import datetime as dt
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


class TestStallCooldown(unittest.TestCase):
    """Anti-thrashing: üst üste ilerlemesiz tur -> hedef cooldown -> secim disi (GPU/LLM koruma)."""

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

    def test_invalid_steps_trigger_cooldown(self):
        st = node._mem_store()
        g = st.add_goal("donguye giren hayal hedef", priority=8)
        bad = '{"action_type": "bogus", "action": ""}'  # gecersiz adim = ilerlemesiz tur
        for _ in range(3):
            with mock.patch.object(node, "llm_generate", return_value=bad):
                node._cognitive_once()
        after = st.get_goal(g["id"])
        self.assertEqual(after["attempts"], 3)
        self.assertIsNotNone(after["cooldown_until"])  # cooldown basildi
        self.assertEqual(after["stalls"], 0)           # sayac sifirlandi
        self.assertNotIn(g["id"], [x["id"] for x in st.active_goals(5)])

    def test_progress_resets_stalls(self):
        st = node._mem_store()
        g = st.add_goal("ilerleyen hedef", priority=8)
        bad = '{"action_type": "bogus", "action": ""}'
        good_step = '{"action_type": "note", "action": "adim", "expected": "x"}'
        good_judge = '{"summary": "isledi", "progress_delta": 10, "done": false}'
        with mock.patch.object(node, "llm_generate", return_value=bad):
            node._cognitive_once()   # stall 1
        with mock.patch.object(node, "llm_generate", side_effect=[good_step, good_judge]):
            node._cognitive_once()   # ilerleme -> stall 0
        after = st.get_goal(g["id"])
        self.assertEqual(after["stalls"], 0)
        self.assertIsNone(after["cooldown_until"])
        self.assertIn(g["id"], [x["id"] for x in st.active_goals(5)])

    def test_cooldown_expires(self):
        st = node._mem_store()
        g = st.add_goal("eski soguyan hedef", priority=8)
        past = (dt.datetime.now().astimezone() - dt.timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S %z")
        st.update_goal(g["id"], cooldown_until=past)
        self.assertIn(g["id"], [x["id"] for x in st.active_goals(5)])  # vadesi gecti: geri döner

    def test_objective_failure_markers(self):
        self.assertTrue(node._objective_failure(
            "New-NetUDPListener : The term 'New-NetUDPListener' is not recognized as the name of a cmdlet"))
        self.assertTrue(node._objective_failure("Traceback (most recent call last):\n  File \"x\", line 1"))
        self.assertFalse(node._objective_failure("265"))
        self.assertFalse(node._objective_failure(""))
        self.assertFalse(node._objective_failure(None))

    def test_rc_failure_blocks_fake_completion(self):
        # 'was not loaded' metni işaret listesinde YOK; ama rc mührü yakalar (genel koruma)
        st = node._mem_store()
        g = st.add_goal("import-modul hata hedefi", priority=8)
        cand = '{"action_type": "host_cmd", "action": "Import-Module Exchange", "expected": "x"}'
        judge = '{"summary": "modul yuklendi", "progress_delta": 50, "done": true}'
        with mock.patch.object(node, "llm_generate", side_effect=[cand, judge]), \
                mock.patch.object(node, "_host_run",
                                  return_value=(1, "The specified module 'Exchange' was not loaded")):
            node._cognitive_once()
        after = st.get_goal(g["id"])
        self.assertEqual(after["progress"], 0)              # sahte +50 kırpıldı
        self.assertNotEqual(after["status"], "completed")   # sahte tamamlanma engellendi
        self.assertEqual(after["stalls"], 1)

    def test_failed_command_progress_clamped_and_not_done(self):
        st = node._mem_store()
        g = st.add_goal("halusine cmdlet hedefi", priority=8)
        cand = '{"action_type": "host_cmd", "action": "New-NetUDPListener -LocalPort 1", "expected": "x"}'
        judge = '{"summary": "dinleyici kuruldu", "progress_delta": 50, "done": true}'
        err = (1, "New-NetUDPListener : The term 'New-NetUDPListener' is not recognized as the name of a cmdlet")
        with mock.patch.object(node, "llm_generate", side_effect=[cand, judge]), \
                mock.patch.object(node, "_host_run", return_value=err):
            node._cognitive_once()
        after = st.get_goal(g["id"])
        self.assertEqual(after["progress"], 0)              # sahte ilerleme kırpıldı
        self.assertNotEqual(after["status"], "completed")   # basarisiz komut tamamlanmayi saglayamaz
        self.assertEqual(after["stalls"], 1)                # stall sayaci isledi
        self.assertIn("nesnel", after["last_outcome"])      # oznel not ozete dustu


if __name__ == "__main__":
    unittest.main()
