import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app


class MonkeyEmulatorHostApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        os.environ["MONKEY_BOT_DB"] = str(self.root / "test.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "test-only-token"
        self.context = TestClient(app, headers={"Authorization": "Bearer test-only-token"})
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp.cleanup()

    def test_allowed_accountmaster_private_network_preflight_returns_permission_header(self):
        response = self.client.options(
            "/api/monkey-emulator/launch",
            headers={
                "Origin": "https://accountmaster.pages.dev",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
                "Access-Control-Request-Private-Network": "true",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("access-control-allow-origin"), "https://accountmaster.pages.dev")
        self.assertEqual(response.headers.get("access-control-allow-private-network"), "true")

    def test_upload_preflight_allows_digest_and_filename_headers(self):
        response = self.client.options(
            "/api/monkey-emulator/provision-base",
            headers={
                "Origin": "https://accountmaster.pages.dev",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type,x-content-sha256,x-file-name",
                "Access-Control-Request-Private-Network": "true",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("access-control-allow-origin"), "https://accountmaster.pages.dev")
        self.assertEqual(response.headers.get("access-control-allow-private-network"), "true")
        allowed = response.headers.get("access-control-allow-headers", "").lower()
        self.assertIn("x-content-sha256", allowed)
        self.assertIn("x-file-name", allowed)

    def test_install_qemu_endpoint_invokes_host_manager(self):
        with patch("app.main.monkey_emulator_manager.install_qemu", return_value={"installed": True, "qemu": "/usr/bin/qemu-system-x86_64"}):
            response = self.client.post("/api/monkey-emulator/install-qemu")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["installed"])

    def test_provision_base_endpoint_accepts_verified_https_disk_metadata(self):
        payload = {"url": "https://images.example.invalid/android-x86_64.qcow2", "sha256": "a" * 64}
        with patch("app.main.monkey_emulator_manager.provision_base", return_value={"success": True, "result": {"verified": True}}) as provision:
            response = self.client.post("/api/monkey-emulator/provision-base", json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["result"]["verified"])
        provision.assert_called_once_with(source_path=None, url=payload["url"], sha256=payload["sha256"])

    def test_provision_base_binary_upload_requires_and_preserves_expected_sha(self):
        staged = self.root / "android.qcow2"
        staged.write_bytes(b"qcow2-test" * 256)
        digest = "b" * 64
        with patch("app.main.monkey_emulator_manager.stage_upload", new=AsyncMock(return_value=(staged, digest, "android.qcow2"))), \
             patch("app.main.monkey_emulator_manager.provision_base", return_value={"success": True, "result": {"verified": True}}) as provision:
            response = self.client.post(
                "/api/monkey-emulator/provision-base?filename=android.qcow2",
                content=b"uploaded-image-payload",
                headers={"Content-Type": "application/octet-stream", "X-Content-SHA256": digest},
            )
        self.assertEqual(response.status_code, 200)
        provision.assert_called_once_with(source_path=str(staged), sha256=digest)
        self.assertFalse(staged.exists())

    def test_install_apk_upload_uses_manager_and_removes_temporary_file(self):
        staged = self.root / "ant-legion.apk"
        staged.write_bytes(b"apk-test" * 256)
        with patch("app.main.monkey_emulator_manager.stage_upload", new=AsyncMock(return_value=(staged, "c" * 64, "ant-legion.apk"))), \
             patch("app.main.monkey_emulator_manager.install_apk", return_value={"success": True, "instance_id": "emu-1", "result": {"package": "com.global.antgame"}}) as install:
            response = self.client.post(
                "/api/monkey-emulator/install-apk?filename=ant-legion.apk",
                content=b"apk-upload-payload",
                headers={"Content-Type": "application/octet-stream"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"]["package"], "com.global.antgame")
        install.assert_called_once_with(str(staged), None)
        self.assertFalse(staged.exists())

    def test_launch_creates_runtime_and_links_verified_adb_to_fleet(self):
        launched = {
            "success": True,
            "result": {"id": "emu-1", "boot_verified": True, "serial": "127.0.0.1:5555", "runtime_verified": True},
            "readiness": {"android_boot_verified": True},
        }
        with patch("app.main.monkey_emulator_manager.launch", return_value=launched) as launch, \
             patch("app.main.connect_adb_device", return_value="connected") as connect, \
             patch("app.main.discover_and_register_instances", return_value={"supported": True, "discovered": 1, "instances": []}) as discover:
            response = self.client.post("/api/monkey-emulator/launch", json={})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["adb_link"]["connected"])
        self.assertEqual(response.json()["adb_link"]["serial"], "127.0.0.1:5555")
        launch.assert_called_once_with(name="MonkeyEmu-01", adb_port=5555, vnc_port=5901, display="auto", boot_timeout=300)
        connect.assert_called_once_with("127.0.0.1:5555")
        discover.assert_called_once_with()

    def test_launch_does_not_link_adb_when_guest_boot_is_unverified(self):
        launched = {"success": True, "result": {"id": "emu-1", "boot_verified": False}, "readiness": {}}
        with patch("app.main.monkey_emulator_manager.launch", return_value=launched), \
             patch("app.main.connect_adb_device") as connect:
            response = self.client.post("/api/monkey-emulator/launch", json={})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["adb_link"])
        connect.assert_not_called()



    def test_sync_rejects_http_and_unpinned_direct_apk_sources(self):
        with patch("app.main.monkey_emulator_manager.sync_game_update") as sync:
            insecure = self.client.post("/api/monkey-emulator/sync-game-update", json={
                "update_url": "http://updates.example.invalid/manifest.json",
            })
            unpinned = self.client.post("/api/monkey-emulator/sync-game-update", json={
                "update_url": "https://updates.example.invalid/game.apk",
            })
        self.assertEqual(insecure.status_code, 400)
        self.assertEqual(unpinned.status_code, 400)
        sync.assert_not_called()

    def test_sync_accepts_https_json_manifest_without_a_direct_file_digest(self):
        expected = {"success": True, "result": {"auto_update_enabled": True}}
        with patch("app.main.monkey_emulator_manager.sync_game_update", return_value=expected) as sync:
            response = self.client.post("/api/monkey-emulator/sync-game-update", json={
                "auto_update_enabled": True,
                "update_url": "https://updates.example.invalid/manifest.json",
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(sync.call_args.kwargs["update_url"], "https://updates.example.invalid/manifest.json")


if __name__ == "__main__":
    unittest.main()
