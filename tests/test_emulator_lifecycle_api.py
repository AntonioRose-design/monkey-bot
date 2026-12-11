import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.database import connect
from app.main import app


class EmulatorLifecycleApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.old = {
            key: os.environ.get(key)
            for key in ("MONKEY_BOT_DB", "MONKEY_BOT_API_TOKEN", "MONKEY_BOT_AUTOMATION_SCHEDULER")
        }
        os.environ["MONKEY_BOT_DB"] = str(self.root / "lifecycle.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "test-lifecycle-token"
        os.environ["MONKEY_BOT_AUTOMATION_SCHEDULER"] = "0"
        self.context = TestClient(app)
        self.client = self.context.__enter__()
        self.headers = {"Authorization": "Bearer test-lifecycle-token"}

    def tearDown(self):
        self.context.__exit__(None, None, None)
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp.cleanup()

    def create_ldplayer(self, emulator_state="stopped"):
        console = self.root / "ldconsole.exe"
        console.write_text("test executable placeholder", encoding="utf-8")
        instance = self.client.post(
            "/api/instances", headers=self.headers, json={"name": "Beardous", "provider": "LDPlayer"}
        ).json()
        with connect() as db:
            db.execute(
                """UPDATE android_instances
                   SET emulator_engine='LDPlayer',emulator_index=0,adb_port=5555,
                       emulator_state=?,console_path=?,status=?
                   WHERE id=?""",
                (emulator_state, str(console), "online" if emulator_state == "running" else "offline", instance["id"]),
            )
        return instance, console

    def test_launch_starts_ldplayer_and_schedules_ant_legion_open(self):
        instance, console = self.create_ldplayer()
        with patch("app.main.launch_ldplayer_instance") as launch_ld, \
             patch("app.main.find_adb_executable", return_value=str(self.root / "adb.exe")), \
             patch("app.main.launch_ant_legion", return_value={
                 "serial": "127.0.0.1:5555", "package": "com.global.antgame", "launch_output": "ok"
             }) as launch_game:
            response = self.client.post(
                "/api/instances/" + instance["id"] + "/launch", headers=self.headers
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["app_launch_requested"])
        launch_ld.assert_called_once_with(str(console), 0)
        launch_game.assert_called_once()
        listed = self.client.get("/api/instances", headers=self.headers).json()[0]
        self.assertEqual(listed["emulator_state"], "running")
        self.assertEqual(listed["app_state"], "ready")
        self.assertEqual(listed["app_package"], "com.global.antgame")

    def test_running_instance_can_be_reopened_without_relaunching_ldplayer(self):
        instance, _ = self.create_ldplayer("running")
        with patch("app.main.launch_ldplayer_instance") as launch_ld, \
             patch("app.main.find_adb_executable", return_value=str(self.root / "adb.exe")), \
             patch("app.main.launch_ant_legion", return_value={
                 "serial": "127.0.0.1:5555", "package": "com.global.antgame", "launch_output": "ok"
             }):
            response = self.client.post(
                "/api/instances/" + instance["id"] + "/launch", headers=self.headers
            )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["launch_requested"])
        self.assertTrue(response.json()["app_launch_requested"])
        launch_ld.assert_not_called()

    def test_launch_is_restricted_to_discovered_ldplayer_instances(self):
        instance = self.client.post(
            "/api/instances", headers=self.headers, json={"name": "Generic ADB", "provider": "ADB"}
        ).json()
        response = self.client.post("/api/instances/" + instance["id"] + "/launch", headers=self.headers)
        self.assertEqual(response.status_code, 409)

    def test_start_bot_requires_ant_legion_ready(self):
        instance, _ = self.create_ldplayer("running")
        response = self.client.post("/api/instances/" + instance["id"] + "/start-bot", headers=self.headers)
        self.assertEqual(response.status_code, 409)
        self.assertIn("Ant Legion is not confirmed open", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
