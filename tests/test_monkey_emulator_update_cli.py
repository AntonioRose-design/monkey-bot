from pathlib import Path
import sys

_VENDOR_ROOT = Path(__file__).resolve().parents[1] / "app" / "vendor" / "monkey_emulator"
if str(_VENDOR_ROOT) not in sys.path:
    sys.path.insert(0, str(_VENDOR_ROOT))

import contextlib
import io
import json
import unittest
from unittest.mock import patch

from engine import ant_legion_cli as cli


class AntLegionCliTests(unittest.TestCase):
    def run_cli(self, argv):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = cli.main(argv)
        return status, json.loads(output.getvalue())

    def test_install_qemu_command_uses_bootstrap_installer(self):
        with patch.object(cli.bootstrap, "install_qemu", return_value={"installed": True, "qemu": "/usr/bin/qemu-system-x86_64"}) as install:
            status, result = self.run_cli(["install-qemu"])
        self.assertEqual(status, 0)
        self.assertTrue(result["installed"])
        install.assert_called_once_with()

    def test_fetch_base_image_download_requires_digest_and_calls_bootstrap(self):
        digest = "a" * 64
        expected = {"path": "/runtime/base.qcow2", "sha256": digest}
        with patch.object(cli.bootstrap, "fetch_base", return_value=expected) as fetch:
            status, result = self.run_cli(["fetch-base-image", "--url", "https://images.example.invalid/android.qcow2", "--sha256", digest])
        self.assertEqual(status, 0)
        self.assertEqual(result["sha256"], digest)
        fetch.assert_called_once_with("https://images.example.invalid/android.qcow2", digest)

    def test_fetch_base_image_import_dispatches_to_verified_local_import(self):
        digest = "b" * 64
        expected = {"path": "/runtime/base.qcow2", "sha256": digest}
        with patch.object(cli.bootstrap, "import_base", return_value=expected) as importer:
            status, result = self.run_cli(["fetch-base-image", "--import", "/tmp/android.img", "--sha256", digest])
        self.assertEqual(status, 0)
        importer.assert_called_once_with("/tmp/android.img", digest)

    def test_bootstrap_installs_host_and_verifies_existing_image(self):
        host_status = {"qemu": "/usr/bin/qemu-system-x86_64", "qemu_img": "/usr/bin/qemu-img"}
        image_status = {"verified": True, "path": "/runtime/base.qcow2"}
        with patch.object(cli.bootstrap, "status", side_effect=[host_status, image_status]) as status_probe:
            status, result = self.run_cli(["bootstrap"])
        self.assertEqual(status, 0)
        self.assertEqual(result["host"], host_status)
        self.assertEqual(result["image"], image_status)
        self.assertEqual(status_probe.call_count, 2)

    def test_launch_creates_default_instance_then_boots_and_launches_game(self):
        created = {"id": "emu-01", "name": "MonkeyEmu-01"}
        started = {"id": "emu-01", "boot_verified": True, "runtime_verified": True}
        with patch.object(cli.runtime, "list_instances", return_value=[]), \
             patch.object(cli.runtime, "create", return_value=created) as create, \
             patch.object(cli.runtime, "start", return_value=started) as start:
            status, result = self.run_cli(["launch"])
        self.assertEqual(status, 0)
        self.assertTrue(result["boot_verified"])
        create.assert_called_once_with("MonkeyEmu-01", 5555, 5901, "auto")
        start.assert_called_once_with("emu-01", 240, True)

    def test_launch_reuses_existing_default_instance(self):
        existing = {"id": "emu-01", "name": "MonkeyEmu-01"}
        with patch.object(cli.runtime, "list_instances", return_value=[existing]), \
             patch.object(cli.runtime, "create") as create, \
             patch.object(cli.runtime, "start", return_value={"id": "emu-01", "boot_verified": False}) as start:
            status, result = self.run_cli(["launch", "--display", "sdl", "--vnc-port", "5902"])
        self.assertEqual(status, 0)
        create.assert_not_called()
        start.assert_called_once_with("emu-01", 240, True)

    def test_launch_uses_running_guest_and_foregrounds_game_without_restarting_qemu(self):
        existing = {"id": "emu-01", "name": "MonkeyEmu-01", "running": True, "pid": 4321}
        boot = {"id": "emu-01", "serial": "127.0.0.1:5555", "boot_verified": True}
        game = {"id": "emu-01", "package": "com.global.antgame", "verified": True}
        current = {"runtime_verified": True}
        with patch.object(cli.runtime, "list_instances", return_value=[existing]), \
             patch.object(cli.runtime, "create") as create, \
             patch.object(cli.runtime, "start") as start, \
             patch.object(cli.runtime, "wait_for_boot", return_value=boot) as wait, \
             patch.object(cli.runtime, "launch_ant_legion", return_value=game) as launch_game, \
             patch.object(cli.runtime, "_find", return_value=current), \
             patch.object(cli.runtime, "host_accelerator", return_value=("kvm", True)):
            status, result = self.run_cli(["launch"])
        self.assertEqual(status, 0)
        self.assertTrue(result["runtime_verified"])
        self.assertTrue(result["game"]["verified"])
        create.assert_not_called()
        start.assert_not_called()
        wait.assert_called_once_with("emu-01", timeout=240)
        launch_game.assert_called_once_with("emu-01")



    def test_extract_apk_only_applies_a_newer_matching_local_source(self):
        extracted = {"package": "com.global.antgame", "version_code": 12,
                     "version_name": "1.2", "source_serial": "127.0.0.1:5555",
                     "apk_paths": ["/cache/base.apk"]}
        report = {"update_available": True, "source": {
            "serial": "127.0.0.1:5555", "version_code": 12,
        }}
        applied = {"success": True, "applied": True}
        with patch.object(cli.runtime, "extract_local_apk", return_value=extracted) as extract, \
             patch.object(cli.runtime, "check_game_update", return_value=report) as check, \
             patch.object(cli.runtime, "sync_game_update", return_value=applied) as sync:
            status, result = self.run_cli(["extract-apk", "--serial", "127.0.0.1:5555", "--install"])
        self.assertEqual(status, 0)
        self.assertTrue(result["update"]["applied"])
        extract.assert_called_once_with("127.0.0.1:5555")
        check.assert_called_once_with("127.0.0.1:5555")
        sync.assert_called_once_with(source_serial="127.0.0.1:5555", apply=True)

    def test_extract_apk_does_not_downgrade_from_an_older_local_source(self):
        extracted = {"package": "com.global.antgame", "version_code": 10,
                     "source_serial": "127.0.0.1:5555", "apk_paths": ["/cache/base.apk"]}
        report = {"update_available": False, "source": {
            "serial": "127.0.0.1:5555", "version_code": 10,
        }}
        with patch.object(cli.runtime, "extract_local_apk", return_value=extracted), \
             patch.object(cli.runtime, "check_game_update", return_value=report), \
             patch.object(cli.runtime, "sync_game_update") as sync:
            status, result = self.run_cli(["extract-apk", "--install"])
        self.assertEqual(status, 0)
        self.assertFalse(result["update"]["applied"])
        self.assertEqual(result["update"]["reason"], "no_newer_verified_local_source")
        sync.assert_not_called()

    def test_check_update_is_read_only_without_apply_flag(self):
        expected = {"update_available": True, "source": {"version_code": 20}}
        with patch.object(cli.runtime, "check_game_update", return_value=expected) as check, \
             patch.object(cli.runtime, "sync_game_update") as sync:
            status, result = self.run_cli(["check-update", "--serial", "emulator-5554"])
        self.assertEqual(status, 0)
        self.assertTrue(result["update_available"])
        check.assert_called_once_with("emulator-5554")
        sync.assert_not_called()

    def test_sync_game_update_persists_toggle_and_dispatches_update(self):
        expected = {"success": True, "auto_update_enabled": True}
        with patch.object(cli.runtime, "sync_game_update", return_value=expected) as sync:
            status, result = self.run_cli(["sync-game-update", "--auto-update-enabled", "true", "--apply"])
        self.assertEqual(status, 0)
        self.assertTrue(result["auto_update_enabled"])
        self.assertEqual(sync.call_args.kwargs["auto_update_enabled"], True)
        self.assertTrue(sync.call_args.kwargs["apply"])


if __name__ == "__main__":
    unittest.main()
