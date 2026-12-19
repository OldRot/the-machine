"""ETW + K1 sensor birlestirme testleri - surucu gerekmez, sadece stdlib.

Calistir:  python -m unittest discover -s tests -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import machine_node as node

T0 = "2026-12-19 09:10:00 +0300"


def ev(kind, pid, t=T0):
    return {"t": t, "kind": kind, "meta": {"pid": pid}}


class TestDedupeProcessEvents(unittest.TestCase):

    def test_k1_duplicate_dropped(self):
        etw = [ev("etw_processstart", 100)]
        k1 = [ev("k1_process_create", 100), ev("k1_process_create", 200)]
        out = node.dedupe_process_events(etw, k1)
        self.assertEqual([e["meta"]["pid"] for e in out], [200])

    def test_etw_alone_no_k1_output(self):
        # Fonksiyon yalnizca K1 listesini suzer; ETW ana akisa ayrica eklenir.
        self.assertEqual(node.dedupe_process_events([ev("etw_processstart", 1)], []), [])

    def test_outside_window_kept(self):
        etw = [ev("etw_processstart", 100, t="2026-12-19 09:10:00 +0300")]
        k1 = [ev("k1_process_create", 100, t="2026-12-19 09:10:30 +0300")]
        self.assertEqual(len(node.dedupe_process_events(etw, k1, window_s=5)), 1)

    def test_inside_window_dropped(self):
        etw = [ev("etw_processstop", 100, t="2026-12-19 09:10:00 +0300")]
        k1 = [ev("k1_process_exit", 100, t="2026-12-19 09:10:03 +0300")]
        self.assertEqual(node.dedupe_process_events(etw, k1), [])

    def test_image_events_untouched(self):
        k1 = [ev("k1_image_load", 100)]
        self.assertEqual(node.dedupe_process_events([], k1), k1)

    def test_unparsable_time_kept(self):
        etw = [ev("etw_processstart", 100, t="bozuk")]
        k1 = [ev("k1_process_create", 100, t="bozuk")]
        self.assertEqual(len(node.dedupe_process_events(etw, k1)), 1)

    def test_different_pid_kept(self):
        etw = [ev("etw_processstart", 100)]
        k1 = [ev("k1_process_create", 101)]
        self.assertEqual(len(node.dedupe_process_events(etw, k1)), 1)

    def test_mixed_time_formats_do_not_crash(self):
        # ETW tz'li, K1 tz'siz zaman uretebilir: karsilastirma cokmemeli.
        # (Yerel saat dilimine gore eslesip elenebilir ya da korunur.)
        etw = [ev("etw_processstart", 100, t="2026-12-19 09:10:00 +0300")]
        k1 = [ev("k1_process_create", 100, t="2026-12-19 09:10:02")]
        out = node.dedupe_process_events(etw, k1)
        self.assertLessEqual(len(out), 1)

    def test_unparsable_pid_does_not_crash(self):
        # ETW parser pid'i cozemezse metin birakabilir; bu olay eslestirmeye girmez.
        etw = [ev("etw_processstart", "PID?")]
        k1 = [ev("k1_process_create", 100)]
        self.assertEqual(len(node.dedupe_process_events(etw, k1)), 1)


if __name__ == "__main__":
    unittest.main()
