"""TTSWorker protokol testleri - model/venv gerekmez, sahte worker sureci ile."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import machine_tts as tts

FAKE_OK = '''
import sys, json
print("###TTS-READY " + json.dumps({"ok": True, "ready": True}), flush=True)
print("gurultu: model yukleniyor", flush=True)
for line in sys.stdin:
    req = json.loads(line)
    print("###TTS " + json.dumps({"ok": True, "wav": "x.wav", "seconds": 0.1, "echo": req["text"]}), flush=True)
'''

FAKE_DIE = '''
import sys
sys.exit(3)
'''

FAKE_SILENT = '''
import sys, time
for line in sys.stdin:
    time.sleep(60)
'''


class TestTTSWorkerProtocol(unittest.TestCase):

    def _worker(self, src):
        d = tempfile.mkdtemp()
        p = Path(d) / "fake_worker.py"
        p.write_text(src, encoding="utf-8")
        return tts.TTSWorker(python=sys.executable, script=p, cwd=d)

    def test_synth_parses_marker_and_ignores_noise(self):
        w = self._worker(FAKE_OK)
        try:
            res = w.synth("merhaba", timeout=10)
        finally:
            w.close()
        self.assertTrue(res["ok"])
        self.assertEqual(res["echo"], "merhaba")

    def test_worker_death_raises(self):
        w = self._worker(FAKE_DIE)
        try:
            with self.assertRaises(RuntimeError):
                w.synth("merhaba", timeout=5)
        finally:
            w.close()

    def test_timeout_kills_hung_worker(self):
        w = self._worker(FAKE_SILENT)
        try:
            with self.assertRaises(RuntimeError):
                w.synth("merhaba", timeout=2)
        finally:
            w.close()

    def test_process_reused_between_calls(self):
        w = self._worker(FAKE_OK)
        try:
            a = w.synth("bir", timeout=10)
            pid1 = w._proc.pid
            b = w.synth("iki", timeout=10)
            self.assertEqual(w._proc.pid, pid1)
        finally:
            w.close()
        self.assertEqual(a["echo"], "bir")
        self.assertEqual(b["echo"], "iki")


if __name__ == "__main__":
    unittest.main()
