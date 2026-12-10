"""Native Anthropic Messages API adapter with tool-use normalization."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

from ..prompt_manager import PromptManager
from .provider_engine import ProviderError


class AnthropicResponseEngine:
    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str = "https://api.anthropic.com",
        timeout: float = 120.0,
        lang: str = "ru",
    ) -> None:
        self.provider = "anthropic"
        self.model = model.strip()
        self.api_key = api_key.strip()
        self.base_url = base_url.strip().rstrip("/")
        self.timeout = timeout
        self.prompt_manager = PromptManager(lang=lang)
        parsed = urlparse(self.base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("Anthropic base URL must be a valid HTTP(S) URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Invalid Anthropic base URL")
        if not self.model or not self.api_key:
            raise ValueError("Anthropic model and API key are required")

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

    async def _messages(
        self,
        request: str,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 2048,
            "system": self.prompt_manager.system_prompt,
            "messages": [{"role": "user", "content": request}],
        }
        if tools:
            payload["tools"] = [
                {
                    "name": item["function"]["name"],
                    "description": item["function"].get("description", ""),
                    "input_schema": item["function"].get("parameters", {"type": "object"}),
                }
                for item in tools
            ]
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(
                    f"{self.base_url}/v1/messages",
                    headers=self._headers(),
                    json=payload,
                )
                response.raise_for_status()
                result = response.json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {401, 403}:
                raise ProviderError("Anthropic authentication failed. Check the API key.") from exc
            raise ProviderError(
                f"Anthropic returned HTTP {exc.response.status_code}: {exc.response.text[:500]}",
                retryable=(exc.response.status_code in {408, 409, 425, 429} or exc.response.status_code >= 500 or (exc.response.status_code == 404 and ("model" in exc.response.text.lower() or "not found" in exc.response.text.lower()))),
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Could not connect to Anthropic: {exc}", retryable=True) from exc
        except ValueError as exc:
            raise ProviderError("Anthropic returned invalid JSON") from exc
        if not isinstance(result, dict) or not isinstance(result.get("content"), list):
            raise ProviderError("Anthropic returned an invalid Messages response")
        return result

    async def handle(self, request: str, web_search: bool = False) -> str:
        result = await self._messages(request)
        text = " ".join(
            str(block.get("text", "")).strip()
            for block in result["content"]
            if block.get("type") == "text" and block.get("text")
        ).strip()
        if not text:
            raise ProviderError("Anthropic returned an empty response")
        return text

    async def handle_with_tools(
        self,
        request: str,
        tools: list[dict[str, Any]],
    ) -> dict[str, Any]:
        result = await self._messages(request, tools)
        text_parts = []
        calls = []
        for block in result["content"]:
            if block.get("type") == "text":
                text_parts.append(str(block.get("text", "")))
            elif block.get("type") == "tool_use":
                calls.append({
                    "name": block.get("name"),
                    "arguments": block.get("input") or {},
                })
        return {"content": " ".join(text_parts).strip(), "tool_calls": calls}
