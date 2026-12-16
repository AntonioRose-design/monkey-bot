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
            with self.assertRaisesRegex(ValueError, "64 hexadecimal"):
                manager.provision_base(url="https://images.example.invalid/android.qcow2", sha256="bad")
        run.assert_not_called()

    def test_local_disk_import_computes_digest_without_user_supplied_hash(self):
        with tempfile.TemporaryDirectory() as folder:
            disk = Path(folder) / "android.qcow2"
            disk.write_bytes(b"x" * 1024)
            with patch.object(manager, "run_cli", return_value={"verified": True, "sha256": "a" * 64}) as run, \
                 patch.object(manager, "probe_monkey_emulator", return_value={}):
                result = manager.provision_base(source_path=str(disk))
            self.assertTrue(result["success"])
            self.assertEqual(run.call_args.args, ("fetch-base-image", "--import", str(disk.resolve())))
            self.assertNotIn("--sha256", run.call_args.args)

    def test_remote_disk_uses_manifest_when_sha_is_not_entered(self):
        with patch.object(manager, "run_cli", return_value={"verified": True}) as run, \
             patch.object(manager, "probe_monkey_emulator", return_value={}):
            result = manager.provision_base(
                url="https://images.example.invalid/android.qcow2",
                manifest_url="https://images.example.invalid/manifest.json",
            )
        self.assertTrue(result["success"])
        self.assertEqual(run.call_args.args, (
            "fetch-base-image", "--url", "https://images.example.invalid/android.qcow2",
            "--manifest-url", "https://images.example.invalid/manifest.json",
        ))

    def test_remote_disk_still_rejects_http_checksum_manifest(self):
        with patch.object(manager, "run_cli") as run:
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                manager.provision_base(
                    url="https://images.example.invalid/android.qcow2",
                    manifest_url="http://images.example.invalid/manifest.json",
                )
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


    def test_run_cli_allows_long_game_update_operations(self):
        completed = type("Completed", (), {"returncode": 0, "stdout": '{"success": true}', "stderr": ""})()
        with patch.object(manager, "_cli_path", return_value=str(manager.BUNDLED_ENGINE_RUNNER)), \
             patch.object(manager, "run_hidden", return_value=completed) as run:
            manager.run_cli("sync-game-update", timeout=7200)
        self.assertEqual(run.call_args.kwargs["timeout"], 7200)



    def test_auto_provision_enrolls_both_heartbeat_agents_only_after_verified_runtime(self):
        ready = {
            "stage": "ready", "runtime_verified": True, "instance_id": "farm-1",
            "readiness": {"runtime_status": "ready", "instances": [{"id": "farm-1", "adb_port": 5557}]},
            "message": "Runtime verified.",
        }
        host_agent = {"registered": True, "service_registered": True, "credential_storage": "os-vault"}
        android_agent = {"success": True, "deployment_mode": "host-side-adb-monitor-service",
                         "watchdog_enabled": True, "credential_storage": "os-vault"}
        with patch.object(manager, "install_qemu", return_value={"installed": True}), \
             patch.object(manager, "run_cli", return_value=ready), \
             patch.object(manager, "register_host_heartbeat_agent", return_value=host_agent) as host, \
             patch.object(manager, "deploy_android_agent", return_value=android_agent) as android:
            result = manager.auto_provision_all(api_token="desktop-session-token")
        self.assertTrue(result["success"])
        self.assertEqual(result["host_heartbeat"], host_agent)
        self.assertEqual(result["android_runtime_agent"], android_agent)
        host.assert_called_once_with("farm-1", api_token="desktop-session-token")
        android.assert_called_once_with(
            instance_id="farm-1", serial="127.0.0.1:5557",
            watchdog=True, api_token="desktop-session-token",
        )

    def test_auto_provision_does_not_install_heartbeat_agents_before_runtime_verification(self):
        not_ready = {
            "stage": "android_base_ready", "runtime_verified": False,
            "readiness": {"instances": []}, "message": "Manual install is still required.",
        }
        with patch.object(manager, "install_qemu", return_value={"installed": True}), \
             patch.object(manager, "run_cli", return_value=not_ready), \
             patch.object(manager, "register_host_heartbeat_agent") as host, \
             patch.object(manager, "deploy_android_agent") as android:
            result = manager.auto_provision_all()
        self.assertFalse(result["success"])
        self.assertIsNone(result["host_heartbeat"])
        self.assertIsNone(result["android_runtime_agent"])
        host.assert_not_called()
        android.assert_not_called()


    def test_progress_cli_stream_forwards_phase_events_and_parses_final_json(self):
        class FakeProcess:
            def __init__(self):
                self.stdout = iter([
                    '@@MONKEY_PROGRESS {"stage":"extract_kernel","progress":12,"message":"Extracting boot kernel"}\n',
                    '@@MONKEY_PROGRESS {"stage":"format_disk","progress":28,"message":"Formatting virtual disk"}\n',
                    '{"stage":"ready","runtime_verified":true}\n',
                ])
                self.returncode = 0
            def poll(self):
                return self.returncode
            def wait(self, timeout=None):
                return self.returncode

        events = []
        process = FakeProcess()
        with patch.object(manager, "_cli_path", return_value=str(manager.BUNDLED_ENGINE_RUNNER)), \
             patch.object(manager.subprocess, "Popen", return_value=process) as popen:
            result = manager.run_cli_with_progress(
                "auto-provision-all", "--stream-progress",
                progress_callback=lambda stage, percent, message: events.append((stage, percent, message)),
            )
        self.assertEqual(result["stage"], "ready")
        self.assertEqual([event[0] for event in events], ["extract_kernel", "format_disk"])
        self.assertEqual(popen.call_args.args[0][-2:], ["auto-provision-all", "--stream-progress"])

    def test_smoke_test_host_preserves_structured_failure_diagnostics(self):
        expected = {
            "ok": False,
            "checks": [{"name": "adb", "ok": False, "message": "Install platform-tools."}],
        }
        with patch.object(manager, "run_cli", return_value=expected) as run:
            result = manager.smoke_test_host()
        self.assertEqual(result, expected)
        run.assert_called_once_with("smoke-test-host", timeout=1800, allow_nonzero=True)

    def test_smoke_test_host_can_skip_heartbeat_checks(self):
        with patch.object(manager, "run_cli", return_value={"ok": True}) as run:
            result = manager.smoke_test_host(skip_heartbeats=True)
        self.assertTrue(result["ok"])
        run.assert_called_once_with("smoke-test-host", "--skip-heartbeats",
                                    timeout=1800, allow_nonzero=True)

if __name__ == "__main__":
    unittest.main()
