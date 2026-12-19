"""machine.log dondurme testleri - gecici dizin, gercek yazim."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import machine_node as node


class TestLogRotation(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name) / "machine.log"
        for p in (mock.patch.object(node, "LOG_PATH", self.log),
                  mock.patch.object(node, "LOG_MAX_BYTES", 500)):
            p.start()
            self.addCleanup(p.stop)

    def test_no_rotation_below_cap(self):
        node.log_line("kisa")
        self.assertTrue(self.log.exists())
        self.assertFalse((self.log.parent / "machine.log.1").exists())

    def test_rotation_keeps_one_backup(self):
        for i in range(40):
            node.log_line(f"satir {i} " + "x" * 40)
        bak = self.log.parent / "machine.log.1"
        self.assertTrue(bak.exists())
        # aktif log tavan civarinda kalir, yedek en fazla bir tane
        self.assertLessEqual(self.log.stat().st_size, 500 + 120)
        self.assertEqual(len(list(self.log.parent.glob("machine.log*"))), 2)

    def test_rotation_readable_utf8(self):
        for i in range(40):
            node.log_line("türkçe şğü " + str(i))
        bak = self.log.parent / "machine.log.1"
        text = bak.read_text(encoding="utf-8") + self.log.read_text(encoding="utf-8")
        self.assertIn("türkçe şğü 39", text)


if __name__ == "__main__":
    unittest.main()
