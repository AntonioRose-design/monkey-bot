import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import smoke_test_host


class HostSmokeTestTests(unittest.TestCase):
    def test_missing_qemu_returns_actionable_failure_without_crashing(self):
        with patch.object(smoke_test_host.bootstrap, "locate_qemu", return_value=None):
            result = smoke_test_host.run_smoke_test()
        self.assertFalse(result["ok"])
        self.assertEqual(result["checks"][0]["name"], "qemu")
        self.assertIn("Install it", result["checks"][0]["message"])

    def test_missing_adb_returns_actionable_failure_without_guest_side_effects(self):
        with tempfile.TemporaryDirectory() as folder:
            qemu = Path(folder) / "qemu"
            qemu.write_text("binary", encoding="utf-8")
            with patch.object(smoke_test_host.bootstrap, "locate_qemu", return_value=str(qemu)), \
                 patch.object(smoke_test_host, "_run_hidden", return_value=type("R", (), {
                     "returncode": 0, "stdout": "QEMU emulator version", "stderr": ""
                 })()), \
                 patch.object(smoke_test_host, "_qemu_acceleration_probe", return_value={
                     "ok": True, "accelerator": "tcg", "preferred_accelerator": "whpx",
                     "fallback_used": True, "warning": "WHPX unavailable; TCG used."
                 }), \
                 patch.object(smoke_test_host.runtime, "adb_binary", return_value="adb"), \
                 patch.object(smoke_test_host.shutil, "which", return_value=None):
                result = smoke_test_host.run_smoke_test()
        self.assertFalse(result["ok"])
        adb = next(item for item in result["checks"] if item["name"] == "adb")
        self.assertFalse(adb["ok"])
        self.assertIn("platform-tools", adb["message"])

    def test_tcg_fallback_is_reported_as_warning_when_hardware_acceleration_missing(self):
        class FakeHandle:
            def close(self):
                pass

        class FakeProcess:
            def __init__(self):
                self.returncode = None
            def poll(self):
                return self.returncode
            def wait(self, timeout=None):
                self.returncode = 0
                return 0

        with tempfile.TemporaryDirectory() as folder:
            qemu = Path(folder) / "qemu"
            qemu.write_text("binary", encoding="utf-8")
            process = FakeProcess()
            qmp = (FakeHandle(), FakeHandle(), lambda command: {})
            with patch.object(smoke_test_host.unattended_install, "select_accelerator", return_value="tcg"), \
                 patch.object(smoke_test_host.unattended_install, "_qmp_port", return_value=19551), \
                 patch.object(smoke_test_host.unattended_install, "popen_hidden", return_value=process), \
                 patch.object(smoke_test_host.unattended_install, "_qmp_connect", return_value=qmp):
                result = smoke_test_host._qemu_acceleration_probe(str(qemu))
        self.assertTrue(result["ok"])
        self.assertEqual(result["accelerator"], "tcg")
        self.assertIn("WHPX/KVM", result["warning"])

    def test_ant_legion_launch_uses_verified_instance_overlay_and_restores_stopped_state(self):
        rows = [
            {"id": "scratch", "name": "Host Smoke", "running": True, "boot_verified": True},
            {"id": "farm", "name": "MonkeyEmu-01", "running": False, "boot_verified": False},
        ]
        def find(instance_id):
            return {
                "id": instance_id, "name": "MonkeyEmu-01" if instance_id == "farm" else "Host Smoke",
                "running": instance_id == "scratch", "boot_verified": instance_id == "scratch",
                "adb_port": 5556 if instance_id == "farm" else 5555,
            }
        with patch.object(smoke_test_host.runtime, "list_instances", return_value=rows), \
             patch.object(smoke_test_host.runtime, "_find", side_effect=find), \
             patch.object(smoke_test_host.runtime, "_package_installed", side_effect=[False, True]), \
             patch.object(smoke_test_host.runtime, "start", return_value={"boot_verified": True, "pid": 42}) as start, \
             patch.object(smoke_test_host.runtime, "launch_ant_legion", return_value={"verified": True, "launched": True}) as launch, \
             patch.object(smoke_test_host.runtime, "stop") as stop:
            result = smoke_test_host._verify_ant_legion_launch("scratch")
        self.assertTrue(result["verified"])
        self.assertEqual(result["instance_id"], "farm")
        self.assertTrue(result["used_existing_instance"])
        start.assert_called_once_with("farm", boot_timeout=240, launch_game=False)
        launch.assert_called_once_with("farm", timeout=90)
        stop.assert_called_once_with("farm")

    def test_heartbeat_check_reports_both_agent_services(self):
        with patch.object(smoke_test_host, "_host_system", return_value="Linux"), \
             patch.object(smoke_test_host, "_run_hidden", side_effect=[
                 type("R", (), {"returncode": 0, "stdout": "active", "stderr": ""})(),
                 type("R", (), {"returncode": 3, "stdout": "inactive", "stderr": ""})(),
             ]):
            result = smoke_test_host._heartbeat_service_checks()
        self.assertEqual([item["name"] for item in result], ["host_heartbeat", "runtime_heartbeat"])
        self.assertTrue(result[0]["ok"])
        self.assertFalse(result[1]["ok"])
        self.assertIn("Auto-Setup", result[1]["message"])


if __name__ == "__main__":
    unittest.main()
