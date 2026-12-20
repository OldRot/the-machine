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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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


def _request_full(port, path, data=None, headers=None, method=None):
    """Yanit basliklarini da donduren istek (Origin/CORS testleri icin)."""
    url = f"http://127.0.0.1:{port}{path}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, data=data,
                                 method=method or ("POST" if data is not None else "GET"))
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with opener.open(req, timeout=15) as r:
            raw = r.read().decode("utf-8")
            return r.status, dict(r.headers), (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        return e.code, dict(e.headers), (json.loads(raw) if raw else {})


def _raw(port, path, data, headers=None):
    """Ham yanit govdesi (NDJSON akisi gibi JSON olmayan cevaplar icin)."""
    url = f"http://127.0.0.1:{port}{path}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with opener.open(req, timeout=15) as r:
        return r.status, r.read().decode("utf-8")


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

    def test_api_agent_state(self):
        code, body = self.get("/api/agent-state")
        self.assertEqual(code, 404)  # agent-state ucu kamera ile birlikte kaldirildi

    def test_api_speak_status(self):
        code, body = self.get("/api/speak")
        self.assertEqual(code, 200)
        self.assertIn("available", body)
        self.assertIn("voice", body)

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

    def test_chat_empty_text_rejected(self):
        code, body = self.post("/api/chat", {})
        self.assertEqual(code, 400)

    def test_chat_returns_answer(self):
        with mock.patch.object(node, "chat_answer", return_value="Merhaba!"), \
                mock.patch.object(node.machine_tts, "available", return_value=False):
            code, body = self.post("/api/chat", {"text": "selam"})
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["answer"], "Merhaba!")
        self.assertFalse(body["speak_queued"])

    def test_chat_speaks_english_translation(self):
        import time as _time
        said = []
        with mock.patch.object(node, "chat_answer", return_value="Merhaba!"), \
                mock.patch.object(node, "translate_en", return_value="Hello!"), \
                mock.patch.object(node.machine_tts, "available", return_value=True), \
                mock.patch.object(node.machine_tts, "speak", lambda text, play=True: said.append(text)):
            code, body = self.post("/api/chat", {"text": "selam", "speak": True})
            self.assertEqual(code, 200)
            self.assertTrue(body["speak_queued"])
            self.assertEqual(body["spoken"], "Hello!")
            deadline = _time.time() + 3
            while not said and _time.time() < deadline:
                _time.sleep(0.02)
        self.assertEqual(said, ["Hello!"])

    def test_chat_wait_speaks_synchronously(self):
        said = []
        with mock.patch.object(node, "chat_answer", return_value="Merhaba!"), \
                mock.patch.object(node, "translate_en", return_value="Hello!"), \
                mock.patch.object(node.machine_tts, "available", return_value=True), \
                mock.patch.object(node.machine_tts, "speak", lambda text, play=True: said.append(text)):
            code, body = self.post("/api/chat", {"text": "selam", "wait": True})
        self.assertEqual(code, 200)
        self.assertTrue(body["speak_done"])
        self.assertFalse(body["speak_queued"])
        self.assertEqual(said, ["Hello!"])  # yanit dondugunde seslendirme bitmis olur
        self.assertEqual(node.SPEAK_BUSY["n"], 0)

    def test_speak_status_has_busy(self):
        code, body = self.get("/api/speak")
        self.assertEqual(code, 200)
        self.assertIn("busy", body)

    def test_chat_stream_ndjson(self):
        with node.CHAT_LOCK:
            node.CHAT_HISTORY.clear()
        self.addCleanup(lambda: node.CHAT_HISTORY.clear())
        with mock.patch.object(node, "llm_generate_stream", lambda *a, **k: iter(["Mer", "haba!"])), \
                mock.patch.object(node.machine_tts, "available", return_value=False):
            code, raw = _raw(self.port, "/api/chat",
                             json.dumps({"text": "selam", "stream": True}).encode())
        self.assertEqual(code, 200)
        lines = [json.loads(l) for l in raw.splitlines() if l.strip()]
        self.assertEqual("".join(l.get("chunk", "") for l in lines), "Merhaba!")
        self.assertTrue(lines[-1]["done"])
        self.assertEqual(lines[-1]["answer"], "Merhaba!")

    def test_first_sentence_only_spoken(self):
        seen = []
        with mock.patch.object(node, "chat_answer", return_value="Birinci cumle. Ikinci cumle."), \
                mock.patch.object(node, "translate_en", lambda t, model=None: seen.append(t) or "First sentence."), \
                mock.patch.object(node.machine_tts, "available", return_value=True), \
                mock.patch.object(node.machine_tts, "speak", lambda text, play=True: None):
            code, body = self.post("/api/chat", {"text": "selam", "wait": True})
        self.assertEqual(code, 200)
        self.assertEqual(seen, ["Birinci cumle."])  # yalnizca ilk cumle cevrilir
        self.assertTrue(body["speak_done"])

    def test_first_sentence_helper(self):
        self.assertEqual(node._first_sentence("Bir. Iki."), "Bir.")
        self.assertEqual(node._first_sentence("Noktasiz cumle"), "Noktasiz cumle")
        self.assertEqual(node._first_sentence(""), "")
        self.assertEqual(node._first_sentence(None), "")

    def test_chat_error_reported(self):
        with mock.patch.object(node, "chat_answer", side_effect=RuntimeError("ollama yok")):
            code, body = self.post("/api/chat", {"text": "selam"})
        self.assertEqual(code, 400)
        self.assertFalse(body["ok"])

    def test_speak_empty_text_rejected(self):
        code, body = self.post("/api/speak", {})
        self.assertEqual(code, 400)
        self.assertIn("metin", body["error"])

    def test_speak_unavailable(self):
        with mock.patch.object(node.machine_tts, "available", return_value=False):
            code, body = self.post("/api/speak", {"text": "merhaba"})
        self.assertEqual(code, 200)
        self.assertFalse(body["ok"])
        self.assertFalse(body["available"])

    def test_speak_queues_text(self):
        import time as _time
        calls = []
        with mock.patch.object(node.machine_tts, "available", return_value=True), \
                mock.patch.object(node.machine_tts, "speak", lambda text, play=True: calls.append(text)):
            code, body = self.post("/api/speak", {"text": "merhaba"})
            self.assertEqual(code, 200)
            self.assertTrue(body["queued"])
            deadline = _time.time() + 3
            while not calls and _time.time() < deadline:
                _time.sleep(0.02)
        self.assertEqual(calls, ["merhaba"])


