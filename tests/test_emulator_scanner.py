import json
import unittest
import tempfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from subprocess import CompletedProcess

from PIL import Image

from app.emulator_scanner import (
    launch_ant_legion, parse_adb_devices, parse_ldconsole_list2,
    capture_ldplayer_screen, _config_instance_index, _config_instance_name,
    _ensure_ldplayer_configs, _ldplayer_installation_records, ensure_ldplayer_adb_debug,
    ldplayer_expected_adb_serials, resolve_ldplayer_adb_serial,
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

    def test_only_named_list2_rows_with_matching_vm_disk_directories_are_returned(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            consoles = []
            configs = {}
            for install in ("C-LDPlayer9", "D-CustomLDPlayer4"):
                root = base / install
                root.mkdir()
                console = root / "ldconsole.exe"
                console.write_text("placeholder", encoding="utf-8")
                consoles.append(console)
                (root / "adb.exe").write_text("bundled adb", encoding="utf-8")
                vm_root = root / "vms"
                (vm_root / "leidian0").mkdir(parents=True)
                (vm_root / "leidian1").mkdir()
                config_dir = vm_root / "config"
                config_dir.mkdir()
                (config_dir / "leidian0.config").write_text(
                    '{"basicSettings.adbDebug": 0, "vm_name": "Main Nest"}',
                    encoding="utf-8",
                )
                (config_dir / "leidian1.config").write_text(
                    '{"basicSettings.adbDebug": 0, "vm_name": "Second Nest"}',
                    encoding="utf-8",
                )
                # A stale config file must never create an instance without a list2 row.
                (config_dir / "leidian2.config").write_text('vm_name="Deleted Farm"', encoding="utf-8")
                configs[str(root.resolve()).lower()] = [config_dir / "leidian2.config"]

            def fake_list2(argv, **kwargs):
                if "list2" in argv:
                    return (
                        "0,Main Nest,1,2,1,7000,8000,1080,1920,240\n"
                        "1,   ,3,4,0,0,0,1080,1920,240\n"
                        "2,Deleted Farm,5,6,0,0,0,1080,1920,240",
                        True,
                    )
                return "", False

            def fake_run(argv, **kwargs):
                if "devices" in argv:
                    return (
                        "List of devices attached\n127.0.0.1:5555 device\n"
                        if "LDPlayer9" in argv[0]
                        else "List of devices attached\n127.0.0.1:5557 device\n"
                    )
                return ""

            with patch("app.emulator_scanner._run_with_status", side_effect=fake_list2), \
                 patch("app.emulator_scanner._run", side_effect=fake_run):
                rows, ports = _ldplayer_installation_records(consoles, configs)

            self.assertEqual(len(rows), 2)
            self.assertEqual(
                {row["discovery_key"] for row in rows},
                {"ldplayer9-0", "ldplayer4-0"},
            )
            self.assertTrue(all(row["name"].endswith("Main Nest") for row in rows))
            self.assertTrue(all(row["console_path"] for row in rows))
            self.assertTrue(all(row["ldconsole_path"] == row["console_path"] for row in rows))
            self.assertTrue(any(row["name"] == "[LD9] Main Nest" for row in rows))
            self.assertTrue(any(row["name"] == "[LD4] Main Nest" for row in rows))
            self.assertEqual(ports, {5555, 5557})
            for root in (base / "C-LDPlayer9", base / "D-CustomLDPlayer4"):
                config = root / "vms" / "config" / "leidian0.config"
                self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["basicSettings.adbDebug"], 1)

    def test_ldplayer_list2_discards_empty_titles(self):
        rows = parse_ldconsole_list2(
            "0,   ,1,2,1,7000,8000,1080,1920,240\n"
            "1,Named Nest,3,4,0,0,0,1080,1920,240",
            r"C:\\LDPlayer\\LDPlayer9\\ldconsole.exe",
        )
        self.assertEqual([row["name"] for row in rows], ["Named Nest"])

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
        self.assertEqual(rows[0]["adb_state"], "device")
        self.assertEqual(rows[0]["adb_serial"], "127.0.0.1:5555")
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



    def test_ldplayer_adb_debug_is_enabled_for_existing_json_and_key_value_configs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            json_config = root / "leidian0.config"
            json_config.write_text(
                '{"basicSettings": {"adbDebug": 0}, "kept": "value"}',
                encoding="utf-8",
            )
            self.assertTrue(ensure_ldplayer_adb_debug(json_config))
            data = json.loads(json_config.read_text(encoding="utf-8"))
            self.assertEqual(data["basicSettings"]["adbDebug"], 1)
            self.assertEqual(data["basicSettings.adbDebug"], 1)
            self.assertEqual(data["kept"], "value")

            text_config = root / "leidian1.config"
            text_config.write_text("vm_name=Farm\nbasicSettings.adbDebug=0\n", encoding="utf-8")
            self.assertTrue(ensure_ldplayer_adb_debug(text_config))
            self.assertIn("basicSettings.adbDebug=1", text_config.read_text(encoding="utf-8"))

    def test_scanning_enables_adb_debug_for_every_config_in_an_installation(self):
        with tempfile.TemporaryDirectory() as folder:
            install = Path(folder) / "LDPlayer14"
            config_dir = install / "vms" / "config"
            config_dir.mkdir(parents=True)
            for index in range(4):
                (config_dir / f"leidian{index}.config").write_text(
                    '{"vm_index": %d, "basicSettings.adbDebug": 0}' % index,
                    encoding="utf-8",
                )
            _ensure_ldplayer_configs(install)
            for index in range(4):
                data = json.loads(
                    (config_dir / f"leidian{index}.config").read_text(encoding="utf-8")
                )
                self.assertEqual(data["basicSettings.adbDebug"], 1)
                self.assertEqual(data["vm_index"], index)

    def test_expected_ldplayer_serials_use_index_formula_and_require_live_devices(self):
        self.assertEqual(
            ldplayer_expected_adb_serials(0),
            ("emulator-5554", "127.0.0.1:5555"),
        )
        self.assertEqual(
            ldplayer_expected_adb_serials(3),
            ("emulator-5560", "127.0.0.1:5561"),
        )
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            console = root / "ldconsole.exe"
            adb = root / "adb.exe"
            console.write_text("console", encoding="utf-8")
            adb.write_text("adb", encoding="utf-8")
            outputs = iter([
                "List of devices attached\n127.0.0.1:5557 offline\n",
                "List of devices attached\n127.0.0.1:5557 device\n",
            ])
            with patch("app.emulator_scanner._run", side_effect=lambda *_args, **_kwargs: next(outputs)), \
                 patch("app.emulator_scanner.run_hidden") as hidden:
                serial = resolve_ldplayer_adb_serial(str(console), 1, adb_path=str(adb), timeout=0)
            self.assertEqual(serial, "127.0.0.1:5557")
            hidden.assert_called_once()
            self.assertEqual(hidden.call_args.args[0], [str(adb), "connect", "127.0.0.1:5557"])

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

    def test_native_ldconsole_runapp_is_used_after_boot_and_cooldown(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            adb = root / "adb.exe"
            console = root / "ldconsole.exe"
            adb.write_text("adb", encoding="utf-8")
            console.write_text("console", encoding="utf-8")
            config_dir = root / "vms" / "config"
            config_dir.mkdir(parents=True)
            (config_dir / "leidian0.config").write_text(
                '{"basicSettings.adbDebug": 0}', encoding="utf-8"
            )
            calls = []
            def fake_run(argv, **kwargs):
                calls.append(argv)
                if "get-state" in argv:
                    return CompletedProcess(argv, 0, stdout="device", stderr="")
                if "sys.boot_completed" in argv:
                    return CompletedProcess(argv, 0, stdout="1", stderr="")
                if "runapp" in argv:
                    return CompletedProcess(argv, 0, stdout="started", stderr="")
                return CompletedProcess(argv, 0, stdout="", stderr="")
            with patch("app.emulator_scanner.subprocess.run", side_effect=fake_run), \
                 patch("app.emulator_scanner.time.sleep") as sleep:
                result = launch_ant_legion(
                    str(adb), "emulator-5554", console_path=str(console), emulator_index=0
                )
            self.assertTrue(result["launched"])
            self.assertEqual(result["launcher"], "ldconsole")
            self.assertEqual(result["serial"], "emulator-5554")
            self.assertIn(
                [str(console), "runapp", "--index", "0", "--packagename", "com.global.antgame"],
                calls,
            )
            sleep.assert_any_call(5)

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



    def test_capture_ldplayer_screen_returns_480px_wide_jpeg(self):
        with tempfile.TemporaryDirectory() as folder:
            adb = Path(folder) / "adb.exe"
            adb.write_text("adb placeholder", encoding="utf-8")
            png = BytesIO()
            Image.new("RGB", (960, 540), (20, 40, 60)).save(png, format="PNG")
            completed_capture = CompletedProcess(
                ["adb", "-s", "127.0.0.1:5555", "exec-out", "screencap", "-p"],
                0, stdout=png.getvalue(), stderr=b"",
            )
            with patch("app.emulator_scanner.subprocess.run", return_value=completed_capture) as run:
                frame, width, height = capture_ldplayer_screen(str(adb), "127.0.0.1:5555")
            self.assertEqual((width, height), (480, 270))
            self.assertEqual(run.call_args_list[1].args[0][1:],
                             ["-s", "127.0.0.1:5555", "exec-out", "screencap", "-p"])
            image = Image.open(BytesIO(frame))
            self.assertEqual(image.format, "JPEG")
            self.assertEqual(image.size, (480, 270))

    def test_capture_ldplayer_screen_rejects_invalid_adb_image(self):
        with tempfile.TemporaryDirectory() as folder:
            adb = Path(folder) / "adb.exe"
            adb.write_text("adb placeholder", encoding="utf-8")
            completed_capture = CompletedProcess(
                ["adb", "-s", "127.0.0.1:5555", "exec-out", "screencap", "-p"],
                1, stdout=b"not png", stderr=b"device offline",
            )
            with patch("app.emulator_scanner.subprocess.run", return_value=completed_capture):
                with self.assertRaisesRegex(RuntimeError, "device offline"):
                    capture_ldplayer_screen(str(adb), "127.0.0.1:5555")

if __name__ == "__main__":
    unittest.main()
