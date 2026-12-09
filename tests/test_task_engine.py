import asyncio
import tempfile
import unittest
from pathlib import Path

from core.host_agent.tools import Workspace, build_workspace_registry
from core.main_engine.task_engine import (
    TaskExecutionEngine,
    TaskValidationError,
    ToolRegistry,
    ToolSpec,
)


class TaskExecutionEngineTests(unittest.TestCase):
    def test_validates_arguments_before_execution(self):
        called = []
        registry = ToolRegistry()
        registry.register(ToolSpec(
            name="test.echo",
            description="Echo",
            parameters={
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
            handler=lambda value: called.append(value) or value,
        ))
        engine = TaskExecutionEngine(registry)
        with self.assertRaises(TaskValidationError):
            engine.create_task("bad plan", [{"tool": "test.echo", "arguments": {"value": 1}}])
        self.assertEqual(called, [])

    def test_pauses_before_write_until_approved(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = build_workspace_registry(directory)
            engine = TaskExecutionEngine(registry)
            task = engine.create_task("create a file", [
                {"id": "write", "tool": "workspace.write_file",
                 "arguments": {"path": "notes.txt", "content": "hello"}}
            ])
            paused = asyncio.run(engine.execute(task.id))
            self.assertEqual(paused.status, "awaiting_approval")
            self.assertFalse((Path(directory) / "notes.txt").exists())
            completed = asyncio.run(engine.approve(task.id, "write"))
            self.assertEqual(completed.status, "completed")
            self.assertEqual((Path(directory) / "notes.txt").read_text(), "hello")

    def test_workspace_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Workspace(directory)
            with self.assertRaises(TaskValidationError):
                workspace.resolve("../outside.txt")
            with self.assertRaises(TaskValidationError):
                workspace.resolve(str(Path(directory) / "absolute.txt"))

    def test_multi_step_task_stops_on_approval_then_continues(self):
        with tempfile.TemporaryDirectory() as directory:
            registry = build_workspace_registry(directory)
            engine = TaskExecutionEngine(registry)
            task = engine.create_task("prepare project", [
                {"id": "mkdir", "tool": "workspace.create_directory",
                 "arguments": {"path": "demo"}},
                {"id": "write", "tool": "workspace.write_file",
                 "arguments": {"path": "demo/README.md", "content": "# Demo"}},
                {"id": "read", "tool": "workspace.read_file",
                 "arguments": {"path": "demo/README.md"}},
            ])
            paused = asyncio.run(engine.execute(task.id))
            self.assertEqual(paused.steps[0].status, "completed")
            self.assertEqual(paused.steps[1].status, "awaiting_approval")
            completed = asyncio.run(engine.approve(task.id, "write"))
            self.assertEqual(completed.status, "completed")
            self.assertEqual(completed.steps[2].result["content"], "# Demo")


if __name__ == "__main__":
    unittest.main()
