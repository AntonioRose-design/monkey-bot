import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.main import app
from app.database import connect


class DesktopApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        os.environ["MONKEY_BOT_DB"] = str(self.root / "desktop-test.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "desktop-test-token"
        self.context = TestClient(app, headers={"Authorization": "Bearer desktop-test-token"})
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp.cleanup()

    def _running_ldplayer(self):
        console = self.root / "LDPlayer14" / "ldconsole.exe"
        console.parent.mkdir(parents=True, exist_ok=True)
        console.write_text("test console", encoding="utf-8")
        created = self.client.post("/api/instances", json={
            "name": "[LD14] Desktop Test",
            "provider": "LDPlayer",
        })
        self.assertEqual(created.status_code, 201)
        instance_id = created.json()["id"]
        with connect() as db:
            db.execute("""UPDATE android_instances SET emulator_engine='LDPlayer',
                emulator_index=3,adb_port=5561,console_path=?,emulator_state='running',
                status='online' WHERE id=?""", (str(console), instance_id))
        return instance_id, console

    def test_native_stop_stops_bot_and_quits_exact_owning_console(self):
        instance_id, console = self._running_ldplayer()
        completed = SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch("app.main.WINDOWS_ONLY", True), \
             patch("app.main.stop_instance_bot", return_value={"status": "stopped"}) as stop_bot, \
             patch("app.main.harvester.stop", return_value={"active": False}) as stop_harvest, \
             patch("app.main.run_hidden", return_value=completed) as run:
            response = self.client.post("/api/instances/" + instance_id + "/stop")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["emulator_state"], "stopped")
        stop_bot.assert_called_once_with(instance_id)
        stop_harvest.assert_called_once_with(instance_id)
        self.assertEqual(
            run.call_args.args[0],
            [str(console), "quit", "--index", "3"],
        )
        with connect() as db:
            row = db.execute("SELECT status,emulator_state,bot_enabled FROM android_instances WHERE id=?",
                             (instance_id,)).fetchone()
        self.assertEqual((row["status"], row["emulator_state"], row["bot_enabled"]),
                         ("offline", "stopped", 0))

    def test_jungle_vision_screen_route_uses_confirmed_serial_and_returns_jpeg(self):
        instance_id, console = self._running_ldplayer()
        with patch("app.automation.find_adb_for_console", return_value=str(console.parent / "adb.exe")) as find_adb, \
             patch("app.automation.resolve_ldplayer_adb_serial", return_value="emulator-5560") as resolve_serial, \
             patch("app.automation.capture_ldplayer_screen", return_value=(b"jpeg-frame", 480, 270)) as capture:
            response = self.client.get("/api/instances/" + instance_id + "/screen")
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["mime_type"], "image/jpeg")
        self.assertEqual(payload["frame_base64"], "anBlZy1mcmFtZQ==")
        self.assertEqual((payload["width"], payload["height"]), (480, 270))
        find_adb.assert_called_once_with(str(console))
        resolve_serial.assert_called_once_with(
            str(console), 3, adb_path=str(console.parent / "adb.exe"),
            known_serial=None, timeout=2,
        )
        capture.assert_called_once_with(str(console.parent / "adb.exe"), "emulator-5560", priority="preview")
        with connect() as db:
            row = db.execute("SELECT endpoint,adb_port FROM android_instances WHERE id=?",
                             (instance_id,)).fetchone()
        self.assertEqual(row["endpoint"], "emulator-5560")
        self.assertEqual(row["adb_port"], 5561)

    def test_auto_harvester_requires_running_discovered_ldplayer(self):
        instance_id, _console = self._running_ldplayer()
        with patch("app.main.WINDOWS_ONLY", True), patch(
            "app.main.harvester.start",
            return_value={"instance_id": instance_id, "active": True, "interval_seconds": 2.0},
        ) as start:
            response = self.client.post("/api/harvester/start", json={
                "instance_id": instance_id, "interval_seconds": 2
            })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["active"])
        self.assertEqual(start.call_args.args[0], instance_id)

    def test_auto_harvester_rejects_stopped_instance(self):
        instance_id, _console = self._running_ldplayer()
        with connect() as db:
            db.execute("UPDATE android_instances SET emulator_state='stopped' WHERE id=?",
                       (instance_id,))
        response = self.client.post("/api/harvester/start", json={"instance_id": instance_id})
        self.assertEqual(response.status_code, 409)

    def test_native_stop_is_not_available_on_non_windows_host(self):
        instance_id, _console = self._running_ldplayer()
        with patch("app.main.WINDOWS_ONLY", False):
            response = self.client.post("/api/instances/" + instance_id + "/stop")
        self.assertEqual(response.status_code, 501)


if __name__ == "__main__":
    unittest.main()
