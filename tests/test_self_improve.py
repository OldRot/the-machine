import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import machine_node as node
from memory_store import MemoryStore


class TestChangeStore(unittest.TestCase):
    def test_lifecycle(self):
        with tempfile.TemporaryDirectory() as d:
            st = MemoryStore(Path(d) / "m.db")
            rec = st.add_change("personality", "personality.json", "neden", "{}")
            self.assertEqual(rec["status"], "proposed")
            out = st.set_change(rec["id"], "accepted", metric_before="1", note="ok")
            self.assertEqual(out["status"], "accepted")
            self.assertEqual(out["metric_before"], "1")
            self.assertIsNotNone(out["decided_t"])
            self.assertEqual(len(st.list_changes(10, status="accepted")), 1)


class TestPersonalityGate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.pers = self.dir / "personality.json"
        self.pers.write_text(json.dumps(
            {"identity": "MACHINE", "traits": ["gizli"], "speech": "kisa"}, ensure_ascii=False),
            encoding="utf-8")
        for target, val in (("MEMORY_PATH", self.dir / "memory.jsonl"),
                            ("PERSONALITY_PATH", self.pers)):
            p = mock.patch.object(node, target, val)
            p.start()
            self.addCleanup(p.stop)
        pe = mock.patch.object(node, "embed_text", return_value=None)
        pe.start()
        self.addCleanup(pe.stop)

    def _metrics(self, scores):
        seq = iter(scores)
        return lambda: next(seq)

    def test_accept_when_score_up(self):
        rec = node.propose_personality_change({"speech": "cok kisa ve net"}, "daha net iletisim")
        self.assertEqual(rec["status"], "proposed")
        low = {"personality_ok": True, "prompt_len": 80, "tests_passed": 5, "tests_failed": 0}
        high = {"personality_ok": True, "prompt_len": 120, "tests_passed": 9, "tests_failed": 0}
        with mock.patch.object(node, "_metric_checks", self._metrics([low, high])):
            out = node.apply_personality_change(rec["id"])
        self.assertEqual(out["status"], "accepted")
        self.assertEqual(json.loads(self.pers.read_text(encoding="utf-8"))["speech"], "cok kisa ve net")

    def test_reject_and_rollback_when_score_down(self):
        orig = self.pers.read_text(encoding="utf-8")
        rec = node.propose_personality_change({"speech": "bozucu metin"}, "kotü fikir gerekcesi var")
        high = {"personality_ok": True, "prompt_len": 80, "tests_passed": 9, "tests_failed": 0}
        low = {"personality_ok": True, "prompt_len": 80, "tests_passed": 0, "tests_failed": 3}
        with mock.patch.object(node, "_metric_checks", self._metrics([high, low])):
            out = node.apply_personality_change(rec["id"])
        self.assertEqual(out["status"], "rejected")
        self.assertEqual(self.pers.read_text(encoding="utf-8"), orig)

    def test_validation_rejects_identity_and_bad_types(self):
        rec = node.propose_personality_change({"identity": "BASKA"}, "kimlik degistir")
        self.assertEqual(rec["status"], "rejected")
        rec2 = node.propose_personality_change({"traits": "liste degil"}, "gecersiz tip")
        self.assertEqual(rec2["status"], "rejected")

    def test_self_improve_once_llm_none(self):
        with mock.patch.object(node, "llm_generate", return_value='{"none": true}'):
            self.assertEqual(node._self_improve_once()["action"], "none")
        self.assertEqual(node._mem_store().list_changes(10), [])

    def test_self_improve_once_accepts(self):
        payload = '{"updates": {"speech": "kisa ve net"}, "rationale": "iletisim daha net olsun istiyorum"}'
        m = {"personality_ok": True, "prompt_len": 90, "tests_passed": 7, "tests_failed": 0}
        with mock.patch.object(node, "llm_generate", return_value=payload), \
                mock.patch.object(node, "_metric_checks", self._metrics([m, m])):
            out = node._self_improve_once()
        self.assertEqual(out["action"], "accepted")
        self.assertEqual(json.loads(self.pers.read_text(encoding="utf-8"))["speech"], "kisa ve net")


class TestCodeChangeSandbox(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name) / "proj"
        (self.base / "tests").mkdir(parents=True)
        (self.base / "sample.py").write_text("X = 1\n", encoding="utf-8")
        (self.base / "tests" / "test_sample.py").write_text(
            "import unittest\nfrom sample import X\n\n\n"
            "class T(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(X, 2)\n",
            encoding="utf-8")
        for target, val in (("BASE", self.base), ("MEMORY_PATH", Path(self._tmp.name) / "memory.jsonl")):
            p = mock.patch.object(node, target, val)
            p.start()
            self.addCleanup(p.stop)
        pe = mock.patch.object(node, "embed_text", return_value=None)
        pe.start()
        self.addCleanup(pe.stop)

    def test_good_patch_tested_and_applied(self):
        rec = node.propose_code_change("sample.py", "X = 2\n", "X degerini 2 yap")
        self.assertEqual(rec["status"], "proposed")
        out = node.test_code_change(rec["id"])
        self.assertEqual(out["status"], "tested_ok")
        self.assertEqual((self.base / "sample.py").read_text(encoding="utf-8"), "X = 1\n")  # canliya dokunulmadi
        out2 = node.apply_code_change(rec["id"])
        self.assertEqual(out2["status"], "accepted")
        self.assertEqual((self.base / "sample.py").read_text(encoding="utf-8"), "X = 2\n")

    def test_bad_patch_fails_sandbox(self):
        rec = node.propose_code_change("sample.py", "X = 3\n", "yanlis deger")
        out = node.test_code_change(rec["id"])
        self.assertEqual(out["status"], "tested_fail")
        out2 = node.apply_code_change(rec["id"])  # tested_ok degil -> uygulanmaz
        self.assertEqual(out2["status"], "tested_fail")
        self.assertEqual((self.base / "sample.py").read_text(encoding="utf-8"), "X = 1\n")

    def test_frozen_compile_gate(self):
        good = node.propose_code_change("sample.py", "X = 5\n", "derlenebilir icerik")
        bad = node.propose_code_change("sample.py", "def bozuk(:\n", "bozuk sozdizimi")
        with mock.patch.object(node.sys, "frozen", True, create=True):
            self.assertEqual(node.test_code_change(good["id"])["status"], "tested_ok")
            self.assertEqual(node.test_code_change(bad["id"])["status"], "tested_fail")

    def test_invalid_target_rejected(self):
        rec = node.propose_code_change("../disari.py", "X=1\n", "kacis")
        self.assertEqual(rec["status"], "rejected")


if __name__ == "__main__":
    unittest.main()
