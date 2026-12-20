import tempfile
import unittest
from pathlib import Path
from unittest import mock

import machine_node as node


class TestDreamConsolidation(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        p = mock.patch.object(node, "MEMORY_PATH", Path(self._tmp.name) / "memory.jsonl")
        p.start()
        self.addCleanup(p.stop)
        pe = mock.patch.object(node, "embed_text", return_value=None)
        pe.start()
        self.addCleanup(pe.stop)

    def _fake_llm(self, calls):
        def fake(prompt, timeout=120):
            calls.append(prompt)
            return "- kullanici telefonu Redmi kullaniyor\n- adb baglantisi aktif"
        return fake

    def test_memory_consolidation(self):
        st = node._mem_store()
        for i in range(3):
            node.memory_add("world", "test", f"ham kayit {i}")
        calls = []
        with mock.patch.object(node, "llm_generate", self._fake_llm(calls)):
            did = node._consolidate_once()
        self.assertGreaterEqual(did, 1)
        sums = st.recent_by_kind("summary", 10)
        self.assertTrue(any(s["source"] == "dream-loop" for s in sums))
        self.assertEqual(st.unconsolidated(10), [])  # ham kayıtlar işaretlendi, silinmedi
        self.assertEqual(st.count(), 3 + len(sums))

    def test_chat_summary_and_no_repeat(self):
        st = node._mem_store()
        sid = st.start_session()
        for i in range(14):
            st.add_message(sid, "user" if i % 2 == 0 else "assistant", f"mesaj {i}")
        calls = []
        with mock.patch.object(node, "llm_generate", self._fake_llm(calls)):
            node._consolidate_once()
            n_calls = len(calls)
            node._consolidate_once()  # aynı mesajlar tekrar özetlenmemeli
        self.assertEqual(len(calls), n_calls)
        sums = [s for s in st.recent_by_kind("summary", 20) if s["source"] == "chat-summary"]
        self.assertTrue(sums)

    def test_llm_failure_marks_nothing(self):
        st = node._mem_store()
        for i in range(3):
            node.memory_add("world", "test", f"ham kayit {i}")

        def boom(prompt, timeout=120):
            raise RuntimeError("model yok")

        with mock.patch.object(node, "llm_generate", boom):
            self.assertEqual(node._consolidate_once(), 0)
        self.assertEqual(len(st.unconsolidated(10)), 3)

    def test_summary_in_prompt(self):
        st = node._mem_store()
        st.add("summary", "dream-loop", "ozet bilgi satiri burada", trust=0.8)
        self.assertIn("ozet bilgi satiri burada", node._memory_prompt("alakasiz"))


if __name__ == "__main__":
    unittest.main()
