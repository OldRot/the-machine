"""Relevance v2 testleri: evaluate_rules, evaluate_correlation, ETW parser.

Calistir:  python -m unittest discover -s tests -v
"""
import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import machine_node as node


def _now(hour=12):
    return dt.datetime(2026, 12, 19, hour, 30, tzinfo=dt.timezone.utc)


def _rule(rid="r1", when=None, then=None, enabled=True):
    return {
        "id": rid,
        "enabled": enabled,
        "when": when or {},
        "then": then or {"severity": "medium", "class": "PRESENT", "title": rid},
    }


class TestEvaluateRules(unittest.TestCase):

    def test_hour_range_normal(self):
        r = _rule(when={"hour_range": [9, 17]})
        self.assertTrue(node.evaluate_rules([r], events=[], now_dt=_now(12)))
        self.assertFalse(node.evaluate_rules([r], events=[], now_dt=_now(20)))

    def test_hour_range_wraps_midnight(self):
        r = _rule(when={"hour_range": [22, 2]})
        self.assertTrue(node.evaluate_rules([r], events=[], now_dt=_now(23)))
        self.assertTrue(node.evaluate_rules([r], events=[], now_dt=_now(1)))
        self.assertFalse(node.evaluate_rules([r], events=[], now_dt=_now(12)))

    def test_face_role_unknown_prefix(self):
        r = _rule(when={"face_role": "UNKNOWN"})
        self.assertTrue(node.evaluate_rules([r], events=[], face_role="UNKNOWN_STATIC"))
        self.assertFalse(node.evaluate_rules([r], events=[], face_role="ADMIN"))

    def test_event_kind_min_count(self):
        r = _rule(when={"event_kind": "anomaly", "min_count": 2})
        one = [{"kind": "anomaly"}]
        two = [{"kind": "anomaly"}, {"kind": "anomaly"}]
        self.assertEqual(node.evaluate_rules([r], events=one), [])
        self.assertEqual(len(node.evaluate_rules([r], events=two)), 1)

    def test_kind_prefix_and_proc_regex(self):
        r = _rule(when={"kind_prefix": "etw_", "proc_name_regex": "evil"})
        hit = [{"kind": "etw_processstart", "meta": {"name": "EvilTool.exe"}}]
        miss = [{"kind": "etw_processstart", "meta": {"name": "notepad.exe"}}]
        self.assertEqual(len(node.evaluate_rules([r], events=hit)), 1)
        self.assertEqual(node.evaluate_rules([r], events=miss), [])

    def test_severity_in(self):
        r = _rule(when={"severity_in": ["high"]})
        self.assertEqual(node.evaluate_rules([r], events=[{"kind": "x", "severity": "low"}]), [])
        self.assertEqual(len(node.evaluate_rules([r], events=[{"kind": "x", "severity": "high"}])), 1)

    def test_output_shape(self):
        r = _rule("gece", when={"hour_range": [0, 23]}, then={"severity": "high", "class": "FLAGGED", "title": "Gece"})
        out = node.evaluate_rules([r], events=[], now_dt=_now(3))
        self.assertEqual(out[0]["kind"], "rule_gece")
        self.assertEqual(out[0]["severity"], "high")
        self.assertEqual(out[0]["class"], "FLAGGED")
        self.assertEqual(out[0]["title"], "Gece")
        self.assertEqual(out[0]["meta"]["rule"], "gece")

    def test_disabled_rule_skipped(self):
        r = _rule(enabled=False)
        self.assertEqual(node.evaluate_rules([r], events=[]), [])


