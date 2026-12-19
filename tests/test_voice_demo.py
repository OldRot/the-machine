"""machine_voice --demo uctan uca duman testi - metin girisi, donanim gerekmez.

Calistir:  python -m unittest discover -s tests -v
"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestVoiceDemo(unittest.TestCase):

    def test_demo_pipeline(self):
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        proc = subprocess.run(
            [sys.executable, "machine_voice.py", "--demo"],
            input="sesi kapat\nonayla\nxyz bilinmeyen komut\n\n".encode("utf-8"),
            capture_output=True, timeout=90, cwd=str(ROOT), env=env,
        )
        out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
        self.assertEqual(proc.returncode, 0, out[-800:])
        self.assertIn("intent: mute", out)
        self.assertIn("RED (no_match)", out)
        self.assertNotIn("Traceback", out)


if __name__ == "__main__":
    unittest.main()
