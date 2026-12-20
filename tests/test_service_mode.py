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
