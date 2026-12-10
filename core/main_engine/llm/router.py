"""Task-aware LLM routing with bounded provider fallback.

The router never retries arbitrary tool execution: it only retries the model request
before a tool plan is handed to the Host Agent.
"""
from __future__ import annotations

import os
import re
from typing import Any, Callable

import httpx

from .provider_config import build_response_engine
from .provider_engine import ProviderError


_CODE_RE = re.compile(
    r"\b(code|coding|program|python|java|golang|debug|bug|refactor|"
    r"реализуй|напиши код|исправь код|программ|функци[яию]|класс|ошибк[ауи])\b",
    re.IGNORECASE,
)


class RoutedResponseEngine:
    """Select chat/code/planner models and retry transient failures on fallbacks."""

    def __init__(self, settings: dict[str, Any], factory: Callable = build_response_engine):
        self.settings = dict(settings)
        self.factory = factory
        self._cache: dict[tuple, Any] = {}
        self.model = str(settings.get("model", "llama3.2"))
        self.provider = str(settings.get("provider", "ollama"))
        self.base_url = str(settings.get("base_url") or os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434"))

    def _config_for(self, role: str) -> list[dict[str, Any]]:
        base = {
            "provider": self.settings.get("provider", "ollama"),
            "model": self.settings.get("model", "llama3.2"),
            "base_url": self.settings.get("base_url", ""),
            "profile_id": self.settings.get("profile_id", "default"),
            "timeout": self.settings.get("timeout", 120.0),
            "lang": self.settings.get("lang", "ru"),
        }
        route = self.settings.get("llm_routes", {}).get(role, {})
        primary = {**base, **(route if isinstance(route, dict) else {})}
        configs = [primary]
        for item in self.settings.get("llm_fallbacks", []):
            if not isinstance(item, dict):
                continue
            if item.get("role") not in (None, role):
                continue
            candidate = {**base, **{k: v for k, v in item.items() if k != "role"}}
            if (candidate.get("provider"), candidate.get("model"), candidate.get("profile_id")) != (
                primary.get("provider"), primary.get("model"), primary.get("profile_id")
            ):
                configs.append(candidate)
        return configs[:4]

    def _engine(self, config: dict[str, Any]):
        key = tuple(sorted((k, str(v)) for k, v in config.items()))
        if key not in self._cache:
            self._cache[key] = self.factory(config)
        return self._cache[key]

    @staticmethod
    def _retryable(exc: Exception) -> bool:
        if isinstance(exc, ProviderError):
            return bool(getattr(exc, "retryable", False))
        if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, TimeoutError, ConnectionError)):
            return True
        if isinstance(exc, RuntimeError):
            message = str(exc).casefold()
            return any(marker in message for marker in (
                "timed out", "timeout", "connection refused", "could not connect",
                "temporarily unavailable", "http 5", "model not found", "could not pull ollama model",
            ))
        return False

    async def _invoke(self, role: str, method: str, *args):
        configs = self._config_for(role)
        last_error: Exception | None = None
        for index, config in enumerate(configs):
            try:
                engine = self._engine(config)
                return await getattr(engine, method)(*args)
            except Exception as exc:
                last_error = exc
                if index + 1 >= len(configs) or not self._retryable(exc):
                    raise
        if last_error:
            raise last_error
        raise RuntimeError("No LLM route is configured")

    async def handle(self, request: str, web_search: bool = False) -> str:
        role = "code" if _CODE_RE.search(request) else "chat"
        return await self._invoke(role, "handle", request, web_search)

    async def handle_with_tools(self, request: str, tools: list[dict[str, Any]]) -> dict[str, Any]:
        return await self._invoke("planner", "handle_with_tools", request, tools)

    async def test_connection(self) -> dict[str, Any]:
        return await self._invoke("chat", "test_connection")
