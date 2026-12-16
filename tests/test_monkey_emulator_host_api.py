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

    def test_smoke_test_endpoint_requires_authenticated_desktop_session(self):
        unauthenticated = TestClient(app)
        response = unauthenticated.post("/api/monkey-emulator/smoke-test-host", json={})
        self.assertEqual(response.status_code, 401)

    def test_smoke_test_endpoint_queues_and_returns_structured_diagnostics(self):
        expected = {
            "ok": False,
            "checks": [{"name": "adb", "ok": False, "message": "Install Android platform-tools."}],
            "warnings": [],
        }
        with patch("app.main.monkey_emulator_manager.smoke_test_host", return_value=expected) as smoke:
            queued = self.client.post("/api/monkey-emulator/smoke-test-host", json={"skip_heartbeats": True})
            self.assertEqual(queued.status_code, 202)
            job_id = queued.json()["job_id"]
            status = self.client.get(f"/api/monkey-emulator/smoke-test-host/{job_id}")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()["state"], "needs_action")
        self.assertEqual(status.json()["result"], expected)
        smoke.assert_called_once_with(skip_heartbeats=True)

    def test_smoke_test_endpoint_rejects_non_boolean_skip_heartbeats(self):
        response = self.client.post(
            "/api/monkey-emulator/smoke-test-host",
            json={"skip_heartbeats": "yes"},
        )
        self.assertEqual(response.status_code, 400)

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
        provision.assert_called_once_with(source_path=None, url=payload["url"], sha256=payload["sha256"], manifest_url=None)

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


    def test_game_update_endpoint_is_read_only_and_returns_version_comparison(self):
        expected = {"update_available": True, "update_status": "UPDATE AVAILABLE",
                    "current_version": {"version_code": 10}, "source": {"version_code": 11}}
        with patch("app.main._monkey_emulator_cli", return_value=expected) as run:
            response = self.client.get("/api/monkey-emulator/game-update")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["update_available"])
        run.assert_called_once_with("check-update", timeout=120)

    def test_extract_local_apk_endpoint_defaults_to_install_shared_base(self):
        expected = {"version_code": 11, "version_name": "1.1", "apk_paths": ["/cache/base.apk"]}
        with patch("app.main._monkey_emulator_action", return_value={"success": True, "result": expected}) as run:
            response = self.client.post("/api/monkey-emulator/extract-local-apk", json={"serial": "127.0.0.1:5555"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"]["version_code"], 11)
        run.assert_called_once_with("extract-apk", "--serial", "127.0.0.1:5555", "--install", timeout=7200)

    def test_extract_local_apk_can_cache_without_updating_shared_base(self):
        with patch("app.main._monkey_emulator_action", return_value={"success": True}) as run:
            response = self.client.post("/api/monkey-emulator/extract-local-apk", json={"install": False})
        self.assertEqual(response.status_code, 200)
        run.assert_called_once_with("extract-apk", timeout=7200)

    def test_sync_game_update_persists_opt_in_toggle_and_source_configuration(self):
        with patch("app.main._monkey_emulator_action", return_value={"success": True, "result": {"auto_update_enabled": True}}) as run:
            response = self.client.post("/api/monkey-emulator/sync-game-update", json={
                "auto_update_enabled": True,
                "update_url": "https://updates.example.invalid/manifest.json",
                "update_sha256": "a" * 64,
            })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        run.assert_called_once_with(
            "sync-game-update", "--auto-update-enabled", "true",
            "--update-url", "https://updates.example.invalid/manifest.json",
            "--update-sha256", "a" * 64, timeout=7200,
        )

    def test_sync_game_update_adds_vision_signal_only_when_update_is_opted_in(self):
        detected = {"detected": True, "phrase": "Update Required"}
        with patch("app.vision_intelligence_v5.detect_ant_legion_update_required", return_value=detected), \
             patch("app.main._monkey_emulator_action", return_value={"success": True}) as run:
            response = self.client.post("/api/monkey-emulator/sync-game-update", json={
                "auto_update_enabled": True, "vision_check": True, "instance_id": "emu-1"
            })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["vision_detection"]["detected"])
        run.assert_called_once_with(
            "sync-game-update", "--auto-update-enabled", "true",
            "--vision-update-required", timeout=7200,
        )




    def test_provision_base_json_accepts_missing_digest_and_manifest_url(self):
        with patch("app.main.monkey_emulator_manager.provision_base",
                   return_value={"success": True, "result": {"verified": True}}) as provision:
            response = self.client.post("/api/monkey-emulator/provision-base", json={
                "url": "https://images.example.invalid/android-x86_64.qcow2",
                "manifest_url": "https://images.example.invalid/manifest.json",
            })
        self.assertEqual(response.status_code, 200)
        provision.assert_called_once_with(
            source_path=None,
            url="https://images.example.invalid/android-x86_64.qcow2",
            sha256=None,
            manifest_url="https://images.example.invalid/manifest.json",
        )

    def test_provision_base_upload_computes_checksum_without_header(self):
        staged = self.root / "android.qcow2"
        staged.write_bytes(b"qcow2-test" * 256)
        digest = "c" * 64
        with patch("app.main.monkey_emulator_manager.stage_upload", new=AsyncMock(return_value=(staged, digest, "android.qcow2"))), \
             patch("app.main.monkey_emulator_manager.provision_base", return_value={"success": True}) as provision:
            response = self.client.post(
                "/api/monkey-emulator/provision-base?filename=android.qcow2",
                content=b"uploaded-disk-payload",
                headers={"Content-Type": "application/octet-stream"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["uploaded_sha256"], digest)
        provision.assert_called_once_with(source_path=str(staged), sha256=digest)
        self.assertFalse(staged.exists())

    def test_instance_manager_routes_list_groups_and_settings(self):
        with patch("app.main._monkey_emulator_cli", return_value={"groups": ["Mains"], "instances": []}) as read:
            response = self.client.get("/api/monkey-emulator/instances")
        self.assertEqual(response.status_code, 200)
        read.assert_called_once_with("instance-manager-status", timeout=90)

        with patch("app.main._monkey_emulator_action", return_value={"success": True}) as action:
            grouped = self.client.post("/api/monkey-emulator/groups", json={"name": "Events"})
            assigned = self.client.post(
                "/api/monkey-emulator/instance/nest-01/group", json={"group": "Events"}
            )
            configured = self.client.post(
                "/api/monkey-emulator/instance/nest-01/settings",
                json={"eco_mode": True, "eco_fps": 25, "mute_android_system": True,
                      "remember_window": True, "window_geometry": "540x960+10+20"},
            )
        self.assertEqual(grouped.status_code, 200)
        self.assertEqual(assigned.status_code, 200)
        self.assertEqual(configured.status_code, 200)
        self.assertEqual(action.call_args_list[0].args, ("create-group", "Events"))
        self.assertEqual(action.call_args_list[1].args, ("set-group", "nest-01", "Events"))
        self.assertEqual(action.call_args_list[2].args, (
            "configure", "nest-01", "--eco-mode", "true", "--mute-android-system", "true",
            "--remember-window", "true", "--eco-fps", "25", "--window-geometry", "540x960+10+20",
        ))

    def test_start_endpoint_registers_verified_guest_with_monkeybot_adb_fleet(self):
        with patch("app.main._monkey_emulator_action", return_value={
            "success": True, "result": {"boot_verified": True}
        }) as action, \
             patch("app.main._monkey_emulator_cli", return_value={
                 "instances": [{"id": "nest-01", "adb_port": 5561}]
             }), \
             patch("app.main.connect_adb_device", return_value="connected") as connect, \
             patch("app.main.discover_and_register_instances", return_value={"registered": 1}) as discover:
            response = self.client.post("/api/monkey-emulator/start", json={"instance_id": "nest-01"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["adb_link"]["connected"])
        self.assertEqual(response.json()["fleet_discovery"], {"registered": 1})
        action.assert_called_once_with("start", "nest-01", "--boot-timeout", "240", timeout=360)
        connect.assert_called_once_with("127.0.0.1:5561")
        discover.assert_called_once()

    def test_open_player_endpoint_passes_selected_instance_to_native_launcher(self):
        with patch("app.main.subprocess.Popen") as popen, \
             patch("app.main.Path.is_file", return_value=True):
            response = self.client.post("/api/monkey-emulator/open-player", json={"instance_id": "nest-01"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["instance_id"], "nest-01")
        self.assertIn("--instance-id", popen.call_args.args[0])
        self.assertIn("nest-01", popen.call_args.args[0])

    def test_snapshot_routes_require_instance_and_snapshot_identity(self):
        with patch("app.main._monkey_emulator_action", return_value={"success": True}) as action, \
             patch("app.main._monkey_emulator_cli", side_effect=[
                 {"instances": [{"id": "nest-01", "running": False}]},
                 {"snapshots": []},
             ]) as read:
            saved = self.client.post("/api/monkey-emulator/instance/nest-01/snapshot")
            listed = self.client.get("/api/monkey-emulator/instance/nest-01/snapshots")
            restored = self.client.post(
                "/api/monkey-emulator/instance/nest-01/restore", json={"snapshot_id": "manual-123"}
            )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(restored.status_code, 200)
        action.assert_any_call("snapshot", "nest-01", "--label", "manual", timeout=3600)
        action.assert_any_call("restore-snapshot", "nest-01", "manual-123", timeout=3600)
        self.assertEqual(read.call_count, 2)
        read.assert_any_call("status", timeout=60)
        read.assert_any_call("snapshots", "nest-01", timeout=45)


if __name__ == "__main__":
    unittest.main()