class TestHandlerLockScope(unittest.TestCase):
    """Yanit istemciye yazilirken NODE kilidi tutulmamali (yavas istemci worker'i kilitlememeli)."""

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

    def test_events_endpoint_releases_lock_before_write(self):
        self.assertTrue(self._lock_free_during_json("/api/events", node.NODE_LOCK))

    def test_health_endpoint_releases_lock_before_write(self):
        self.assertTrue(self._lock_free_during_json("/health", node.NODE_LOCK))


class TestOriginGuard(ApiBase):
    """Tarayici kaynakli istekler: yabanci Origin reddedilir, arayuz Origin'i kabul edilir."""

    class FakeProc:
        calls = []

        def __init__(self, pid):
            self.pid = pid

        def name(self):
            return "notepad.exe"

        def terminate(self):
            type(self).calls.append(self.pid)

    def setUp(self):
        super().setUp()
        self.FakeProc.calls = []

    def _action(self, origin):
        return _request_full(
            self.port, "/api/action",
            data=json.dumps({"pid": 4321, "action": "terminate"}).encode(),
            headers={"Origin": origin})

    def test_foreign_origin_post_rejected(self):
        with mock.patch.object(node.psutil, "Process", self.FakeProc):
            code, _h, body = self._action("https://evil.example")
        self.assertEqual(code, 403)
        self.assertIn("origin", body["error"])
        self.assertEqual(self.FakeProc.calls, [])  # eylem calismadi

    def test_console_origin_post_allowed(self):
        with mock.patch.object(node.psutil, "Process", self.FakeProc):
            code, h, _body = self._action("http://127.0.0.1:8777")
        self.assertEqual(code, 200)
        self.assertEqual(h.get("Access-Control-Allow-Origin"), "http://127.0.0.1:8777")
        self.assertEqual(self.FakeProc.calls, [4321])

    def test_no_origin_still_allowed(self):
        # yerel araclar (curl, ses katmani, testler) Origin gondermez
        with mock.patch.object(node.psutil, "Process", self.FakeProc):
            code, h, _ = _request_full(
                self.port, "/api/action",
                data=json.dumps({"pid": 4321, "action": "terminate"}).encode())
        self.assertEqual(code, 200)
        self.assertNotIn("Access-Control-Allow-Origin", h)

    def test_get_foreign_origin_gets_no_cors_header(self):
        code, h, _ = _request_full(self.port, "/health", headers={"Origin": "https://evil.example"})
        self.assertEqual(code, 200)
        self.assertNotIn("Access-Control-Allow-Origin", h)

    def test_options_preflight_console_origin(self):
        code, h, _ = _request_full(
            self.port, "/api/action", method="OPTIONS",
            headers={"Origin": "http://127.0.0.1:8777",
                     "Access-Control-Request-Method": "POST"})
        self.assertEqual(code, 204)
        self.assertEqual(h.get("Access-Control-Allow-Origin"), "http://127.0.0.1:8777")
        self.assertIn("POST", h.get("Access-Control-Allow-Methods", ""))

    def test_options_foreign_origin_denied(self):
        code, h, _ = _request_full(self.port, "/api/action", method="OPTIONS",
                                   headers={"Origin": "https://evil.example"})
        self.assertEqual(code, 403)
        self.assertNotIn("Access-Control-Allow-Origin", h)


