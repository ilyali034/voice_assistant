import unittest
from unittest.mock import patch

from core.main_engine.llm.provider_engine import (
    OpenAICompatibleResponseEngine,
    ProviderError,
)


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
        self.text = "provider error"

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx
            request = httpx.Request("POST", "https://provider.test/v1/chat/completions")
            response = httpx.Response(self.status_code, request=request, text=self.text)
            raise httpx.HTTPStatusError("request failed", request=request, response=response)


class FakeAsyncClient:
    response_payload = {
        "choices": [{
            "message": {
                "role": "assistant",
                "content": "Hello from cloud.",
                "tool_calls": [],
            }
        }]
    }
    last_request = None

    def __init__(self, *args, **kwargs):
        self.timeout = kwargs.get("timeout")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def post(self, url, headers, json):
        type(self).last_request = {"url": url, "headers": headers, "json": json}
        return FakeResponse(type(self).response_payload)


class ProviderEngineTests(unittest.IsolatedAsyncioTestCase):
    def make_engine(self, base_url="https://api.example.test"):
        return OpenAICompatibleResponseEngine(
            provider="custom",
            model="test-model",
            base_url=base_url,
            api_key="secret-test-key",
        )

    def test_base_url_normalization(self):
        self.assertEqual(self.make_engine().base_url, "https://api.example.test/v1")
        self.assertEqual(
            self.make_engine("https://generativelanguage.googleapis.com/v1beta/openai").base_url,
            "https://generativelanguage.googleapis.com/v1beta/openai",
        )

    def test_rejects_credentials_embedded_in_url(self):
        with self.assertRaises(ValueError):
            self.make_engine("https://user:password@example.test/v1")

    def test_custom_local_endpoint_does_not_require_api_key(self):
        engine = OpenAICompatibleResponseEngine(
            provider="custom",
            model="local-model",
            base_url="http://127.0.0.1:1234/v1",
            api_key="",
        )
        self.assertNotIn("Authorization", engine._headers())

    async def test_chat_completion_uses_bearer_auth_and_selected_model(self):
        engine = self.make_engine()
        with patch("core.main_engine.llm.provider_engine.httpx.AsyncClient", FakeAsyncClient):
            answer = await engine.handle("Hello", web_search=False)
        self.assertEqual(answer, "Hello from cloud.")
        self.assertEqual(FakeAsyncClient.last_request["json"]["model"], "test-model")
        self.assertEqual(
            FakeAsyncClient.last_request["headers"]["Authorization"],
            "Bearer secret-test-key",
        )

    async def test_tool_call_response_is_normalized(self):
        FakeAsyncClient.response_payload = {
            "choices": [{
                "message": {
                    "content": "",
                    "tool_calls": [{
                        "function": {
                            "name": "workspace.read_file",
                            "arguments": "{\"path\": \"notes.txt\"}",
                        }
                    }],
                }
            }]
        }
        engine = self.make_engine()
        with patch("core.main_engine.llm.provider_engine.httpx.AsyncClient", FakeAsyncClient):
            result = await engine.handle_with_tools("Read notes", [{
                "type": "function",
                "function": {"name": "workspace.read_file", "parameters": {"type": "object"}},
            }])
        self.assertEqual(result["tool_calls"][0]["name"], "workspace.read_file")
        self.assertEqual(result["tool_calls"][0]["arguments"]["path"], "notes.txt")
        FakeAsyncClient.response_payload = {
            "choices": [{"message": {"role": "assistant", "content": "Hello from cloud.", "tool_calls": []}}]
        }

    async def test_authentication_errors_are_sanitized(self):
        class UnauthorizedClient(FakeAsyncClient):
            async def post(self, url, headers, json):
                import httpx
                request = httpx.Request("POST", url)
                response = httpx.Response(401, request=request, text="invalid api key secret")
                raise httpx.HTTPStatusError("unauthorized", request=request, response=response)

        engine = self.make_engine()
        with patch("core.main_engine.llm.provider_engine.httpx.AsyncClient", UnauthorizedClient):
            with self.assertRaisesRegex(ProviderError, "Check the API key"):
                await engine.handle("Hello", web_search=False)


if __name__ == "__main__":
    unittest.main()
