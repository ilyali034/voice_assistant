import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from core.main_engine.response_engine import ActionEngine


class FakeProcess:
    def __init__(self, name):
        self.info = {"name": name}
        self.terminated = False

    def terminate(self):
        self.terminated = True


class ActionEngineTests(unittest.TestCase):
    def make_engine(self, **shell_overrides):
        shell = {
            "apps": {"browser": "browser"},
            "processes": {"browser": "browser.exe"},
            "safe_prefixes": ["python --version"],
            "blocked_regex": [r"\brm\s+-[a-z]*r"],
            "workdir": tempfile.gettempdir(),
            "audit_log": "",
            **shell_overrides,
        }
        return ActionEngine(config={"shell": shell, "web": {"sites": {}}})

    def test_recognizes_wake_word_and_browser_action(self):
        engine = self.make_engine()
        self.assertTrue(engine.can_handle("Ассистент, открой браузер"))

    def test_rejects_unlisted_shell_command(self):
        engine = self.make_engine()
        response = asyncio.run(
            engine.handle("выполни команду python -c print(1)")
        )
        self.assertIn("полностью перечисленные", response)

    def test_rejects_shell_command_chaining(self):
        engine = self.make_engine()
        response = asyncio.run(
            engine.handle("выполни команду python --version && whoami")
        )
        self.assertIn("цепочками запрещены", response)

    def test_process_close_requires_confirmation_by_default(self):
        engine = self.make_engine()
        self.assertTrue(engine.confirm_process_close)
        match = __import__("re").match(r"(?P<target>browser)", "browser")
        response = asyncio.run(engine._request_process_close(match))
        self.assertIn("подтверждаю", response)

    def test_process_close_refuses_to_terminate_multiple_instances(self):
        engine = self.make_engine()
        first, second = FakeProcess("browser.exe"), FakeProcess("browser.exe")
        with patch(
            "core.main_engine.response_engine.psutil.process_iter",
            return_value=[first, second],
        ):
            response = asyncio.run(engine._terminate_configured_processes("browser"))
        self.assertIn("Автоматическое завершение нескольких экземпляров запрещено", response)
        self.assertFalse(first.terminated)
        self.assertFalse(second.terminated)

    def test_process_close_terminates_single_matching_instance(self):
        engine = self.make_engine()
        process = FakeProcess("browser.exe")
        with patch(
            "core.main_engine.response_engine.psutil.process_iter",
            return_value=[process],
        ):
            response = asyncio.run(engine._terminate_configured_processes("browser"))
        self.assertIn("одного процесса", response)
        self.assertTrue(process.terminated)

    def test_website_action_uses_validated_http_url(self):
        engine = self.make_engine()
        engine._open_url = AsyncMock(return_value="Открываю сайт.")
        response = asyncio.run(engine.handle("открой сайт https://example.com"))
        self.assertEqual(response, "Открываю сайт.")
        engine._open_url.assert_awaited_once_with(
            "https://example.com", "Открываю сайт: https://example.com"
        )


if __name__ == "__main__":
    unittest.main()
