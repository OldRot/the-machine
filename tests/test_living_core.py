import tempfile
import unittest
from pathlib import Path
from unittest import mock

import machine_node as node


class LivingBase(unittest.TestCase):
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

    def _step_llm(self, seq):
        it = iter(seq)
        return lambda prompt, timeout=120: next(it)


class TestLivingCore(LivingBase):
    def test_percept_becomes_goal_and_raises_curiosity(self):
        st = node._mem_store()
        before = st.drive_level("curiosity")
        st.add_percept("telemetry", "kritik yeni dinleyici portu acildi 49705")
        with mock.patch.object(node, "_cognitive_once", return_value={"action": "step"}), \
                mock.patch.object(node, "llm_generate", return_value='{"subgoals": []}'):
            node._core_once()
        self.assertEqual(st.drain_percepts(5), [])
        self.assertTrue(any("kritik yeni dinleyici" in g["text"] for g in st.active_goals(10)))
        self.assertGreater(st.drive_level("curiosity"), before)

    def test_prediction_and_belief_recorded(self):
        st = node._mem_store()
        st.add_goal("ongoru testi hedefi", priority=9)
        seq = ['{"action_type": "note", "action": "not birak", "expected": "kaydedilir", "confidence": 0.9}',
               '{"summary": "kaydedildi", "progress_delta": 20, "done": true, "user_belief": "kullanici olcumlu geri bildirim verdi"}']
        with mock.patch.object(node, "llm_generate", self._step_llm(seq)):
            node._cognitive_once()
        ok, total = st.prediction_stats()
        self.assertEqual((ok, total), (1, 1))
        self.assertEqual(st.calibration()[0]["bucket"], 4)
        self.assertTrue(any(b["key"] == "tool:note" for b in st.beliefs_for("self", 5)))
        self.assertTrue(st.beliefs_for("user", 5))

    def test_skill_learned_and_reused(self):
        st = node._mem_store()
        st.add_goal("beceri ogrenme hedefi", priority=9)
        seq = ['{"action_type": "note", "action": "beceri adimi metni", "expected": "ok"}',
               '{"summary": "bitti", "progress_delta": 50, "done": true}']
        with mock.patch.object(node, "llm_generate", self._step_llm(seq)):
            node._cognitive_once()
        skills = st.list_skills(5)
        self.assertTrue(skills)
        name = skills[0]["name"]
        out = node._execute_agent_action("skill", name)
        self.assertIn("beceri adimi metni", out)
        self.assertGreaterEqual(st.skill_by_name(name)["successes"], 1)

    def test_race_picks_highest_score(self):
        st = node._mem_store()
        st.add_goal("yaris testi hedefi", priority=9)
        seq = ['{"candidates": [{"action_type": "host_cmd", "action": "echo kotu", "score": 0.2},'
               ' {"action_type": "note", "action": "kazanan adim", "score": 0.9}]}',
               '{"summary": "ilerledi", "progress_delta": 30, "done": true}']
        with mock.patch.object(node, "llm_generate", self._step_llm(seq)), \
                mock.patch.object(node, "_host_run") as mh:
            node._cognitive_once()
        mh.assert_not_called()
        joined = "\n".join(r["text"] for r in node.memory_recent(20))
        self.assertIn("Hipotez yarışı elenenler", joined)

    def test_decompose_and_parent_completion(self):
        st = node._mem_store()
        g = st.add_goal("ust hedef metni", priority=6)
        with mock.patch.object(node, "llm_generate",
                               return_value='{"subgoals": ["alt bir", "alt iki"]}'):
            made = node._decompose_goal(g)
        self.assertEqual(len(made), 2)
        self.assertEqual(len(st.children(g["id"])), 2)
        for kid in st.children(g["id"]):
            st.update_goal(kid["id"], status="completed")
        node._maybe_complete_parents(st.children(g["id"])[0])
        self.assertEqual(st.get_goal(g["id"])["status"], "completed")

    def test_drive_scoring_picks_pressed_goal(self):
        st = node._mem_store()
        st.drive_touch("competence", 5.0)  # competence baskisi yuksek
        g1 = st.add_goal("merak hedefi", drive="curiosity", priority=5)
        g2 = st.add_goal("yetkinlik hedefi", drive="competence", priority=5)
        seq = ['{"action_type": "note", "action": "adim", "expected": "ok"}',
               '{"summary": "bitti", "progress_delta": 10, "done": true}']
        with mock.patch.object(node, "llm_generate", self._step_llm(seq)):
            out = node._cognitive_once()
        self.assertEqual(out["id"], g2["id"])

    def test_self_audit_writes_metacognition(self):
        st = node._mem_store()
        pid = st.add_prediction(1, "note", "x", "y", 0.7)
        st.resolve_prediction(pid, True, "oldu")
        out = node._self_audit_once()
        self.assertEqual(out["total"], 1)
        joined = "\n".join(r["text"] for r in node.memory_recent(20))
        self.assertIn("Öz-denetim", joined)

    def test_workspace_has_drives_and_calibration(self):
        st = node._mem_store()
        pid = st.add_prediction(1, "note", "x", "y", 0.7)
        st.resolve_prediction(pid, False, "olmadi")
        ws = node._workspace_prompt()
        self.assertIn("Sürücü basınçların", ws)
        self.assertIn("Öngörü isabetin", ws)


