"""machine_app kabuk yardimcilari testleri - webview/pencere gerekmez."""
import contextlib
import io
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import machine_app


class _H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = b"THE MACHINE ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _Server:
    def __enter__(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.srv.shutdown()
        self.srv.server_close()
        return False


class TestPortOpen(unittest.TestCase):

    def test_open_then_closed(self):
        with _Server() as s:
            self.assertTrue(machine_app.port_open(s.port))
        # dinleyici kapandi: artik baglanti reddedilmeli
        self.assertFalse(machine_app.port_open(s.port))


class TestHttpProbe(unittest.TestCase):

    def test_needle_matching(self):
        with _Server() as s:
            url = f"http://127.0.0.1:{s.port}/"
            self.assertTrue(machine_app.http_probe(url, b"THE MACHINE"))
            self.assertFalse(machine_app.http_probe(url, b"baska-metin"))

    def test_closed_port_false(self):
        with _Server() as s:
            pass
        self.assertFalse(machine_app.http_probe(f"http://127.0.0.1:{s.port}/", b"x"))


class TestShellHelpers(unittest.TestCase):

    def test_frontend_dir_exists(self):
        d = machine_app.frontend_dir()
        self.assertEqual(d, machine_app.HERE / "frontend")
        self.assertTrue(d.exists())

    def test_fatal_raises_systemexit(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as cm:
                machine_app.fatal("test hatasi")
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("test hatasi", err.getvalue())


if __name__ == "__main__":
    unittest.main()
