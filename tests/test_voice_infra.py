"""Voice altyapisi testleri — sadece stdlib, indirme yok, gercek eylem yok.

Calistir:  python -m unittest discover -s tests -v
"""
import importlib.util
import io
import json
import math
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_core import (AuditWriter, CommandBook, SelfNoiseRegistry, gate_intent,
                        normalize_tr)
import machine_hands as hands
import machine_voice as voice

_TMP = None
_ORIG_AUDITS = {}


def setUpModule():
    # Gercek data/voice_audit.jsonl dosyasina yazmayalim.
    global _TMP, _ORIG_AUDITS
    _TMP = tempfile.TemporaryDirectory()
    _ORIG_AUDITS = {"voice": voice.AUDIT, "hands": hands.AUDIT}
    voice.AUDIT = AuditWriter(Path(_TMP.name) / "voice.jsonl")
    hands.AUDIT = AuditWriter(Path(_TMP.name) / "hands.jsonl")


def tearDownModule():
    voice.AUDIT = _ORIG_AUDITS["voice"]
    hands.AUDIT = _ORIG_AUDITS["hands"]
    _TMP.cleanup()


class TestNormalize(unittest.TestCase):
    def test_turkish(self):
        self.assertEqual(normalize_tr("KAPAT!  Şunu"), "kapat sunu")
        self.assertEqual(normalize_tr("Ekranı Kilitle"), "ekrani kilitle")

    def test_lowercase_special_chars_fold(self):
        # "ç/ğ/ö/ş/ü" kucuk harfleri de ASCII'ye katlanmali; yoksa "aç" -> "a"
        # olur ve onay sozu "onayla" "{arg} aç" kalibina eslesir.
        self.assertEqual(normalize_tr("sesi aç"), "sesi ac")
        self.assertEqual(normalize_tr("{arg} aç"), "arg ac")
        self.assertEqual(normalize_tr("çğöşü"), "cgosu")

    def test_circumflex_does_not_split_word(self):
        self.assertEqual(normalize_tr("kâğıt"), "kagit")

    def test_empty(self):
        self.assertEqual(normalize_tr(None), "")
        self.assertEqual(normalize_tr("!!!"), "")

    def test_normalize_arg(self):
        from voice_core import normalize_arg
        self.assertEqual(normalize_arg("cmd penceresi"), "cmd")
        self.assertEqual(normalize_arg("not defteri uygulamasini"), "not defteri")
        self.assertEqual(normalize_arg("chrome"), "chrome")
        self.assertEqual(normalize_arg(None), "")


class TestCommandBook(unittest.TestCase):
    def setUp(self):
        self.book = CommandBook()

    def test_exact(self):
        m = self.book.match("sesi kapat")
        self.assertIsNotNone(m)
        self.assertEqual(m["cmd"]["id"], "mute")

    def test_arg_capture(self):
        m = self.book.match("chrome penceresine odaklan")
        self.assertIsNotNone(m)
        self.assertEqual(m["arg"], "chrome")

    def test_no_match(self):
        self.assertIsNone(self.book.match("alakasiz bir cumle xyz"))

    def test_confirm_words_are_not_commands(self):
        for w in ("evet", "onayla", "eminim"):
            self.assertIsNone(self.book.match(w), w)

    def test_placeholder_without_arg_does_not_match(self):
        # Arg yakalanamayan parametreli kalip intent uretmemeli.
        self.assertIsNone(self.book.match("penceresine odaklan"))
        m = self.book.match("kapat")
        self.assertTrue(m is None or m["cmd"]["id"] != "close-app")

    def test_close_app_arg(self):
        m = self.book.match("notepad kapat")
        self.assertEqual((m["cmd"]["id"], m["arg"]), ("close-app", "notepad"))

    def test_exact_literal_beats_arg_pattern(self):
        # "{arg} aç" deseni "sesi aç"i da yakalayabilir; birebir kalip kazanmali.
        self.assertEqual(self.book.match("sesi aç")["cmd"]["id"], "unmute")
        self.assertEqual(self.book.match("bilgisayari kapat")["cmd"]["id"], "shutdown")


