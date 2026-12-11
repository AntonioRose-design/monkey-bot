import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.main import app


class EmulatorDiscoveryApiTests(unittest.TestCase):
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

    def _ld_record(self, console):
        return {
            "discovery_key": "ldplayer:test:0",
            "name": "Main Nest",
            "provider": "LDPlayer",
            "emulator_engine": "LDPlayer",
            "emulator_index": 0,
            "adb_port": 5555,
            "emulator_state": "stopped",
            "status": "offline",
            "endpoint": None,
            "console_path": str(console),
        }

    def test_discover_registers_idempotently_and_hides_console_path(self):
        console = self.root / "ldconsole.exe"
        console.write_text("test placeholder", encoding="utf-8")
        record = self._ld_record(console)
        with patch("app.main.WINDOWS_ONLY", True), patch("app.main.scan_host_emulators", return_value=[record]):
            first = self.client.post("/api/instances/discover")
            second = self.client.post("/api/instances/discover")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["discovered"], 1)
        self.assertEqual(second.json()["discovered"], 1)
        self.assertEqual(len(self.client.get("/api/instances").json()), 1)
        listed = self.client.get("/api/instances").json()[0]
        self.assertEqual(listed["emulator_index"], 0)
        self.assertEqual(listed["adb_port"], 5555)
        self.assertEqual(listed["emulator_state"], "stopped")
        self.assertTrue(listed["can_launch"])
        self.assertNotIn("console_path", listed)

    def test_launch_waits_for_adb_and_opens_ant_legion(self):
        console = self.root / "ldconsole.exe"
        console.write_text("test placeholder", encoding="utf-8")
        record = self._ld_record(console)
        with patch("app.main.WINDOWS_ONLY", True), patch("app.main.scan_host_emulators", return_value=[record]):
            discovered = self.client.post("/api/instances/discover").json()
        instance_id = discovered["instances"][0]["id"]
        adb_path = self.root / "adb.exe"
        with patch("app.main.launch_ldplayer_instance") as launch, \
             patch("app.main.find_adb_executable", return_value=adb_path) as find_adb, \
             patch("app.main.launch_ant_legion", return_value={
                 "serial": "127.0.0.1:5555",
                 "package": "com.global.antgame",
                 "launch_output": "Events injected: 1",
             }) as open_game:
            response = self.client.post(f"/api/instances/{instance_id}/launch")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["launch_requested"])
        self.assertTrue(response.json()["ant_legion_started"])
        self.assertEqual(response.json()["game_package"], "com.global.antgame")
        launch.assert_called_once_with(str(console), 0)
        find_adb.assert_called_once_with(str(console))
        open_game.assert_called_once_with(adb_path, 5555, ready_timeout_seconds=120, stabilization_seconds=5)
        updated = self.client.get("/api/instances").json()[0]
        self.assertEqual(updated["status"], "online")
        self.assertEqual(updated["emulator_state"], "running")
        self.assertEqual(updated["game_package"], "com.global.antgame")

    def test_launch_resolves_adb_port_for_a_previously_stopped_instance(self):
        console = self.root / "ldconsole.exe"
        console.write_text("test placeholder", encoding="utf-8")
        record = self._ld_record(console)
        record["adb_port"] = None
        with patch("app.main.WINDOWS_ONLY", True), patch("app.main.scan_host_emulators", return_value=[record]):
            discovered = self.client.post("/api/instances/discover").json()
        instance_id = discovered["instances"][0]["id"]

        with patch("app.main.launch_ldplayer_instance"), \
             patch("app.main.find_adb_executable", return_value=self.root / "adb.exe"), \
             patch("app.main.wait_for_ldplayer_adb_port", return_value=5557) as resolve_port, \
             patch("app.main.launch_ant_legion", return_value={
                 "serial": "127.0.0.1:5557", "package": "com.global.antgame", "launch_output": "Events injected: 1"
             }) as open_game:
            response = self.client.post(f"/api/instances/{instance_id}/launch")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["adb_port"], 5557)
        resolve_port.assert_called_once_with(str(console), 0, timeout_seconds=120)
        open_game.assert_called_once_with(self.root / "adb.exe", 5557, ready_timeout_seconds=120, stabilization_seconds=5)
        self.assertEqual(self.client.get("/api/instances").json()[0]["adb_port"], 5557)

    def test_start_bot_queues_enabled_routines_and_stop_bot_cancels_them(self):
        console = self.root / "ldconsole.exe"
        console.write_text("test placeholder", encoding="utf-8")
        record = self._ld_record(console)
        with patch("app.main.WINDOWS_ONLY", True), patch("app.main.scan_host_emulators", return_value=[record]):
            discovered = self.client.post("/api/instances/discover").json()
        instance_id = discovered["instances"][0]["id"]
        with patch("app.main.launch_ldplayer_instance"), \
             patch("app.main.find_adb_executable", return_value=self.root / "adb.exe"), \
             patch("app.main.launch_ant_legion", return_value={
                 "serial": "127.0.0.1:5555", "package": "com.global.antgame", "launch_output": "Events injected: 1"
             }):
            launched = self.client.post(f"/api/instances/{instance_id}/launch")
        self.assertEqual(launched.status_code, 200, launched.text)

        account = self.client.post("/api/accounts", json={
            "label": "Main Nest", "account_reference": "nest-main"
        }).json()
        assigned = self.client.post("/api/assignments", json={
            "account_id": account["id"], "instance_id": instance_id
        })
        self.assertEqual(assigned.status_code, 201, assigned.text)

        token = self.client.post(f"/api/instances/{instance_id}/heartbeat-token").json()["heartbeat_token"]
        healthy = self.client.post(
            f"/api/instances/{instance_id}/network-health",
            headers={"Authorization": "Bearer " + token},
            json={"connected": True},
        )
        self.assertEqual(healthy.status_code, 200, healthy.text)
        saved = self.client.put("/api/nests/nest-main/routines", json={
            "routines": [
                {"routine_key": "daily_login_rewards", "enabled": True, "cooldown_hours": 24, "sub_options": {}},
                {"routine_key": "base_rewards", "enabled": True, "cooldown_hours": 24, "sub_options": {}},
            ]
        })
        self.assertEqual(saved.status_code, 200, saved.text)

        started = self.client.post(f"/api/instances/{instance_id}/start-bot", json={})
        self.assertEqual(started.status_code, 200, started.text)
        self.assertEqual(started.json()["bot_state"], "running")
        self.assertEqual(started.json()["queued_tasks"], 2)
        self.assertTrue(started.json()["agent_required"])
        self.assertEqual(started.json()["execution_mode"], "queue_only")
        queued = self.client.get("/api/tasks?status=queued").json()
        self.assertEqual(len(queued), 2)

        stopped = self.client.post(f"/api/instances/{instance_id}/stop-bot")
        self.assertEqual(stopped.status_code, 200, stopped.text)
        self.assertEqual(stopped.json()["bot_state"], "stopped")
        self.assertEqual(stopped.json()["cancelled_queued_tasks"], 2)
        cancelled = self.client.get("/api/tasks?status=cancelled").json()
        self.assertEqual(len(cancelled), 2)

    def test_startup_discovery_runs_once_per_process(self):
        with patch("app.main.WINDOWS_ONLY", True), \
             patch("app.main._STARTUP_DISCOVERY_ATTEMPTED", False), \
             patch("app.main.discover_and_register_instances") as discover:
            with TestClient(app):
                pass
            with TestClient(app):
                pass
        discover.assert_called_once_with()

    def test_discovery_requires_bearer_authentication(self):
        response = TestClient(app).post("/api/instances/discover")
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
