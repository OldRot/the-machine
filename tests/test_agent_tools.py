import json
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import machine_node as node


class TestParseHelpers(unittest.TestCase):
    def test_html_to_text(self):
        h = "<html><head><style>x{}</style><script>y()</script></head><body><p>Merhaba   <b>dünya</b></p></body></html>"
        self.assertEqual(node._html_to_text(h), "Merhaba dünya")

    def test_parse_bing(self):
        h = ('<li class="b_algo"><h2><a href="https://example.com/x">Bing Başlık</a></h2>'
             '<p>bing özeti burada</p></li>')
        out = node._parse_bing(h)
        self.assertEqual(out[0]["url"], "https://example.com/x")
        self.assertEqual(out[0]["title"], "Bing Başlık")
        self.assertIn("özeti", out[0]["snippet"])

    def test_parse_ddg(self):
        h = ('<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa">'
             'Örnek Başlık</a> <a class="result__snippet" href="#">ilk özet burada</a>'
             '<a class="result__a" href="https://example.org/b">İkinci</a>')
        out = node._parse_ddg(h)
        self.assertEqual(out[0]["url"], "https://example.com/a")
        self.assertEqual(out[0]["title"], "Örnek Başlık")
        self.assertIn("özet", out[0]["snippet"])
        self.assertEqual(out[1]["url"], "https://example.org/b")