class TestGate(unittest.TestCase):
    def setUp(self):
        self.book = CommandBook()

    def test_low_stt_blocked(self):
        m = self.book.match("sesi kapat")
        intent, reason = gate_intent(m, "sesi kapat", 0.3, min_stt=0.55)
        self.assertIsNone(intent)
        self.assertIn("low_stt", reason)

    def test_no_match(self):
        intent, reason = gate_intent(None, "xyz", 0.99)
        self.assertIsNone(intent)
        self.assertEqual(reason, "no_match")

    def test_ok_and_params_merged(self):
        m = self.book.match("sesi kapat")
        intent, _ = gate_intent(m, "sesi kapat", 0.9)
        self.assertIsNotNone(intent)
        self.assertEqual(intent.action["params"].get("key"), "mute")


class TestSTTConfidence(unittest.TestCase):
    def _seg(self, lp):
        return mock.Mock(avg_logprob=lp)

    def test_no_segments(self):
        self.assertEqual(voice.stt_confidence([]), 0.0)

    def test_typical_logprob_passes_default_gate(self):
        # avg_logprob <= 0; eski formul 0.5'i gecemedigi icin gercek STT
        # ciktisi hep "low_stt" sayiliyordu.
        conf = voice.stt_confidence([self._seg(-0.3)])
        self.assertAlmostEqual(conf, math.exp(-0.3), places=6)
        self.assertGreaterEqual(conf, voice.CONFIG.get("min_stt_confidence", 0.55))

    def test_very_low_logprob_fails_gate(self):
        self.assertLess(voice.stt_confidence([self._seg(-3.0)]), 0.55)

    def test_clamped(self):
        self.assertEqual(voice.stt_confidence([self._seg(5.0)]), 1.0)
        conf = voice.stt_confidence([self._seg(-50.0)])
        self.assertGreaterEqual(conf, 0.0)
        self.assertLess(conf, 0.55)  # pratikte 0'a cok yakin, kapidan gecmez


class TestVadSegmenter(unittest.TestCase):
    BLOCK = 512  # 32 ms @ 16 kHz

    def test_continuous_speech_flushes_at_max_speech(self):
        # Kesintisiz konusmada sessizlik hic gelmez; azami sure yine de zorlanmali.
        seg = voice.VadSegmenter(16000, min_speech=0.1, max_silence=0.8,
                                 max_speech=0.5)
        out = None
        for _ in range(30):
            out = seg.feed([0.1] * self.BLOCK, True)
            if out:
                break
        self.assertIsNotNone(out)
        self.assertEqual(len(out), 16)  # 16 * 32 ms = 512 ms >= 500 ms
        self.assertFalse(seg.speaking)
        self.assertEqual(seg.buf, [])

    def test_silence_flushes_segment(self):
        seg = voice.VadSegmenter(16000, min_speech=0.01, max_silence=0.1,
                                 max_speech=8.0)
        self.assertIsNone(seg.feed([0.1] * self.BLOCK, True))
        out = None
        for _ in range(10):
            out = seg.feed([0.0] * self.BLOCK, False)
            if out:
                break
        self.assertIsNotNone(out)
        self.assertEqual(len(out), 5)  # 1 konusma + 4 sessizlik blogu

    def test_short_blip_discarded(self):
        seg = voice.VadSegmenter(16000, min_speech=0.35, max_silence=0.1,
                                 max_speech=8.0)
        self.assertIsNone(seg.feed([0.1] * self.BLOCK, True))
        out = None
        for _ in range(10):
            out = seg.feed([0.0] * self.BLOCK, False)
            if out:
                break
        self.assertIsNone(out)
        self.assertFalse(seg.speaking)

    def test_idle_silence_keeps_buffer_empty(self):
        seg = voice.VadSegmenter(16000)
        for _ in range(3):
            self.assertIsNone(seg.feed([0.0] * self.BLOCK, False))
        self.assertEqual(seg.buf, [])

    def test_reset_clears_speaking_state(self):
        # Yanki sonrasi: konusma ortasindayken sifirlaninca temiz baslar.
        seg = voice.VadSegmenter(16000)
        seg.feed([0.1] * self.BLOCK, True)
        self.assertTrue(seg.speaking)
        self.assertTrue(seg.buf)
        seg.reset()
        self.assertFalse(seg.speaking)
        self.assertEqual(seg.buf, [])
        self.assertEqual(seg.speech_s, 0.0)
        self.assertIsNone(seg.feed([0.0] * self.BLOCK, False))


