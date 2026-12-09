import unittest
from unittest.mock import patch

from core.main_engine.task_orchestrator import HostTaskOrchestrator
from core.api.app import create_app


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
        self.text = ""

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeClient:
    def __init__(self, *args, **kwargs):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get(self, url, **kwargs):
        return FakeResponse({
            "tools": [{
                "name": "workspace.read_file",
                "description": "Read a workspace file",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                    "additionalProperties": False,
                },
                "requires_approval": False,
            }]
        })

    async def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if url.endswith("/api/chat"):
            return FakeResponse({
                "message": {
                    "content": "",
                    "tool_calls": [{
                        "function": {
                            "name": "workspace.read_file",
                            "arguments": {"path": "notes.txt"},
                        }
                    }],
                }
            })
        return FakeResponse({
            "id": "task-123",
            "status": "completed",
            "steps": [{"tool": "workspace.read_file", "status": "completed"}],
        })


class FakeLLM:
    model = "llama3.2"
    base_url = "http://ollama:11434"


class HostTaskOrchestratorTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_call_is_forwarded_as_structured_plan(self):
        fake_client = FakeClient()
        orchestrator = HostTaskOrchestrator(
            "http://host.docker.internal:8766",
            "x" * 40,
        )
        with patch("core.main_engine.task_orchestrator.httpx.AsyncClient", return_value=fake_client):
            result = await orchestrator.plan_and_submit(FakeLLM(), "Read notes.txt")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(fake_client.calls), 2)
        submitted = fake_client.calls[-1][1]["json"]
        self.assertEqual(submitted["steps"][0]["tool"], "workspace.read_file")
        self.assertEqual(submitted["steps"][0]["arguments"]["path"], "notes.txt")

    def test_api_registers_task_routes(self):
        app = create_app(
            service=object(),
            api_key="test-api-key",
            task_orchestrator=HostTaskOrchestrator(
                "http://host.docker.internal:8766",
                "x" * 40,
            ),
        )
        paths = {route.path for route in app.routes}
        self.assertIn("/v1/tasks", paths)
        self.assertIn("/v1/tasks/{task_id}", paths)
        self.assertIn("/v1/tasks/{task_id}/approve", paths)

    async def test_no_tool_call_returns_normal_answer(self):
        class NoActionClient(FakeClient):
            async def post(self, url, **kwargs):
                if url.endswith("/api/chat"):
                    return FakeResponse({"message": {"content": "Here is an explanation."}})
                self.fail("Host Agent should not receive a task without tool calls")

        orchestrator = HostTaskOrchestrator("http://host.docker.internal:8766", "x" * 40)
        with patch("core.main_engine.task_orchestrator.httpx.AsyncClient", return_value=NoActionClient()):
            result = await orchestrator.plan_and_submit(FakeLLM(), "Explain Docker")
        self.assertEqual(result["status"], "no_action")
        self.assertEqual(result["response"], "Here is an explanation.")


if __name__ == "__main__":
    unittest.main()