class TestHostRun(unittest.TestCase):
    def test_echo_and_audit(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / ".agent_cmds.jsonl"
            with mock.patch.object(node, "AGENT_CMD_LOG", log):
                rc, out = node._host_run("echo merhaba-ajan")
            self.assertEqual(rc, 0)
            self.assertIn("merhaba-ajan", out)
            rec = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual(rec["cmd"], "echo merhaba-ajan")


class TestAgentHostMarker(unittest.TestCase):
    """rc != 0 -> '[nesnel-hata rc=N]' mührü: yargıç hata çıktısına puan veremesin."""

    def test_failure_gets_marker(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / ".agent_cmds.jsonl"
            with mock.patch.object(node, "AGENT_CMD_LOG", log), \
                    mock.patch.object(node, "_host_run", return_value=(1, "boom")), \
                    mock.patch.object(node, "embed_text", return_value=None):
                out = node._agent_host("bogus-komut")
        self.assertTrue(out.startswith("[nesnel-hata rc=1]"))
        self.assertIn("boom", out)
        self.assertTrue(node._objective_failure(out))

    def test_success_no_marker(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / ".agent_cmds.jsonl"
            with mock.patch.object(node, "AGENT_CMD_LOG", log), \
                    mock.patch.object(node, "_host_run", return_value=(0, "iyi cikti")), \
                    mock.patch.object(node, "embed_text", return_value=None):
                out = node._agent_host("iyi-komut")
        self.assertEqual(out, "iyi cikti")
        self.assertFalse(node._objective_failure(out))

    def test_failure_with_empty_output_still_marked(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / ".agent_cmds.jsonl"
            with mock.patch.object(node, "AGENT_CMD_LOG", log), \
                    mock.patch.object(node, "_host_run", return_value=(1, "")), \
                    mock.patch.object(node, "embed_text", return_value=None):
                out = node._agent_host("sessiz-dusen-komut")
        self.assertTrue(out.startswith("[nesnel-hata rc=1]"))


class TestNormalizePs(unittest.TestCase):
    """Cift powershell sarmalayici soucusu: $_ ve $? bozulmadan calismali (koken neden duzeltmesi)."""

    def test_strips_powershell_wrapper(self):
        cmd = 'powershell -NoProfile -Command "Get-Process | Where-Object { $_.Name -like \'coucou*\' }"'
        out = node._normalize_ps(cmd)
        self.assertIn("$_.Name", out)
        self.assertFalse(out.lower().startswith("powershell"))
        self.assertTrue(out.startswith("Get-Process"))

    def test_strips_pwsh_wrapper(self):
        out = node._normalize_ps('pwsh -Command "Get-Service | Where-Object { $_.Status }"')
        self.assertIn("$_.Status", out)
        self.assertFalse(out.lower().startswith("pwsh"))

    def test_raw_command_untouched(self):
        raw = "Get-Process | Where-Object { $_.Name }"
        self.assertEqual(node._normalize_ps(raw), raw)

    def test_plain_command_untouched(self):
        raw = "netstat -ano -p UDP"
        self.assertEqual(node._normalize_ps(raw), raw)

    def test_host_run_survives_wrapped_command(self):
        # $_ degerlenmeden calisir: process sayisi sayiyi donmeli, syntax hatasi olmamali
        rc, out = node._host_run('powershell -NoProfile -Command "(Get-Process).Count"')
        self.assertEqual(rc, 0)
        self.assertTrue(out.strip().isdigit())


class TestChatFallback(unittest.TestCase):
    """Bulut sohbet 429/5xx/ulasilamaz -> yerel Ollama yedegi (makine durmaz)."""

    @staticmethod
    def _cfg(backend="openai"):
        return {"backend": backend, "base_url": "http://bulut.example/v1",
                "model": "bulut-modeli", "api_key": "anahtar"}

    @staticmethod
    def _http_err(code):
        return urllib.error.HTTPError("http://bulut.example/v1", code, "hata", {}, None)

    def test_429_falls_back_to_local(self):
        with mock.patch.object(node, "_chat_cfg", return_value=self._cfg()), \
                mock.patch.object(node, "openai_generate", side_effect=self._http_err(429)), \
                mock.patch.object(node, "ollama_generate", return_value="YEREL") as mo, \
                mock.patch.object(node, "log_line"):
            out = node.llm_generate("test")
        self.assertEqual(out, "YEREL")
        mo.assert_called_once()
        self.assertEqual(mo.call_args.kwargs.get("model") or mo.call_args.args[1], node.CHAT_MODEL)

    def test_server_errors_fall_back(self):
        for code in (500, 502, 503, 504):
            with mock.patch.object(node, "_chat_cfg", return_value=self._cfg()), \
                    mock.patch.object(node, "openai_generate", side_effect=self._http_err(code)), \
                    mock.patch.object(node, "ollama_generate", return_value="YEREL"), \
                    mock.patch.object(node, "log_line"):
                self.assertEqual(node.llm_generate("test"), "YEREL", f"{code} dusede etmeli")

    def test_auth_error_propagates(self):
        # 401/403 gibi kalici hatalar gizilmemeli: yukariya sansin
        with mock.patch.object(node, "_chat_cfg", return_value=self._cfg()), \
                mock.patch.object(node, "openai_generate", side_effect=self._http_err(401)), \
                mock.patch.object(node, "ollama_generate") as mo:
            with self.assertRaises(urllib.error.HTTPError):
                node.llm_generate("test")
        mo.assert_not_called()

    def test_unreachable_falls_back(self):
        with mock.patch.object(node, "_chat_cfg", return_value=self._cfg()), \
                mock.patch.object(node, "openai_generate",
                                  side_effect=urllib.error.URLError("baglanti yok")), \
                mock.patch.object(node, "ollama_generate", return_value="YEREL"), \
                mock.patch.object(node, "log_line"):
            self.assertEqual(node.llm_generate("test"), "YEREL")

    def test_ollama_backend_untouched(self):
        with mock.patch.object(node, "_chat_cfg", return_value=self._cfg(backend="ollama")), \
                mock.patch.object(node, "ollama_generate", return_value="YEREL") as mo:
            self.assertEqual(node.llm_generate("test"), "YEREL")
        self.assertEqual(mo.call_args.kwargs.get("model"), "bulut-modeli")  # cfg modeli kullanilir

    def test_stream_429_before_first_chunk_falls_back(self):
        with mock.patch.object(node, "_chat_cfg", return_value=self._cfg()), \
                mock.patch.object(node, "openai_generate_stream", side_effect=self._http_err(429)), \
                mock.patch.object(node, "ollama_generate_stream",
                                  return_value=iter(["YEREL", "!"])) as ms, \
                mock.patch.object(node, "log_line"):
            out = list(node.llm_generate_stream("test"))
        self.assertEqual(out, ["YEREL", "!"])
        ms.assert_called_once()

    def test_stream_mid_failure_does_not_double(self):
        # akis basladiktan sonra hata: yedege DUNME (kullanici ayni seyi iki kez gormesin)
        def boom(*a, **k):
            yield "parca"
            raise self._http_err(429)
        with mock.patch.object(node, "_chat_cfg", return_value=self._cfg()), \
                mock.patch.object(node, "openai_generate_stream", side_effect=boom), \
                mock.patch.object(node, "ollama_generate_stream") as ms:
            with self.assertRaises(urllib.error.HTTPError):
                list(node.llm_generate_stream("test"))
        ms.assert_not_called()

    def test_429_sets_degraded_flag(self):
        # bulut dukunca degraded mod bayragi kalkar: cekirdek ritmi yavaslar (isi koruma)
        node.NODE_STATE["cloud_down_until"] = 0
        self.addCleanup(lambda: node.NODE_STATE.__setitem__("cloud_down_until", 0))
        with mock.patch.object(node, "_chat_cfg", return_value=self._cfg()), \
                mock.patch.object(node, "openai_generate", side_effect=self._http_err(429)), \
                mock.patch.object(node, "ollama_generate", return_value="YEREL"), \
                mock.patch.object(node, "log_line"):
            node.llm_generate("test")
        self.assertGreater(node.NODE_STATE["cloud_down_until"], time.time())

    def test_cloud_success_clears_degraded_flag(self):
        node.NODE_STATE["cloud_down_until"] = time.time() + 999
        self.addCleanup(lambda: node.NODE_STATE.__setitem__("cloud_down_until", 0))
        with mock.patch.object(node, "_chat_cfg", return_value=self._cfg()), \
                mock.patch.object(node, "openai_generate", return_value="BULUT"):
            self.assertEqual(node.llm_generate("test"), "BULUT")
        self.assertEqual(node.NODE_STATE["cloud_down_until"], 0)


class TestAdbGate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        p = mock.patch.object(node, "MEMORY_PATH", Path(self._tmp.name) / "memory.jsonl")
        p.start()
        self.addCleanup(p.stop)
        pe = mock.patch.object(node, "embed_text", return_value=None)
        pe.start()
        self.addCleanup(pe.stop)

    def test_reboot_allowed_wipe_blocked(self):
        with mock.patch.object(node, "_adb_run", return_value=(0, "rebooting")) as mr, \
                mock.patch.object(node, "_adb_audit", lambda *a, **k: None):
            out = node._agent_adb("reboot", ["dev1"])
            self.assertEqual(out, "rebooting")
            mr.assert_called_once()
            out2 = node._agent_adb("wipe data", ["dev1"])
            self.assertEqual(out2, "")
            mr.assert_called_once()  # ikinci cagri yapilmadi


class TestCuriosityTools(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        for target, val in (("MEMORY_PATH", Path(self._tmp.name) / "memory.jsonl"),):
            p = mock.patch.object(node, target, val)
            p.start()
            self.addCleanup(p.stop)
        pe = mock.patch.object(node, "embed_text", return_value=None)
        pe.start()
        self.addCleanup(pe.stop)
        self._old_events = node.NODE_STATE.get("events")
        node.NODE_STATE["events"] = [{"severity": "high", "title": "yeni dinleyici portu acildi"}]
        self.addCleanup(lambda: node.NODE_STATE.__setitem__("events", self._old_events))

    def _run_once(self, payload):
        with mock.patch.object(node, "_adb_devices", return_value=([], "")), \
                mock.patch.object(node, "_adb_clone_once", return_value=(False, "")), \
                mock.patch.object(node, "_adb_exchange_once", return_value=(False, "")), \
                mock.patch.object(node, "llm_generate", return_value=json.dumps(payload)):
            node._curiosity_once()

    def test_agent_researches_and_runs_cmd(self):
        payload = {"finding": "yeni port arastirilmali", "important": False, "adb_cmd": None,
                   "web_search": "acik port tespiti",
                   "web_url": "https://example.com/portlar",
                   "host_cmd": "netstat -ano | Select-String 49705"}
        with mock.patch.object(node, "_web_search", return_value=[
                {"title": "Port rehberi", "url": "https://example.com/p", "snippet": "ozet"}]) as ms, \
                mock.patch.object(node, "_web_fetch", return_value="sayfa icerigi burada") as mf, \
                mock.patch.object(node, "_host_run", return_value=(0, "TCP 0.0.0.0:49705 LISTENING")) as mh:
            self._run_once(payload)
        ms.assert_called_once()
        mf.assert_called_once()
        mh.assert_called_once()
        texts = [r["text"] for r in node.memory_recent(20)]
        joined = "\n".join(texts)
        self.assertIn("Port rehberi", joined)
        self.assertIn("sayfa icerigi burada", joined)
        self.assertIn("Host komutu calistirdim", joined)

    def test_env_off_skips_host_cmd(self):
        payload = {"finding": "bulgu", "important": False, "adb_cmd": None, "host_cmd": "echo x"}
        with mock.patch.dict("os.environ", {"THEMACHINE_AGENT_CMDS": "0"}), \
                mock.patch.object(node, "_host_run") as mh:
            self._run_once(payload)
        mh.assert_not_called()


if __name__ == "__main__":
    unittest.main()
