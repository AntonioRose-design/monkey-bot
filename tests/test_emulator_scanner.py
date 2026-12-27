import os
import unittest
import tempfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from subprocess import CompletedProcess

from PIL import Image

from app.emulator_scanner import (
    launch_ant_legion, launch_ant_legion_for_emulator, launch_emulator_instance,
    parse_adb_devices, parse_ldconsole_list2, parse_bluestacks_conf,
    parse_memu_listvms, parse_nox_list, scan_host_emulators_with_status,
    capture_ldplayer_screen,
    _config_instance_index, _config_instance_name, _ldplayer_installation_records,
    _read_bluestacks_conf, read_ldplayer_adb_status, ldplayer_expected_adb_serials,
    resolve_ldplayer_adb_serial, resolve_tcp_adb_serial, find_monkeybot_adb,
    _monkey_emulator_discovery_records,
)


class EmulatorScannerParserTests(unittest.TestCase):
    def test_monkeyemu_discovery_exposes_each_verified_qemu_guest_separately(self):
        status = {
            "installation_detected": True,
            "instance_controls_enabled": True,
            "cli_path": "/opt/monkey-emulator/runner.py",
            "instances": [
                {
                    "id": "main-nest", "name": "Main Nest", "group": "Mains",
                    "adb_port": 5561, "running": True, "boot_verified": True,
                    "game_foreground_verified": True, "runtime_verified": True,
                    "ant_legion_installed": True, "ant_legion_version_code": 1234,
                },
                {
                    "id": "farm-02", "name": "Farm 02", "group": "New Farms",
                    "adb_port": 5563, "running": True, "boot_verified": False,
                },
            ],
        }
        with patch("app.emulator_scanner.probe_monkey_emulator", return_value=status):
            rows = _monkey_emulator_discovery_records()
        self.assertEqual([row["discovery_key"] for row in rows], [
            "monkeyemu:main-nest", "monkeyemu:farm-02",
        ])
        self.assertEqual([row["adb_port"] for row in rows], [5561, 5563])
        self.assertEqual(rows[0]["endpoint"], "127.0.0.1:5561")
        self.assertEqual(rows[0]["status"], "online")
        self.assertTrue(rows[0]["runtime_verified"])
        self.assertTrue(rows[0]["ant_legion_installed"])
        self.assertIsNone(rows[1]["endpoint"])
        self.assertEqual(rows[1]["status"], "offline")
        self.assertEqual(rows[1]["group"], "New Farms")

    def test_monkeyemu_without_guest_profiles_does_not_create_a_fake_fleet_instance(self):
        with patch("app.emulator_scanner.probe_monkey_emulator", return_value={
            "installation_detected": True,
            "instance_controls_enabled": True,
            "adb_readiness": "Unavailable",
            "message": "Create a guest first.",
            "cli_path": "/opt/monkey-emulator/runner.py",
            "instances": [],
        }):
            rows = _monkey_emulator_discovery_records()
        self.assertEqual(rows, [])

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
                    '{"basicSettings.adbDebug": 1, "vm_name": "Main Nest"}',
                    encoding="utf-8",
                )
                (config_dir / "leidian1.config").write_text(
                    '{"basicSettings.adbDebug": 1, "vm_name": "Second Nest"}',
                    encoding="utf-8",
                )
                # A stale config file must never create an instance without a list2 row.
                (config_dir / "leidian2.config").write_text('vm_name="Deleted Farm"', encoding="utf-8")
                configs[str(root.resolve()).lower()] = [config_dir / "leidian2.config"]

            def fake_list2(argv, **kwargs):
                if "list2" in argv:
                    if "CustomLDPlayer4" in argv[0]:
                        return (
                            "1,Main Nest,1,2,1,7000,8000,1080,1920,240",
                            True,
                        )
                    return (
                        "0,Main Nest,1,2,1,7000,8000,1080,1920,240\n"
                        "1,   ,3,4,0,0,0,1080,1920,240\n"
                        "2,Deleted Farm,5,6,0,0,0,1080,1920,240",
                        True,
                    )
                return "", False

            def fake_run(argv, **kwargs):
                if "devices" in argv:
                    # ONE canonical binary sees every transport on the
                    # shared server.  The old fake returned a different
                    # device list per install adb.exe -- exactly the
                    # multi-binary polling that killed the shared-port
                    # server (self-kill bug), so it is replaced, not
                    # preserved.
                    return (
                        "List of devices attached\n"
                        "127.0.0.1:5555 device\n127.0.0.1:5557 device\n"
                    )
                return ""

            with patch("app.emulator_scanner._run_with_status", side_effect=fake_list2), \
                 patch("app.emulator_scanner._run", side_effect=fake_run):
                rows, ports = _ldplayer_installation_records(consoles, configs)

            self.assertEqual(len(rows), 2)
            self.assertEqual(
                {row["discovery_key"] for row in rows},
                {"ldplayer9-0", "ldplayer4-1"},
            )
            self.assertTrue(all(row["name"].endswith("Main Nest") for row in rows))
            self.assertTrue(all(row["console_path"] for row in rows))
            self.assertTrue(all(row["ldconsole_path"] == row["console_path"] for row in rows))
            self.assertTrue(any(row["name"] == "[LD9] Main Nest" for row in rows))
            self.assertTrue(any(row["name"] == "[LD4] Main Nest" for row in rows))
            self.assertEqual(ports, {5555, 5557})
            for root in (base / "C-LDPlayer9", base / "D-CustomLDPlayer4"):
                config = root / "vms" / "config" / "leidian0.config"
                self.assertEqual(
                    config.read_text(encoding="utf-8"),
                    '{"basicSettings.adbDebug": 1, "vm_name": "Main Nest"}',
                )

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

    def test_adb_port_helper_accepts_localhost_and_equivalent_emulator_serial(self):
        from app.emulator_scanner import _adb_port_from_serial
        self.assertEqual(_adb_port_from_serial("localhost:5555"), 5555)
        self.assertEqual(_adb_port_from_serial("127.0.0.1:5555"), 5555)
        self.assertEqual(_adb_port_from_serial("emulator-5554"), 5555)
        self.assertIsNone(_adb_port_from_serial("emulator-65535"))

    def test_adb_engine_is_inferred_from_install_path(self):
        rows = parse_adb_devices(
            "List of devices attached\n127.0.0.1:5555 device",
            r"C:\\Program Files\\BlueStacks_nxt\\HD-Adb.exe",
        )
        self.assertEqual(rows[0]["provider"], "BlueStacks")
        self.assertEqual(rows[0]["emulator_engine"], "BlueStacks")



    def test_managed_ldplayer_slots_filter_ghost_adb_serials_by_console_and_transport_ports(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            adb = root / "platform-tools" / "adb.exe"
            adb.parent.mkdir()
            adb.write_text("adb", encoding="utf-8")
            managed = {
                "discovery_key": "ldplayer9-3",
                "name": "[LD9] Main Nest",
                "provider": "LDPlayer",
                "emulator_engine": "LDPlayer",
                "emulator_index": 3,
                "adb_port": 5561,
                "emulator_state": "running",
                "status": "online",
                "endpoint": "127.0.0.1:5561",
                "console_path": str(root / "ldconsole.exe"),
            }

            def find_executables(names):
                return [] if "ldconsole.exe" in names else [adb]

            adb_output = (
                "List of devices attached\n"
                "127.0.0.1:5561 device model:SM_G973N\n"
                "emulator-5560 device model:V2218A\n"
                "127.0.0.1:5579 device model:Other_Phone\n"
            )
            with (
                patch("app.emulator_scanner.WINDOWS_ONLY", True),
                patch("app.emulator_scanner._scan_ldplayer_filesystem", return_value=([], {})),
                patch("app.emulator_scanner._find_executables", side_effect=find_executables),
                patch("app.emulator_scanner._ldplayer_installation_records_with_status", return_value=([managed], {5561}, set())),
                patch("app.emulator_scanner._provider_managed_records", return_value=([], set(), set())),
                patch("app.emulator_scanner._run", return_value=adb_output),
            ):
                rows, _scanned = scan_host_emulators_with_status()

        # Canonical fleet: generic ADB excluded by default, even unmatched.
        self.assertEqual([row["discovery_key"] for row in rows], ["ldplayer9-3"])
        self.assertEqual(rows[0]["name"], "[LD9] Main Nest")
        self.assertNotIn("SM G973N", [row["name"] for row in rows])
        self.assertNotIn("V2218A", [row["name"] for row in rows])

    def test_ghost_adb_models_are_filtered_by_running_ld9_and_ld14_port_mappings(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            adb = root / "platform-tools" / "adb.exe"
            adb.parent.mkdir()
            adb.write_text("adb", encoding="utf-8")
            managed = [
                {
                    "discovery_key": "ldplayer9-0",
                    "name": "[LD9] Main Nest",
                    "provider": "LDPlayer",
                    "emulator_engine": "LDPlayer",
                    "emulator_index": 0,
                    "adb_port": 5555,
                    "emulator_state": "running",
                    "status": "online",
                    "endpoint": "127.0.0.1:5555",
                    "console_path": str(root / "LDPlayer9" / "ldconsole.exe"),
                },
                {
                    "discovery_key": "ldplayer14-5",
                    "name": "[LD14] Farm Nest",
                    "provider": "LDPlayer",
                    "emulator_engine": "LDPlayer",
                    "emulator_index": 5,
                    "adb_port": 5565,
                    "emulator_state": "running",
                    "status": "online",
                    "endpoint": "127.0.0.1:5565",
                    "console_path": str(root / "LDPlayer14" / "ldconsole.exe"),
                },
            ]

            def find_executables(names):
                return [] if "ldconsole.exe" in names else [adb]

            adb_output = (
                "List of devices attached\n"
                "127.0.0.1:5555 device model:SM_G973N\n"
                "emulator-5564 device model:V2218A\n"
                "127.0.0.1:5599 device model:Independent_Device\n"
            )
            with (
                patch("app.emulator_scanner.WINDOWS_ONLY", True),
                patch("app.emulator_scanner._scan_ldplayer_filesystem", return_value=([], {})),
                patch("app.emulator_scanner._find_executables", side_effect=find_executables),
                patch("app.emulator_scanner._ldplayer_installation_records_with_status", return_value=(managed, {5555, 5565}, set())),
                patch("app.emulator_scanner._provider_managed_records", return_value=([], set(), set())),
                patch("app.emulator_scanner._run", return_value=adb_output),
            ):
                rows, _scanned = scan_host_emulators_with_status()

        self.assertEqual(
            [row["discovery_key"] for row in rows],
            ["ldplayer9-0", "ldplayer14-5"],
        )
        self.assertEqual([row["name"] for row in rows], ["[LD9] Main Nest", "[LD14] Farm Nest"])

    def test_unmanaged_adb_devices_are_normalized_and_deduplicated_by_serial_when_explicitly_included(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            adb1 = root / "adb-one" / "adb.exe"
            adb2 = root / "adb-two" / "adb.exe"
            adb1.parent.mkdir()
            adb2.parent.mkdir()
            adb1.write_text("adb", encoding="utf-8")
            adb2.write_text("adb", encoding="utf-8")

            def find_executables(names):
                if "ldconsole.exe" in names:
                    return []
                return [adb1, adb2]

            with patch("app.emulator_scanner.WINDOWS_ONLY", True), \
                 patch("app.emulator_scanner._scan_ldplayer_filesystem", return_value=([], {})), \
                 patch("app.emulator_scanner._find_executables", side_effect=find_executables), \
                 patch("app.emulator_scanner._ldplayer_installation_records_with_status", return_value=([], set(), set())), \
                 patch("app.emulator_scanner._provider_managed_records", return_value=([], set(), set())), \
                 patch("app.emulator_scanner._run", return_value=(
                     "List of devices attached\nemulator-5556 device model:Android_Test\n"
                 )):
                default_rows, _ = scan_host_emulators_with_status()
                rows, _scanned = scan_host_emulators_with_status(
                    include_external=True)
        self.assertEqual(default_rows, [])

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["provider"], "ADB")
        self.assertEqual(rows[0]["emulator_engine"], "ADB")
        self.assertEqual(rows[0]["provider_badge"], "ADB")
        self.assertEqual(rows[0]["name"], "[ADB] Android Test")
        self.assertIsNone(rows[0]["console_path"])
        self.assertIsNone(rows[0]["emulator_index"])
        self.assertEqual(rows[0]["endpoint"], "emulator-5556")

    def test_ldplayer_adb_config_is_strictly_read_only_and_reports_disabled_status(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "leidian0.config"
            original = '{"basicSettings": {"adbDebug": 0}, "kept": "value"}\n'
            config.write_text(original, encoding="utf-8")
            before = config.stat().st_mtime_ns
            status, message = read_ldplayer_adb_status(config)
            self.assertEqual(status, "disabled")
            self.assertIn("Open local connection", message)
            self.assertEqual(config.read_text(encoding="utf-8"), original)
            self.assertEqual(config.stat().st_mtime_ns, before)

            enabled = Path(folder) / "leidian1.config"
            enabled.write_text('{"basicSettings.adbDebug": 1}', encoding="utf-8")
            self.assertEqual(read_ldplayer_adb_status(enabled)[0], "enabled")

    def test_scanning_multiple_ldplayer_configs_never_rewrites_them(self):
        with tempfile.TemporaryDirectory() as folder:
            install = Path(folder) / "LDPlayer14"
            config_dir = install / "vms" / "config"
            config_dir.mkdir(parents=True)
            originals = {}
            for index in range(4):
                config = config_dir / f"leidian{index}.config"
                originals[config] = '{"vm_index": %d, "basicSettings.adbDebug": 0}' % index
                config.write_text(originals[config], encoding="utf-8")
            from app.emulator_scanner import _scan_ldplayer_filesystem
            # The scanner may not find an executable in this fixture, but it must not open files for writing.
            _scan_ldplayer_filesystem()
            for config, original in originals.items():
                self.assertEqual(config.read_text(encoding="utf-8"), original)

    def test_bluestacks_conf_parses_named_slots_and_reports_disabled_adb_read_only(self):
        config = (
            'bst.enable_adb_access="0"\n'
            'bst.instance.Pie64.display_name="Main Blue Nest"\n'
            'bst.instance.Pie64.adb_port="5555"\n'
            'bst.instance.Nougat32.display_name="Farm Blue Nest"\n'
            'bst.instance.Nougat32.adb_port="5557"\n'
        )
        rows = parse_bluestacks_conf(
            config, r"C:\\Program Files\\BlueStacks_nxt\\HD-Player.exe",
            r"C:\\Program Files\\BlueStacks_nxt\\HD-Adb.exe",
        )
        self.assertEqual([row["provider_instance_id"] for row in rows], ["Nougat32", "Pie64"])
        self.assertEqual(rows[1]["name"], "[BS5] Main Blue Nest")
        self.assertEqual(rows[1]["adb_port"], 5555)
        self.assertEqual(rows[1]["adb_status"], "disabled")
        self.assertIn("will not edit bluestacks.conf", rows[0]["adb_message"])

    def test_bluestacks_tcp_adb_connects_then_verifies_the_serial_in_devices_list(self):
        with tempfile.TemporaryDirectory() as folder:
            adb = Path(folder) / "HD-Adb.exe"
            adb.write_text("adb fixture", encoding="utf-8")
            completed = CompletedProcess(
                [str(adb), "connect", "127.0.0.1:5555"], 0,
                stdout="connected", stderr="",
            )
            with patch.dict(os.environ, {"MONKEY_EMULATOR_ADB": ""}), \
                 patch("app.emulator_scanner.run_hidden", return_value=completed) as connect, \
                 patch("app.emulator_scanner._run", return_value=(
                     "List of devices attached\n127.0.0.1:5555 device product:bst model:BlueStacks\n"
                 )):
                serial = resolve_tcp_adb_serial(str(adb), 5555)
            self.assertEqual(serial, "127.0.0.1:5555")
            connect.assert_called_once()
            self.assertEqual(connect.call_args.args[0], [
                str(adb), "connect", "127.0.0.1:5555"
            ])

    def test_memu_listvms_parser_preserves_index_name_and_running_state(self):
        rows = parse_memu_listvms(
            "0,MEmu,1234,1,5678\n1,Farm Nest,0,0,0",
            r"C:\\Program Files\\Microvirt\\MEmu\\memuc.exe",
        )
        self.assertEqual([row["emulator_index"] for row in rows], [0, 1])
        self.assertEqual(rows[0]["name"], "[MEmu] MEmu")
        self.assertEqual(rows[0]["emulator_state"], "running")
        self.assertEqual(rows[1]["emulator_state"], "stopped")
        self.assertEqual(rows[0]["provider_badge"], "MEmu")

    def test_nox_list_parser_uses_internal_id_for_discovery_and_numeric_row_index_for_launch(self):
        rows = parse_nox_list(
            "nox,NoxPlayer,2032678,1704928,3567547,7456\n"
            "Nox_2,NoxPlayer2,852422,590830,36566,0",
            r"C:\\Program Files (x86)\\Nox\\bin\\NoxConsole.exe",
        )
        self.assertEqual(rows[0]["discovery_key"], "nox:nox")
        self.assertEqual(rows[0]["emulator_index"], 0)
        self.assertEqual(rows[0]["provider_instance_id"], "nox")
        self.assertEqual(rows[0]["emulator_state"], "running")
        self.assertEqual(rows[1]["emulator_index"], 1)
        self.assertEqual(rows[1]["emulator_state"], "stopped")

    def test_provider_launch_commands_use_the_native_manager_and_visible_helpers(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            memuc = root / "memuc.exe"
            nox = root / "NoxConsole.exe"
            player = root / "HD-Player.exe"
            for path in (memuc, nox, player):
                path.write_text("fixture", encoding="utf-8")

            completed = CompletedProcess([], 0, "", "")
            with patch("app.emulator_scanner.run_visible", return_value=completed) as run, \
                 patch("app.emulator_scanner.popen_visible") as popen:
                launch_emulator_instance("MEmu", str(memuc), 2, "memu:2")
                self.assertEqual(run.call_args.args[0], [str(memuc), "start", "-i", "2"])
                launch_emulator_instance("Nox", str(nox), 1, "nox:Nox_2")
                self.assertEqual(run.call_args.args[0], [str(nox), "launch", "-index:1"])
                launch_emulator_instance("BlueStacks", str(player), 0, "bluestacks5:Pie64")
                self.assertEqual(
                    popen.call_args.args[0], [str(player), "--instance", "Pie64"]
                )

    def test_ldplayer_native_ant_legion_launch_does_not_edit_disabled_adb_config(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            console = root / "ldconsole.exe"
            config = root / "leidian0.config"
            console.write_text("console", encoding="utf-8")
            original = '{"basicSettings.adbDebug": 0}'
            config.write_text(original, encoding="utf-8")
            completed = CompletedProcess([], 0, "started", "")
            with patch("app.emulator_scanner.run_hidden", return_value=completed) as run, \
                 patch("app.emulator_scanner.time.sleep") as sleep:
                result = launch_ant_legion_for_emulator(
                    "LDPlayer", str(console), 0, "ldplayer9-0", adb_status="disabled"
                )
            self.assertTrue(result["launched"])
            self.assertEqual(run.call_args.args[0], [
                str(console), "runapp", "--index", "0", "--packagename", "com.global.antgame"
            ])
            sleep.assert_called_once_with(5)
            self.assertEqual(config.read_text(encoding="utf-8"), original)

    def test_ldplayer_missing_adb_falls_back_to_native_game_launcher_without_config_writes(self):
        with tempfile.TemporaryDirectory() as folder:
            console = Path(folder) / "ldconsole.exe"
            console.write_text("console", encoding="utf-8")
            completed = CompletedProcess([], 0, "started", "")
            with patch("app.emulator_scanner.find_adb_for_console", side_effect=FileNotFoundError("adb missing")), \
                 patch("app.emulator_scanner.run_hidden", return_value=completed) as run, \
                 patch("app.emulator_scanner.time.sleep") as sleep:
                result = launch_ant_legion_for_emulator(
                    "LDPlayer", str(console), 0, "ldplayer9-0", adb_status="unknown"
                )
            self.assertTrue(result["launched"])
            self.assertEqual(result["adb_status"], "not_attached")
            self.assertEqual(run.call_args.args[0], [
                str(console), "runapp", "--index", "0", "--packagename", "com.global.antgame"
            ])
            sleep.assert_called_once_with(5)

    def test_memu_and_nox_native_ant_legion_launches_wait_five_seconds(self):
        with patch("app.emulator_scanner.run_hidden", return_value=CompletedProcess([], 0, "", "")) as run, \
             patch("app.emulator_scanner.time.sleep") as sleep:
            memu = launch_ant_legion_for_emulator(
                "MEmu", "memuc.exe", 3, "memu:3"
            )
            self.assertTrue(memu["launched"])
            self.assertEqual(
                run.call_args.args[0],
                ["memuc.exe", "-i", "3", "startapp", "com.global.antgame"],
            )
            sleep.assert_any_call(5)

            nox = launch_ant_legion_for_emulator(
                "Nox", "NoxConsole.exe", 1, "nox:Nox_2"
            )
            self.assertTrue(nox["launched"])
            self.assertEqual(
                run.call_args.args[0],
                ["NoxConsole.exe", "runapp", "-index:1", "-packagename:com.global.antgame"],
            )

    def test_scanner_source_contains_no_emulator_config_write_paths(self):
        source = (Path(__file__).parents[1] / "app" / "emulator_scanner.py").read_text(encoding="utf-8")
        self.assertNotIn("write_text(", source)
        self.assertNotIn("write_bytes(", source)
        self.assertNotIn("ensure_ldplayer_adb_debug", source)
        self.assertNotIn("_ensure_ldplayer_configs", source)

    def test_bluestacks_config_reader_opens_in_read_only_mode(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bluestacks.conf"
            original = 'bst.enable_adb_access="0"\nbst.instance.Pie64.display_name="Main"\n'
            path.write_text(original, encoding="utf-8")
            before = path.stat().st_mtime_ns
            values, error = _read_bluestacks_conf(path)
            self.assertIsNone(error)
            self.assertEqual(values["bst.enable_adb_access"], "0")
            self.assertEqual(path.read_text(encoding="utf-8"), original)
            self.assertEqual(path.stat().st_mtime_ns, before)

    def test_expected_ldplayer_serials_use_index_formula_and_require_live_devices(self):
        self.assertEqual(
            ldplayer_expected_adb_serials(0),
            ("127.0.0.1:5555", "emulator-5554"),
        )
        self.assertEqual(
            ldplayer_expected_adb_serials(3),
            ("127.0.0.1:5561", "emulator-5560"),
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
            with patch.dict(os.environ, {"MONKEY_EMULATOR_ADB": ""}), \
                 patch("app.emulator_scanner._run", side_effect=lambda *_args, **_kwargs: next(outputs)), \
                 patch("app.emulator_scanner.run_hidden") as hidden:
                serial = resolve_ldplayer_adb_serial(str(console), 1, adb_path=str(adb), timeout=0)
            self.assertEqual(serial, "127.0.0.1:5557")
            # Offline alias: stale connect state is dropped, then reconnected.
            self.assertEqual(
                [call.args[0] for call in hidden.call_args_list],
                [[str(adb), "disconnect", "127.0.0.1:5557"],
                 [str(adb), "connect", "127.0.0.1:5557"]],
            )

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
            with patch("app.emulator_scanner.run_hidden", side_effect=fake_run), \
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
            config_path = config_dir / "leidian0.config"
            original_config = '{"basicSettings.adbDebug": 0}'
            config_path.write_text(original_config, encoding="utf-8")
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
            with patch("app.emulator_scanner.run_hidden", side_effect=fake_run), \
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
            self.assertEqual(config_path.read_text(encoding="utf-8"), original_config)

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
            with patch("app.emulator_scanner.run_hidden", side_effect=fake_run), \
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
            with patch("app.emulator_scanner.run_hidden", return_value=completed_capture) as run:
                frame, width, height = capture_ldplayer_screen(str(adb), "127.0.0.1:5555")
            self.assertEqual((width, height), (480, 270))
            self.assertEqual(run.call_args_list[0].args[0][1:],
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
            with patch("app.emulator_scanner.run_hidden", return_value=completed_capture):
                with self.assertRaisesRegex(RuntimeError, "device offline"):
                    capture_ldplayer_screen(str(adb), "127.0.0.1:5555")


    def test_shared_adb_discovery_finds_ldplayer_bundled_adb(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "LDPlayer" / "LDPlayer9"
            root.mkdir(parents=True)
            console = root / "ldconsole.exe"
            adb = root / "adb.exe"
            console.write_text("console", encoding="utf-8")
            adb.write_text("adb", encoding="utf-8")
            original_path = os.environ.get("PATH", "")
            with patch.dict(os.environ, {
                "PATH": original_path, "MONKEY_EMULATOR_ADB": "",
                "LOCALAPPDATA": str(root / "LocalAppData"),
                "ProgramFiles": str(root / "ProgramFiles"),
            }, clear=False), \
                 patch("app.emulator_scanner.LINUX_HOST", False), \
                 patch("app.emulator_scanner.WINDOWS_ONLY", True), \
                 patch("app.emulator_scanner.shutil.which", return_value=None), \
                 patch("app.emulator_scanner._find_executables", side_effect=lambda names: [console] if "ldconsole.exe" in names else []):
                found = find_monkeybot_adb()
                self.assertEqual(os.environ["MONKEY_EMULATOR_ADB"], str(adb.resolve()))
                self.assertIn(str(root.resolve()), os.environ["PATH"].split(os.pathsep))
        self.assertEqual(found, str(adb.resolve()))



    def test_shared_adb_discovery_reuses_bluestacks_hd_adb_and_exports_exact_path(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "BlueStacks_nxt"
            root.mkdir(parents=True)
            player = root / "HD-Player.exe"
            adb = root / "HD-Adb.exe"
            player.write_text("player", encoding="utf-8")
            adb.write_text("hd adb", encoding="utf-8")
            original_path = os.environ.get("PATH", "")
            with patch.dict(os.environ, {
                "PATH": original_path, "MONKEY_EMULATOR_ADB": "",
                "LOCALAPPDATA": str(root / "LocalAppData"),
                "ProgramFiles": str(root / "ProgramFiles"),
            }, clear=False), \
                 patch("app.emulator_scanner.LINUX_HOST", False), \
                 patch("app.emulator_scanner.WINDOWS_ONLY", True), \
                 patch("app.emulator_scanner.shutil.which", return_value=None), \
                 patch("app.emulator_scanner._find_executables", side_effect=lambda names: [player] if "HD-Player.exe" in names else []), \
                 patch("app.emulator_scanner.find_adb_for_bluestacks", return_value=str(adb)):
                found = find_monkeybot_adb()
                self.assertEqual(found, str(adb.resolve()))
                self.assertEqual(os.environ["MONKEY_EMULATOR_ADB"], str(adb.resolve()))
                self.assertIn(str(root.resolve()), os.environ["PATH"].split(os.pathsep))


    def test_generic_discovery_polls_only_the_canonical_adb_once(self):
        # Regression (Beard of Oz 2026-12-27): generic discovery looped
        # every adb.exe/HD-Adb.exe/nox_adb.exe on the host, and the
        # mismatched clients (LDPlayer v41 vs Nox v36) killed each
        # other's shared-port-5037 server every poll, so the fleet
        # device vanished mid-scan.  Only the canonical binary may run.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ld_adb = root / "LDPlayer9" / "adb.exe"
            nox_adb = root / "Nox" / "bin" / "nox_adb.exe"
            hd_adb = root / "BlueStacks_nxt" / "HD-Adb.exe"
            for adb in (ld_adb, nox_adb, hd_adb):
                adb.parent.mkdir(parents=True, exist_ok=True)
                adb.write_text("adb", encoding="utf-8")
            find_calls = []

            def find_executables(names):
                find_calls.append(tuple(names))
                if "ldconsole.exe" in names:
                    return []
                return [ld_adb, hd_adb, nox_adb]

            run_calls = []

            def fake_run(argv, **_kwargs):
                run_calls.append(list(argv))
                return (
                    "List of devices attached\n"
                    "127.0.0.1:5599 device model:Independent_Device\n"
                )

            with patch("app.emulator_scanner.WINDOWS_ONLY", True), \
                 patch("app.emulator_scanner._scan_ldplayer_filesystem", return_value=([], {})), \
                 patch("app.emulator_scanner._find_executables", side_effect=find_executables), \
                 patch("app.emulator_scanner._ldplayer_installation_records_with_status", return_value=([], set(), set())), \
                 patch("app.emulator_scanner._provider_managed_records", return_value=([], set(), set())), \
                 patch("app.emulator_scanner.find_monkeybot_adb", return_value=str(ld_adb)), \
                 patch("app.emulator_scanner._run", side_effect=fake_run):
                rows, _scanned = scan_host_emulators_with_status(
                    include_external=True)

        self.assertEqual(run_calls, [[str(ld_adb), "devices", "-l"]])
        self.assertNotIn(("adb.exe", "HD-Adb.exe", "nox_adb.exe"), find_calls)
        self.assertEqual([row["endpoint"] for row in rows], ["127.0.0.1:5599"])

    def test_resolver_reconnects_after_server_version_mismatch(self):
        # Isolation capture path: a version-mismatch devices reply must
        # restart/reconnect with the SAME binary and then succeed, not
        # fail the routine with device-not-found.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            console = root / "ldconsole.exe"
            adb = root / "adb.exe"
            console.write_text("console", encoding="utf-8")
            adb.write_text("adb", encoding="utf-8")
            outputs = iter([
                "adb server version (36) doesn't match this client (41); "
                "killing...\nerror: device '127.0.0.1:5559' not found\n",
                "List of devices attached\n127.0.0.1:5559 device\n",
            ])
            with patch.dict(os.environ, {"MONKEY_EMULATOR_ADB": ""}), \
                 patch("app.emulator_scanner._run", side_effect=lambda *_a, **_k: next(outputs)), \
                 patch("app.emulator_scanner.run_hidden") as hidden, \
                 patch("app.emulator_scanner.time.sleep"):
                serial = resolve_ldplayer_adb_serial(
                    str(console), 2, adb_path=str(adb), timeout=30)
            self.assertEqual(serial, "127.0.0.1:5559")
            host_calls = [call.args[0] for call in hidden.call_args_list]
            self.assertIn([str(adb), "connect", "127.0.0.1:5559"], host_calls)
            # Every host command used the one canonical binary.
            self.assertTrue(all(call[0] == str(adb) for call in host_calls))


    def test_bluestacks_discovery_never_invokes_hd_adb(self):
        # Audit site 935: BlueStacks conf matching must reuse the
        # canonical devices output, never poll HD-Adb.exe itself.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            conf = root / "bluestacks.conf"
            conf.write_text(
                'bst.instance.Pie64.display_name="Main Blue Nest"\n'
                'bst.instance.Pie64.adb_port="5555"\n', encoding="utf-8")
            player = root / "BlueStacks_nxt" / "HD-Player.exe"
            hd_adb = root / "BlueStacks_nxt" / "HD-Adb.exe"
            ld_adb = root / "LDPlayer9" / "adb.exe"
            for exe in (player, hd_adb, ld_adb):
                exe.parent.mkdir(parents=True, exist_ok=True)
                exe.write_text("exe", encoding="utf-8")

            def provider_executable(name, _terms=()):
                return {"HD-Player.exe": player, "HD-Adb.exe": hd_adb}.get(name)

            run_calls = []
            def fake_run(argv, **_kwargs):
                run_calls.append(list(argv))
                return "List of devices attached\n127.0.0.1:5555 device\n"

            from app.emulator_scanner import _provider_managed_records
            with patch("app.emulator_scanner._find_bluestacks_conf", return_value=conf), \
                 patch("app.emulator_scanner._find_provider_executable", side_effect=provider_executable), \
                 patch("app.emulator_scanner.find_monkeybot_adb", return_value=str(ld_adb)), \
                 patch("app.emulator_scanner._run", side_effect=fake_run):
                records, ports, _scanned = _provider_managed_records()
        self.assertEqual(run_calls, [[str(ld_adb), "devices", "-l"]])
        self.assertEqual([row["name"] for row in records], ["[BS5] Main Blue Nest"])
        self.assertEqual(records[0]["adb_status"], "connected")
        self.assertEqual(ports, {5555})

    def test_resolve_tcp_enforces_canonical_over_provider_binary(self):
        # Audit site 1656: a BlueStacks HD-Adb caller must not drive
        # connect/devices (or kill-server) when an established
        # canonical binary exists (remembered MONKEY_EMULATOR_ADB).
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            hd_adb = root / "HD-Adb.exe"
            ld_adb = root / "adb.exe"
            hd_adb.write_text("hd", encoding="utf-8")
            ld_adb.write_text("ld", encoding="utf-8")
            completed = CompletedProcess([], 0, stdout="connected", stderr="")
            with patch.dict(os.environ, {"MONKEY_EMULATOR_ADB": str(ld_adb)}), \
                 patch("app.emulator_scanner.run_hidden", return_value=completed) as connect, \
                 patch("app.emulator_scanner._run", return_value=(
                     "List of devices attached\n127.0.0.1:5555 device\n")) as devices:
                serial = resolve_tcp_adb_serial(str(hd_adb), 5555)
        self.assertEqual(serial, "127.0.0.1:5555")
        self.assertEqual(connect.call_args.args[0],
                         [str(ld_adb.resolve()), "connect", "127.0.0.1:5555"])
        self.assertEqual(devices.call_args.args[0],
                         [str(ld_adb.resolve()), "devices", "-l"])


if __name__ == "__main__":
    unittest.main()
