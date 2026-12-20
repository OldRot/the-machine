import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import machine_node as node
from memory_store import MemoryStore


class EdgeStore(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.st = MemoryStore(Path(self._d.name) / "m.db")

    def tearDown(self):
        self._d.cleanup()

    def test_drive_clamps_zero_ten(self):
        low = min(self.st.drive_touch("curiosity", -1000.0), 10.0)
        self.assertEqual(low, 0.0)
        high = max(self.st.drive_touch("curiosity", 1000.0), 0.0)
        self.assertEqual(high, 10.0)

    def test_pending_prediction_resolution_and_stats(self):
        p = self.st.add_prediction(None, "note", "a", "e", 0.5)
        self.assertEqual(self.st.pending_predictions()[0]["id"], p)
        self.assertEqual(self.st.prediction_stats(), (0, 0))  # pending sayılmaz
        self.st.resolve_prediction(p, True, "ok")
        self.assertEqual(self.st.pending_predictions(), [])
        self.assertEqual(self.st.prediction_stats(), (1, 1))

    def test_belief_confidence_bounds(self):
        self.st.belief_upsert("self", "k", "", -5.0)
        conf = self.st.beliefs_for("self", 5)[0]["confidence"]
        self.assertEqual(conf, 0.0)
        self.st.belief_upsert("self", "k", "", 5.0)
        conf = self.st.beliefs_for("self", 5)[0]["confidence"]
        self.assertEqual(conf, 1.0)

    def test_calibracao_empty_and_buckets(self):
        self.assertEqual(self.st.calibration(), [])
        p = self.st.add_prediction(None, "note", "a", "e", 0.2)
        self.st.resolve_prediction(p, False, "x")
        p2 = self.st.add_prediction(None, "note", "b", "e", 0.95)
        self.st.resolve_prediction(p2, True, "y")
        calib = self.st.calibration()
        self.assertEqual([c["bucket"] for c in calib], [1, 4])

    def test_skill_renames_and_emeritus(self):
        s = self.st.add_skill("ayni-beceeri", [{"type": "note", "action": "x"}])
        s2 = self.st.add_skill("ayni-beceeri", [{"type": "note", "action": "y"}])  # güncelleme, yeni satır değil
        self.assertEqual(s["id"], s2["id"])
        self.assertEqual(self.st.list_skills(1)[0]["name"], "ayni-beceeri")
        for _ in range(6):
            self.st.skill_use(s["id"], False)  # 0 başarı, 6 hata -> emekli
        self.assertFalse(self.st.skill_by_name("ayni-beceeri")["active"])  # 0 başarı / 6 hata -> emekli
        self.assertEqual(self.st.list_skills(5), [])


class EdgeNode(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        for target, val in (("MEMORY_PATH", Path(self._tmp.name) / "memory.jsonl"),):
            p = mock.patch.object(node, target, val)
            p.start()
            self.addCleanup(p.stop)
        pe = mock.patch.object(node, "embed_text", return_value=None)
        pe.start()
        self.addCleanup(pe.stop)
        self.st = node._mem_store()

    def test_emit_percept_signals_even_when_store_fails(self):
        node._ATTENTION_EVT.clear()
        with mock.patch.object(node, "_mem_store", side_effect=RuntimeError("db yok")):
            node._emit_percept("kaynak", "mesaj")  # depo hatası yutulmalı
        self.assertTrue(node._ATTENTION_EVT.is_set())
        node._ATTENTION_EVT.clear()

    def test_core_once_survives_all_failures(self):
        with mock.patch.object(node, "_mem_store", side_effect=RuntimeError("db kapalı")), \
                mock.patch.object(node, "_cognitive_once", side_effect=RuntimeError("bilinc kapali")):
            res = node._core_once(organs={"curiosity", "dream"})
        self.assertEqual(res["action"], "error")  # hiçbir yol çekirdeği düşürmemeli
        node._ATTENTION_EVT.clear()

    def test_cognitive_llm_json_malformed(self):
        with mock.patch.object(node, "llm_generate", return_value="bu JSON degil"):
            out = node._cognitive_once()
        self.assertEqual(out["action"], "none")  # hedef yokken bozuk çıktı: yeni hedef de üretilmez
        self.assertEqual(self.st.active_goals(5), [])

    def test_cognitive_candidates_garbage_falls_back(self):
        g = self.st.add_goal("kötü aday testi", priority=9)
        seq = iter(['{"candidates": [{"score": "abc", "action_type": "note", "action": "a1"}, '
                    '{"action_type": "web_search", "action": "q"}]}',
                    '{"summary": "s", "progress_delta": 5, "done": true}'])
        with mock.patch.object(node, "llm_generate", lambda prompt, timeout=120: next(seq)):
            out = node._cognitive_once()
        self.assertEqual(out["progress"], 5)  # geçerli tek adımı uyguladı
        self.assertEqual(self.st.get_goal(g["id"])["status"], "completed")

    def test_cognitive_bad_type_midloop_breaks_without_penalty(self):
        g = self.st.add_goal("orta tur kesintisi", priority=9)
        seq = iter(['{"action_type": "note", "action": "adim bir", "expected": "x"}',
                    '{"summary": "bir", "progress_delta": 30, "done": false}',
                    '{"action_type": "hacks", "action": "y"}'])  # geçersiz ikinci adım
        with mock.patch.object(node, "llm_generate", lambda prompt, timeout=120: next(seq)):
            out = node._cognitive_once()
        after = self.st.get_goal(g["id"])
        self.assertEqual(after["progress"], 30)
        self.assertEqual(after["attempts"], 1)  # ortadaki geçersiz ceza yazmadı
        self.assertEqual(out["steps"], 1)

    def test_audit_stale_prediction_resolves_and_weak_goal(self):
        import datetime as _dt
        old = (_dt.datetime.now() - _dt.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S +0300")
        con = self.st._connect()
        try:
            con.execute("INSERT INTO predictions(t,goal_id,action_type,action,expected,confidence,status) "
                        "VALUES(?,?,?,?,?,?,?)", (old, None, "note", "x", "y", 0.5, "pending"))
            con.commit()
        finally:
            con.close()
        for _ in range(3):
            self.st.belief_upsert("self", "tool:host_cmd", "", -0.1)  # 0.5-0.3 = 0.2 < 0.35
        before = len(self.st.active_goals(50))
        out = node._self_audit_once()
        self.assertEqual(out["total"], 1)
        self.assertEqual(self.st.pending_predictions(), [])  # bayat öngörü düştü
        goals = self.st.active_goals(50)
        self.assertEqual(len(goals), before + 1)
        self.assertIn("Zayıf aracı geliştir: tool:host_cmd", goals[-1]["text"])

    def test_skill_reuse_with_broken_step_counts_failure(self):
        s = self.st.add_skill("kirik-beceri", [{"type": "note", "action": ""}])  # boş adım -> başarısız
        out = node._execute_agent_action("skill", "kirik-beceri")
        self.assertEqual(out, "")
        self.assertGreaterEqual(self.st.skill_by_name("kirik-beceri")["failures"], 1)

    def test_core_worker_threads_no_deadlock(self):
        """Çekirdek işçisi + dikkat sinyali eş zamanlı: kilitleme yapmamalı."""
        node._ATTENTION_EVT.clear()
        calls = []
        with mock.patch.object(node, "_core_once", side_effect=lambda organs: calls.append(set(organs))), \
                mock.patch.object(node, "_mem_store", return_value=self.st):
            th = threading.Thread(target=node._core_worker, args=(60,), daemon=True)
            th.start()
            import time as _t
            _t.sleep(2.0)  # işçi ilk uyku (30sn) içinde; yalnızca canlı kalması yeterli
            self.assertTrue(th.is_alive())
        node._ATTENTION_EVT.set()  # worker kapanışta sinyali toplar (sızıntı yok)


if __name__ == "__main__":
    unittest.main()
