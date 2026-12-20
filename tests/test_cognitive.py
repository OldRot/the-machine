import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import machine_node as node
from memory_store import MemoryStore


class TestGoalStore(unittest.TestCase):
    def test_lifecycle(self):
        with tempfile.TemporaryDirectory() as d:
            st = MemoryStore(Path(d) / "m.db")
            g = st.add_goal("disk durumu ogren", drive="curiosity", priority=7)
            self.assertEqual(g["status"], "active")
            self.assertEqual(st.active_goals(3)[0]["id"], g["id"])
            out = st.update_goal(g["id"], progress=40, attempts=1, last_outcome="olculdu")
            self.assertEqual(out["progress"], 40)
            st.update_goal(g["id"], status="completed")
            self.assertEqual(st.active_goals(3), [])


class TestCognitiveCycle(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        p = mock.patch.object(node, "MEMORY_PATH", Path(self._tmp.name) / "memory.jsonl")
        p.start()
        self.addCleanup(p.stop)
        pe = mock.patch.object(node, "embed_text", return_value=None)
        pe.start()
        self.addCleanup(pe.stop)
        node._reset_goal_budget()
        self.addCleanup(node._reset_goal_budget)

    def test_step_updates_goal_and_memory(self):
        st = node._mem_store()
        g = st.add_goal("bu bilgisayarın disk durumunu öğren", priority=8)
        seq = iter([
            '{"action_type": "host_cmd", "action": "echo disk-ok", "expected": "disk bilgisi"}',
            '{"summary": "disk durumu olculdu", "progress_delta": 40, "done": false}',
        ])
        with mock.patch.object(node, "llm_generate", lambda prompt, timeout=120: next(seq)), \
                mock.patch.object(node, "_host_run", return_value=(0, "disk-ok cikti")):
            out = node._cognitive_once()
        self.assertEqual(out["action"], "step")
        self.assertEqual(out["progress"], 40)
        after = st.get_goal(g["id"])
        self.assertEqual(after["attempts"], 1)
        self.assertEqual(after["last_outcome"], "disk durumu olculdu")
        joined = "\n".join(r["text"] for r in node.memory_recent(20))
        self.assertIn("Hedef adımı", joined)

    def test_multi_step_deliberation(self):
        st = node._mem_store()
        g = st.add_goal("iki adimli hedef", priority=8)
        seq = iter([
            '{"action_type": "note", "action": "birinci adim", "expected": "x"}',
            '{"summary": "adim1 bitti", "progress_delta": 30, "done": false}',
            '{"action_type": "note", "action": "ikinci adim", "expected": "y"}',
            '{"summary": "adim2 bitti", "progress_delta": 40, "done": true}',
        ])
        with mock.patch.object(node, "llm_generate", lambda prompt, timeout=120: next(seq)):
            out = node._cognitive_once()
        self.assertEqual(out["steps"], 2)
        self.assertEqual(out["status"], "completed")
        self.assertEqual(st.get_goal(g["id"])["attempts"], 2)
        self.assertEqual(st.get_goal(g["id"])["progress"], 70)

    def test_attention_signal(self):
        node._ATTENTION_EVT.clear()
        node._attention_signal()
        self.assertTrue(node._ATTENTION_EVT.is_set())
        node._ATTENTION_EVT.clear()

    def test_done_completes_goal(self):
        st = node._mem_store()
        g = st.add_goal("kisa bir hedef", priority=9)
        seq = iter([
            '{"action_type": "note", "action": "tamamlandi notu", "expected": "ok"}',
            '{"summary": "bitti", "progress_delta": 60, "done": true}',
        ])
        with mock.patch.object(node, "llm_generate", lambda prompt, timeout=120: next(seq)):
            out = node._cognitive_once()
        self.assertEqual(out["status"], "completed")
        self.assertEqual(st.active_goals(5), [])

    def test_no_goal_and_none(self):
        with mock.patch.object(node, "llm_generate", return_value='{"none": true}'):
            self.assertEqual(node._cognitive_once()["action"], "none")

    def test_no_goal_creates_goal(self):
        with mock.patch.object(node, "llm_generate",
                               return_value='{"goal": "ag guvenligini incele", "drive": "competence"}'):
            out = node._cognitive_once()
        self.assertEqual(out["action"], "goal_created")
        self.assertEqual(len(node._mem_store().active_goals(5)), 1)

    def test_workspace_in_prompt(self):
        node._mem_store().add_goal("calisma alani hedefi", priority=5)
        self.assertIn("calisma alani hedefi", node._workspace_prompt())
        self.assertIn("calisma alani hedefi", node._chat_prompt("selam"))

    def test_curiosity_spawns_goal_on_important(self):
        with mock.patch.object(node, "_adb_devices", return_value=([], "")), \
                mock.patch.object(node, "_adb_clone_once", return_value=(False, "")), \
                mock.patch.object(node, "_adb_exchange_once", return_value=(False, "")), \
                mock.patch.object(node, "llm_generate", return_value=json.dumps(
                    {"finding": "onemli acik dinleyici bulundu", "important": True, "adb_cmd": None})):
            node.NODE_STATE["events"] = [{"severity": "high", "title": "x"}]
            node._curiosity_once()
        goals = node._mem_store().active_goals(5)
        self.assertTrue(any("onemli acik" in g["text"] for g in goals))


if __name__ == "__main__":
    unittest.main()
