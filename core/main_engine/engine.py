import asyncio
import shutil
import subprocess
import time
from pathlib import Path
from typing import Literal
from urllib.error import URLError
from urllib.request import Request, urlopen

from .assistant_service import AssistantService
from .agent_memory import AgentMemoryResponseEngine, AgentMemoryStore
from .response_engine import ActionEngine, ResponseEngine
from .database.db_sql import DBManager
from ..runtime.plan import RuntimeMode, RuntimePlan

AssistantMode = Literal["hybrid", "llm", "actions", "agent_memory"]


class HybridResponseEngine:
    """Route known desktop commands to actions and other requests to the LLM."""

    def __init__(self, llm: ResponseEngine, actions: ActionEngine) -> None:
        self.llm = llm
        self.actions = actions

    async def handle(self, request: str) -> str:
        if self.actions.can_handle(request):
            return await self.actions.handle(request)
        return await self.llm.handle(request)


class AssistentEngine:
    """Application facade that wires independently optional assistant capabilities.

    The legacy constructor remains supported. Passing a RuntimePlan opts into
    explicit capability loading: Actions runtime does not import or instantiate
    Ollama, Vosk, or TTS modules.
    """

    def __init__(
        self,
        lang: str = "ru",
        volume: float = 1.0,
        assistant_mode: AssistantMode = "hybrid",
        llm_model: str = "llama3.2",
        ollama_url: str = "http://localhost:11434",
        ollama_timeout: float = 120.0,
        ollama_num_ctx: int = 4096,
        prompt_preset: str = "assistant",
        custom_prompt: str | None = None,
        llm_engine: ResponseEngine | None = None,
        action_engine: ActionEngine | None = None,
        runtime_plan: RuntimePlan | None = None,
        agent_memory_settings: dict | None = None,
    ) -> None:
        self.runtime_plan = runtime_plan
        self.db = DBManager(Path(__file__).resolve().parents[1] / "chat.db")
        self.voice_enabled = runtime_plan.voice_enabled if runtime_plan else True

        if runtime_plan is not None:
            mode_by_runtime = {
                RuntimeMode.ACTIONS: "actions",
                RuntimeMode.CLOUD: "llm",
                RuntimeMode.LOCAL: "llm",
                RuntimeMode.HYBRID: "hybrid",
            }
            if runtime_plan.mode not in mode_by_runtime:
                raise ValueError("Server runtime plans must use the headless server factory")
            assistant_mode = mode_by_runtime[runtime_plan.mode]
            if runtime_plan.mode is RuntimeMode.ACTIONS:
                llm_engine = None

        self.voice_r = None
        self.voice_tts = None
        self.wake_up = None
        if self.voice_enabled:
            # Audio dependencies and Vosk model are imported only when voice is selected.
            from .voice_engine.voice import VoiceRecognition, VoiceTTSModule, WakeUpModule

            print("Загружаю модель распознавания речи Vosk...", flush=True)
            self.voice_r = VoiceRecognition()
            self.voice_tts = VoiceTTSModule(lang=lang, volume=volume)
            self.wake_up = WakeUpModule(model=self.voice_r.model)

        self.action_engine = action_engine or ActionEngine()
        self.llm_engine = llm_engine
        should_create_default_llm = runtime_plan is None or runtime_plan.local_inference_enabled
        if self.llm_engine is None and should_create_default_llm:
            from .llm.ollama_engine import OllamaResponseEngine

            self.llm_engine = OllamaResponseEngine(
                model=llm_model,
                base_url=ollama_url,
                timeout=ollama_timeout,
                num_ctx=ollama_num_ctx,
                lang=lang,
                prompt_preset=prompt_preset,
                custom_prompt=custom_prompt,
            )
        if runtime_plan is not None and runtime_plan.cloud_inference_enabled and self.llm_engine is None:
            raise ValueError("Cloud runtime requires an injected cloud LLM engine")

        self.response_engines: dict[str, ResponseEngine] = {
            "actions": self.action_engine,
        }
        self.agent_memory_engine = None
        if self.llm_engine is not None:
            self.response_engines["llm"] = self.llm_engine
            self.response_engines["hybrid"] = HybridResponseEngine(
                self.llm_engine, self.action_engine
            )
            memory_settings = agent_memory_settings or {}
            self.agent_memory_engine = AgentMemoryResponseEngine(
                self.llm_engine,
                AgentMemoryStore(
                    document_path=memory_settings.get("document_path"),
                    qdrant_path=memory_settings.get("qdrant_path"),
                    qdrant_url=memory_settings.get("qdrant_url"),
                    qdrant_api_key=memory_settings.get("qdrant_api_key"),
                    collection=memory_settings.get("collection", "agent_memory"),
                    embedding_url=memory_settings.get("embedding_url"),
                    embedding_model=memory_settings.get("embedding_model"),
                    embedding_timeout=float(memory_settings.get("embedding_timeout", 60.0)),
                    user_id=memory_settings.get("user_id", "default"),
                ),
            )
            self.response_engines["agent_memory"] = self.agent_memory_engine

        self.service = AssistantService(
            self.response_engines,
            assistant_mode=assistant_mode,
        )
        self._ollama_server_process: subprocess.Popen[str] | None = None
        self._started = False

    @property
    def assistant_mode(self) -> str:
        """Return the selected response mode."""
        return self.service.assistant_mode

    @assistant_mode.setter
    def assistant_mode(self, mode: AssistantMode) -> None:
        self.select_mode(mode)

    @property
    def available_prompt_presets(self) -> tuple[str, ...]:
        """Return built-in presets when the configured LLM engine is Ollama."""
        return self._get_ollama_engine().prompt_manager.available_presets

    def select_prompt_preset(self, preset: str) -> None:
        self._get_ollama_engine().prompt_manager.select_preset(preset)

    def set_custom_prompt(self, prompt: str) -> None:
        self._get_ollama_engine().prompt_manager.set_custom_prompt(prompt)

    def clear_custom_prompt(self) -> None:
        self._get_ollama_engine().prompt_manager.clear_custom_prompt()

    def _get_ollama_engine(self):
        if self.llm_engine is None:
            raise RuntimeError("This runtime does not include an LLM engine.")
        from .llm.ollama_engine import OllamaResponseEngine

        if not isinstance(self.llm_engine, OllamaResponseEngine):
            raise RuntimeError(
                "Prompt settings are available only with OllamaResponseEngine."
            )
        return self.llm_engine

    def select_mode(self, mode: AssistantMode) -> None:
        """Select an available mode and manage only the configured local runtime."""
        self.service.select_mode(mode)
        if not self._started:
            return
        if mode in {"hybrid", "llm", "agent_memory"}:
            self._ensure_ollama_server_running()
        else:
            self._stop_ollama_server()

    def _should_manage_ollama(self, mode: str | None = None) -> bool:
        selected_mode = mode or self.service.assistant_mode
        if selected_mode not in {"hybrid", "llm", "agent_memory"} or self.llm_engine is None:
            return False
        from .llm.ollama_engine import OllamaResponseEngine

        if not isinstance(self.llm_engine, OllamaResponseEngine) and getattr(self.llm_engine, "provider", None) != "ollama":
            return False
        parsed_url = self.llm_engine.base_url.lower()
        return "localhost" in parsed_url or "127.0.0.1" in parsed_url or "0.0.0.0" in parsed_url

    def _wait_for_ollama_server(self, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        request = Request(f"{self.llm_engine.base_url}/api/tags", method="GET")

        while time.monotonic() < deadline:
            if self._ollama_server_process is not None and self._ollama_server_process.poll() is not None:
                raise RuntimeError("The Ollama server process exited before it became ready.")
            try:
                with urlopen(request, timeout=1) as response:
                    if response.status == 200:
                        return
            except (URLError, OSError, ValueError):
                pass
            time.sleep(0.5)

        raise RuntimeError(
            f"Ollama did not start on {self.llm_engine.base_url} within {timeout} seconds."
        )

    def _ensure_ollama_model_ready(self) -> None:
        if not self._should_manage_ollama():
            return

        model_name = getattr(self.llm_engine, "model", "")
        if not model_name:
            return

        if shutil.which("ollama") is None:
            raise RuntimeError(
                "Ollama command is not available in PATH. Install Ollama or add it to PATH."
            )

        try:
            result = subprocess.run(
                ["ollama", "list"],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            raise RuntimeError("Could not query the installed Ollama models.") from exc

        installed = set()
        if result.returncode == 0:
            for line in (result.stdout or "").splitlines()[1:]:
                parts = line.split()
                if parts:
                    installed.add(parts[0].strip())

        if any(model_name == name or name.startswith(f"{model_name}:") for name in installed):
            return

        print(f"Скачиваю модель Ollama «{model_name}»...", flush=True)
        pull = subprocess.run(["ollama", "pull", model_name], check=False)
        if pull.returncode != 0:
            raise RuntimeError(
                f"Ollama could not pull model '{model_name}'. See the Ollama output above."
            )

    def _ensure_ollama_server_running(self) -> None:
        if not self._should_manage_ollama():
            return
        if self._ollama_server_process is not None and self._ollama_server_process.poll() is None:
            return

        if shutil.which("ollama") is None:
            raise RuntimeError(
                "Ollama command is not available in PATH. Install Ollama or add it to PATH."
            )

        self._ollama_server_process = subprocess.Popen(
            ["ollama", "serve"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
        self._wait_for_ollama_server()
        self._ensure_ollama_model_ready()

    def _stop_ollama_server(self) -> None:
        if self._ollama_server_process is None:
            return
        process = self._ollama_server_process
        self._ollama_server_process = None

        if process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=10)
            except (subprocess.TimeoutExpired, OSError):
                process.kill()

    async def start(self) -> None:
        """Initialize persistence and only the runtime components selected."""
        if self._started:
            return
        print("Подключаю локальную базу данных...", flush=True)
        try:
            await self.db.connect()
            await self.db.init_database()
        except Exception:
            await self.db.disconnect()
            raise
        self._started = True

        if self._should_manage_ollama():
            print("Запускаю Ollama и проверяю модель...", flush=True)
            await asyncio.to_thread(self._ensure_ollama_server_running)
        if (
            self.agent_memory_engine is not None
            and self.service.assistant_mode == "agent_memory"
        ):
            await self.agent_memory_engine.start()

    async def stop(self) -> None:
        if self.agent_memory_engine is not None and self.agent_memory_engine.memory._started:
            await self.agent_memory_engine.stop()
        if self._started:
            await self.db.disconnect()
            self._started = False
        self._stop_ollama_server()

    async def start_assistent(self, wake_word: str = "ассистент") -> None:
        if not self.voice_enabled or self.wake_up is None or self.voice_r is None:
            raise RuntimeError("Voice capability is not enabled in the selected runtime.")
        if not self._started:
            await self.start()

        try:
            while True:
                detected = await self.wake_up.recognize_wake_up_word(wake_word)
                if not detected:
                    return

                request = await self.voice_r.start_recognize()
                if not request:
                    continue

                response = await self.service.handle_request(request)
                await self.voice_tts.say(response)
                await self.db.save_chat_message(text=request, role="user")
                await self.db.save_chat_message(text=response, role="assistant")

        except asyncio.CancelledError:
            raise
