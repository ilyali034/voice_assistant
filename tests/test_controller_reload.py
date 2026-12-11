import asyncio
import unittest
from unittest.mock import AsyncMock

from core.api.controller import AssistantController


class FakeEngine:
    def __init__(self, fail=False):
        self.fail = fail
        self.stopped = False
        self.service = object()

    async def start(self):
        if self.fail:
            raise RuntimeError("replacement failed")

    async def stop(self):
        self.stopped = True


class ControllerReloadTests(unittest.TestCase):
    def test_failed_reload_keeps_working_engine_and_rolls_back_settings(self):
        created = []

        def factory(settings):
            engine = FakeEngine(fail=settings["model"] == "broken")
            created.append(engine)
            return engine

        controller = AssistantController(factory, {"model": "working"})
        asyncio.run(controller.load())
        old_engine = controller.engine

        with self.assertRaisesRegex(RuntimeError, "replacement failed"):
            asyncio.run(controller.update_settings({"model": "broken"}))

        self.assertIs(controller.engine, old_engine)
        self.assertTrue(controller.ready)
        self.assertEqual(controller.settings["model"], "working")
        self.assertFalse(old_engine.stopped)

    def test_successful_reload_swaps_then_stops_old_engine(self):
        created = []

        def factory(_settings):
            engine = FakeEngine()
            created.append(engine)
            return engine

        controller = AssistantController(factory, {"model": "first"})
        asyncio.run(controller.load())
        old_engine = controller.engine

        result = asyncio.run(controller.update_settings({"model": "second"}))

        self.assertEqual(result["model"], "second")
        self.assertIs(controller.engine, created[-1])
        self.assertTrue(old_engine.stopped)
        self.assertTrue(controller.ready)


if __name__ == "__main__":
    unittest.main()
