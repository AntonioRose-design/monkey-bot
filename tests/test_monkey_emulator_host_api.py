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


    def test_host_agent_bootstrap_allows_loopback_and_trusted_accountmaster_origin(self):
        from starlette.requests import Request
        from app.main import _require_loopback_agent_request
        scope = {
            "type": "http", "method": "POST",
            "path": "/api/heartbeat/agent/auto-register",
            "headers": [(b"origin", b"https://accountmaster.pages.dev")],
            "client": ("127.0.0.1", 54000), "server": ("127.0.0.1", 8000),
            "scheme": "http", "query_string": b"", "root_path": "",
        }
        _require_loopback_agent_request(Request(scope))

    def test_host_agent_bootstrap_rejects_remote_peer_and_untrusted_origin(self):
        from starlette.requests import Request
        from fastapi import HTTPException
        from app.main import _require_loopback_agent_request
        remote = {
            "type": "http", "method": "POST",
            "path": "/api/heartbeat/agent/auto-register",
            "headers": [], "client": ("192.168.1.24", 54000),
            "server": ("127.0.0.1", 8000), "scheme": "http",
            "query_string": b"", "root_path": "",
        }
        with self.assertRaises(HTTPException) as error:
            _require_loopback_agent_request(Request(remote))
        self.assertEqual(error.exception.status_code, 403)
        untrusted = {
            "type": "http", "method": "POST",
            "path": "/api/heartbeat/agent/auto-register",
            "headers": [(b"origin", b"https://evil.example")],
            "client": ("127.0.0.1", 54000), "server": ("127.0.0.1", 8000),
            "scheme": "http", "query_string": b"", "root_path": "",
        }
        with self.assertRaises(HTTPException) as error:
            _require_loopback_agent_request(Request(untrusted))
        self.assertEqual(error.exception.status_code, 403)

    def test_local_host_agent_auto_registers_without_bearer_and_persists_only_hash(self):
        with patch("app.main._require_loopback_agent_request"):
            response = self.client.post("/api/heartbeat/agent/auto-register", json={
                "machine_fingerprint": "test-machine-identity-0001",
                "name": "Test Workstation",
                "platform": "Windows",
                "architecture": "AMD64",
                "agent_version": "2.0.0",
            })
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["registered"])
        self.assertTrue(payload["heartbeat_token"])
        from app.database import connect
        with connect() as db:
            row = db.execute("SELECT heartbeat_token_hash,machine_fingerprint FROM compute_hosts WHERE id=?",
                             (payload["host_id"],)).fetchone()
        self.assertNotEqual(row["heartbeat_token_hash"], payload["heartbeat_token"])
        self.assertEqual(row["machine_fingerprint"], "test-machine-identity-0001")

    def test_host_heartbeat_persists_bounded_telemetry(self):
        with patch("app.main._require_loopback_agent_request"):
            registered = self.client.post("/api/heartbeat/agent/auto-register", json={
                "machine_fingerprint": "test-machine-identity-0002",
                "name": "Telemetry Host",
                "platform": "Linux",
                "architecture": "x86_64",
            }).json()
        response = self.client.post(
            f"/api/hosts/{registered['host_id']}/heartbeat",
            headers={"Authorization": "Bearer " + registered["heartbeat_token"]},
            json={
                "cpu_percent": 130,
                "ram_total_mb": 8192,
                "ram_used_mb": 9000,
                "processes": {"qemu": 2, "ldplayer": 3, "bluestacks": 1},
                "adb_server_healthy": True,
                "adb_ports": {"5037": True, "5555": False},
                "uptime_seconds": 7200,
                "agent_version": "2.0.0",
            },
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["telemetry"]["cpu_percent"], 100)
        self.assertEqual(body["telemetry"]["ram_used_mb"], 8192)
        self.assertEqual(body["telemetry"]["processes"]["qemu"], 2)
        from app.database import connect
        with connect() as db:
            row = db.execute("SELECT telemetry_json FROM host_metrics WHERE host_id=?",
                             (registered["host_id"],)).fetchone()
        saved = __import__("json").loads(row["telemetry_json"])
        self.assertTrue(saved["adb_server_healthy"])
        self.assertEqual(saved["uptime_seconds"], 7200)

    def test_instance_heartbeat_auto_register_is_loopback_guarded(self):
        from app.database import connect
        with connect() as db:
            db.execute(
                "INSERT INTO android_instances(id,name,created_at,updated_at) VALUES(?,?,?,?)",
                ("guest-agent-1", "MonkeyEmu-01", "2026-12-16T00:00:00+00:00",
                 "2026-12-16T00:00:00+00:00"),
            )
        with patch("app.main._require_loopback_agent_request"):
            response = self.client.post("/api/instances/guest-agent-1/heartbeat/auto-register")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["heartbeat_token"])
        heartbeat = self.client.post(
            "/api/instances/guest-agent-1/runtime-heartbeat",
            headers={"Authorization": "Bearer " + response.json()["heartbeat_token"]},
            json={"boot_completed": True, "package_installed": True,
                  "version_name": "8.1.0", "version_code": 12345, "foreground": True},
        )
        self.assertEqual(heartbeat.status_code, 200)
        self.assertTrue(heartbeat.json()["runtime"]["boot_completed"])
        with connect() as db:
            row = db.execute("SELECT runtime_telemetry_json FROM android_instances WHERE id=?",
                             ("guest-agent-1",)).fetchone()
        saved = __import__("json").loads(row["runtime_telemetry_json"])
        self.assertEqual(saved["version_code"], 12345)
        self.assertTrue(saved["foreground"])


    def test_whats_new_feed_lists_zero_touch_setup_and_production_heartbeat_features(self):
        response = self.client.get("/api/release-notes")
        self.assertEqual(response.status_code, 200, response.text)
        cards = response.json()["cards"]
        content = " ".join(card["title"] + " " + card["description"] for card in cards)
        for phrase in (
            "Cross-Platform Heartbeat Services",
            "Ant Legion Guest Health",
            "1-Click Monkey Emulator Setup",
            "Monkey MultiPlayer",
            "Vision Intelligence 5.0",
        ):
            self.assertIn(phrase, content)

    def test_auto_provision_all_accepts_finalize_from_json_body(self):
        with patch("app.main.monkey_emulator_manager.auto_provision_all", return_value={
            "stage": "host_ready", "success": False, "requires_interactive_install": True
        }) as provision:
            response = self.client.post(
                "/api/monkey-emulator/auto-provision-all",
                json={"finalize": True},
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["stage"], "host_ready")
        provision.assert_called_once_with(finalize=True)

    def test_auto_provision_all_keeps_ready_setup_when_watchdog_backend_is_unavailable(self):
        with patch("app.main.monkey_emulator_manager.auto_provision_all", return_value={
            "stage": "ready", "runtime_verified": True, "success": True
        }), patch("app.main.monkey_emulator_deploy_android_agent",
                 side_effect=__import__("fastapi").HTTPException(503, "OS keyring unavailable")), \
             patch("app.main.monkey_emulator_manager.run_cli",
                   return_value={"success": True, "auto_update_enabled": True}):
            response = self.client.post(
                "/api/monkey-emulator/auto-provision-all",
                json={"finalize": True},
            )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["runtime_agent"]["status"], "not_deployed")
        self.assertTrue(body["auto_update_settings"]["auto_update_enabled"])

    def test_host_heartbeat_install_service_uses_os_service_manager(self):
        with patch("app.main._run_heartbeat_agent_script", return_value={
            "platform": "Windows", "service": "Task Scheduler",
            "name": "MonkeyBot Host Heartbeat",
        }) as run_agent:
            response = self.client.post("/api/heartbeat/agent/install-service")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        self.assertEqual(response.json()["service"]["service"], "Task Scheduler")
        run_agent.assert_called_once_with(
            "instance_heartbeat.py", "--install-service", timeout=60
        )

    def test_deploy_android_agent_selects_local_guest_registers_and_starts_watchdog(self):
        from app.database import connect
        with connect() as db:
            db.execute("""INSERT INTO android_instances
                (id,name,provider,status,endpoint,created_at,updated_at,
                 discovery_key,emulator_engine,adb_port,emulator_state,adb_status)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                ("agent-target-1","LDPlayer-1","LDPlayer","online","127.0.0.1:5555",
                 "2026-12-16T00:00:00+00:00","2026-12-16T00:00:00+00:00",
                 "ldplayer:test-agent-target","LDPlayer",5555,"running","connected"))
        with patch("app.main.monkey_emulator_manager.run_cli", return_value={"instances": []}), \
             patch("app.main.discover_and_register_instances", return_value={"discovered": 1}), \
             patch("app.main.connect_adb_device", return_value="connected") as connect, \
             patch("app.main._run_heartbeat_agent_script", side_effect=[
                 {"success": True, "runtime": {"boot_completed": True}},
                 {"service": "Task Scheduler", "name": "agent-target-1"},
             ]) as run_agent:
            response = self.client.post("/api/monkey-emulator/deploy-android-agent", json={
                "instance_id": "agent-target-1", "watchdog_enabled": True
            })
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["deployment_mode"], "host_adb_monitor")
        self.assertEqual(body["adb_serial"], "127.0.0.1:5555")
        self.assertTrue(body["watchdog_enabled"])
        self.assertEqual(body["service"]["service"], "Task Scheduler")
        connect.assert_called_once_with("127.0.0.1:5555")
        self.assertEqual(run_agent.call_count, 2)
        self.assertIn("--watchdog", run_agent.call_args_list[0].args)
        self.assertIn("--once", run_agent.call_args_list[0].args)
        self.assertIn("--install-service", run_agent.call_args_list[1].args)

    def test_deploy_android_agent_rejects_public_adb_target(self):
        with patch("app.main.monkey_emulator_manager.run_cli", return_value={"instances": []}):
            response = self.client.post("/api/monkey-emulator/deploy-android-agent", json={
                "adb_serial": "8.8.8.8:5555"
            })
        self.assertEqual(response.status_code, 403)


if __name__ == "__main__":
    unittest.main()
