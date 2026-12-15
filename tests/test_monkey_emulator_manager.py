import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import monkey_emulator_manager as manager


class MonkeyEmulatorManagerTests(unittest.TestCase):
    def test_install_engine_uses_bundled_runner_without_network(self):
        result = manager.install_engine()
        self.assertTrue(result["installed"])
        self.assertTrue(result["bundled"])
        self.assertTrue(Path(result["cli"]).is_file())
        self.assertEqual(result["source_commit"], manager.MONKEY_EMULATOR_ENGINE_COMMIT)
        self.assertNotIn("github.com", result["cli"])

    def test_run_cli_invokes_bundled_runner_with_current_python(self):
        completed = type("Completed", (), {"returncode": 0, "stdout": '{"ok": true}', "stderr": ""})()
        with patch.object(manager, "_cli_path", return_value=str(manager.BUNDLED_ENGINE_RUNNER)), \
             patch.object(manager, "run_hidden", return_value=completed) as run:
            result = manager.run_cli("status", timeout=45)
        self.assertTrue(result["ok"])
        argv = run.call_args.args[0]
        self.assertEqual(argv[:2], [sys.executable, str(manager.BUNDLED_ENGINE_RUNNER)])
        self.assertEqual(argv[2], "status")

    def test_https_base_provisioning_invokes_cli_with_expected_sha(self):
        digest = "a" * 64
        expected = {"path": "/runtime/base.qcow2", "sha256": digest, "verified": True}
        with patch.object(manager, "run_cli", return_value=expected) as run, \
             patch.object(manager, "probe_monkey_emulator", return_value={}):
            result = manager.provision_base(url="https://images.example.invalid/android.qcow2", sha256=digest)
        self.assertTrue(result["success"])
        run.assert_called_once_with("fetch-base-image", "--url", "https://images.example.invalid/android.qcow2", "--sha256", digest, timeout=1800)

    def test_http_download_is_rejected_before_cli(self):
        with patch.object(manager, "run_cli") as run:
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                manager.provision_base(url="http://images.example.invalid/android.qcow2", sha256="a" * 64)
        run.assert_not_called()

    def test_iso_is_explicitly_treated_as_installer_media(self):
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "android-installer.iso"
            image.write_bytes(b"iso-placeholder")
            with patch.object(manager, "run_cli") as run:
                with self.assertRaisesRegex(ValueError, "installer media"):
                    manager.provision_base(source_path=str(image), sha256="a" * 64)
            run.assert_not_called()

    def test_invalid_digest_rejected_before_cli(self):
        with patch.object(manager, "run_cli") as run:
            with self.assertRaisesRegex(ValueError, "64-character"):
                manager.provision_base(url="https://images.example.invalid/android.qcow2", sha256="bad")
        run.assert_not_called()

    def test_adb_path_reuses_monkeybot_discovery_and_updates_process_path(self):
        with tempfile.TemporaryDirectory() as folder:
            adb_dir = Path(folder) / "LDPlayer" / "LDPlayer9"
            adb_dir.mkdir(parents=True)
            adb = adb_dir / "adb.exe"
            adb.write_text("placeholder", encoding="utf-8")
            with patch.object(manager, "find_monkeybot_adb", return_value=str(adb)):
                found = manager._adb_path()
        self.assertEqual(found, str(adb.resolve()))
        self.assertIn(str(adb_dir.resolve()), os.environ["PATH"].split(os.pathsep))

    def test_qemu_paths_add_program_files_qemu_to_process_path(self):
        with tempfile.TemporaryDirectory() as folder:
            qemu_dir = Path(folder) / "qemu"
            qemu_dir.mkdir()
            qemu = qemu_dir / "qemu-system-x86_64.exe"
            qemu_img = qemu_dir / "qemu-img.exe"
            qemu.write_text("qemu", encoding="utf-8")
            qemu_img.write_text("qemu-img", encoding="utf-8")
            with patch.object(manager, "platform") as p, patch.dict(os.environ, {"ProgramFiles": folder}, clear=False):
                p.system.return_value = "Windows"
                found = manager._qemu_paths()
                self.assertIn(str(qemu_dir.resolve()), os.environ["PATH"].split(os.pathsep))
        self.assertEqual(found, (str(qemu), str(qemu_img)))

    def test_windows_setup_installs_qemu_with_winget_and_reuses_existing_adb(self):
        completed = type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        qemu = r"C:\Program Files\qemu\qemu-system-x86_64.exe"
        qemu_img = r"C:\Program Files\qemu\qemu-img.exe"
        adb = r"C:\LDPlayer\LDPlayer9\adb.exe"
        with patch.object(manager, "platform") as p, \
             patch.object(manager, "_qemu_paths", side_effect=[(None, None), (qemu, qemu_img)]), \
             patch.object(manager, "_adb_path", return_value=adb), \
             patch.object(manager.shutil, "which", side_effect=lambda name: "C:\\Windows\\winget.exe" if name == "winget" else None), \
             patch.object(manager, "run_hidden", return_value=completed) as run:
            p.system.return_value = "Windows"
            result = manager.install_qemu()
        self.assertTrue(result["installed"])
        self.assertTrue(result["engine"]["bundled"])
        self.assertEqual(result["qemu"], qemu)
        self.assertEqual(result["adb"], adb)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0], ["winget", "install", "-e", "--id", "SoftwareFreedomConservancy.QEMU", "--accept-source-agreements", "--accept-package-agreements"])

    def test_linux_setup_uses_requested_apt_qemu_packages(self):
        completed = type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        with patch.object(manager, "platform") as p, \
             patch.object(manager, "_qemu_paths", side_effect=[(None, None), ("/usr/bin/qemu-system-x86_64", "/usr/bin/qemu-img")]), \
             patch.object(manager, "_adb_path", return_value="/usr/bin/adb"), \
             patch.object(manager.shutil, "which", side_effect=lambda name: "/usr/bin/apt-get" if name == "apt-get" else None), \
             patch.object(manager.os, "geteuid", return_value=0, create=True), \
             patch.object(manager, "run_hidden", return_value=completed) as run:
            p.system.return_value = "Linux"
            result = manager.install_qemu()
        self.assertTrue(result["installed"])
        self.assertEqual(run.call_args.args[0], ["apt-get", "install", "-y", "qemu-system-x86", "qemu-utils"])

    def test_qemu_setup_does_not_fail_or_install_duplicate_adb_when_none_is_found(self):
        with patch.object(manager, "_qemu_paths", return_value=("/usr/bin/qemu-system-x86_64", "/usr/bin/qemu-img")), \
             patch.object(manager, "_adb_path", return_value=None):
            result = manager.install_qemu()
        self.assertTrue(result["installed"])
        self.assertIsNone(result["adb"])

    def test_launch_uses_single_default_profile_and_vnc_framebuffer(self):
        expected = {"id": "emu-1", "boot_verified": True, "serial": "127.0.0.1:5555"}
        with patch.object(manager, "run_cli", return_value=expected) as run, \
             patch.object(manager, "probe_monkey_emulator", return_value={"runtime_status": "ready"}):
            result = manager.launch()
        self.assertTrue(result["success"])
        run.assert_called_once_with("launch", "--name", "MonkeyEmu-01", "--adb-port", "5555", "--vnc-port", "5901", "--display", "auto", "--boot-timeout", "300", timeout=480)

    def test_invalid_instance_name_is_rejected_before_cli(self):
        with patch.object(manager, "run_cli") as run:
            with self.assertRaisesRegex(ValueError, "safe"):
                manager.launch(name="../../bad")
        run.assert_not_called()



    def test_extract_local_apk_installs_only_a_newer_matching_adb_source(self):
        serial = "127.0.0.1:5555"
        extracted = {"source_serial": serial, "version_code": 12, "apk_paths": ["/cache/base.apk"]}
        report = {"update_available": True, "source": {"serial": serial, "version_code": 12}}
        applied = {"applied": True, "version_code": 12}
        with patch.object(manager, "_adb_path", return_value="/usr/bin/adb"), \
             patch.object(manager, "run_cli", side_effect=[extracted, report, applied]) as run, \
             patch.object(manager, "probe_monkey_emulator", return_value={}):
            result = manager.extract_local_apk(serial=serial, install=True)
        self.assertTrue(result["result"]["update"]["applied"])
        self.assertEqual(run.call_args_list[0].args, ("extract-apk", "--serial", serial))
        self.assertEqual(run.call_args_list[1].args, ("check-update", "--serial", serial))
        self.assertEqual(run.call_args_list[2].args, ("sync-game-update", "--serial", serial, "--apply"))

    def test_extract_local_apk_never_applies_an_older_or_non_candidate_build(self):
        serial = "127.0.0.1:5555"
        extracted = {"source_serial": serial, "version_code": 10, "apk_paths": ["/cache/base.apk"]}
        report = {"update_available": False, "source": {"serial": serial, "version_code": 10}}
        with patch.object(manager, "_adb_path", return_value="/usr/bin/adb"), \
             patch.object(manager, "run_cli", side_effect=[extracted, report]) as run, \
             patch.object(manager, "probe_monkey_emulator", return_value={}):
            result = manager.extract_local_apk(serial=serial, install=True)
        self.assertFalse(result["result"]["update"]["applied"])
        self.assertEqual(result["result"]["update"]["reason"], "no_newer_verified_local_source")
        self.assertEqual(run.call_count, 2)

    def test_update_sync_passes_settings_and_apply_flags_to_cli(self):
        with patch.object(manager, "_adb_path", return_value="/usr/bin/adb"), \
             patch.object(manager, "run_cli", return_value={"success": True, "auto_update_enabled": True}) as run, \
             patch.object(manager, "probe_monkey_emulator", return_value={}):
            result = manager.sync_game_update(
                auto_update_enabled=True,
                source_serial="127.0.0.1:5555",
                update_url="https://updates.example.invalid/manifest.json",
                update_sha256="a" * 64,
                update_version_code=99,
                update_version_name="9.9",
                apply=True,
            )
        self.assertTrue(result["success"])
        self.assertEqual(run.call_args.args, (
            "sync-game-update", "--serial", "127.0.0.1:5555",
            "--auto-update-enabled", "true",
            "--update-url", "https://updates.example.invalid/manifest.json",
            "--update-sha256", "a" * 64,
            "--update-version-code", "99",
            "--update-version-name", "9.9", "--apply",
        ))
        self.assertEqual(run.call_args.kwargs["timeout"], 1800)

    def test_extract_local_apk_rejects_unsafe_adb_serial(self):
        with patch.object(manager, "_adb_path", return_value="/usr/bin/adb"), patch.object(manager, "run_cli") as run:
            with self.assertRaisesRegex(ValueError, "serial is invalid"):
                manager.extract_local_apk(serial="../escape")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