class TestVoiceErrorPaths(unittest.TestCase):
    class BoomSTT(voice.FasterWhisperSTT):
        def __init__(self):
            pass

        def _load(self):
            raise RuntimeError("cuda yok")

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "numpy yok")
    def test_wav_load_error_is_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "a.wav"
            wav.write_bytes(b"RIFF")
            pipe = voice.VoicePipeline(config=voice.CONFIG)
            out = io.StringIO()
            with mock.patch.object(voice, "make_stt", return_value=self.BoomSTT()), \
                    redirect_stdout(out):
                voice.live_loop(pipe, wav_path=str(wav))  # patlamamali
            self.assertIn("basarisiz", out.getvalue())

    @unittest.skipUnless(importlib.util.find_spec("numpy")
                         and importlib.util.find_spec("sounddevice"),
                         "numpy/sounddevice yok")
    def test_live_stt_load_error_returns_before_mic(self):
        # Model yuklenemezse mikrofon ACILMADAN net mesajla cikilmali.
        pipe = voice.VoicePipeline(config=voice.CONFIG)
        out = io.StringIO()
        with mock.patch.object(voice, "make_stt", return_value=self.BoomSTT()), \
                redirect_stdout(out):
            voice.live_loop(pipe, ptt=True)
        self.assertIn("yuklenemedi", out.getvalue())

    def test_demo_loop_ctrl_c_exits_cleanly(self):
        pipe = voice.VoicePipeline(config=voice.CONFIG)
        with mock.patch("builtins.input", side_effect=KeyboardInterrupt), \
                redirect_stdout(io.StringIO()):
            voice.demo_loop(pipe)  # KeyboardInterrupt disari sizmamali


