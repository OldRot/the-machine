"""Node HTTP API testleri: do_GET/do_POST uclari, kilit kapsamlari, /api/action kontrolleri.

Gercek bir ThreadingHTTPServer 127.0.0.1:0 uzerinde calisir; DB ve log gecici
dizine yonlendirilir, boylece repo verisine yazilmaz.

Calistir:  python -m unittest discover -s tests -p "test_node_*.py" -v
"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import machine_node as node


def _request(port, path, data=None):
    url = f"http://127.0.0.1:{port}{path}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with opener.open(req, timeout=15) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        return e.code, json.loads(raw) if raw else {}


class ApiBase(unittest.TestCase):
    """Sunucuyu bir kez kaldirir; her testte DB/log gecici dizine tasinir."""

    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), node.NodeHandler)
        cls.port = cls.srv.server_address[1]
        cls.th = threading.Thread(target=cls.srv.serve_forever,
                                  kwargs={"poll_interval": 0.02}, daemon=True)
        cls.th.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.th.join(timeout=5)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "machine.db"
        self.log_path = Path(self.tmp.name) / "machine.log"
        p_db = mock.patch.object(node, "DB_PATH", self.db_path)
        p_log = mock.patch.object(node, "LOG_PATH", self.log_path)
        p_db.start()
        p_log.start()
        self.addCleanup(p_db.stop)
        self.addCleanup(p_log.stop)

    def get(self, path):
        return _request(self.port, path)

    def post(self, path, payload):
        return _request(self.port, path, data=json.dumps(payload).encode())

    def post_raw(self, path, raw):
        return _request(self.port, path, data=raw)


class TestGetEndpoints(ApiBase):

    def test_health(self):
        code, body = self.get("/health")
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])

    def test_api_state_has_sensor_keys(self):
        code, body = self.get("/api/state")
        self.assertEqual(code, 200)
        for key in ("etw", "k1", "admin", "summary"):
            self.assertIn(key, body)

    def test_api_events(self):
        code, body = self.get("/api/events")
        self.assertEqual(code, 200)
        self.assertIn("events", body)

    def test_api_audit_limit(self):
        con = node.db()
        for i in range(3):
            node.store_action(con, 100 + i, f"p{i}.exe", "terminate", "ok", "")
        con.close()
        code, body = self.get("/api/audit?limit=2")
        self.assertEqual(code, 200)
        self.assertEqual(len(body["actions"]), 2)
        self.assertEqual(body["actions"][0]["pid"], 102)  # en yeni once

    def test_api_audit_default(self):
        code, body = self.get("/api/audit")
        self.assertEqual(code, 200)
        self.assertEqual(body["actions"], [])

    def test_api_processes_limit(self):
        code, body = self.get("/api/processes?limit=3")
        self.assertEqual(code, 200)
        self.assertLessEqual(len(body["items"]), 3)
        self.assertIn("count", body)

    def test_api_processes_bad_limit_falls_back(self):
        code, body = self.get("/api/processes?limit=abc")
        self.assertEqual(code, 200)
        self.assertLessEqual(len(body["items"]), 80)

    def test_api_log_limit(self):
        self.log_path.write_text("a\nb\nc\n", encoding="utf-8")
        code, body = self.get("/api/log?limit=2")
        self.assertEqual(code, 200)
        self.assertEqual(body["lines"], ["b", "c"])

    def test_api_health_last_action(self):
        con = node.db()
        node.store_action(con, 4242, "x.exe", "terminate", "ok", "")
        con.close()
        code, body = self.get("/api/health")
        self.assertEqual(code, 200)
        self.assertEqual(body["last_action"]["action"], "terminate")
        self.assertEqual(body["last_action"]["name"], "x.exe")
        self.assertEqual(body["last_action"]["result"], "ok")
        self.assertIn("etw", body)
        self.assertIn("k1", body)

    def test_api_face(self):
        code, body = self.get("/api/face")
        self.assertEqual(code, 200)
        self.assertIn("faces", body)

    def test_api_agent_state(self):
        code, body = self.get("/api/agent-state")
        self.assertEqual(code, 200)
        self.assertIn("active", body)

    def test_api_admin_status(self):
        code, body = self.get("/api/admin_status")
        self.assertEqual(code, 200)
        self.assertIn("is_admin", body)

    def test_api_autostart_readonly(self):
        code, body = self.get("/api/autostart")
        self.assertEqual(code, 200)
        self.assertIn("enabled", body)

    def test_api_rules(self):
        code, body = self.get("/api/rules")
        self.assertEqual(code, 200)
        self.assertIn("rules", body)


class TestPostEndpoints(ApiBase):

    def test_agent_state_set_and_clear(self):
        saved = dict(node.AGENT_STATE)

        def restore():
            node.AGENT_STATE.clear()
            node.AGENT_STATE.update(saved)
        self.addCleanup(restore)
        code, body = self.post("/api/agent-state", {"active": True, "seconds": 5})
        self.assertEqual(code, 200)
        self.assertTrue(body["active"])
        self.assertTrue(node._agent_active())
        code, body = self.post("/api/agent-state", {"active": False, "seconds": 5})
        self.assertEqual(code, 200)
        self.assertFalse(body["active"])
        self.assertFalse(node._agent_active())

    def test_action_on_self_rejected(self):
        code, body = self.post("/api/action", {"pid": os.getpid(), "action": "terminate"})
        self.assertEqual(code, 400)
        self.assertIn("kendi", body["error"])

    def test_action_on_critical_process_rejected(self):
        calls = []

        class FakeProc:
            def __init__(self, pid):
                self.pid = pid

            def name(self):
                return "lsass.exe"

            def terminate(self):
                calls.append(self.pid)

        with mock.patch.object(node.psutil, "Process", FakeProc):
            code, body = self.post("/api/action", {"pid": 123456, "action": "terminate"})
        self.assertEqual(code, 400)
        self.assertIn("kritik", body["error"])
        self.assertEqual(calls, [])

    def test_action_ok_recorded(self):
        calls = []

        class FakeProc:
            def __init__(self, pid):
                self.pid = pid

            def name(self):
                return "notepad.exe"

            def terminate(self):
                calls.append(self.pid)

        with mock.patch.object(node.psutil, "Process", FakeProc):
            code, body = self.post("/api/action", {"pid": 4321, "action": "terminate"})
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(calls, [4321])
        acts = node.list_actions(5)
        self.assertEqual(acts[0]["result"], "ok")
        self.assertEqual(acts[0]["pid"], 4321)
        self.assertEqual(acts[0]["action"], "terminate")

    def test_unknown_action_recorded_as_rejected(self):
        code, body = self.post("/api/action", {"pid": os.getpid(), "action": "explode"})
        self.assertEqual(code, 400)
        acts = node.list_actions(5)
        self.assertEqual(acts[0]["result"], "rejected")

    def test_malformed_json_action_recorded(self):
        code, body = self.post_raw("/api/action", b"{bozuk")
        self.assertEqual(code, 400)
        self.assertIn("error", body)
        acts = node.list_actions(5)
        self.assertEqual(len(acts), 1)
        self.assertEqual(acts[0]["result"], "error")

    def test_elevate_failure_reported(self):
        class FakeShell32:
            def ShellExecuteW(self, *a):
                return 5  # SE_ERR_ACCESSDENIED (UAC reddedildi)

        class FakeWindll:
            shell32 = FakeShell32()

        class FakeCtypes:
            windll = FakeWindll()

        with mock.patch.object(node, "is_admin", lambda: False), \
                mock.patch.object(node, "ctypes", FakeCtypes()):
            code, body = self.post("/api/elevate", {})
        self.assertEqual(code, 400)
        self.assertIn("error", body)

    def test_elevate_success(self):
        class FakeShell32:
            def ShellExecuteW(self, *a):
                return 42  # > 32: basarili

        class FakeWindll:
            shell32 = FakeShell32()

        class FakeCtypes:
            windll = FakeWindll()

        with mock.patch.object(node, "is_admin", lambda: False), \
                mock.patch.object(node, "ctypes", FakeCtypes()):
            code, body = self.post("/api/elevate", {})
        self.assertEqual(code, 200)
        self.assertTrue(body["elevating"])


class TestHandlerLockScope(unittest.TestCase):
    """Yanit istemciye yazilirken NODE/FACE kilidi tutulmamali (yavas istemci worker'i kilitlememeli)."""

    def _lock_free_during_json(self, path, lock):
        got = []

        class FakeHandler:
            def _json(self, obj, code=200):
                acquired = lock.acquire(timeout=0.2)
                got.append(acquired)
                if acquired:
                    lock.release()

        h = FakeHandler()
        h.path = path
        node.NodeHandler.do_GET(h)
        return got[0]

    def test_face_endpoint_releases_lock_before_write(self):
        self.assertTrue(self._lock_free_during_json("/api/face", node.FACE_LOCK))

    def test_events_endpoint_releases_lock_before_write(self):
        self.assertTrue(self._lock_free_during_json("/api/events", node.NODE_LOCK))

    def test_health_endpoint_releases_lock_before_write(self):
        self.assertTrue(self._lock_free_during_json("/health", node.NODE_LOCK))


class TestFeedStream(unittest.TestCase):
    """MJPEG akisinda istemci kopmasi handler'dan istisna olarak sizmamali."""

    def test_client_abort_does_not_escape(self):
        saved = dict(node.FACE_JPEG)
        node.FACE_JPEG.update(data=b"x", seq=1)
        self.addCleanup(lambda: (node.FACE_JPEG.clear(), node.FACE_JPEG.update(saved)))

        class Wfile:
            def write(self, b):
                raise ConnectionAbortedError(10053, "istemci iptal etti")

            def flush(self):
                pass

        class FakeHandler:
            path = "/api/feed"
            wfile = Wfile()

            def send_response(self, *a):
                pass

            def send_header(self, *a):
                pass

            def end_headers(self):
                pass

        node.NodeHandler.do_GET(FakeHandler())  # istisna sizarsa test hata verir

    def test_feed_client_counter_balanced(self):
        """FEED_CLIENTS: akis sirasinda 1, istemci kopunca tekrar 0."""
        saved = dict(node.FACE_JPEG)
        node.FACE_JPEG.update(data=b"x", seq=1)
        self.addCleanup(lambda: (node.FACE_JPEG.clear(), node.FACE_JPEG.update(saved)))
        seen = []

        class Wfile:
            def write(self, b):
                seen.append(node.FEED_CLIENTS["n"])
                raise ConnectionAbortedError(10053, "istemci iptal etti")

            def flush(self):
                pass

        class FakeHandler:
            path = "/api/feed"
            wfile = Wfile()

            def send_response(self, *a):
                pass

            def send_header(self, *a):
                pass

            def end_headers(self):
                pass

        node.NodeHandler.do_GET(FakeHandler())
        self.assertEqual(seen, [1])
        self.assertEqual(node.FEED_CLIENTS["n"], 0)


class TestSuspendedRegistry(ApiBase):
    """Faz2: askiya alinan surecler gorunur ve geri alma akisi kaydi temizler."""

    class FakeProc:
        def __init__(self, pid):
            self.pid = pid

        def name(self):
            return "notepad.exe"

        def suspend(self):
            pass

        def resume(self):
            pass

        def terminate(self):
            pass

    def setUp(self):
        super().setUp()
        with node.SUSPEND_LOCK:
            node.SUSPENDED.clear()
        self.addCleanup(lambda: node.SUSPENDED.clear())

    def test_suspend_registers_and_resume_clears(self):
        with mock.patch.object(node.psutil, "Process", self.FakeProc), \
             mock.patch.object(node.psutil, "pid_exists", lambda pid: True):
            code, _ = self.post("/api/action", {"pid": 4322, "action": "suspend"})
            self.assertEqual(code, 200)
            self.assertEqual([x["pid"] for x in node._suspended_list()], [4322])
            code, _ = self.post("/api/action", {"pid": 4322, "action": "resume"})
            self.assertEqual(code, 200)
        self.assertEqual(node._suspended_list(), [])

    def test_terminate_clears_registry(self):
        with node.SUSPEND_LOCK:
            node.SUSPENDED[500] = {"pid": 500, "name": "x.exe", "t": "t"}
        with mock.patch.object(node.psutil, "Process", self.FakeProc), \
             mock.patch.object(node.psutil, "pid_exists", lambda pid: True):
            code, _ = self.post("/api/action", {"pid": 500, "action": "terminate"})
        self.assertEqual(code, 200)
        self.assertEqual(node._suspended_list(), [])

    def test_dead_pid_pruned(self):
        with node.SUSPEND_LOCK:
            node.SUSPENDED[501] = {"pid": 501, "name": "x.exe", "t": "t"}
        with mock.patch.object(node.psutil, "pid_exists", lambda pid: False):
            self.assertEqual(node._suspended_list(), [])

    def test_state_exposes_suspended(self):
        with node.SUSPEND_LOCK:
            node.SUSPENDED[502] = {"pid": 502, "name": "y.exe", "t": "t"}
        with mock.patch.object(node.psutil, "pid_exists", lambda pid: True):
            code, body = self.get("/api/state")
        self.assertEqual(code, 200)
        self.assertIn("suspended", body)


if __name__ == "__main__":
    unittest.main()
