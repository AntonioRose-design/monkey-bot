import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.self_healing_repair import _resolve_adb, read_self_heal_audit, repair_adb_target


class SelfHealingAdbTests(unittest.TestCase):
    def test_already_online_target_does_not_run_repair_commands(self):
        calls = []
        def runner(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="device\n", stderr="")
        with tempfile.TemporaryDirectory() as folder:
            result = repair_adb_target(
                "127.0.0.1:5555", adb_binary="adb", audit_file=Path(folder) / "audit.json",
                runner=runner,
            )
            self.assertTrue(result["success"])
            self.assertEqual(result["action"], "none")
            self.assertEqual(len(calls), 1)
            self.assertEqual(read_self_heal_audit(audit_file=Path(folder) / "audit.json")[0]["serial"], "127.0.0.1:5555")

    def test_offline_loopback_guest_uses_targeted_reconnect_and_verifies_state(self):
        states = iter([
            subprocess.CompletedProcess([], 1, stdout="", stderr="error: device offline"),
            subprocess.CompletedProcess([], 0, stdout="connected to 127.0.0.1:5555", stderr=""),
            subprocess.CompletedProcess([], 0, stdout="", stderr=""),
            subprocess.CompletedProcess([], 0, stdout="device\n", stderr=""),
        ])
        calls = []
        def runner(args, **kwargs):
            calls.append(args)
            return next(states)
        with tempfile.TemporaryDirectory() as folder:
            result = repair_adb_target(
                "127.0.0.1:5555", adb_binary="adb", audit_file=Path(folder) / "audit.json",
                runner=runner,
            )
        self.assertTrue(result["success"])
        self.assertEqual(result["action"], "reconnect_loopback")
        self.assertIn(Path(calls[1][0]).name.lower(), {"adb", "adb.exe"})
        self.assertEqual(calls[1][1:], ["connect", "127.0.0.1:5555"])
        self.assertTrue(all(isinstance(call, list) for call in calls))

    def test_unauthorized_device_requires_manual_confirmation(self):
        calls = []
        def runner(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="error: device unauthorized")
        with tempfile.TemporaryDirectory() as folder:
            result = repair_adb_target(
                "USBABC123", adb_binary="adb", audit_file=Path(folder) / "audit.json",
                runner=runner,
            )
        self.assertFalse(result["success"])
        self.assertEqual(result["action"], "manual_authorization_required")
        self.assertEqual(len(calls), 1)

    def test_offline_non_loopback_target_does_not_trigger_global_reconnect(self):
        calls = []
        def runner(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="error: device offline")
        with tempfile.TemporaryDirectory() as folder:
            result = repair_adb_target(
                "USBABC123", adb_binary="adb", audit_file=Path(folder) / "audit.json",
                runner=runner,
            )
        self.assertEqual(result["action"], "manual_recovery_required")
        self.assertEqual(len(calls), 1)

    def test_malformed_serial_is_rejected_before_adb_is_invoked(self):
        with self.assertRaises(ValueError):
            repair_adb_target("127.0.0.1:5555;whoami", adb_binary="adb",
                              runner=lambda *args, **kwargs: self.fail("ADB must not be invoked"))

    def test_audit_reader_validates_limit(self):
        with self.assertRaises(ValueError):
            read_self_heal_audit(0)

    def test_repair_audit_is_bounded_and_corrupt_audit_recovers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "audit.json"
            path.write_text("{corrupt", encoding="utf-8")
            for index in range(505):
                def runner(args, **kwargs):
                    return subprocess.CompletedProcess(args, 0, stdout="device", stderr="")
                repair_adb_target("127.0.0.1:5555", adb_binary="adb",
                                  audit_file=path, runner=runner)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(len(data["records"]), 500)
            latest = read_self_heal_audit(1, audit_file=path)[0]
            self.assertTrue(latest["success"])


    def test_resolve_adb_prefers_canonical_over_path_and_override(self):
        # Audit: the 60s self-heal probe must never use a PATH or
        # override adb that differs from the canonical binary.
        with patch("app.emulator_scanner.find_monkeybot_adb",
                   return_value=r"C:\LDPlayer\LDPlayer9\adb.exe"), \
             patch("app.self_healing_repair.shutil.which",
                   return_value=r"C:\platform-tools\adb.exe"):
            self.assertEqual(
                _resolve_adb(r"C:\platform-tools\adb.exe"),
                r"C:\LDPlayer\LDPlayer9\adb.exe",
            )


if __name__ == "__main__":
    unittest.main()
