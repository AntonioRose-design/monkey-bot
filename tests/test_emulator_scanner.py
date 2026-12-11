import unittest

from unittest.mock import patch, Mock
from pathlib import Path
from app.emulator_scanner import parse_adb_devices, parse_ldconsole_list2, select_ant_legion_package, open_ant_legion_for_instance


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


    def test_ant_legion_package_prefers_global_and_detects_single_regional_variant(self):
        self.assertEqual(select_ant_legion_package(
            "package:com.other.app\\npackage:com.global.antgame\\n"), "com.global.antgame")
        self.assertEqual(select_ant_legion_package(
            "package:com.vendor.antlegion\\n"), "com.vendor.antlegion")

    def test_open_ant_legion_waits_for_boot_then_five_second_stabilization(self):
        responses = [
            Mock(returncode=0,stdout="connected",stderr=""),
            Mock(returncode=0,stdout="device",stderr=""),
            Mock(returncode=0,stdout="1",stderr=""),
            Mock(returncode=0,stdout="package:com.global.antgame\\n",stderr=""),
            Mock(returncode=0,stdout="Events injected: 1",stderr=""),
        ]
        with patch("app.emulator_scanner._find_adb_for_console",return_value=Path("C:/LDPlayer/adb.exe")), \
             patch("app.emulator_scanner.subprocess.run",side_effect=responses) as run, \
             patch("app.emulator_scanner.time.sleep") as sleep:
            result=open_ant_legion_for_instance("C:/LDPlayer/ldconsole.exe",0,5555)
        self.assertEqual(result["package_name"],"com.global.antgame")
        self.assertEqual(result["serial"],"127.0.0.1:5555")
        self.assertTrue(any(call.args[0] == 5 for call in sleep.call_args_list))
        command=run.call_args_list[-1].args[0]
        self.assertEqual(command[-7:],["shell","monkey","-p","com.global.antgame","-c","android.intent.category.LAUNCHER","1"])

    def test_ant_legion_package_selection_rejects_ambiguous_variant_installations(self):
        with self.assertRaisesRegex(RuntimeError,"Multiple Ant Legion-like"):
            select_ant_legion_package("package:com.one.antgame\\npackage:com.two.antlegion\\n")

if __name__ == "__main__":
    unittest.main()