class _RecordingHandler(BaseHTTPRequestHandler):
    """hands API yerine gecen kayit tutan kucuk sunucu."""

    records = []
    response = {"ok": True, "result": "done"}

    def log_message(self, *a):
        pass

    def do_POST(self):
        ln = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(ln).decode()
        try:
            body = json.loads(raw or "{}")
        except Exception:
            body = raw
        type(self).records.append({"path": self.path, "body": body,
                                   "token": self.headers.get("X-Machine-Token")})
        out = json.dumps(type(self).response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(out)


class _LocalServer:
    def __init__(self, handler):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(2)


class TestConfirmForwarding(unittest.TestCase):
    """Onay sozu voice katmanindan hands'e gercekten gidiyor mu?"""

    def setUp(self):
        _RecordingHandler.records = []
        _RecordingHandler.response = {"ok": True, "result": "done"}
        self.srv = _LocalServer(_RecordingHandler).start()
        self.addCleanup(self.srv.close)
        self.pipe = voice.VoicePipeline(config={
            **voice.CONFIG,
            "hands_api": f"http://127.0.0.1:{self.srv.port}",
            "hands_token": "test-token",
            "confirm_phrases": ["evet", "onayla", "eminim"],
        })

    def test_confirm_word_is_forwarded(self):
        res = self.pipe.confirm_pending("Evet.")
        self.assertEqual(res, {"ok": True, "result": "done"})
        self.assertEqual(len(_RecordingHandler.records), 1)
        rec = _RecordingHandler.records[0]
        self.assertEqual(rec["path"], "/intent")
        self.assertEqual(rec["body"], {"transcript": "Evet."})
        self.assertEqual(rec["token"], "test-token")

    def test_non_confirm_goes_nowhere(self):
        self.assertIsNone(self.pipe.confirm_pending("sesi kapat"))
        self.assertEqual(_RecordingHandler.records, [])

    def test_confirm_word_is_not_an_intent(self):
        self.assertIsNone(self.pipe.process_text("onayla"))


class TestHandsDryRun(unittest.TestCase):
    def setUp(self):
        hands.BACKEND = hands.DryRunBackend()
        hands.PENDING_CONFIRM["intent"] = None

    def _media_intent(self, destructive=False):
        return {"command_id": "mute", "transcript": "sesi kapat",
                "action": {"type": "media", "destructive": destructive,
                           "params": {"key": "mute"}}}

    def test_simple_intent(self):
        r = hands.execute_intent(self._media_intent())
        self.assertTrue(r["ok"])
        self.assertTrue(r["verified"])

    def test_empty_intent_fails(self):
        r = hands.execute_intent({"action": {}})
        self.assertFalse(r["ok"])
        self.assertIn("eylem tipi", r["detail"])

    def test_none_intent_does_not_crash(self):
        r = hands.execute_intent(None)
        self.assertFalse(r["ok"])

    def test_destructive_needs_confirm(self):
        it = {"command_id": "shutdown", "transcript": "bilgisayari kapat",
              "action": {"type": "shutdown", "destructive": True, "params": {}}}
        r = hands.execute_intent(it)
        self.assertEqual(r["result"], "needs_confirm")
        r2 = hands.execute_intent(it, confirmed_phrase="evet")
        # Onaylansa bile shutdown hands katmanindan bilerek engellenir.
        self.assertEqual(r2["result"], "failed")
        self.assertIn("engellendi", r2["detail"])

    def test_confirm_phrase_with_punctuation(self):
        it = self._media_intent(destructive=True)
        self.assertEqual(hands.execute_intent(it)["result"], "needs_confirm")
        r2 = hands.execute_intent(it, confirmed_phrase="Evet.")
        self.assertTrue(r2["ok"])

    def test_pending_confirmation_flow(self):
        it = self._media_intent(destructive=True)
        r = hands.execute_intent(it)
        self.assertEqual(r["result"], "needs_confirm")
        r2 = hands.take_pending_confirmation("evet")
        self.assertTrue(r2["ok"])
        # Ikinci onay: bekleyen yok.
        self.assertIsNone(hands.take_pending_confirmation("evet"))

    def test_pending_confirmation_expires(self):
        it = self._media_intent(destructive=True)
        hands.execute_intent(it)
        hands.PENDING_CONFIRM["expires"] = 0.0
        r = hands.take_pending_confirmation("evet")
        self.assertEqual(r["result"], "confirm_expired")
        self.assertIsNone(hands.PENDING_CONFIRM["intent"])

    def test_close_app_destructive_then_dry_run(self):
        # close_app destructive: once onay ister, onaylaninca backend'e gider.
        hands.PENDING_CONFIRM["intent"] = None
        it = {"command_id": "close-app", "transcript": "notepad kapat",
              "action": {"type": "close_app", "destructive": True, "params": {"arg": "notepad"}}}
        r = hands.execute_intent(it)
        self.assertEqual(r["result"], "needs_confirm")
        r2 = hands.execute_intent(it, confirmed_phrase="evet")
        self.assertTrue(r2["ok"])  # dry-run backend
        self.assertTrue(r2["verified"])


@unittest.skipUnless(importlib.util.find_spec("pywinauto"), "pywinauto yok")
class TestUIAFocusLogic(unittest.TestCase):
    """Gercek pencereye odaklanmadan _focus mantigini dogrular."""

    class FakeWin:
        def __init__(self, active):
            self.active = active

        def window_text(self):
            return "Fake Pencere"

        def set_focus(self):
            pass

        def is_active(self):
            return self.active

        def process_id(self):
            return 42

    class FakeDesktop:
        def __init__(self, wins):
            self.wins = wins

        def windows(self):
            return self.wins

    def _backend(self, wins):
        b = hands.UIABackend.__new__(hands.UIABackend)
        b._desktop = lambda: self.FakeDesktop(wins)
        return b

    def test_verification_uses_is_active(self):
        r = self._backend([self.FakeWin(True)])._focus("fake")
        self.assertTrue(r["ok"])
        self.assertTrue(r["verified"])
        self.assertEqual(r["pid"], 42)

    def test_inactive_window_is_not_verified(self):
        r = self._backend([self.FakeWin(False)])._focus("fake")
        self.assertFalse(r["ok"])
        self.assertFalse(r["verified"])

    def test_missing_window(self):
        r = hands.UIABackend()._focus("the-machine-test-pencere-yok-123")
        self.assertFalse(r["ok"])


class TestHandsServer(unittest.TestCase):
    def setUp(self):
        hands.STOP_EVENT.clear()
        hands.PENDING_CONFIRM["intent"] = None
        hands.BACKEND = hands.DryRunBackend()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), hands.HandsHandler)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=hands.run_server, args=(self.srv,),
                                       daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        hands.STOP_EVENT.set()
        self.thread.join(5)
        hands.STOP_EVENT.clear()

    def _post(self, path, obj, token=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Machine-Token"] = token
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(obj).encode(), headers=headers, method="POST")
        for attempt in (1, 2):
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
            except ConnectionError:
                # Windows yerel yigininda nadiren gorulen baglanti kopmasi
                # (10053); sunucu tarafi durum degismedigi icin tek tekrar.
                if attempt == 2:
                    raise

    def _token(self):
        return hands.CONFIG.get("hands_token", "")

    def test_stop_post_really_stops_server(self):
        code, _ = self._post("/stop", {}, token=self._token())
        self.assertEqual(code, 200)
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())
        self.assertTrue(hands.STOP_EVENT.is_set())

    def test_unauthorized(self):
        code, body = self._post("/intent", {}, token="yanlis-token")
        self.assertEqual(code, 401)
        self.assertIn("error", body)

    def test_bad_body_is_400(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/intent", data=b"[1,2]",
            headers={"Content-Type": "application/json",
                     "X-Machine-Token": self._token()}, method="POST")
        try:
            urllib.request.urlopen(req, timeout=5)
            self.fail("400 bekleniyordu")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 400)

    def test_empty_intent_over_http(self):
        code, body = self._post("/intent", {"intent": {}}, token=self._token())
        self.assertEqual(code, 200)
        self.assertFalse(body["ok"])

    def test_confirm_phrase_over_http(self):
        it = {"command_id": "m", "transcript": "sesi kapat",
              "action": {"type": "media", "destructive": True,
                         "params": {"key": "mute"}}}
        _, r1 = self._post("/intent", {"intent": it}, token=self._token())
        self.assertEqual(r1["result"], "needs_confirm")
        _, r2 = self._post("/intent", {"transcript": "Evet."}, token=self._token())
        self.assertTrue(r2["ok"])


class TestSelfNoise(unittest.TestCase):
    def test_registry(self):
        with tempfile.TemporaryDirectory() as d:
            reg = SelfNoiseRegistry(Path(d) / "pids.json")
            reg.register(4242)
            self.assertTrue(reg.is_mine(4242))
            self.assertFalse(reg.is_mine(9999))
            reg2 = SelfNoiseRegistry(Path(d) / "pids.json")
            self.assertTrue(reg2.is_mine(4242))
            reg2.discard(4242)
            self.assertFalse(reg2.is_mine(4242))

    def test_discard_bad_pid_is_noop(self):
        with tempfile.TemporaryDirectory() as d:
            reg = SelfNoiseRegistry(Path(d) / "pids.json")
            reg.register(7)
            reg.discard(None)      # hata vermemeli
            reg.discard("abc")
            self.assertTrue(reg.is_mine(7))


if __name__ == "__main__":
    unittest.main()


