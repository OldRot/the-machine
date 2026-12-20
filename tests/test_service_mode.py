import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import machine_app


class TestServiceRouting(unittest.TestCase):
    def test_actions(self):
        self.assertEqual(machine_app.service_action([]), "gui")
        self.assertEqual(machine_app.service_action(["--service"]), "service")
        self.assertEqual(machine_app.service_action(["--install-service"]), "install")
        self.assertEqual(machine_app.service_action(["--uninstall-service"]), "uninstall")
        self.assertEqual(machine_app.service_action(["--install-service", "--service"]), "install")

    def test_service_identity(self):
        if machine_app.HAS_PYWIN32:
            self.assertEqual(machine_app.TheMachineSvc._svc_name_, "TheMachine")
            self.assertIn("--service", machine_app._service_binpath())

    def test_start_web_binds_when_free(self):
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        free_port = s.getsockname()[1]
        s.close()
        orig = machine_app.WEB_PORT
        machine_app.WEB_PORT = free_port
        try:
            web = machine_app.start_web()
            self.assertIsNotNone(web)
            import urllib.request
            with urllib.request.urlopen(f"http://127.0.0.1:{free_port}/", timeout=5) as r:
                self.assertEqual(r.status, 200)
        finally:
            machine_app.WEB_PORT = orig
            if web is not None:
                web.shutdown()

    def test_start_web_no_double_bind(self):
        # port zaten doluysa start_web mevcut sunucuyu kullanir (None doner), ikinci bag yapmaz
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        busy_port = s.getsockname()[1]
        orig = machine_app.WEB_PORT
        machine_app.WEB_PORT = busy_port
        try:
            self.assertIsNone(machine_app.start_web())
        finally:
            machine_app.WEB_PORT = orig
            s.close()

    def test_data_dir_env_override(self):
        """THEMACHINE_DATA_DIR, SYSTEM altinda calisan serviste dogru yolu secer."""
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ)
            env["THEMACHINE_DATA_DIR"] = d
            env["PYTHONIOENCODING"] = "utf-8"
            code = "import machine_node as n; print(n.DATA)"
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                               encoding="utf-8", env=env, cwd=str(machine_app.HERE), timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr[-500:])
            self.assertEqual(r.stdout.strip().splitlines()[-1].strip(), d)


if __name__ == "__main__":
    unittest.main()
