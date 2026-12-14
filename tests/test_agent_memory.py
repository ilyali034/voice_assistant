import unittest
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

from core.main_engine.agent_memory import AgentMemoryResponseEngine, AgentMemoryStore


class AgentMemoryResponseEngineTests(unittest.IsolatedAsyncioTestCase):
    async def test_recalled_documents_are_added_and_turn_is_saved(self):
        memory = AsyncMock()
        memory.retrieve.return_value = [{"content": "The user prefers concise answers."}]
        llm = AsyncMock()
        llm.handle.return_value = "Understood."
        engine = AgentMemoryResponseEngine(llm, memory)

        response = await engine.handle("How should you answer me?", web_search=True)

        self.assertEqual(response, "Understood.")
        prompt = llm.handle.await_args.args[0]
        self.assertIn("The user prefers concise answers.", prompt)
        self.assertIn("How should you answer me?", prompt)
        self.assertTrue(llm.handle.await_args.kwargs["web_search"])
        memory.save_document.assert_awaited_once_with(
            "Пользователь: How should you answer me?\nАссистент: Understood.",
            metadata={"kind": "conversation"},
        )

    async def test_empty_memory_keeps_original_request(self):
        memory = AsyncMock()
        memory.retrieve.return_value = []
        llm = AsyncMock()
        llm.handle.return_value = "Hello."
        engine = AgentMemoryResponseEngine(llm, memory)

        await engine.handle("Hello")

        llm.handle.assert_awaited_once_with("Hello", web_search=False)

    async def test_empty_document_store_skips_embedding_and_qdrant(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = AgentMemoryStore(document_path=Path(directory) / "memory.sqlite3")
            await memory.start()
            try:
                self.assertEqual(await memory.retrieve("first request"), [])
                self.assertIsNone(memory._vector_client)
            finally:
                await memory.stop()


if __name__ == "__main__":
    unittest.main()
