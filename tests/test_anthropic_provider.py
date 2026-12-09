import unittest
from unittest.mock import patch

from core.main_engine.llm.anthropic_engine import AnthropicResponseEngine


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload
        self.text = ""

    def json(self):
        return self.payload

    def raise_for_status(self):
        return None


class FakeClient:
    payload = {"content": [{"type": "text", "text": "Claude says hello."}]}
    last_request = None

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def post(self, url, headers, json):
        type(self).last_request = {"url": url, "headers": headers, "json": json}
        return FakeResponse(type(self).payload)


class AnthropicEngineTests(unittest.IsolatedAsyncioTestCase):
    def make_engine(self):
        return AnthropicResponseEngine(model="claude-sonnet-4-5", api_key="anthropic-secret")

    async def test_native_messages_api_request(self):
        engine = self.make_engine()
        with patch("core.main_engine.llm.anthropic_engine.httpx.AsyncClient", FakeClient):
            answer = await engine.handle("Hello")
        self.assertEqual(answer, "Claude says hello.")
        self.assertEqual(FakeClient.last_request["url"], "https://api.anthropic.com/v1/messages")
        self.assertEqual(FakeClient.last_request["headers"]["x-api-key"], "anthropic-secret")

    async def test_tool_use_is_normalized_for_task_orchestrator(self):
        FakeClient.payload = {
            "content": [
                {"type": "text", "text": "I will read that file."},
                {"type": "tool_use", "name": "workspace.read_file", "input": {"path": "notes.txt"}},
            ]
        }
        engine = self.make_engine()
        with patch("core.main_engine.llm.anthropic_engine.httpx.AsyncClient", FakeClient):
            result = await engine.handle_with_tools("Read notes.txt", [{
                "type": "function",
                "function": {
                    "name": "workspace.read_file",
                    "description": "Read a file",
                    "parameters": {"type": "object"},
                },
            }])
        self.assertEqual(result["tool_calls"][0]["name"], "workspace.read_file")
        self.assertEqual(result["tool_calls"][0]["arguments"]["path"], "notes.txt")
        self.assertEqual(FakeClient.last_request["json"]["tools"][0]["name"], "workspace.read_file")
        FakeClient.payload = {"content": [{"type": "text", "text": "Claude says hello."}]}


if __name__ == "__main__":
    unittest.main()