class TestGoalBudget(LivingBase):
    """Hedef patlaması engeli: bütçe + desen-dedup + aktif üst-sınır."""

    def setUp(self):
        super().setUp()
        # ayrıştırmayı nötrle: alt hedef üretmesin, sadece üst hedef sayılsın
        p = mock.patch.object(node, "llm_generate", return_value='{"subgoals": []}')
        p.start()
        self.addCleanup(p.stop)

    def test_signature_normalizes_ip_port(self):
        a = node._goal_signature("medium: NEW LISTENER 169.254.249.9:65151/DGRAM")
        b = node._goal_signature("medium: NEW LISTENER 10.55.217.165:65152/DGRAM")
        self.assertEqual(a, b)  # IP ve port farkı imzayı bozmaz -> aynı desen

    def test_dedup_same_pattern(self):
        st = node._mem_store()
        g1 = node._spawn_goal_from_finding("medium: NEW LISTENER 169.254.249.9:65151/DGRAM")
        self.assertIsNotNone(g1)
        g2 = node._spawn_goal_from_finding("medium: NEW LISTENER 10.55.217.165:65152/DGRAM")
        self.assertIsNone(g2)  # aynı desen -> ikinci hedef üretilmez
        self.assertEqual(len(st.active_goals(50)), 1)

    # ayrık jetonlar: her bulgu farklı imzaya düşsün ki dedup değil bütçe/sınır test edilsin
    _DISTINCT = ["kirmizi gezegen", "mavi okyanus", "yesil orman", "sari cul", "mor bulut",
                 "beyaz kar", "siyah gece", "turuncu gunes", "gumi ay", "bronZ heykel"]

    def test_budget_limits_spawns_per_window(self):
        st = node._mem_store()
        made = [node._spawn_goal_from_finding(f"{w} hakkinda derin inceleme") for w in self._DISTINCT]
        spawned = [g for g in made if g]
        self.assertLessEqual(len(spawned), node.GOAL_BUDGET_PER_WINDOW)  # bütçe aşımına izin vermez
        self.assertEqual(len(spawned), node.GOAL_BUDGET_PER_WINDOW)      # tam bütçe kullanıldı
        self.assertEqual(len(st.active_goals(50)), len(spawned))

    def test_active_cap_blocks_spawns(self):
        st = node._mem_store()
        node._reset_goal_budget()
        bak_budget, bak_cap = node.GOAL_BUDGET_PER_WINDOW, node.MAX_ACTIVE_GOALS
        try:
            node.GOAL_BUDGET_PER_WINDOW = 1000  # bütçeyi devre dışı bırak, yalnızca üst sınırı test et
            node.MAX_ACTIVE_GOALS = 3
            for w in self._DISTINCT:
                node._spawn_goal_from_finding(f"{w} hakkinda derin inceleme")
            self.assertLessEqual(len(st.active_goals(50)), 3)  # üst sınır kesin
        finally:
            node.GOAL_BUDGET_PER_WINDOW, node.MAX_ACTIVE_GOALS = bak_budget, bak_cap
            node._reset_goal_budget()

    def test_reset_budget_allows_new_window(self):
        st = node._mem_store()
        for w in self._DISTINCT[:node.GOAL_BUDGET_PER_WINDOW]:  # ayrı bulgularla bütçeyi doldur
            node._spawn_goal_from_finding(f"{w} hakkinda inceleme")
        self.assertIsNone(node._spawn_goal_from_finding("kirmizi bati gunesi inceleme"))  # bütçe doldu
        node._reset_goal_budget()
        self.assertIsNotNone(node._spawn_goal_from_finding("mavi kuzey isigi inceleme"))  # yeni pencere


if __name__ == "__main__":
    unittest.main()