class TestWindowFiltering(unittest.TestCase):
    """window_s, ts() formatindaki (tz'li) zamanlarla da calismali."""

    NOW = dt.datetime(2026, 12, 19, 12, 0, 0, tzinfo=dt.timezone.utc)

    def _rule(self):
        return _rule(when={"event_kind": "anomaly", "window_s": 60})

    def test_window_excludes_old_tz_aware_event(self):
        old = [{"kind": "anomaly", "t": "2026-12-19 09:00:00 +0000"}]
        self.assertEqual(node.evaluate_rules([self._rule()], events=old, now_dt=self.NOW), [])

    def test_window_keeps_recent_tz_aware_event(self):
        recent = [{"kind": "anomaly", "t": "2026-12-19 11:59:30 +0000"}]
        self.assertEqual(len(node.evaluate_rules([self._rule()], events=recent, now_dt=self.NOW)), 1)

    def test_window_keeps_unparsable_event(self):
        weird = [{"kind": "anomaly", "t": "bozuk"}]
        self.assertEqual(len(node.evaluate_rules([self._rule()], events=weird, now_dt=self.NOW)), 1)


class TestEvaluateCorrelation(unittest.TestCase):

    def setUp(self):
        node.CORR_STATE.update(last_anomaly_t=0.0, last_unknown_face_t=0.0, last_emit_t=0.0)

    def test_anomaly_plus_unknown_face_flagged(self):
        events = [{"kind": "anomaly", "severity": "high"}]
        out = node.evaluate_correlation(events=events, face_role="UNKNOWN", now_ts=1000.0)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["kind"], "rule_correlation_60s")
        self.assertEqual(out[0]["class"], "FLAGGED")

    def test_no_unknown_face_no_flag(self):
        events = [{"kind": "anomaly", "severity": "high"}]
        self.assertEqual(node.evaluate_correlation(events=events, face_role="ADMIN", now_ts=1000.0), [])

    def test_emit_throttled_30s(self):
        events = [{"kind": "anomaly", "severity": "high"}]
        node.evaluate_correlation(events=events, face_role="UNKNOWN", now_ts=1000.0)
        # ayni olaylar 10 sn sonra tekrar gelirse yeniden uretmez
        self.assertEqual(node.evaluate_correlation(events=events, face_role="UNKNOWN", now_ts=1010.0), [])
        # 30 sn sonra uretebilir
        self.assertEqual(len(node.evaluate_correlation(events=[], face_role="UNKNOWN", now_ts=1035.0)), 1)

    def test_old_anomaly_expires(self):
        events = [{"kind": "anomaly", "severity": "high"}]
        node.evaluate_correlation(events=events, face_role="UNKNOWN", now_ts=1000.0)
        node.CORR_STATE["last_emit_t"] = 0.0
        # anomali 61+ sn once kaldi: pencere disi
        self.assertEqual(node.evaluate_correlation(events=[], face_role="UNKNOWN", now_ts=1070.0), [])


class TestEtwParseLine(unittest.TestCase):

    def test_process_start(self):
        line = "ProcessStart: ProcessId=0x1234, ParentId=0x10, ImageName=\"C:\\a\\b.exe\""
        ev = node._etw_parse_line("ProcessStart", line)
        self.assertEqual(ev["kind"], "etw_processstart")
        self.assertEqual(ev["severity"], "low")
        self.assertEqual(ev["meta"]["pid"], 0x1234)
        self.assertEqual(ev["meta"]["ppid"], 0x10)
        self.assertEqual(ev["meta"]["image"], "C:\\a\\b.exe")
        self.assertIn("b.exe", ev["title"])
        self.assertEqual(ev["source"], "etw")

    def test_image_load_temp_medium(self):
        line = "ImageLoad: ImageName=C:\\Users\\x\\AppData\\Local\\Temp\\y.dll, ProcessId=5"
        ev = node._etw_parse_line("ImageLoad", line)
        self.assertEqual(ev["severity"], "medium")

    def test_pid_fallback_decimal(self):
        ev = node._etw_parse_line("ThreadStart", "ThreadStart PID 5678 TID 42")
        self.assertEqual(ev["meta"]["pid"], 5678)

    def test_unparsed_keeps_raw_kind(self):
        ev = node._etw_parse_line("ProcessStop", "garip bir satir")
        self.assertEqual(ev["kind"], "etw_processstop")
        self.assertEqual(ev["meta"]["raw_kind"], "ProcessStop")


if __name__ == "__main__":
    unittest.main()
