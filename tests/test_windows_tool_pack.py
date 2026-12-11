import asyncio
import unittest
from unittest.mock import patch

from core.host_agent.windows_tools import (
    WindowsToolPack,
    _validate_http_url,
    register_windows_tools,
)
from core.main_engine.task_engine import ToolRegistry, TaskExecutionEngine, TaskValidationError


class FakeProcess:
    def __init__(self, pid, name, status="running"):
        self.info = {"pid": pid, "name": name, "status": status}
        self.terminated = False

    def terminate(self):
        self.terminated = True

    def name(self):
        return self.info["name"]

    def create_time(self):
        return 1234.5


class WindowsToolPackTests(unittest.TestCase):
    def make_pack(self):
        return WindowsToolPack({
            "shell": {
                "apps": {"browser": "start chrome", "vscode": "code"},
                "processes": {"browser": "chrome.exe", "editor": "Code.exe"},
            },
            "web": {"search_engine": "duckduckgo"},
        })

    def test_url_validation_accepts_http_and_adds_https(self):
        self.assertEqual(_validate_http_url("example.com"), "https://example.com")
        self.assertEqual(_validate_http_url("http://localhost:8000"), "http://localhost:8000")

    def test_url_validation_rejects_unsafe_schemes_and_credentials(self):
        for value in ("file:///C:/Windows/win.ini", "javascript:alert(1)", "https://user:pass@example.com"):
            with self.subTest(value=value), self.assertRaises(TaskValidationError):
                _validate_http_url(value)

    def test_app_alias_must_be_allowlisted(self):
        pack = self.make_pack()
        with self.assertRaises(TaskValidationError):
            asyncio.run(pack.launch_app("powershell"))

    def test_open_url_uses_default_browser(self):
        pack = self.make_pack()
        with patch("core.host_agent.windows_tools.webbrowser.open_new_tab", return_value=True) as opened:
            result = asyncio.run(pack.open_url("example.com"))
        self.assertEqual(result["status"], "opened")
        opened.assert_called_once_with("https://example.com")

    def test_search_uses_configured_search_engine(self):
        pack = self.make_pack()
        with patch("core.host_agent.windows_tools.webbrowser.open_new_tab", return_value=True) as opened:
            result = asyncio.run(pack.search_web("python async"))
        self.assertIn("duckduckgo.com", result["url"])
        opened.assert_called_once()

    def test_process_listing_is_filtered_to_allowlist(self):
        pack = self.make_pack()
        fake = [FakeProcess(10, "chrome.exe"), FakeProcess(11, "notepad.exe")]
        with patch("core.host_agent.windows_tools.psutil.process_iter", return_value=fake):
            result = pack.list_processes()
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["processes"][0]["pid"], 10)
        self.assertEqual(result["processes"][0]["create_time"], 1234.5)

    def test_process_termination_requires_task_approval(self):
        registry = ToolRegistry()
        register_windows_tools(registry, {
            "shell": {"apps": {}, "processes": {"browser": "chrome.exe"}},
            "web": {},
        })
        spec = registry.get("windows.terminate_process")
        self.assertTrue(spec.requires_approval)

        fake = FakeProcess(42, "chrome.exe")
        with patch("core.host_agent.windows_tools.psutil.process_iter", return_value=[fake]):
            engine = TaskExecutionEngine(registry)
            task = engine.create_task("close browser", [{
                "id": "close",
                "tool": "windows.terminate_process",
                "arguments": {"pid": 42, "create_time": 1234.5},
            }])
            paused = asyncio.run(engine.execute(task.id))
            self.assertEqual(paused.status, "awaiting_approval")
            self.assertFalse(fake.terminated)
            with patch("core.host_agent.windows_tools.psutil.Process", return_value=fake):
                completed = asyncio.run(engine.approve(task.id, "close"))
        self.assertEqual(completed.status, "completed")
        self.assertTrue(fake.terminated)

    def test_registry_exposes_five_windows_tools(self):
        registry = ToolRegistry()
        register_windows_tools(registry, {"shell": {}, "web": {}})
        names = {item["name"] for item in registry.describe()}
        self.assertTrue({
            "windows.launch_app",
            "windows.open_url",
            "windows.search_web",
            "windows.list_processes",
            "windows.terminate_process",
        }.issubset(names))


if __name__ == "__main__":
    unittest.main()
