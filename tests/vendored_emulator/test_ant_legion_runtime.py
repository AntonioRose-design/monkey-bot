import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from engine import ant_legion_runtime as r


class AntLegionRuntimeTests(unittest.TestCase):
    def test_ant_legion_fixed_profile(self):
        self.assertEqual((r.PACKAGE, r.WIDTH, r.HEIGHT, r.DPI, r.MEMORY_MB, r.VCPUS),
                         ("com.global.antgame", 540, 960, 160, 1536, 2))

    def test_host_accelerator_falls_back_to_tcg(self):
        # The runtime intentionally uses os.name/sys.platform for its host
        # policy; patch that stable abstraction instead of platform.system,
        # which does not affect Windows detection in _host_system().
        with patch.object(r, "_host_system", return_value="Linux"), patch.object(Path, "exists", return_value=False):
            self.assertEqual(r.host_accelerator(), ("tcg", False))

    def test_create_refuses_missing_unverified_base(self):
        with tempfile.TemporaryDirectory() as d, patch.object(r, "runtime_root", return_value=Path(d)), patch.object(r, "base_image", return_value=Path(d) / "missing.qcow2"):
            with self.assertRaises(FileNotFoundError):
                r.create("test")

    def test_launch_contains_no_audio_loopback_adb_and_interactive_display(self):
        with tempfile.TemporaryDirectory() as d:
            disk = Path(d) / "disk.qcow2"
            disk.touch()
            instance = {"disk": str(disk), "adb_port": 5588, "vnc_port": 5901, "display_mode": "gtk"}
            with patch.object(r, "host_accelerator", return_value=("tcg", False)), patch.object(r, "qemu_binary", return_value="/usr/bin/qemu-system-x86_64"), patch("shutil.which", return_value="/usr/bin/qemu-system-x86_64"):
                args = r.launch_args(instance)
            self.assertIn("none,id=noaudio", args)
            self.assertIn("user,id=net0,hostfwd=tcp:127.0.0.1:5588-:5555", args)
            self.assertIn("gtk", args)
            self.assertIn("127.0.0.1:1", args)
            self.assertIn("usb-tablet", args)
            self.assertIn("usb-kbd", args)

    def test_sdl_selected_for_windows_auto_display(self):
        with patch.object(r, "_host_system", return_value="Windows"), patch.dict(os.environ, {"DISPLAY": "", "WAYLAND_DISPLAY": ""}):
            self.assertEqual(r._display_mode({"display_mode": "auto"}), "sdl")

    def test_vnc_is_loopback_only(self):
        with tempfile.TemporaryDirectory() as d:
            disk = Path(d) / "disk.qcow2"
            disk.touch()
            with patch.object(r, "host_accelerator", return_value=("tcg", False)), patch.object(r, "qemu_binary", return_value="/usr/bin/qemu-system-x86_64"), patch("shutil.which", return_value="/usr/bin/qemu-system-x86_64"):
                args = r.launch_args({"disk": str(disk), "adb_port": 5555, "vnc_port": 5902, "display_mode": "vnc"})
            self.assertEqual(args[args.index("-vnc") + 1], "127.0.0.1:2")

    def test_boot_poll_requires_adb_boot_and_package_manager(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            folder = root / "instances" / "instance"
            folder.mkdir(parents=True)
            disk = folder / "disk.qcow2"
            disk.touch()
            (folder / "instance.json").write_text(json.dumps({"id": "instance", "disk": str(disk), "adb_port": 5555, "created_at": 1}))
            completed = [
                type("R", (), {"returncode": 0, "stdout": "device", "stderr": ""})(),
                type("R", (), {"returncode": 0, "stdout": "1", "stderr": ""})(),
                type("R", (), {"returncode": 0, "stdout": "Service package: found", "stderr": ""})(),
            ]
            with patch.object(r, "runtime_root", return_value=root), patch("subprocess.run", side_effect=[None, *completed]), patch.object(r, "_adb", side_effect=[*completed, completed[0], completed[0]]):
                # Connect command is mocked separately; ADB readiness commands return in sequence.
                result = r.wait_for_boot("instance", timeout=1, interval=.25)
            self.assertTrue(result["boot_verified"])

    def test_foreground_verification_requires_target_package(self):
        with patch.object(r, "_adb", side_effect=[
            type("R", (), {"returncode": 0, "stdout": "mCurrentFocus=Window{abc com.global.antgame/.MainActivity}", "stderr": ""})()
        ]):
            self.assertTrue(r.verify_game_foreground("127.0.0.1:5555"))

    def test_launch_ant_legion_requires_installed_package_and_foreground_confirmation(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / "instances" / "nest-01"
            folder.mkdir(parents=True)
            disk = folder / "disk.qcow2"
            disk.touch()
            record = {"id": "nest-01", "disk": str(disk), "adb_port": 5555, "boot_verified": True, "game_foreground_verified": False, "runtime_verified": False, "created_at": 1}
            (folder / "instance.json").write_text(json.dumps(record))
            launched = type("R", (), {"returncode": 0, "stdout": "Events injected: 1", "stderr": ""})()
            with patch.object(r, "runtime_root", return_value=Path(d)), patch.object(r, "_package_installed", return_value=True), patch.object(r, "_adb", return_value=launched) as adb_call, patch.object(r, "verify_game_foreground", return_value=True):
                result = r.launch_ant_legion("nest-01", timeout=1)
            self.assertTrue(result["verified"])
            self.assertTrue(json.loads((folder / "instance.json").read_text())["runtime_verified"])
            self.assertIn("com.global.antgame", adb_call.call_args.args)

    def test_foreground_verification_rejects_background_package_window(self):
        window = type("R", (), {"returncode": 0, "stdout": "Window #0 com.global.antgame/.MainActivity\nmCurrentFocus=Window{abc com.android.launcher/.Home}", "stderr": ""})()
        activity = type("R", (), {"returncode": 0, "stdout": "mResumedActivity: ActivityRecord{launcher com.android.launcher/.Home}", "stderr": ""})()
        with patch.object(r, "_adb", side_effect=[window, activity]):
            self.assertFalse(r.verify_game_foreground("127.0.0.1:5555"))

    def test_status_promotes_only_a_running_booted_foreground_game(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / "instances" / "nest-01"
            folder.mkdir(parents=True)
            disk = folder / "disk.qcow2"
            disk.touch()
            (folder / "qemu.pid").write_text(str(os.getpid()))
            (folder / "instance.json").write_text(json.dumps({"id": "nest-01", "disk": str(disk), "adb_port": 5555, "boot_verified": True, "game_foreground_verified": True, "runtime_verified": True, "created_at": 1}))
            adb_results = [
                type("R", (), {"returncode": 0, "stdout": "1", "stderr": ""})(),
                type("R", (), {"returncode": 0, "stdout": "Service package: found", "stderr": ""})(),
                type("R", (), {"returncode": 0, "stdout": "package:/data/app/com.global.antgame/base.apk", "stderr": ""})(),
            ]
            with patch.object(r, "runtime_root", return_value=Path(d)), patch.object(r, "verify_base", return_value=Path(d) / "base.qcow2"), patch("shutil.which", side_effect=lambda name: "/usr/bin/" + name), patch.object(r, "host_accelerator", return_value=("kvm", True)), patch.object(r, "_adb", side_effect=adb_results), patch.object(r, "verify_game_foreground", return_value=True), patch.object(r, "_process_metrics", return_value={"ram_mb": 128, "cpu_percent": 0.0}):
                result = r.status()
            self.assertTrue(result["guest_boot_verified"])
            self.assertTrue(result["ant_legion_installed"])
            self.assertTrue(result["runtime_verified"])
            self.assertFalse(result["browser_bridge_ready"])
    def test_status_clears_stale_boot_flags_for_stopped_guest(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / "instances" / "nest-01"
            folder.mkdir(parents=True)
            disk = folder / "disk.qcow2"
            disk.touch()
            (folder / "instance.json").write_text(json.dumps({"id": "nest-01", "disk": str(disk), "adb_port": 5555, "boot_verified": True, "game_foreground_verified": True, "runtime_verified": True, "created_at": 1}))
            with patch.object(r, "runtime_root", return_value=Path(d)), patch.object(r, "verify_base", side_effect=FileNotFoundError("missing")), patch.object(r, "host_accelerator", return_value=("tcg", False)), patch("shutil.which", return_value=None):
                result = r.status()
            self.assertFalse(result["guest_boot_verified"])
            self.assertFalse(result["runtime_verified"])
    def test_stopped_guest_preserves_verified_ant_legion_package_readiness(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / "instances" / "nest-01"
            folder.mkdir(parents=True)
            disk = folder / "disk.qcow2"
            disk.touch()
            record = {
                "id": "nest-01", "disk": str(disk), "adb_port": 5555,
                "boot_verified": True, "ant_legion_installed": True,
                "ant_legion_package": "com.global.antgame",
                "game_foreground_verified": True, "runtime_verified": True,
                "created_at": 1,
            }
            (folder / "instance.json").write_text(json.dumps(record))
            with patch.object(r, "runtime_root", return_value=Path(d)), \
                 patch.object(r, "verify_base", return_value=Path(d) / "base.qcow2"), \
                 patch.object(r, "host_accelerator", return_value=("tcg", False)), \
                 patch("shutil.which", return_value=None):
                result = r.status()
            self.assertTrue(result["ant_legion_installed"])
            self.assertFalse(result["guest_boot_verified"])
            self.assertFalse(result["ant_legion_foreground_verified"])
            self.assertFalse(result["runtime_verified"])
            self.assertTrue(result["instances"][0]["ant_legion_installed"])

    def test_status_never_claims_guest_verified_without_running_guest(self):
        with patch.object(r, "verify_base", side_effect=FileNotFoundError("missing")), patch.object(r, "host_accelerator", return_value=("tcg", False)), patch("shutil.which", return_value=None):
            status = r.status()
        self.assertFalse(status["runtime_verified"])
        self.assertFalse(status["browser_bridge_ready"])



    def test_parse_package_version_reads_version_code_and_name(self):
        parsed = r._parse_package_version("versionCode=123 minSdk=23 targetSdk=35\nversionName=7.8.9")
        self.assertEqual(parsed["version_code"], 123)
        self.assertEqual(parsed["version_name"], "7.8.9")

    def test_extract_local_apk_pulls_base_and_split_apks_and_records_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base = root / "base.apk"
            split = root / "split_config.x86_64.apk"
            def adb(*args, **kwargs):
                if args[:3] == ("devices", "-l"):
                    return type("R", (), {"returncode": 0, "stdout": "List of devices attached\n127.0.0.1:5555 device model:LDPlayer\n", "stderr": ""})()
                if args[0:3] == ("-s", "127.0.0.1:5555", "shell") and args[3:6] == ("pm", "path", r.PACKAGE):
                    return type("R", (), {"returncode": 0, "stdout": "package:/data/app/pkg/base.apk\npackage:/data/app/pkg/split_config.x86_64.apk\n", "stderr": ""})()
                if args[0:3] == ("-s", "127.0.0.1:5555", "shell"):
                    return type("R", (), {"returncode": 0, "stdout": "versionCode=77 minSdk=23\nversionName=3.2.1", "stderr": ""})()
                if args[0:2] == ("-s", "127.0.0.1:5555") and args[2] == "pull":
                    target = Path(args[4])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(b"apk-content")
                    return type("R", (), {"returncode": 0, "stdout": "1 file pulled", "stderr": ""})()
                raise AssertionError(args)
            with patch.object(r, "runtime_root", return_value=root), patch.object(r, "_host_adb", side_effect=adb):
                result = r.extract_local_apk()
            self.assertEqual(result["version_code"], 77)
            self.assertEqual(result["version_name"], "3.2.1")
            self.assertEqual(len(result["apk_paths"]), 2)
            self.assertTrue((root / "cache" / "antlegion" / "77-3.2.1" / "manifest.json").is_file())

    def test_extract_local_apk_respects_selected_serial(self):
        with patch.object(r, "list_local_adb_targets", return_value=[]):
            with self.assertRaisesRegex(ValueError, "not connected"):
                r.extract_local_apk("127.0.0.1:5555")

    def test_prepare_xapk_rejects_unsafe_archive_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            xapk = Path(folder) / "bad.xapk"
            import zipfile
            with zipfile.ZipFile(xapk, "w") as archive:
                archive.writestr("../escape.apk", b"apk")
            with patch.object(r, "game_cache_root", return_value=Path(folder) / "cache"), \
                 self.assertRaisesRegex(ValueError, "unsafe archive path"):
                r._prepare_apk_bundle(xapk)

    def test_install_multiple_uses_reinstall_flag_and_preserves_package_data(self):
        with tempfile.TemporaryDirectory() as folder:
            apk = Path(folder) / "base.apk"
            apk.write_bytes(b"test apk")
            with patch.object(r, "_host_adb", side_effect=[
                type("R", (), {"returncode": 0, "stdout": "Success", "stderr": ""})(),
                type("R", (), {"returncode": 0, "stdout": "package:/data/app/com.global.antgame/base.apk", "stderr": ""})(),
                type("R", (), {"returncode": 0, "stdout": "versionCode=88\nversionName=4.0", "stderr": ""})(),
            ]) as adb:
                result = r._install_multiple("127.0.0.1:5555", [str(apk)], expected_version_code=88)
            self.assertEqual(result["version_code"], 88)
            argv = adb.call_args_list[0].args
            self.assertEqual(argv[:3], ("-s", "127.0.0.1:5555", "install-multiple"))
            self.assertIn("-r", argv)

    def test_update_settings_require_https_and_sha256(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(r, "runtime_root", return_value=Path(folder)):
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                r.save_game_update_settings(update_url="http://example.test/game.apk")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                r.save_game_update_settings(update_sha256="bad")



    def test_prepare_xapk_extracts_base_split_and_obb_files(self):
        import zipfile
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            xapk = root / "ant-legion.xapk"
            manifest = {"package_name": "com.global.antgame", "version_code": 109,
                        "version_name": "8.1.0"}
            with zipfile.ZipFile(xapk, "w") as archive:
                archive.writestr("manifest.json", json.dumps(manifest))
                archive.writestr("base.apk", b"base-apk")
                archive.writestr("split_config.x86_64.apk", b"split-apk")
                archive.writestr("main.obb", b"obb-data")
                archive.writestr("readme.txt", b"ignored")
            with patch.object(r, "runtime_root", return_value=root):
                result = r._prepare_apk_bundle(xapk)
            self.assertEqual(result["package"], r.PACKAGE)
            self.assertEqual(result["version_code"], 109)
            self.assertEqual(result["version_name"], "8.1.0")
            self.assertEqual(len(result["apk_paths"]), 2)
            self.assertEqual(len(result["obb_paths"]), 1)
            self.assertTrue(all(Path(item).is_file() for item in result["apk_paths"] + result["obb_paths"]))

    def test_install_version_on_stopped_instance_restarts_before_upgrading_then_restores_foreground(self):
        item = {"id": "emu-1", "adb_port": 5555}
        package = {"apk_paths": [str(Path(__file__).resolve())], "version_code": 12}
        with patch.object(r, "_find", side_effect=[
            {"id": "emu-1", "adb_port": 5555, "running": False},
            {"id": "emu-1", "adb_port": 5555, "running": True},
        ]), \
             patch.object(r, "start", return_value={"boot_verified": True}) as start_guest, \
             patch.object(r, "wait_for_boot") as wait, \
             patch.object(r, "_host_adb", return_value=type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()), \
             patch.object(r, "_install_multiple", return_value={"version_code": 12, "version_name": "1.2"}) as install, \
             patch.object(r, "_write_record") as write, \
             patch.object(r, "launch_ant_legion", return_value={"verified": True}) as launch:
            result = r._install_version_on_instance(
                item, package, restore_running=True, restore_foreground=True
            )
        self.assertTrue(result["restored_running"])
        start_guest.assert_called_once_with("emu-1", 300, False)
        wait.assert_not_called()
        self.assertEqual(install.call_count, 1)
        launch.assert_called_once_with("emu-1")
        self.assertEqual(write.call_count, 1)

    def test_install_version_on_stopped_background_instance_restores_running_without_foreground_launch(self):
        item = {"id": "emu-2", "adb_port": 5557}
        package = {"apk_paths": [str(Path(__file__).resolve())], "version_code": 12}
        with patch.object(r, "_find", side_effect=[
            {"id": "emu-2", "adb_port": 5557, "running": False},
            {"id": "emu-2", "adb_port": 5557, "running": True},
        ]), \
             patch.object(r, "start", return_value={"boot_verified": True}) as start_guest, \
             patch.object(r, "_host_adb", return_value=type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()), \
             patch.object(r, "_install_multiple", return_value={"version_code": 12, "version_name": "1.2"}), \
             patch.object(r, "_write_record"), \
             patch.object(r, "launch_ant_legion") as launch, \
             patch.object(r, "stop") as stop_guest:
            result = r._install_version_on_instance(
                item, package, restore_running=True, restore_foreground=False
            )
        self.assertTrue(result["restored_running"])
        start_guest.assert_called_once_with("emu-2", 300, False)
        launch.assert_not_called()
        stop_guest.assert_not_called()

    def test_install_version_on_previously_stopped_instance_is_stopped_again_after_update(self):
        item = {"id": "emu-3", "adb_port": 5559}
        package = {"apk_paths": [str(Path(__file__).resolve())], "version_code": 12}
        with patch.object(r, "_find", return_value={"id": "emu-3", "adb_port": 5559, "running": False}), \
             patch.object(r, "start", return_value={"boot_verified": True}) as start_guest, \
             patch.object(r, "_host_adb", return_value=type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()), \
             patch.object(r, "_install_multiple", return_value={"version_code": 12, "version_name": "1.2"}), \
             patch.object(r, "_write_record"), \
             patch.object(r, "stop") as stop_guest:
            result = r._install_version_on_instance(
                item, package, restore_running=False, restore_foreground=False
            )
        self.assertFalse(result["restored_running"])
        start_guest.assert_called_once_with("emu-3", 300, False)
        stop_guest.assert_called_once_with("emu-3")



    def test_install_multiple_rejects_a_version_code_that_does_not_match_exactly(self):
        with tempfile.TemporaryDirectory() as folder:
            apk = Path(folder) / "base.apk"
            apk.write_bytes(b"test apk")
            success = type("R", (), {"returncode": 0, "stdout": "Success", "stderr": ""})()
            package_path = type("R", (), {"returncode": 0, "stdout": "package:/data/app/com.global.antgame/base.apk", "stderr": ""})()
            package_info = type("R", (), {"returncode": 0, "stdout": "versionCode=89\\nversionName=4.1", "stderr": ""})()
            with patch.object(r, "_host_adb", side_effect=[success, package_path, package_info]):
                with self.assertRaisesRegex(RuntimeError, "does not exactly match"):
                    r._install_multiple("127.0.0.1:5555", [str(apk)], expected_version_code=88)

    def test_xapk_duplicate_apk_basenames_are_kept_as_distinct_files(self):
        import zipfile
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            xapk = root / "duplicate-names.xapk"
            manifest = {"package_name": "com.global.antgame", "version_code": 110, "version_name": "8.2"}
            with zipfile.ZipFile(xapk, "w") as archive:
                archive.writestr("manifest.json", json.dumps(manifest))
                archive.writestr("base.apk", b"base-apk")
                archive.writestr("splits/base.apk", b"split-apk")
            with patch.object(r, "runtime_root", return_value=root):
                result = r._prepare_apk_bundle(xapk)
            self.assertEqual(len(result["apk_paths"]), 2)
            self.assertNotEqual(Path(result["apk_paths"][0]).name, Path(result["apk_paths"][1]).name)
            self.assertEqual({Path(p).read_bytes() for p in result["apk_paths"]}, {b"base-apk", b"split-apk"})

    def test_shared_base_update_lock_rejects_a_second_concurrent_update(self):
        package = {"package": r.PACKAGE, "version_code": 88, "apk_paths": [str(Path(__file__).resolve())]}
        with r._GAME_UPDATE_LOCK:
            with self.assertRaisesRegex(RuntimeError, "already in progress"):
                r.apply_game_update(package)

    def test_update_settings_reject_negative_direct_version_code(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(r, "runtime_root", return_value=Path(folder)):
            with self.assertRaisesRegex(ValueError, "non-negative"):
                r.save_game_update_settings(update_version_code=-1)



    def test_game_update_process_lock_rejects_a_second_file_lock(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(r, "runtime_root", return_value=Path(folder)):
            with r._game_update_process_lock():
                with self.assertRaisesRegex(RuntimeError, "already in progress"):
                    with r._game_update_process_lock():
                        pass



    def test_extract_records_last_source_without_pinning_future_auto_update_scans(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            local_apk = root / "base.apk"
            local_apk.write_bytes(b"apk-data")
            target = {"serial": "127.0.0.1:5555", "provider": "LDPlayer",
                      "version_code": 77, "version_name": "3.2.1",
                      "apk_paths": ["/data/app/pkg/base.apk"]}
            def adb(*args, **kwargs):
                if args[:3] == ("-s", "127.0.0.1:5555", "pull"):
                    Path(args[4]).write_bytes(b"apk-data")
                    return type("R", (), {"returncode": 0, "stdout": "pulled", "stderr": ""})()
                raise AssertionError(args)
            with patch.object(r, "runtime_root", return_value=root), \
                 patch.object(r, "list_local_adb_targets", return_value=[{"serial": target["serial"], "provider": "LDPlayer", "details": ""}]), \
                 patch.object(r, "package_version", return_value=target), \
                 patch.object(r, "_host_adb", side_effect=adb):
                result = r.extract_local_apk()
            settings = json.loads((root / "cache" / "antlegion" / "update-settings.json").read_text())
        self.assertEqual(result["source_serial"], "127.0.0.1:5555")
        self.assertEqual(settings["last_extracted_source_serial"], "127.0.0.1:5555")
        self.assertIsNone(settings.get("source_serial"))

    def test_vision_signal_never_bypasses_newer_version_comparison(self):
        settings = {"auto_update_enabled": True}
        report = {"update_available": False, "source": {"source": "remote", "version_code": 10},
                  "checked_at": 123, "update_status": "UP TO DATE"}
        with patch.object(r, "game_update_settings", return_value=settings), \
             patch.object(r, "save_game_update_settings", return_value=settings), \
             patch.object(r, "check_game_update", return_value=report), \
             patch.object(r, "_write_json_atomic") as write, \
             patch.object(r, "apply_game_update") as apply:
            result = r.sync_game_update(vision_update_required=True)
        self.assertFalse(result["applied"])
        self.assertTrue(result["vision_update_required"])
        apply.assert_not_called()
        write.assert_called_once()



    def test_update_check_falls_back_to_all_local_sources_when_remembered_source_is_offline(self):
        settings = {"source_serial": "127.0.0.1:5999", "auto_update_enabled": True}
        targets = [{"serial": "127.0.0.1:5555", "provider": "LDPlayer", "details": ""}]
        version = {"package": r.PACKAGE, "version_code": 25, "version_name": "2.5",
                   "serial": "127.0.0.1:5555", "apk_paths": ["/data/app/base.apk"]}
        with patch.object(r, "game_update_settings", return_value=settings), \
             patch.object(r, "list_local_adb_targets", return_value=targets), \
             patch.object(r, "package_version", return_value=version), \
             patch.object(r, "_base_game_metadata", return_value={"version_code": 20, "version_name": "2.0"}), \
             patch.object(r, "list_instances", return_value=[]), \
             patch.object(r, "time") as clock:
            clock.time.return_value = 123
            report = r.check_game_update()
        self.assertEqual(report["source"]["serial"], "127.0.0.1:5555")
        self.assertTrue(report["update_available"])



    def test_update_check_never_selects_a_build_older_than_the_highest_installed_target(self):
        settings = {"auto_update_enabled": True}
        targets = [{"serial": "127.0.0.1:5555", "provider": "LDPlayer", "details": ""}]
        source = {"package": r.PACKAGE, "version_code": 10, "version_name": "1.0",
                  "serial": "127.0.0.1:5555", "apk_paths": ["/data/app/base.apk"]}
        instances = [{
            "id": "old-instance", "name": "Older Guest", "running": False,
            "ant_legion_version_code": 8, "ant_legion_version_name": "0.8",
        }]
        with patch.object(r, "game_update_settings", return_value=settings):
            with patch.object(r, "list_local_adb_targets", return_value=targets):
                with patch.object(r, "package_version", return_value=source):
                    with patch.object(r, "_base_game_metadata", return_value={"version_code": 20, "version_name": "2.0"}):
                        with patch.object(r, "list_instances", return_value=instances):
                            report = r.check_game_update()
        self.assertEqual(report["source"]["version_code"], 10)
        self.assertFalse(report["update_available"])

    def test_multiplayer_groups_and_instance_group_persist(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(r, "runtime_root", return_value=Path(folder)):
            root = Path(folder) / "instances" / "nest-01"
            root.mkdir(parents=True)
            disk = root / "ant-legion.qcow2"
            disk.write_bytes(b"guest")
            (root / "instance.json").write_text(json.dumps({
                "id": "nest-01", "name": "Main Nest", "disk": str(disk),
                "adb_port": 5555, "created_at": 1,
            }), encoding="utf-8")
            created = r.create_group("Weekend Farms")
            moved = r.set_instance_group("nest-01", "Weekend Farms")
            stored = json.loads((root / "instance.json").read_text(encoding="utf-8"))
            self.assertIn("Weekend Farms", created["groups"])
            self.assertEqual(moved["group"], "Weekend Farms")
            self.assertEqual(stored["group"], "Weekend Farms")

    def test_instance_snapshot_creates_validated_stopped_backup(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(r, "runtime_root", return_value=Path(folder)):
            root = Path(folder) / "instances" / "nest-01"
            root.mkdir(parents=True)
            disk = root / "ant-legion.qcow2"
            disk.write_bytes(b"d" * (1024 * 1024))
            (root / "instance.json").write_text(json.dumps({
                "id": "nest-01", "name": "Main Nest", "disk": str(disk),
                "adb_port": 5555, "created_at": 1,
            }), encoding="utf-8")
            def fake_run(args, *unused, **kwargs):
                if args[1] == "convert":
                    Path(args[-1]).write_bytes(b"s" * (1024 * 1024))
                return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
            with patch.object(r, "qemu_img_binary", return_value="qemu-img"), patch.object(r, "_run", side_effect=fake_run):
                result = r.snapshot_instance("nest-01", "manual")
            self.assertTrue(result["success"])
            self.assertTrue(Path(result["path"]).is_file())
            self.assertEqual(len(r.instance_snapshots("nest-01")), 1)

    def test_snapshot_refuses_running_instance(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(r, "runtime_root", return_value=Path(folder)):
            root = Path(folder) / "instances" / "nest-01"
            root.mkdir(parents=True)
            disk = root / "ant-legion.qcow2"
            disk.write_bytes(b"d" * (1024 * 1024))
            (root / "qemu.pid").write_text(str(os.getpid()), encoding="ascii")
            (root / "instance.json").write_text(json.dumps({
                "id": "nest-01", "name": "Main Nest", "disk": str(disk),
                "adb_port": 5555, "created_at": 1,
            }), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "Stop the instance"):
                r.snapshot_instance("nest-01")

    def test_instance_eco_fps_is_bounded_to_ten_through_thirty(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(r, "runtime_root", return_value=Path(folder)):
            root = Path(folder) / "instances" / "nest-01"
            root.mkdir(parents=True)
            disk = root / "ant-legion.qcow2"
            disk.write_bytes(b"guest")
            (root / "instance.json").write_text(json.dumps({
                "id": "nest-01", "name": "Main Nest", "disk": str(disk),
                "adb_port": 5555, "created_at": 1,
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "between 10 and 30"):
                r.update_instance_settings("nest-01", eco_fps=9)
            result = r.update_instance_settings(
                "nest-01", eco_mode=True, eco_fps=25, mute_android_system=True,
                remember_window=True, window_geometry="540x960+20+20",
            )
            self.assertEqual(result["settings"]["eco_fps"], 25)
            self.assertTrue(result["settings"]["mute_android_system"])
            self.assertTrue(result["settings"]["eco_mode"])


    def test_auto_update_is_enabled_by_default_for_new_runtime_profiles(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(r, "runtime_root", return_value=Path(folder)):
            settings = r.game_update_settings()
        self.assertTrue(settings["auto_update_enabled"])


if __name__ == "__main__":
    unittest.main()
