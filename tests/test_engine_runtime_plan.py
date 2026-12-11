import builtins
import unittest
from unittest.mock import patch

from core.main_engine.engine import AssistentEngine
from core.runtime import RuntimeMode, RuntimePlan


class FakeActionEngine:
    def can_handle(self, request: str) -> bool:
        return True

    async def handle(self, request: str) -> str:
        return "ok"


class ActionsOnlyRuntimeTests(unittest.TestCase):
    def test_actions_runtime_does_not_import_optional_llm_or_voice_modules(self):
        real_import = builtins.__import__

        def guarded_import(name, *args, **kwargs):
            if name.endswith("ollama_engine") or name.endswith("voice_engine.voice"):
                raise AssertionError(f"Optional module imported in Actions runtime: {name}")
            return real_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=guarded_import):
            engine = AssistentEngine(
                runtime_plan=RuntimePlan.for_mode(RuntimeMode.ACTIONS),
                action_engine=FakeActionEngine(),
            )

        self.assertEqual(engine.assistant_mode, "actions")
        self.assertIsNone(engine.llm_engine)
        self.assertFalse(engine.voice_enabled)
        self.assertIsNone(engine.voice_r)
        self.assertIsNone(engine.voice_tts)
        self.assertEqual(set(engine.response_engines), {"actions"})

    def test_actions_runtime_rejects_switch_to_unavailable_llm(self):
        engine = AssistentEngine(
            runtime_plan=RuntimePlan.for_mode(RuntimeMode.ACTIONS),
            action_engine=FakeActionEngine(),
        )

        with self.assertRaises(ValueError):
            engine.select_mode("llm")


if __name__ == "__main__":
    unittest.main()
