import asyncio
import json
import os
import threading

import anyio  # noqa: F401
import httpcore  # noqa: F401
import httpx
from PyQt5.QtCore import QThread, pyqtSignal

STATE_KEYS = {
    "idle": "st_idle", "wake": "st_wake", "command": "st_cmd",
    "think": "st_think", "speak": "st_speak", "loading": "st_loading",
}
ERR_KEYS = {"answer": "err_answer", "voice": "err_voice", "tts": "err_tts", "stopped": "err_stopped"}
SYNC_KEYS = ("mode", "lang", "wake", "tts", "performance_profile")


class Worker(QThread):
    state = pyqtSignal(str, str)         
    message = pyqtSignal(str, str)       
    error = pyqtSignal(str, str)         
    latency = pyqtSignal(float)
    ready = pyqtSignal()                 
    loading = pyqtSignal()               
    offline = pyqtSignal()               
    listening_changed = pyqtSignal(bool)
    stats = pyqtSignal(dict)
    settings = pyqtSignal(dict)
    weather = pyqtSignal(dict)          # {'city': str, 'current': dict}
    weather_failed = pyqtSignal()

    def __init__(self, cfg: dict) -> None:
        super().__init__()
        self.cfg = dict(cfg)
        self.url = (os.environ.get("ASSISTANT_API_URL") or "http://127.0.0.1:8765").rstrip("/")
        self.key = os.environ.get("ASSISTANT_API_KEY", "")
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue | None = None
        self._client: httpx.AsyncClient | None = None
        self._ext: httpx.AsyncClient | None = None   
        self._lock = threading.Lock()
        self._pending: list[tuple] = []
        self._tasks: set[asyncio.Task] = set()
        self._connected = False

    def submit(self, *cmd) -> None:
        with self._lock:
            loop, queue = self._loop, self._queue
            if not (loop and queue):     
                self._pending.append(cmd)
                return
        try:
            loop.call_soon_threadsafe(queue.put_nowait, cmd)
        except RuntimeError:  
            pass

    def run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except Exception as exc:  # noqa: BLE001
            self.error.emit("err_stopped", str(exc))
        finally:
            self._loop.close()
            self._loop = None

    async def _main(self) -> None:
        queue = asyncio.Queue()
        with self._lock:
            for cmd in self._pending:
                queue.put_nowait(cmd)
            self._pending.clear()
            self._queue = queue
        if not self.key:
            self.error.emit("err_generic", "ASSISTANT_API_KEY is not set")
        async with httpx.AsyncClient(
            base_url=self.url,
            headers={"Authorization": f"Bearer {self.key}"} if self.key else {},  
            timeout=httpx.Timeout(10.0, read=300.0),
        ) as client, httpx.AsyncClient(timeout=8.0) as ext:
            self._client, self._ext = client, ext
            background = [asyncio.create_task(self._events_loop()), asyncio.create_task(self._stats_loop())]
            try:
                while True:
                    cmd = await self._queue.get()
                    if cmd[0] == "stop":
                        break
                    task = asyncio.create_task(self._command(cmd))
                    self._tasks.add(task)
                    task.add_done_callback(self._tasks.discard)
            finally:
                everything = background + list(self._tasks)
                for task in everything:
                    task.cancel()
                await asyncio.gather(*everything, return_exceptions=True)

    async def _command(self, cmd: tuple) -> None:
        kind = cmd[0]
        try:
            if kind == "text":
                r = await self._client.post("/v1/requests", json={"request": cmd[1]})
                r.raise_for_status()     
            elif kind == "listen":
                r = await self._client.post("/v1/voice/listen", json={"enabled": cmd[1]})
                r.raise_for_status()
            elif kind == "cfg":
                patch = {k: v for k, v in cmd[1].items() if k in SYNC_KEYS}
                r = await self._client.put("/v1/settings", json=patch)
                r.raise_for_status()
            elif kind == "llm":
                patch = dict(cmd[1])
                test_connection = bool(patch.pop("test_connection", False))
                if not patch.get("api_key"):
                    patch.pop("api_key", None)
                r = await self._client.put("/v1/llm/provider", json=patch)
                r.raise_for_status()
                if test_connection:
                    test_payload = {
                        "provider": patch["provider"],
                        "model": patch["model"],
                        "base_url": patch.get("base_url") or None,
                        "profile_id": patch.get("profile_id", "default"),
                    }
                    tested = await self._client.post("/v1/llm/test", json=test_payload)
                    tested.raise_for_status()
                    result = tested.json()
                    self.message.emit("assistant", f"LLM connection successful: {result.get('provider')} / {result.get('model')}")
            elif kind == "llm_test":
                r = await self._client.post("/v1/llm/test", json=cmd[1])
                r.raise_for_status()
                result = r.json()
                self.message.emit("assistant", f"LLM connection successful: {result.get('provider')} / {result.get('model')}")
            elif kind == "stats":
                await self._fetch_stats()
            elif kind == "weather":
                await self._fetch_weather(cmd[1], cmd[2])
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            if kind == "listen":
                self.listening_changed.emit(False)
            key = {"text": "err_answer", "listen": "err_voice"}.get(kind, "err_generic")
            self.error.emit(key, self._explain(exc))

    @staticmethod
    def _explain(exc: Exception) -> str:
        if isinstance(exc, httpx.HTTPStatusError):
            try:
                detail = exc.response.json().get("detail")
                if isinstance(detail, str):
                    return detail
                if isinstance(detail, list) and detail and isinstance(detail[0], dict):
                    return str(detail[0].get("msg", ""))[:200]
            except ValueError:
                pass
            return f"HTTP {exc.response.status_code}"
        if isinstance(exc, httpx.ConnectError):
            return "backend unreachable"
        return str(exc) or exc.__class__.__name__

    async def _events_loop(self) -> None:
        delay = 1.0
        while True:
            try:
                async with self._client.stream(
                    "GET", "/v1/events", timeout=httpx.Timeout(10.0, read=45.0) 
                ) as r:
                    r.raise_for_status()
                    event, data = None, []
                    async for line in r.aiter_lines():
                        if line == "":
                            if event and data:
                                delay = 1.0
                                self._dispatch(event, json.loads("\n".join(data)))
                            event, data = None, []
                        elif line.startswith("event:"):
                            event = line[6:].strip()
                        elif line.startswith("data:"):
                            data.append(line[5:].lstrip())
            except asyncio.CancelledError:
                raise
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 401:
                    self.error.emit("err_generic", "Invalid API key (ASSISTANT_API_KEY)")
                    delay = 10.0
            except Exception:  # noqa: BLE001 
                pass
            self._connected = False
            self.offline.emit()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 5.0)

    def _dispatch(self, event: str, d: dict) -> None:
        if event == "status":
            self._connected = True
            self.settings.emit(d["settings"])
            self.state.emit(d["state"], STATE_KEYS.get(d["detail"], "st_idle"))
            self.listening_changed.emit(d["listening"])
            (self.ready if d["ready"] else self.loading).emit()
        elif event == "state":
            self.state.emit(d["state"], STATE_KEYS.get(d["detail"], "st_idle"))
        elif event == "ready":
            (self.ready if d["ready"] else self.loading).emit()
        elif event == "message":
            self.message.emit(d["role"], d["text"])
        elif event == "latency":
            self.latency.emit(float(d["seconds"]))
        elif event == "listening":
            self.listening_changed.emit(bool(d["enabled"]))
        elif event == "settings":
            self.settings.emit(d)
        elif event == "error":
            self.error.emit(ERR_KEYS.get(d["code"], "err_generic"), d["message"])

    async def _fetch_weather(self, city: str, lang: str) -> None:
        try:
            g = await self._ext.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"count": 1, "language": lang, "name": city},
            )
            g.raise_for_status()
            place = g.json()["results"][0]
            w = await self._ext.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": place["latitude"], "longitude": place["longitude"],
                    "wind_speed_unit": "ms",
                    "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
                               "wind_speed_10m,weather_code",
                },
            )
            w.raise_for_status()
            self.weather.emit({"city": place["name"], "current": w.json()["current"]})
        except Exception:  # noqa: BLE001
            self.weather_failed.emit()

    async def _fetch_stats(self) -> None:
        r = await self._client.get("/v1/stats", timeout=5.0)
        r.raise_for_status()
        self.stats.emit(r.json())

    async def _stats_loop(self) -> None:
        while True:
            if self._connected:
                try:
                    await self._fetch_stats()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    pass
            await asyncio.sleep(3)