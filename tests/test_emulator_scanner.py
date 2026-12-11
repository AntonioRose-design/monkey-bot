import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from app.emulator_scanner import (
    launch_ant_legion, parse_adb_devices, parse_ldconsole_list2,
    _config_instance_index, _config_instance_name, _ldplayer_installation_records,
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

    def test_config_files_reconcile_multiple_installations_with_unique_ids(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            consoles = []
            groups = {}
            for install in ("C-LDPlayer9", "D-CustomLDPlayer4"):
                root = base / install
                root.mkdir()
                console = root / "ldconsole.exe"
                console.write_text("placeholder", encoding="utf-8")
                consoles.append(console)
                config_dir = root / "vms" / "config"
                config_dir.mkdir(parents=True)
                (config_dir / "leidian0.config").write_text('vm_name="Main Nest"', encoding="utf-8")
                (config_dir / "leidian1.config").write_text('vm_name="Farm Nest"', encoding="utf-8")
                groups[str(root.resolve()).lower()] = [
                    config_dir / "leidian0.config", config_dir / "leidian1.config"
                ]

            def fake_run(argv, **kwargs):
                if "list2" in argv:
                    return "0,Main Nest,1,2,1,7000,8000,1080,1920,240"
                if "--command" in argv:
                    return "5555" if "LDPlayer9" in argv[0] else "5557"
                return ""

            with patch("app.emulator_scanner._run", side_effect=fake_run):
                rows, ports = _ldplayer_installation_records(consoles, groups)

            self.assertEqual(len(rows), 4)
            self.assertEqual(
                {row["discovery_key"] for row in rows},
                {"ldplayer9-0", "ldplayer9-1", "ldplayer4-0", "ldplayer4-1"},
            )
            self.assertEqual(len({row["discovery_key"] for row in rows}), 4)
            self.assertEqual(sum(row["name"].endswith("Farm Nest") for row in rows), 2)
            self.assertTrue(all(row["console_path"] for row in rows))
            self.assertTrue(all(row["ldconsole_path"] == row["console_path"] for row in rows))
            self.assertTrue(any(row["name"] == "[LD9] Main Nest" for row in rows))
            self.assertTrue(any(row["name"] == "[LD4] Main Nest" for row in rows))
            self.assertEqual(len(ports), 2)

    def test_ldplayer_config_filename_and_name_are_parsed(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "leidian12.config"
            config.write_text('vm_name="Alliance Farm"', encoding="utf-8")
            self.assertEqual(_config_instance_index(config), 12)
            self.assertEqual(_config_instance_name(config), "Alliance Farm")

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



    def test_ant_legion_launch_waits_for_boot_and_five_second_cooldown(self):
        with tempfile.TemporaryDirectory() as folder:
            adb = Path(folder) / "adb.exe"
            adb.write_text("test adb placeholder", encoding="utf-8")
            def fake_run(argv, **kwargs):
                if "get-state" in argv:
                    stdout = "device"
                elif "sys.boot_completed" in argv:
                    stdout = "1"
                elif "packages" in argv:
                    stdout = "package:com.global.antgame\n"
                else:
                    stdout = "Events injected: 1"
                return type("Completed", (), {"stdout": stdout, "stderr": ""})()
            clock = [0.0]
            def advance(seconds):
                clock[0] += seconds
            events = []
            with patch("app.emulator_scanner.subprocess.run", side_effect=fake_run), \
                 patch("app.emulator_scanner.time.monotonic", side_effect=lambda: clock[0]), \
                 patch("app.emulator_scanner.time.sleep", side_effect=advance) as sleep:
                result = launch_ant_legion(str(adb), 5555, log_event=lambda level, message: events.append((level, message)))
            self.assertEqual(result["serial"], "127.0.0.1:5555")
            self.assertEqual(result["package"], "com.global.antgame")
            self.assertTrue(result["launched"])
            sleep.assert_any_call(5)
            self.assertTrue(any("5-second" in message for _, message in events))
            self.assertTrue(any("package identified" in message for _, message in events))
            self.assertEqual(events[-1][0], "SUCCESS")

    def test_ant_legion_detects_regional_package_variant(self):
        with tempfile.TemporaryDirectory() as folder:
            adb = Path(folder) / "adb.exe"
            adb.write_text("test adb placeholder", encoding="utf-8")
            def fake_run(argv, **kwargs):
                if "get-state" in argv:
                    stdout = "device"
                elif "sys.boot_completed" in argv:
                    stdout = "1"
                elif "packages" in argv:
                    stdout = "package:com.region.antlegion.game"
                else:
                    stdout = "Events injected: 1"
                return type("Completed", (), {"stdout": stdout, "stderr": ""})()
            clock = [0.0]
            def advance(seconds):
                clock[0] += seconds
            with patch("app.emulator_scanner.subprocess.run", side_effect=fake_run), \
                 patch("app.emulator_scanner.time.monotonic", side_effect=lambda: clock[0]), \
                 patch("app.emulator_scanner.time.sleep", side_effect=advance):
                result = launch_ant_legion(str(adb), 5557)
            self.assertEqual(result["package"], "com.region.antlegion.game")

if __name__ == "__main__":
    unittest.main()
