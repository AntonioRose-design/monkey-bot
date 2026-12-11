import subprocess
import unittest
from unittest.mock import patch

from app.emulator_scanner import (
    launch_ant_legion, parse_adb_devices, parse_ldconsole_list2,
    select_ant_legion_package,
)


class EmulatorScannerParserTests(unittest.TestCase):
    def test_ldplayer_list2_captures_index_name_and_lifecycle(self):
        rows = parse_ldconsole_list2(
            "0,Main Nest,123,456,1,7000,8000,1080,1920,240\n"
            "1,Farm Nest,124,457,0,0,0,1080,1920,240\n"
            "invalid,broken,row",
            r"C:\\Program Files\\LDPlayer\\LDPlayer9\\ldconsole.exe",
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["name"], "Main Nest")
        self.assertEqual(rows[0]["emulator_index"], 0)
        self.assertEqual(rows[0]["emulator_state"], "running")
        self.assertEqual(rows[1]["emulator_state"], "stopped")
        self.assertEqual(rows[1]["status"], "offline")

    def test_adb_devices_parses_tcp_ports_and_ignores_headers(self):
        rows = parse_adb_devices(
            "List of devices attached\n"
            "127.0.0.1:5555 device product:foo model:LDPlayer_9\n"
            "emulator-5556 device product:bar model:Android_Emulator\n"
            "127.0.0.1:5557 offline\n",
            r"C:\\Android\\platform-tools\\adb.exe",
        )
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["adb_port"], 5555)
        self.assertEqual(rows[0]["name"], "LDPlayer 9")
        self.assertEqual(rows[0]["emulator_state"], "running")
        self.assertEqual(rows[1]["adb_port"], 5557)
        self.assertEqual(rows[2]["emulator_state"], "stopped")
        self.assertEqual(rows[2]["adb_port"], 5557)

    def test_adb_engine_is_inferred_from_install_path(self):
        rows = parse_adb_devices(
            "List of devices attached\n127.0.0.1:5555 device",
            r"C:\\Program Files\\BlueStacks_nxt\\HD-Adb.exe",
        )
        self.assertEqual(rows[0]["provider"], "BlueStacks")
        self.assertEqual(rows[0]["emulator_engine"], "BlueStacks")



    def test_ant_legion_package_selection_prefers_official_then_regional_variant(self):
        self.assertEqual(
            select_ant_legion_package("package:com.example.other\\npackage:com.global.antgame"),
            "com.global.antgame",
        )
        self.assertEqual(
            select_ant_legion_package("package:com.example.antlegion.vn"),
            "com.example.antlegion.vn",
        )

    def test_ant_legion_package_selection_fails_closed_when_ambiguous_or_missing(self):
        with self.assertRaises(FileNotFoundError):
            select_ant_legion_package("package:com.example.calendar")
        with self.assertRaises(RuntimeError):
            select_ant_legion_package("package:com.example.ant.alpha\\npackage:com.example.ant.beta")

    def test_ant_legion_launch_waits_for_boot_then_stabilizes_five_seconds(self):
        adb_responses = [
            "connected to 127.0.0.1:5555",
            "device",
            "1",
            "package:com.global.antgame",
        ]
        def fake_run(argv, timeout=12):
            return adb_responses.pop(0)
        completed = subprocess.CompletedProcess(
            args=["adb"], returncode=0, stdout="Events injected: 1", stderr=""
        )
        with patch("app.emulator_scanner._run", side_effect=fake_run), \\
             patch("app.emulator_scanner.time.sleep") as sleep, \\
             patch("app.emulator_scanner.subprocess.run", return_value=completed) as run:
            result = launch_ant_legion(r"C:\\LDPlayer\\adb.exe", 5555)
        self.assertEqual(result["package"], "com.global.antgame")
        sleep.assert_called_once_with(5)
        self.assertEqual(run.call_args.args[0][-1], "1")
        self.assertIn("monkey", run.call_args.args[0])

if __name__ == "__main__":
    unittest.main()