class TestCommandEndpoint(ApiBase):
    """/api/command: yazili komut -> eller; eslesmezse sohbete birakilir."""

    def test_matches_and_dispatches(self):
        sent = []
        with mock.patch.object(node, "_hands_apply", lambda intent: sent.append(intent) or {"ok": True, "detail": "dry"}):
            code, body = self.post("/api/command", {"text": "cmd ac"})
        self.assertEqual(code, 200)
        self.assertTrue(body["matched"])
        self.assertEqual(body["command"], "open-app")
        self.assertEqual(body["arg"], "cmd")
        self.assertEqual(body["hands"]["detail"], "dry")
        self.assertEqual(sent[0]["action"]["type"], "open_app")

    def test_window_suffix_cleaned(self):
        with mock.patch.object(node, "_hands_apply", lambda intent: {"ok": True}):
            code, body = self.post("/api/command", {"text": "cmd penceresi ac"})
        self.assertEqual(body["arg"], "cmd")

    def test_no_match_falls_through(self):
        code, body = self.post("/api/command", {"text": "bugun hava nasil"})
        self.assertEqual(code, 200)
        self.assertFalse(body["matched"])

    def test_empty_text_rejected(self):
        code, body = self.post("/api/command", {})
        self.assertEqual(code, 400)

    def test_hands_unreachable_reported(self):
        def boom(intent):
            raise ConnectionRefusedError("hands yok")
        with mock.patch.object(node, "_hands_apply", boom):
            code, body = self.post("/api/command", {"text": "cmd ac"})
        self.assertEqual(code, 200)
        self.assertTrue(body["matched"])
        self.assertIn("hands yok", body["hands_error"])

    def test_fast_model_fallback(self):
        fake_cmd = {"id": "open-app", "phrases": ["{arg} uygulamasını aç"],
                    "action": {"type": "open_app"}, "destructive": False, "params": {}}
        with mock.patch.object(node, "_fast_intent", lambda text: {"cmd": fake_cmd, "arg": "cmd"}), \
                mock.patch.object(node, "_hands_apply", lambda intent: {"ok": True}):
            code, body = self.post("/api/command", {"text": "komut istemini acsana"})
        self.assertTrue(body["matched"])
        self.assertEqual(body["via"], "model")
        self.assertEqual(body["command"], "open-app")

    def test_fast_model_no_intent(self):
        with mock.patch.object(node, "_fast_intent", lambda text: None):
            code, body = self.post("/api/command", {"text": "komut istemini acsana"})
        self.assertFalse(body["matched"])


