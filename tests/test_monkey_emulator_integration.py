import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.emulator_scanner import probe_monkey_emulator, _monkey_emulator_discovery_record
from app.main import app


class MonkeyEmulatorProbeTests(unittest.TestCase):
    def test_qemu_prerequisites_are_detected_without_claiming_verified_runtime(self):
        def which(name):
            return {
                "qemu-system-x86_64": "/usr/bin/qemu-system-x86_64",
                "qemu-img": "/usr/bin/qemu-img",
            }.get(name)
        with patch("app.emulator_scanner.WINDOWS_ONLY", False), \
             patch("app.emulator_scanner.shutil.which", side_effect=which), \
             patch.dict(os.environ, {"MONKEY_EMULATOR_HOME": "", "MONKEY_EMULATOR_ADB_PORT": ""}, clear=False):
            result = probe_monkey_emulator()
        self.assertTrue(result["installation_detected"])
        self.assertTrue(result["qemu_available"])
        self.assertTrue(result["qemu_img_available"])
        self.assertEqual(result["runtime_status"], "Experimental QEMU Runtime")
        self.assertFalse(result["runtime_verified"])
        self.assertFalse(result["instance_controls_enabled"])
        self.assertFalse(result["browser_bridge_ready"])
        self.assertEqual(result["adb_readiness"], "Unavailable")

    def test_adb_states_distinguish_detected_running_and_verified_boot(self):
        def which(name):
            return "/usr/bin/adb" if name == "adb" else (
                "/usr/bin/qemu-system-x86_64" if name == "qemu-system-x86_64" else None
            )
        with patch("app.emulator_scanner.WINDOWS_ONLY", False), \
             patch("app.emulator_scanner.shutil.which", side_effect=which), \
             patch("app.emulator_scanner._run", return_value="List of devices attached\n127.0.0.1:5555 device product:android\n"), \
             patch("app.emulator_scanner.run_hidden", side_effect=[
                 subprocess.CompletedProcess([], 0, "1", ""),
                 subprocess.CompletedProcess([], 0, "Service package: found", ""),
             ]), \
             patch.dict(os.environ, {"MONKEY_EMULATOR_ADB_PORT": "5555"}, clear=False):
            result = probe_monkey_emulator()
        self.assertEqual(result["adb_readiness"], "Android Boot Verified")
        self.assertTrue(result["android_boot_verified"])
        self.assertEqual(result["adb_port"], 5555)

    def test_discovery_record_is_explicitly_gated(self):
        status = {
            "installation_detected": True, "adb_readiness": "Detected",
            "adb_port": 5555, "adb_serial": "127.0.0.1:5555",
            "cli_path": None, "qemu_path": "/usr/bin/qemu-system-x86_64",
            "installation_path": None, "message": "Prerequisites only."
        }
        with patch("app.emulator_scanner.probe_monkey_emulator", return_value=status):
            record = _monkey_emulator_discovery_record()
        self.assertEqual(record["provider"], "MonkeyEmu")
        self.assertTrue(record["discovery_key"].startswith("monkeyemu:"))
        self.assertEqual(record["emulator_state"], "stopped")
        self.assertFalse(record["runtime_verified"])
        self.assertFalse(record["instance_controls_enabled"])

    def test_status_api_reports_read_only_probe(self):
        with tempfile.TemporaryDirectory() as folder:
            os.environ["MONKEY_BOT_DB"] = str(Path(folder) / "test.sqlite3")
            os.environ["MONKEY_BOT_API_TOKEN"] = "test-only-token"
            with TestClient(app) as client:
                with patch("app.main.probe_monkey_emulator", return_value={
                    "provider": "MonkeyEmu", "installation_detected": True,
                    "runtime_status": "Experimental QEMU Runtime",
                    "adb_readiness": "Detected", "runtime_verified": False,
                    "instance_controls_enabled": False, "browser_bridge_ready": False,
                }):
                    response = client.get("/api/monkey-emulator/status",
                        headers={"Authorization": "Bearer test-only-token"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["provider"], "MonkeyEmu")
                self.assertFalse(response.json()["instance_controls_enabled"])
            os.environ.pop("MONKEY_BOT_DB", None)
            os.environ.pop("MONKEY_BOT_API_TOKEN", None)


if __name__ == "__main__":
    unittest.main()
