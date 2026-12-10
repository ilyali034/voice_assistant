import unittest
from unittest.mock import AsyncMock

from core.main_engine.llm.router import RoutedResponseEngine
from core.main_engine.llm.provider_engine import ProviderError


class FakeEngine:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = 0

    async def handle(self, request, web_search=False):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result or "ok"

    async def handle_with_tools(self, request, tools):
        self.calls += 1
        if self.error:
            raise self.error
        return {"content": "", "tool_calls": []}


class RouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_code_requests_use_code_route(self):
        made = []
        def factory(config):
            made.append(config)
            return FakeEngine("code-answer")
        router = RoutedResponseEngine({
            "provider": "ollama", "model": "chat-model",
            "llm_routes": {"code": {"provider": "openai", "model": "code-model"}},
        }, factory=factory)
        self.assertEqual(await router.handle("Напиши код на Python"), "code-answer")
        self.assertEqual(made[0]["provider"], "openai")
        self.assertEqual(made[0]["model"], "code-model")

    async def test_chat_requests_use_chat_route(self):
        made = []
        def factory(config):
            made.append(config)
            return FakeEngine("chat-answer")
        router = RoutedResponseEngine({"provider": "ollama", "model": "local"}, factory=factory)
        self.assertEqual(await router.handle("Привет, как дела?"), "chat-answer")
        self.assertEqual(made[0]["model"], "local")

    async def test_transient_failure_uses_fallback(self):
        made = []
        def factory(config):
            made.append(config)
            if config["provider"] == "primary":
                return FakeEngine(error=ProviderError("rate limited", retryable=True))
            return FakeEngine("fallback-answer")
        router = RoutedResponseEngine({
            "provider": "primary", "model": "first",
            "llm_fallbacks": [{"provider": "backup", "model": "second"}],
        }, factory=factory)
        self.assertEqual(await router.handle("Hello"), "fallback-answer")
        self.assertEqual([x["provider"] for x in made], ["primary", "backup"])

    async def test_non_retryable_failure_does_not_fallback(self):
        made = []
        def factory(config):
            made.append(config)
            return FakeEngine(error=ProviderError("bad request", retryable=False))
        router = RoutedResponseEngine({
            "provider": "primary", "model": "first",
            "llm_fallbacks": [{"provider": "backup", "model": "second"}],
        }, factory=factory)
        with self.assertRaises(ProviderError):
            await router.handle("Hello")
        self.assertEqual(len(made), 1)

    async def test_tool_calls_use_planner_route(self):
        made = []
        def factory(config):
            made.append(config)
            return FakeEngine()
        router = RoutedResponseEngine({
            "provider": "ollama", "model": "chat",
            "llm_routes": {"planner": {"provider": "anthropic", "model": "claude"}},
        }, factory=factory)
        await router.handle_with_tools("Create a file", [])
        self.assertEqual(made[0]["provider"], "anthropic")


if __name__ == "__main__":
    unittest.main()
