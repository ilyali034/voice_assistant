"""Backend entry point: ``python -m core.api.server``.

Environment variables:
ASSISTANT_API_KEY   required
ASSISTANT_HOST      defaults to 127.0.0.1
ASSISTANT_PORT      defaults to 8765
ASSISTANT_VOICE     1 (default) — full engine with microphone and voice output; 0 — text-only
ASSISTANT_MODE      hybrid | llm | actions | agent_memory (defaults to 'hybrid', or 'llm' if voice is disabled)
ASSISTANT_MODEL     Ollama model; defaults to 'llama3.2'
ASSISTANT_LANGUAGE  ru | en
OLLAMA_BASE_URL, OLLAMA_TIMEOUT_S
OLLAMA_KEEP_ALIVE   duration to keep the model in memory (defaults to 30m)
"""

import logging
import os

import uvicorn
from fastapi import FastAPI

from ..main_engine.assistant_service import AssistantService
from ..main_engine.agent_memory import AgentMemoryResponseEngine, AgentMemoryStore
from ..main_engine.llm.router import RoutedResponseEngine
from ..main_engine.llm.provider_config import load_llm_routing_config
from .app import create_app
from .controller import DEFAULT_WAKE, AssistantController
from ..main_engine.task_orchestrator import HostTaskOrchestrator


class TextEngine:

    def __init__(self, cfg: dict) -> None:
        self.llm_engine = RoutedResponseEngine(cfg)
        self.memory_engine = AgentMemoryResponseEngine(self.llm_engine, AgentMemoryStore())
        self.service = AssistantService(
            {"llm": self.llm_engine, "agent_memory": self.memory_engine},
            assistant_mode=cfg.get("mode", "llm"),
        )

    def select_mode(self, mode: str) -> None:
        self.service.select_mode(mode)

    async def start(self) -> None:
        if self.service.assistant_mode == "agent_memory":
            await self.memory_engine.start()

    async def stop(self) -> None:
        if self.memory_engine.memory._started:
            await self.memory_engine.stop()


def _full_engine(cfg: dict):
    from ..main_engine.engine import AssistentEngine
    from ..runtime.plan import RuntimePlan

    if cfg.get("performance_profile") == "low-resource":
        return AssistentEngine(
            lang=cfg["lang"],
            assistant_mode="actions",
            llm_model=cfg["model"],
            runtime_plan=RuntimePlan.low_resource(),
        )

    return AssistentEngine(
        lang=cfg["lang"],
        assistant_mode=cfg["mode"],
        llm_model=cfg["model"],
        ollama_url=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434"),
        ollama_timeout=float(os.environ.get("OLLAMA_TIMEOUT_S", "120")),
        ollama_num_ctx=int(os.environ.get("OLLAMA_NUM_CTX", "4096")),
        llm_engine=RoutedResponseEngine(cfg),
    )


def create_server_app(api_key: str | None = None) -> FastAPI:
    resolved_api_key = api_key or os.environ.get("ASSISTANT_API_KEY", "")
    if not resolved_api_key.strip():
        raise ValueError("Set ASSISTANT_API_KEY before starting the backend")

    voice = os.environ.get("ASSISTANT_VOICE", "1") != "0"
    lang = os.environ.get("ASSISTANT_LANGUAGE", "ru")
    controller = AssistantController(
        _full_engine if voice else TextEngine,
        {
            "mode": os.environ.get("ASSISTANT_MODE", "hybrid" if voice else "llm"),
            "model": os.environ.get("ASSISTANT_MODEL", "llama3.2"),
            "provider": os.environ.get("ASSISTANT_LLM_PROVIDER", "ollama"),
            "base_url": os.environ.get("ASSISTANT_LLM_BASE_URL", ""),
            "timeout": float(os.environ.get("ASSISTANT_LLM_TIMEOUT_S", "120")),
            "lang": lang,
            "wake": os.environ.get("ASSISTANT_WAKE", DEFAULT_WAKE.get(lang, "ассистент")),
            "performance_profile": os.environ.get("ASSISTANT_PROFILE", "balanced"),
            **load_llm_routing_config(),
        },
    )
    host_agent_url = os.environ.get("ASSISTANT_HOST_AGENT_URL", "").strip()
    host_agent_token = os.environ.get("ASSISTANT_HOST_AGENT_TOKEN", "").strip()
    task_orchestrator = None
    if host_agent_url and len(host_agent_token) >= 32:
        task_orchestrator = HostTaskOrchestrator(
            host_agent_url=host_agent_url,
            host_agent_token=host_agent_token,
            timeout=float(os.environ.get("ASSISTANT_HOST_AGENT_TIMEOUT_S", "60")),
        )
    return create_app(None, resolved_api_key, controller, task_orchestrator)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    os.environ.setdefault("OLLAMA_KEEP_ALIVE", "30m")
    api = create_server_app()
    host = os.environ.get("ASSISTANT_HOST", "127.0.0.1")
    port = int(os.environ.get("ASSISTANT_PORT", "8765"))
    uvicorn.run(api, host=host, port=port, timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
