import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.automation import CATALOG
from app.character_switcher import character_key
from app.database import connect
from app.main import app


class CharacterRosterApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        os.environ["MONKEY_BOT_DB"] = str(self.root / "character-test.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "character-test-token"
        self.context = TestClient(
            app, headers={"Authorization": "Bearer character-test-token"}
        )
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        self.temp.cleanup()

    def _instance(self):
        console = self.root / "LDPlayer14" / "ldconsole.exe"
        console.parent.mkdir(parents=True, exist_ok=True)
        console.write_text("test console", encoding="utf-8")
        (console.parent / "vms" / "leidian3").mkdir(parents=True)
        response = self.client.post("/api/instances", json={
            "name": "[LD14] Character Test",
            "provider": "LDPlayer",
        })
        self.assertEqual(response.status_code, 201, response.text)
        instance_id = response.json()["id"]
        with connect() as db:
            db.execute("""UPDATE android_instances SET emulator_engine='LDPlayer',
                emulator_index=3,adb_port=5561,console_path=?,emulator_state='running',
                status='online',endpoint='127.0.0.1:5561' WHERE id=?""",
                (str(console), instance_id))
        return instance_id, console

    def _seed_character(self, instance_id, state, name, order, active=False):
        identity = character_key(instance_id, state, name)
        timestamp = "2026-12-11T20:00:00+00:00"
        with connect() as db:
            db.execute("""INSERT INTO instance_characters
                (id,instance_id,sort_order,game_state,character_name,queen_level,
                 is_active,include_in_rotation,discovered_at,updated_at)
                VALUES(?,?,?,?,?,15,?,1,?,?)""",
                (identity, instance_id, order, state, name, int(active), timestamp, timestamp))
        return identity

    def test_roster_listing_bulk_selection_and_character_profile_scope(self):
        instance_id, _console = self._instance()
        first = self._seed_character(instance_id, "S374 State", "Beard O' War", 0, True)
        second = self._seed_character(instance_id, "S514 State", "Beard_AI 1", 1)

        listed = self.client.get("/api/instances/" + instance_id + "/characters")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual([item["id"] for item in listed.json()["characters"]], [first, second])
        self.assertTrue(listed.json()["characters"][0]["is_active"])

        included = self.client.patch(
            f"/api/instances/{instance_id}/characters/{first}/include",
            json={"include_in_rotation": False},
        )
        self.assertEqual(included.status_code, 200, included.text)
        self.assertFalse(included.json()["include_in_rotation"])

        bulk = self.client.put(
            f"/api/instances/{instance_id}/characters/rotation",
            json={"included_character_ids": [second]},
        )
        self.assertEqual(bulk.status_code, 200, bulk.text)
        self.assertEqual(bulk.json()["included_count"], 1)
        self.assertFalse(bulk.json()["characters"][0]["include_in_rotation"])
        self.assertTrue(bulk.json()["characters"][1]["include_in_rotation"])

        profile = self.client.get("/api/nests/character:" + second + "/routines")
        self.assertEqual(profile.status_code, 200, profile.text)
        self.assertEqual(profile.json()["nest_id"], "character:" + second)
        self.assertIn("Beard_AI 1", profile.json()["nest_label"])

        global_roster = self.client.get("/api/characters")
        self.assertEqual(global_roster.status_code, 200, global_roster.text)
        self.assertEqual(len(global_roster.json()["characters"]), 2)

    def test_rescan_replaces_roster_but_preserves_existing_include_preferences(self):
        instance_id, _console = self._instance()
        cards = [
            {"game_state": "S374 State", "character_name": "Beard O' War",
             "queen_level": 15, "is_active": True, "sort_order": 0},
            {"game_state": "S514 State", "character_name": "Beard_AI 1",
             "queen_level": 10, "is_active": False, "sort_order": 1},
        ]
        with patch("app.main.WINDOWS_ONLY", True), \
             patch("app.main.find_adb_for_console", return_value="adb.exe"), \
             patch("app.main.resolve_ldplayer_adb_serial", return_value="127.0.0.1:5561"), \
             patch("app.main.CharacterSwitcher.scan_all", return_value=cards):
            first = self.client.post(f"/api/instances/{instance_id}/characters/scan")
        self.assertEqual(first.status_code, 200, first.text)
        first_id = first.json()["characters"][0]["id"]
        second_id = first.json()["characters"][1]["id"]

        disabled = self.client.patch(
            f"/api/instances/{instance_id}/characters/{first_id}/include",
            json={"include_in_rotation": False},
        )
        self.assertEqual(disabled.status_code, 200)

        revised = [
            {"game_state": "S374 State", "character_name": "Beard O' War",
             "queen_level": 16, "is_active": True, "sort_order": 0},
            {"game_state": "S600 State", "character_name": "New Nest",
             "queen_level": 4, "is_active": False, "sort_order": 1},
        ]
        with patch("app.main.WINDOWS_ONLY", True), \
             patch("app.main.find_adb_for_console", return_value="adb.exe"), \
             patch("app.main.resolve_ldplayer_adb_serial", return_value="127.0.0.1:5561"), \
             patch("app.main.CharacterSwitcher.scan_all", return_value=revised):
            second = self.client.post(f"/api/instances/{instance_id}/characters/rescan")
        self.assertEqual(second.status_code, 200, second.text)
        current = second.json()["characters"]
        self.assertEqual(len(current), 2)
        self.assertEqual(current[0]["id"], first_id)
        self.assertFalse(current[0]["include_in_rotation"])
        self.assertEqual(current[0]["queen_level"], 16)
        self.assertNotIn(second_id, [item["id"] for item in current])

    def test_scan_characters_direct_runtime_persists_live_roster_and_state_api_exposes_it(self):
        from app.runtime_worker import DirectADBExecutor
        instance_id, _console = self._instance()
        cards = [
            {"game_state": "S374 State", "character_name": "Beard of Oz",
             "queen_level": 48, "server_number": 374, "alliance_tag": "WAD",
             "is_active": True, "sort_order": 0},
            {"game_state": "S514 State", "character_name": "Monkey",
             "queen_level": 32, "server_number": 514, "alliance_tag": "ANT",
             "is_active": False, "sort_order": 1},
        ]
        executor = DirectADBExecutor(harvester=object())
        with patch("app.character_switcher.CharacterSwitcher.scan_all", return_value=cards), \
             patch.object(executor, "_capture_inspection", return_value={"text": "Queen Level 48"}):
            result = executor._execute_scan_characters(instance_id, "adb.exe", "127.0.0.1:5561")
        self.assertTrue(result["success"])
        self.assertEqual(result["characters_scanned"], 2)
        self.assertEqual(result["characters"][0]["nest_name"], "Beard of Oz")
        self.assertEqual(result["characters"][0]["queen_level"], 48)
        self.assertEqual(result["characters"][0]["server_number"], 374)
        self.assertTrue(result["characters"][0]["scanned_at"])

        listed = self.client.get("/api/instances/" + instance_id + "/characters")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()["characters"][0]["nest_name"], "Beard of Oz")
        self.assertEqual(listed.json()["characters"][0]["scanned_at"], result["scanned_at"])
        self.assertEqual(listed.json()["latest_scan_at"], result["scanned_at"])

        state = self.client.get("/api/state")
        self.assertEqual(state.status_code, 200, state.text)
        self.assertEqual(len(state.json()["characters"]), 2)
        self.assertEqual(
            state.json()["latest_character_scan_by_instance"][instance_id],
            result["scanned_at"],
        )

    def test_fleet_cards_expose_one_click_character_scan_control(self):
        html = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("data-scan-characters", html)
        self.assertIn("Scan Characters", html)
        self.assertIn("/characters/scan", html)
        self.assertIn("CHARACTERS: '+characters.length+' DISCOVERED", html)

    def test_launch_and_run_uses_ordered_character_scheduler_for_saved_roster(self):
        instance_id, _console = self._instance()
        self._seed_character(instance_id, "S374 State", "Launch Character", 0, True)
        timestamp = datetime.now(timezone.utc).isoformat()
        with connect() as db:
            db.execute("""INSERT INTO network_guard_states
                (instance_id,connected,details,checked_at,updated_at)
                VALUES(?,1,'verified by test',?,?)""",
                (instance_id, timestamp, timestamp))

        with (
            patch("app.main.refresh_direct_pc_states", return_value={"connected": True}),
            patch("app.main.rotation_scheduler.status", return_value={
                "active": False, "slots": [], "instance_ids": [],
            }),
            patch("app.main.rotation_scheduler.start", return_value={
                "active": True, "instance_ids": [instance_id], "slots": [],
            }) as start_rotation,
        ):
            response = self.client.post(f"/api/instances/{instance_id}/start-bot")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["character_rotation"])
        self.assertEqual(response.json()["character_count"], 1)
        self.assertIn("main account first", response.json()["message"])
        start_rotation.assert_called_once_with([instance_id], max_concurrent_slots=1)

    def test_character_profiles_clone_between_characters_without_sharing_scope(self):
        instance_id, _console = self._instance()
        source = self._seed_character(instance_id, "S374 State", "Source Nest", 0)
        target = self._seed_character(instance_id, "S514 State", "Target Nest", 1)
        routine_key = next(iter(CATALOG))
        update = self.client.put(
            "/api/nests/character:" + source + "/routines",
            json={"routines": [{
                "routine_key": routine_key,
                "enabled": True,
                "cooldown_hours": 7,
                "sub_options": {},
            }]},
        )
        self.assertEqual(update.status_code, 200, update.text)

        clone = self.client.post("/api/routines/clone", json={
            "source_instance_id": instance_id,
            "source_nest_id": "character:" + source,
            "target_nest_ids": ["character:" + target],
            "confirmed": True,
        })
        self.assertEqual(clone.status_code, 200, clone.text)
        self.assertTrue(clone.json()["cloned"])
        self.assertEqual(clone.json()["target_count"], 1)

        target_profile = self.client.get("/api/nests/character:" + target + "/routines")
        self.assertEqual(target_profile.status_code, 200, target_profile.text)
        copied = next(item for item in target_profile.json()["routines"]
                      if item["routine_key"] == routine_key)
        self.assertTrue(copied["enabled"])
        self.assertEqual(copied["cooldown_hours"], 7)


if __name__ == "__main__":
    unittest.main()
