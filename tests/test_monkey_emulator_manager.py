import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import monkey_emulator_manager as manager


class MonkeyEmulatorManagerTests(unittest.TestCase):
    def test_https_base_provisioning_invokes_cli_with_expected_sha(self):
        digest = "a" * 64
        expected = {"path": "/runtime/base.qcow2", "sha256": digest, "verified": True}
        with patch.object(manager, "run_cli", return_value=expected) as run:
            result = manager.provision_base(url="https://images.example.invalid/android.qcow2", sha256=digest)
        self.assertTrue(result["success"])
        run.assert_called_once_with(
            "fetch-base-image", "--url", "https://images.example.invalid/android.qcow2",
            "--sha256", digest, timeout=1800,
        )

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

    def test_install_engine_reuses_discoverable_cli(self):
        with patch.object(manager, "probe_monkey_emulator", return_value={"cli_path": "/opt/monkey-emu"}):
            result = manager.install_engine()
        self.assertTrue(result["installed"])
        self.assertTrue(result["already_present"])
        self.assertEqual(result["cli"], "/opt/monkey-emu")

    def test_install_qemu_returns_engine_cli_and_qemu_paths_when_preinstalled(self):
        with patch.object(manager, "install_engine", return_value={"installed": True, "cli": "/opt/monkey-emu"}), \
             patch.object(manager, "_qemu_paths", return_value=("/usr/bin/qemu-system-x86_64", "/usr/bin/qemu-img")), \
             patch.object(manager, "_adb_path", return_value="/usr/bin/adb"):
            result = manager.install_qemu()
        self.assertTrue(result["installed"])
        self.assertTrue(result["already_present"])
        self.assertEqual(result["engine"]["cli"], "/opt/monkey-emu")
        self.assertEqual(result["qemu_img"], "/usr/bin/qemu-img")

    def test_windows_setup_installs_qemu_and_android_platform_tools(self):
        completed = type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        with patch.object(manager, "platform") as platform_mock, \
             patch.object(manager, "install_engine", return_value={"installed": True, "cli": r"C:\\Users\\test\\.monkey-emulator\\venv\\Scripts\\monkey-emu.exe"}), \
             patch.object(manager, "_qemu_paths", side_effect=[
                 (None, None),
                 (r"C:\\Program Files\\qemu\\qemu-system-x86_64.exe", r"C:\\Program Files\\qemu\\qemu-img.exe"),
                 (r"C:\\Program Files\\qemu\\qemu-system-x86_64.exe", r"C:\\Program Files\\qemu\\qemu-img.exe"),
             ]), \
             patch.object(manager, "_adb_path", side_effect=[None, None, r"C:\\Android\\platform-tools\\adb.exe"]), \
             patch.object(manager.shutil, "which", return_value="C:\\Windows\\winget.exe"), \
             patch.object(manager, "run_hidden", return_value=completed) as run_hidden:
            platform_mock.system.return_value = "Windows"
            result = manager.install_qemu()
        self.assertTrue(result["installed"])
        self.assertEqual(result["adb"], r"C:\\Android\\platform-tools\\adb.exe")
        self.assertEqual(run_hidden.call_count, 2)
        commands = [call.args[0] for call in run_hidden.call_args_list]
        self.assertIn("SoftwareFreedomConservancy.QEMU", commands[0])
        self.assertIn("--silent", commands[0])
        self.assertIn("Google.PlatformTools", commands[1])
        self.assertIn("--silent", commands[1])

    def test_launch_uses_single_default_profile_and_vnc_framebuffer(self):
        expected = {"id": "emu-1", "boot_verified": True, "serial": "127.0.0.1:5555"}
        with patch.object(manager, "run_cli", return_value=expected) as run, \
             patch.object(manager, "probe_monkey_emulator", return_value={"runtime_status": "ready"}):
            result = manager.launch()
        self.assertTrue(result["success"])
        run.assert_called_once_with(
            "launch", "--name", "MonkeyEmu-01", "--adb-port", "5555",
            "--vnc-port", "5901", "--display", "auto", "--boot-timeout", "300",
            timeout=480,
        )

    def test_invalid_instance_name_is_rejected_before_cli(self):
        with patch.object(manager, "run_cli") as run:
            with self.assertRaisesRegex(ValueError, "safe"):
                manager.launch(name="../../bad")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
