import unittest
from unittest.mock import patch

from app.emulator_scanner import parse_adb_devices, parse_ldconsole_list2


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

    def test_ant_legion_package_detection_prefers_global_package(self):
        from subprocess import CompletedProcess
        from app.emulator_scanner import detect_ant_legion_package

        result = CompletedProcess(
            ["adb"], 0,
            stdout="package:com.other.antgame\npackage:com.global.antgame\n",
            stderr="",
        )
        with patch("app.emulator_scanner._run_adb", return_value=result):
            self.assertEqual(detect_ant_legion_package("adb.exe", "127.0.0.1:5555"), "com.global.antgame")

    def test_regional_ant_legion_package_is_selected_when_unambiguous(self):
        from subprocess import CompletedProcess
        from app.emulator_scanner import detect_ant_legion_package

        result = CompletedProcess(
            ["adb"], 0,
            stdout="package:com.region.antlegion\npackage:com.android.settings\n",
            stderr="",
        )
        with patch("app.emulator_scanner._run_adb", return_value=result):
            self.assertEqual(detect_ant_legion_package("adb.exe", "127.0.0.1:5555"), "com.region.antlegion")

    def test_launch_ant_legion_waits_for_adb_then_waits_five_seconds_and_runs_monkey(self):
        from subprocess import CompletedProcess
        from app.emulator_scanner import launch_ant_legion

        with patch("app.emulator_scanner.wait_for_adb_device", return_value="127.0.0.1:5555") as wait, \
             patch("app.emulator_scanner.time.sleep") as sleep, \
             patch("app.emulator_scanner.detect_ant_legion_package", return_value="com.global.antgame"), \
             patch("app.emulator_scanner._run_adb", return_value=CompletedProcess(
                 ["adb"], 0, stdout="Events injected: 1", stderr=""
             )) as run_adb:
            result = launch_ant_legion("adb.exe", 5555, ready_timeout_seconds=90, stabilization_seconds=5)

        wait.assert_called_once_with("adb.exe", 5555, timeout_seconds=90)
        sleep.assert_called_once_with(5)
        run_adb.assert_called_once_with(
            "adb.exe",
            "127.0.0.1:5555",
            ["shell", "monkey", "-p", "com.global.antgame", "-c", "android.intent.category.LAUNCHER", "1"],
            timeout=30,
        )
        self.assertTrue(result["package"] == "com.global.antgame")

    def test_stopped_ldplayer_adb_port_is_resolved_after_boot(self):
        from app.emulator_scanner import wait_for_ldplayer_adb_port

        with patch("app.emulator_scanner._run", return_value="adb tcp port: 5555") as run:
            port = wait_for_ldplayer_adb_port(
                r"C:\\LDPlayer\\LDPlayer9\\ldconsole.exe", 3,
                timeout_seconds=10,
            )
        self.assertEqual(port, 5555)
        run.assert_called_once()

    def test_adb_engine_is_inferred_from_install_path(self):
        rows = parse_adb_devices(
            "List of devices attached\n127.0.0.1:5555 device",
            r"C:\\Program Files\\BlueStacks_nxt\\HD-Adb.exe",
        )
        self.assertEqual(rows[0]["provider"], "BlueStacks")
        self.assertEqual(rows[0]["emulator_engine"], "BlueStacks")


if __name__ == "__main__":
    unittest.main()
