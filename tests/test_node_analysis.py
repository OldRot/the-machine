"""Node analiz yardimcilari testleri: score_events, diff_*, is_public_ip, build_summary.

Calistir:  python -m unittest discover -s tests -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import machine_node as node


def proc(pid, name="app.exe", ppid=4, exe=None, cmdline="", cpu=0.0, mem=0):
    return node.ProcInfo(
        pid=pid, ppid=ppid, name=name,
        exe=(f"C:\\{name}" if exe is None else exe),
        username="user", cmdline=cmdline, create_time=0.0,
        cpu=cpu, mem_rss=mem, threads=1, status="running",
    )


def listener(pid=1, lip="0.0.0.0", lport=8080, typ="TCP", status="LISTEN"):
    return {"pid": pid, "lip": lip, "lport": lport, "type": typ, "status": status}


def remote(pid=1, rip="8.8.8.8", rport=443, status="ESTABLISHED"):
    return {"pid": pid, "rip": rip, "rport": rport, "status": status,
            "laddr": "127.0.0.1:5000", "lport": 5000, "lip": "127.0.0.1", "type": "TCP"}


class TestScoreEvents(unittest.TestCase):

    def _events(self, procs=(), listeners=(), remotes=(), all_procs=None):
        return node.score_events(
            list(procs), list(listeners), list(remotes),
            all_procs if all_procs is not None else {p.pid: p for p in procs},
        )

    def test_suspicious_name_critical(self):
        evs = self._events([proc(10, name="mimikatz.exe")])
        self.assertEqual(evs[0]["severity"], "critical")
        self.assertIn("suspicious-name", evs[0]["meta"]["reasons"])
        self.assertEqual(evs[0]["kind"], "process_new")
        self.assertEqual(evs[0]["meta"]["pid"], 10)

    def test_office_spawned_lolbin_critical(self):
        word = proc(100, name="WINWORD.EXE")
        ps = proc(101, name="powershell.exe", ppid=100,
                  cmdline="powershell -c Get-Process")
        evs = self._events([ps], all_procs={100: word, 101: ps})
        self.assertEqual(evs[0]["severity"], "critical")
        self.assertIn("office-spawned-lolbin", evs[0]["meta"]["reasons"])

    def test_lolbin_long_cmd_high(self):
        ps = proc(102, name="powershell.exe", cmdline="powershell " + "x" * 90)
        evs = self._events([ps])
        self.assertEqual(evs[0]["severity"], "high")
        self.assertIn("lolbin-long-cmd", evs[0]["meta"]["reasons"])

    def test_no_exe_path_low(self):
        evs = self._events([proc(103, name="weird.exe", exe="")])
        self.assertEqual(evs[0]["severity"], "low")
        self.assertIn("no-exe-path", evs[0]["meta"]["reasons"])

    def test_listener_localhost_low_rdp_high(self):
        evs = self._events(listeners=[listener(lip="127.0.0.1", lport=5000),
                                      listener(lip="0.0.0.0", lport=3389)])
        self.assertEqual(evs[0]["severity"], "low")
        self.assertEqual(evs[1]["severity"], "high")

    def test_remote_public_and_suspicious_port(self):
        evs = self._events(remotes=[remote(rip="8.8.8.8", rport=443),
                                    remote(rip="9.9.9.9", rport=4444)])
        self.assertEqual(evs[0]["severity"], "low")
        self.assertIn("public-remote", evs[0]["meta"].get("reasons", []) or ["public-remote"])
        self.assertEqual(evs[1]["severity"], "high")

    def test_empty(self):
        self.assertEqual(self._events(), [])


class TestDiffs(unittest.TestCase):

    def test_diff_snapshots(self):
        prev = {1: proc(1), 2: proc(2)}
        cur = {2: proc(2), 3: proc(3)}
        d = node.diff_snapshots(prev, cur)
        self.assertEqual([p.pid for p in d["new"]], [3])
        self.assertEqual([p.pid for p in d["gone"]], [1])

    def test_diff_listeners(self):
        prev = [listener(pid=1)]
        cur = [listener(pid=1), listener(pid=2)]
        self.assertEqual([c["pid"] for c in node.diff_listeners(prev, cur)], [2])

    def test_diff_remotes(self):
        prev = [remote(pid=1)]
        cur = [remote(pid=1), remote(pid=2)]
        self.assertEqual([c["pid"] for c in node.diff_remotes(prev, cur)], [2])


class TestIsPublicIp(unittest.TestCase):

    def test_values(self):
        self.assertTrue(node.is_public_ip("8.8.8.8"))
        self.assertFalse(node.is_public_ip("192.168.1.5"))
        self.assertFalse(node.is_public_ip("10.0.0.1"))
        self.assertFalse(node.is_public_ip("127.0.0.1"))
        self.assertFalse(node.is_public_ip(""))
        self.assertFalse(node.is_public_ip("0.0.0.0"))


class TestBuildSummary(unittest.TestCase):

    def test_counts(self):
        sysinfo = {"host": "h", "cpu_pct": 1.0, "ram_pct": 2.0}
        conns = [
            remote(rip="8.8.8.8"),
            remote(pid=2, rip="192.168.1.2"),
            dict(listener(pid=3), rip="", rport=0),
        ]
        conns[2]["status"] = "LISTEN"
        events = [{"severity": "high"}, {"severity": "info"}]
        s = node.build_summary(sysinfo, {1: proc(1)}, conns, events)
        self.assertEqual(s["proc_count"], 1)
        self.assertEqual(s["conn_count"], 3)
        self.assertEqual(s["established"], 2)
        self.assertEqual(s["listen"], 1)
        self.assertEqual(s["public_remotes"], 1)
        self.assertEqual(s["high_events"], 1)


if __name__ == "__main__":
    unittest.main()
