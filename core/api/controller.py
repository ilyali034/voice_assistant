import asyncio
import json
import logging
import time
from urllib.request import Request, urlopen
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_WAKE = {"ru": "ассистент", "en": "assistant"}


class NotReadyError(RuntimeError):
    """The engine is still loading."""


class VoiceUnavailableError(RuntimeError):
    """The backend has been launched without the voice module."""


class AssistantController:
    def __init__(self, engine_factory: Callable[[dict], Any], settings: dict | None = None) -> None:
        self._factory = engine_factory
        self.settings: dict[str, Any] = {
            "mode": "hybrid", "model": "llama3.2", "provider": "ollama", "base_url": "", "timeout": 120.0, "lang": "ru", "wake": "ассистент", "tts": True, "performance_profile": "balanced",
            **(settings or {}),
        }
        self.engine: Any = None
        self.ready = False
        self.state, self.detail = "thinking", "loading"
        self.requests = 0
        self.started = time.monotonic()
        self._subs: set[asyncio.Queue] = set()
        self._tasks: set[asyncio.Task] = set()
        self._listen_task: asyncio.Task | None = None
        self._lock: asyncio.Lock | None = None
        self._settings_lock: asyncio.Lock | None = None

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._subs.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subs.discard(queue)

    def publish(self, event: str, **data: Any) -> None:
        for queue in list(self._subs):
            try:
                queue.put_nowait((event, data))
            except asyncio.QueueFull: 
                pass

    def close_streams(self) -> None:
        for queue in list(self._subs):
            try:
                queue.put_nowait(None)
            except asyncio.QueueFull:
                pass

    def _error(self, code: str, exc: Exception | str) -> None:
        logger.warning("%s: %s", code, exc)
        self.publish("error", code=code, message=str(exc)[:300])

    def _set_state(self, state: str, detail: str) -> None:
        self.state, self.detail = state, detail
        self.publish("state", state=state, detail=detail)

    def _restore_state(self) -> None:
        if self._listen_task:
            self._set_state("listening", "wake")
        else:
            self._set_state("idle", "idle")

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @property
    def voice(self) -> bool:
        return all(hasattr(self.engine, a) for a in ("wake_up", "voice_r", "voice_tts"))

    def snapshot(self) -> dict:
        return {
            "ready": self.ready,
            "state": self.state,
            "detail": self.detail,
            "listening": self._listen_task is not None,
            "voice": self.voice,
            "settings": dict(self.settings),
            "uptime_s": int(time.monotonic() - self.started),
            "requests": self.requests,
        }

    async def load(self) -> None:
        self.ready = False
        self.publish("ready", ready=False)
        self._set_state("thinking", "loading")
        try:
            t0 = time.perf_counter()
            engine = await asyncio.to_thread(self._factory, dict(self.settings))
            t1 = time.perf_counter()
            await engine.start()
            logger.info("Engine built in %.1fs, started (db, Ollama) in %.1fs",
                        t1 - t0, time.perf_counter() - t1)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Engine failed to start")
            self._error("stopped", exc)
            return
        self.engine = engine
        self._lock = self._lock or asyncio.Lock()
        self._settings_lock = self._settings_lock or asyncio.Lock()
        self.ready = True
        self.publish("ready", ready=True)
        self._set_state("idle", "idle")
        self._spawn(self._warmup())

    async def _warmup(self) -> None:
        """Загрузить модель в память Ollama заранее, чтобы первый ответ не ждал загрузки."""
        llm = getattr(self.engine, "llm_engine", None)
        base_url, model = getattr(llm, "base_url", None), getattr(llm, "model", None)
        if not (base_url and model) or hasattr(llm, "provider"):
            return
        body = json.dumps({
            "model": model, "prompt": "", "stream": False, "keep_alive": "30m",
            "options": {"num_ctx": getattr(llm, "num_ctx", 4096)},
        }).encode()
        request = Request(f"{base_url}/api/generate", data=body,
                          headers={"Content-Type": "application/json"}, method="POST")
        started = time.perf_counter()
        try:
            await asyncio.to_thread(lambda: urlopen(request, timeout=300).read())
            logger.info("LLM '%s' loaded into memory in %.1fs", model, time.perf_counter() - started)
        except Exception as exc:  # noqa: BLE001
            logger.info("LLM warm-up skipped: %s", exc)

    async def shutdown(self) -> None:
        self.close_streams()
        await self._stop_listening()
        for task in list(self._tasks):
            task.cancel()
        if self.engine is not None:
            await self.engine.stop()

    def _require_ready(self) -> None:
        if not self.ready or self.engine is None:
            raise NotReadyError("Assistant is still loading")

    async def ask(self, text: str) -> str:
        self._require_ready()
        async with self._lock:
            self.publish("message", role="user", text=text)
            self._set_state("thinking", "think")
            started = time.perf_counter()
            try:
                response = await self.engine.service.handle_request(text)
            except Exception as exc:  # noqa: BLE001
                self._error("answer", exc)
                self._restore_state()
                raise
            self.publish("latency", seconds=round(time.perf_counter() - started, 2))
            self.publish("message", role="assistant", text=response)
            self.requests += 1
            self._spawn(self._save(text, response))
            self._restore_state()
            return response

    async def speak(self, text: str) -> None:
        if not (self.settings["tts"] and text and self.voice):
            return
        async with self._lock:
            self._set_state("speaking", "speak")
            try:
                await self.engine.voice_tts.say(text)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._error("tts", exc)
            finally:
                self._restore_state()

    async def handle_text(self, text: str) -> str:
        """Запрос из API: ответ возвращается сразу, озвучка идёт в фоне."""
        response = await self.ask(text)
        if response:
            self._spawn(self.speak(response))
        return response

    async def _save(self, request: str, response: str) -> None:
        db = getattr(self.engine, "db", None)
        if db is None:
            return
        try:
            await db.save_chat_message(text=request, role="user")
            await db.save_chat_message(text=response, role="assistant")
        except Exception:  # noqa: BLE001
            logger.exception("Could not save chat messages")

    async def history(self, limit: int) -> list[dict]:
        self._require_ready()
        db = getattr(self.engine, "db", None)
        return [dict(row) for row in await db.get_chat_history(limit)] if db else []

    async def set_listening(self, enabled: bool) -> bool:
        self._require_ready()
        if enabled:
            if not self.voice:
                raise VoiceUnavailableError("Backend runs without voice (ASSISTANT_VOICE=0)")
            if self._listen_task is None:
                self._listen_task = asyncio.create_task(self._voice_loop())
                self.publish("listening", enabled=True)
                self._set_state("listening", "wake")
        else:
            await self._stop_listening()
        return self._listen_task is not None

    async def _stop_listening(self) -> None:
        task, self._listen_task = self._listen_task, None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.publish("listening", enabled=False)
        self._set_state("idle", "idle")

    async def _voice_loop(self) -> None:
        me = asyncio.current_task()
        try:
            while True:
                self._set_state("listening", "wake")
                if not await self.engine.wake_up.recognize_wake_up_word(self.settings["wake"]):
                    break
                self._set_state("listening", "command")
                request = await self.engine.voice_r.start_recognize()
                if not request:
                    continue
                try:
                    response = await self.ask(request)
                except Exception:  # noqa: BLE001  
                    await asyncio.sleep(1)
                    continue
                await self.speak(response)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._error("voice", exc)
        finally:
            if self._listen_task is me:
                self._listen_task = None
                self.publish("listening", enabled=False)
                self._set_state("idle", "idle")

    async def update_settings(self, patch: dict) -> dict:
        self._require_ready()
        async with self._settings_lock:
            old = dict(self.settings)
            new = {**old, **{k: v for k, v in patch.items() if v is not None}}
            if new["lang"] != old["lang"] and "wake" not in patch and old["wake"] == DEFAULT_WAKE.get(old["lang"]):
                new["wake"] = DEFAULT_WAKE.get(new["lang"], new["wake"])

            provider_changed = any(
                new.get(key) != old.get(key)
                for key in ("provider", "base_url", "profile_id", "model", "llm_routes", "llm_fallbacks")
            )
            reload_required = (
                new["lang"] != old["lang"]
                or new["mode"] != old["mode"]
                or new.get("performance_profile") != old.get("performance_profile")
                or provider_changed
            )
            self.settings = new
            try:
                if reload_required:
                    await self._reload()
                elif new["model"] != old["model"] and hasattr(self.engine.llm_engine, "model"):
                    self.engine.llm_engine.model = new["model"]
            except Exception:
                self.settings = old
                self.publish("settings", **self.settings)
                raise

            self.publish("settings", **self.settings)
            return dict(self.settings)

    async def _reload(self) -> None:
        """Build and start a replacement before swapping out the working engine."""
        old_engine = self.engine
        replacement = None
        transferred_process = None
        transferred = False

        try:
            replacement = await asyncio.to_thread(self._factory, dict(self.settings))

            # Reuse an assistant-owned local Ollama process when the replacement
            # targets the same endpoint; otherwise the second engine may fail to bind.
            old_llm = getattr(old_engine, "llm_engine", None)
            new_llm = getattr(replacement, "llm_engine", None)
            old_process = getattr(old_engine, "_ollama_server_process", None)
            if (
                old_process is not None
                and getattr(old_llm, "base_url", None)
                and getattr(old_llm, "base_url", None) == getattr(new_llm, "base_url", None)
                and hasattr(replacement, "_ollama_server_process")
            ):
                transferred_process = old_process
                replacement._ollama_server_process = old_process
                old_engine._ollama_server_process = None
                transferred = True

            await replacement.start()
        except Exception:
            if transferred and old_engine is not None:
                old_engine._ollama_server_process = transferred_process
                replacement._ollama_server_process = None
            if replacement is not None:
                try:
                    await replacement.stop()
                except Exception:  # noqa: BLE001
                    logger.exception("Could not clean up failed replacement engine")
            raise

        await self._stop_listening()
        self.ready = False
        self.publish("ready", ready=False)
        async with self._lock:
            self.engine = replacement
            if old_engine is not None:
                try:
                    await old_engine.stop()
                except Exception as exc:  # noqa: BLE001
                    self._error("generic", exc)

        self.ready = True
        self.publish("ready", ready=True)
        self._set_state("idle", "idle")
        self._spawn(self._warmup())