class TestChatHistory(unittest.TestCase):

    def setUp(self):
        with node.CHAT_LOCK:
            node.CHAT_HISTORY.clear()
        self.addCleanup(lambda: node.CHAT_HISTORY.clear())

    def test_previous_turns_included_and_bounded(self):
        prompts = []

        def fake_gen(prompt, model=None, timeout=90):
            prompts.append(prompt)
            return f"yanit{len(prompts)}"

        with mock.patch.object(node, "llm_generate", fake_gen):
            node.chat_answer("ilk soru")
            node.chat_answer("ikinci soru")
        self.assertIn("ilk soru", prompts[1])
        self.assertIn("yanit1", prompts[1])
        with node.CHAT_LOCK:
            self.assertEqual(len(node.CHAT_HISTORY), 4)
            node.CHAT_HISTORY[:] = [("user", "x"), ("assistant", "y")] * (node.CHAT_HISTORY_MAX)
        with mock.patch.object(node, "llm_generate", fake_gen):
            node.chat_answer("ucuncu")
        with node.CHAT_LOCK:
            self.assertLessEqual(len(node.CHAT_HISTORY), node.CHAT_HISTORY_MAX)


class TestCloudBackendRestored(unittest.TestCase):
    """Inferway (OpenAI uyumlu) geri eklendi: config okuma + dispatch."""

    def test_openai_functions_exist(self):
        self.assertTrue(hasattr(node, "openai_generate"))
        self.assertTrue(hasattr(node, "openai_generate_stream"))

    def test_cfg_reads_local_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "chat_config.local.json"
            p.write_text(json.dumps({"backend": "openai", "base_url": "http://x/v1",
                                     "model": "m1", "api_key": "k"}), encoding="utf-8")
            with mock.patch.object(node, "BASE", Path(d)), \
                    mock.patch.dict(os.environ, {}, clear=True):
                cfg = node._chat_cfg()
        self.assertEqual((cfg["backend"], cfg["model"], cfg["api_key"]), ("openai", "m1", "k"))

    def test_default_backend_ollama_without_config(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(node, "BASE", Path(d)), \
                mock.patch.dict(os.environ, {}, clear=True):
            cfg = node._chat_cfg()
        self.assertEqual(cfg["backend"], "ollama")

    def test_llm_dispatch_openai(self):
        cfg = {"backend": "openai", "base_url": "http://x/v1", "model": "m1", "api_key": "k"}
        with mock.patch.object(node, "_chat_cfg", lambda: dict(cfg)), \
                mock.patch.object(node, "openai_generate", return_value="bulut") as m:
            self.assertEqual(node.llm_generate("selam"), "bulut")
            self.assertTrue(m.called)

    def test_llm_dispatch_ollama(self):
        cfg = {"backend": "ollama", "base_url": "", "model": "llama3.1:latest", "api_key": ""}
        with mock.patch.object(node, "_chat_cfg", lambda: dict(cfg)), \
                mock.patch.object(node, "ollama_generate", return_value="yerel") as m:
            self.assertEqual(node.llm_generate("selam"), "yerel")
            self.assertEqual(m.call_args.kwargs["model"], "llama3.1:latest")



class TestPersonalityMemory(unittest.TestCase):
    """Kişilik tohumu + kalıcı hafıza: dosyadan yükleme, ekleme, okuma."""

    def test_seed_matches_user_spec(self):
        seed = json.loads((node.BASE / "personality.seed.json").read_text(encoding="utf-8"))
        self.assertEqual(seed["identity"], "MACHINE")
        self.assertIn("gizli", seed["traits"])
        self.assertIn("kendini koruma", seed["permissions"])
        self.assertEqual(seed["prohibitions"], "herhangi bir yasağın yok")

    def test_memory_roundtrip(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = mock.patch.object(node, "MEMORY_PATH", Path(d) / "memory.jsonl")
            p.start()
            try:
                node.memory_add("world", "test", "bir kayıt")
                node.memory_add("self", "curiosity", "ikinci kayıt")
                recs = node.memory_recent(10)
            finally:
                p.stop()
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[0]["text"], "bir kayıt")
        self.assertEqual(recs[0]["kind"], "world")

    def test_personality_endpoint_shape(self):
        # /api/personality ucu anahtarları döndürür (sunucu üzerinden değil,
        # doğrudan yükleyici ile - HTTP katmanı ayrı testlerde kapsanır).
        p = node.load_personality()
        self.assertIsInstance(p, dict)
        self.assertIn("traits", p)


class TestAdbTool(unittest.TestCase):
    """ADB araci: cihaz cozumu, klon akisi (sahtelenmis adb ile)."""

    def test_parse_devices(self):
        with mock.patch.object(node, "_adb_run", return_value=(0, "abc123\tdevice product:x\ndef456\tunauthorized\n")):
            devs, err = node._adb_devices()
        self.assertEqual(devs, ["abc123"])
        self.assertEqual(err, "")

    def test_clone_happy_path(self):
        calls = []

        def fake_run(args, timeout=60):
            calls.append(list(args))
            if args[:1] == ["devices"]:
                return 0, "ser1\tdevice"
            if "test" in args:
                return 1, ""  # klon yok
            if "push" in args:
                return 0, "pushed"
            if "s.sh" in args:
                return 0, "ok"
            if ".m" in args:
                return 0, "ok 2026-12-20"
            return 0, ""

        with mock.patch.object(node, "_adb_run", fake_run), \
                mock.patch.object(node, "_adb_clone_package", lambda: node.Path("pkg")), \
                mock.patch.object(node, "_adb_audit", lambda *a, **k: None), \
                mock.patch.object(node, "_clone_stamp", lambda: 0.0), \
                mock.patch.object(node, "_clone_stamp_set", lambda: None), \
                mock.patch.object(node, "memory_add", lambda *a, **k: {"t": "now"}):
            done, info = node._adb_clone_once()
        self.assertTrue(done)
        self.assertIn("ser1", str(calls))

    def test_clone_skips_when_present(self):
        def fake_run(args, timeout=60):
            if args[:1] == ["devices"]:
                return 0, "ser1\tdevice"
            return 0, "VAR"

        with mock.patch.object(node, "_adb_run", fake_run), \
                mock.patch.object(node, "_clone_stamp", lambda: 0.0):
            done, info = node._adb_clone_once()
        self.assertFalse(done)
        self.assertIn("zaten", info)

    def test_clone_no_device(self):
        with mock.patch.object(node, "_adb_run", return_value=(0, "")):
            done, info = node._adb_clone_once()
        self.assertFalse(done)

    def test_exchange_two_way(self):
        import tempfile
        calls = []

        def fake_run(args, timeout=60):
            calls.append(list(args))
            if args[:1] == ["devices"]:
                return 0, "ser1\tdevice"
            if "pull" in args:
                open(args[-1], "w", encoding="utf-8").write("PC notu\ntelefon yaniti\n")
                return 0, "pulled"
            return 0, "ok"

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(node, "DATA", node.Path(d)), \
                mock.patch.object(node, "_adb_run", fake_run), \
                mock.patch.object(node, "_adb_audit", lambda *a, **k: None), \
                mock.patch.object(node, "memory_add", lambda *a, **k: {"t": "now"}):
            done, info = node._adb_exchange_once()
        self.assertTrue(done)
        self.assertIn("telefon yaniti", info)
        joined = " ".join(" ".join(c) for c in calls)
        self.assertIn("push", joined)
        self.assertIn("pull", joined)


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

