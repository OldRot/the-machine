"""Node worker dongusu testleri: ETW/K1/FACE bekleyen olaylarin ana akisa alinmasi.

_Node_worker gercek dongudur; toplayicilar ve depolama mock'lanir, dongu
ucuncu turda SystemExit ile durdurulur (except Exception bunu yakalamaz).

Calistir:  python -m unittest discover -s tests -p "test_node_*.py" -v
"""
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import machine_node as node


def _proc(pid=1):
    return node.ProcInfo(
        pid=pid, ppid=4, name="app.exe", exe="C:\\app.exe", username="u",
        cmdline="", create_time=0.0, cpu=0.0, mem_rss=0, threads=1, status="running",
    )


class TestWorkerDrains(unittest.TestCase):

    def test_pending_sensor_events_reach_main_stream(self):
        stored = []
        calls = {"n": 0}

        def fake_system():
            calls["n"] += 1
            if calls["n"] > 2:
                raise SystemExit  # donguyu test icin durdur
            return {"host": "h", "cpu_pct": 1.0, "ram_pct": 2.0}

        etw_ev = {"t": "2026-12-19 09:10:00 +0300", "kind": "etw_processstart",
                  "severity": "low", "title": "etw", "detail": "", "meta": {"pid": 111}}
        k1_ev = {"t": "2026-12-19 09:10:01 +0300", "kind": "k1_process_create",
                 "severity": "low", "title": "k1", "detail": "", "meta": {"pid": 222}}
        face_ev = {"t": "2026-12-19 09:10:02 +0300", "kind": "face_unknown",
                   "severity": "medium", "title": "face", "detail": "", "meta": {}}

        with node.FACE_LOCK:
            saved_faces = list(node.FACE_PENDING)
            node.FACE_PENDING.clear()
            node.FACE_PENDING.append(face_ev)
        with node.ETW_LOCK:
            node.ETW_PENDING.append(etw_ev)
        with node.K1_LOCK:
            node.K1_PENDING.append(k1_ev)
        try:
            with mock.patch.multiple(
                node,
                collect_system=fake_system,
                collect_processes=lambda: {1: _proc(1)},
                collect_connections=lambda: [],
                db=lambda: mock.MagicMock(),
                store_events=lambda con, evs: stored.extend(evs),
                store_snapshot=lambda con, s: None,
                get_foreground_window=lambda: {},
                list_startup_entries=lambda: [],
                load_rules=lambda: [],
                evaluate_rules=lambda *a, **k: [],
                evaluate_correlation=lambda *a, **k: [],
            ):
                th = threading.Thread(target=node._node_worker, args=(0.01,), daemon=True)
                th.start()
                th.join(timeout=10)
                self.assertFalse(th.is_alive(), "worker dongusu durdurulamadi")
        finally:
            with node.FACE_LOCK:
                node.FACE_PENDING.clear()
                node.FACE_PENDING.extend(saved_faces)
            with node.ETW_LOCK:
                node.ETW_PENDING.clear()
            with node.K1_LOCK:
                node.K1_PENDING.clear()

        kinds = [e["kind"] for e in stored]
        self.assertIn("etw_processstart", kinds)
        self.assertIn("k1_process_create", kinds)
        self.assertIn("face_unknown", kinds)
        with node.FACE_LOCK:
            self.assertEqual(node.FACE_PENDING, [])


if __name__ == "__main__":
    unittest.main()
