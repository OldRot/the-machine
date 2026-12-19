"""DB retention testleri (prune_db) - gecici veritabani, surucu/kamera gerekmez.

Calistir:  python -m unittest discover -s tests -v
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import machine_node as node


class TestPruneDb(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(node, "DB_PATH", Path(self.tmp.name) / "m.db")
        p.start()
        self.addCleanup(p.stop)
        self.con = node.db()
        self.addCleanup(self.con.close)

    def _fill_events(self, n):
        for _ in range(n):
            self.con.execute(
                "INSERT INTO events(t,kind,severity,title,detail,meta) VALUES('t','k','info','x','d','{}')")
        self.con.commit()

    def _fill_snapshots(self, n):
        for _ in range(n):
            self.con.execute("INSERT INTO snapshots(t,summary) VALUES('t','{}')")
        self.con.commit()

    def _count(self, table):
        return self.con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_events_pruned_to_cap_newest_kept(self):
        self._fill_events(25)
        mx = self.con.execute("SELECT MAX(id) FROM events").fetchone()[0]
        r = node.prune_db(self.con, events_max=10, snapshots_max=10)
        self.assertEqual(r["events"], 15)
        self.assertEqual(self._count("events"), 10)
        self.assertEqual(self.con.execute("SELECT MAX(id) FROM events").fetchone()[0], mx)

    def test_snapshots_pruned(self):
        self._fill_snapshots(12)
        r = node.prune_db(self.con, events_max=10, snapshots_max=5)
        self.assertEqual(r["snapshots"], 7)
        self.assertEqual(self._count("snapshots"), 5)

    def test_below_cap_untouched(self):
        self._fill_events(3)
        r = node.prune_db(self.con, events_max=10, snapshots_max=10)
        self.assertEqual(r, {"events": 0, "snapshots": 0})
        self.assertEqual(self._count("events"), 3)

    def test_actions_never_pruned(self):
        for _ in range(5):
            node.store_action(self.con, 1, "x.exe", "suspend", "ok")
        node.prune_db(self.con, events_max=0, snapshots_max=0)
        self.assertEqual(self._count("actions"), 5)

    def test_empty_db(self):
        r = node.prune_db(self.con, events_max=10, snapshots_max=10)
        self.assertEqual(r, {"events": 0, "snapshots": 0})


if __name__ == "__main__":
    unittest.main()
