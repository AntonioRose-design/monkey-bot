"""Frosty manual-play guard + Bots-on naming (2026-12-25 live).

Beard'sFrostyNutSack (leidian12, played by hand) kept ending up
selected and BOT ON while Beard of Oz sat BOT OFF, and "Bots on: 1"
never said which slot.  Guard: Frosty excluded from bot-on/rotation/
auto-selection unless explicit override; Oz is the selector target;
the Bots-on label names the slot.
"""
import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.database import connect
from app.main import app
from app.protected_slots import (
    bots_on_label, is_protected_instance, preferred_selector_instance,
)
from app.rotation_scheduler import RotationScheduler, ordered_rotation_characters

NOW = "2026-12-26T03:40:00+00:00"
FROSTY = "[LD9] Beard'sFrostyNutSack"
OZ = "[LD9] Beard of Oz"


class ProtectedIdentityTests(unittest.TestCase):
    def test_exact_frosty_identity_variants(self):
        for name in (FROSTY, "BeardsFrostyNutSack", "[LD14] Beard’sFrostyNutSack"):
            self.assertTrue(is_protected_instance(
                {"name": name, "emulator_index": 12}), name)
        # leidian12 corroborates a Frosty label with a suffix.
        self.assertTrue(is_protected_instance(
            {"name": "[LD9] Frosty main", "emulator_index": 12}))

    def test_near_identical_and_slot12_alone_not_protected(self):
        self.assertFalse(is_protected_instance(
            {"name": "[LD9] BeardsFrostyNutSackk", "emulator_index": 3}))
        self.assertFalse(is_protected_instance(
            {"name": "[LD9] Farm 12", "emulator_index": 12}))
        self.assertFalse(is_protected_instance(
            {"name": OZ, "emulator_index": 2}))

    def test_oz_is_selector_never_frosty(self):
        rows = [{"id": "frosty", "name": FROSTY, "emulator_index": 12},
                {"id": "oz", "name": OZ, "emulator_index": 2}]
        self.assertEqual(preferred_selector_instance(rows)["id"], "oz")
        self.assertIsNone(preferred_selector_instance(rows[:1]))

    def test_bots_on_label_names_slot_and_excludes_frosty(self):
        rows = [{"name": FROSTY, "emulator_index": 12, "bot_enabled": True},
                {"name": OZ, "emulator_index": 2, "bot_enabled": True}]
        self.assertEqual(bots_on_label(rows), "1 — Beard of Oz")
        self.assertEqual(bots_on_label(rows[:1]), "0 — none")

    def test_rotation_characters_exclude_frosty(self):
        characters = [
            {"game_state": "374", "character_name": "Beard of Oz",
             "is_active": 1},
            {"game_state": "374", "character_name": "BeardsFrostyNutSack",
             "is_active": 0},
            {"game_state": "374", "character_name": "Farm One",
             "is_active": 0},
        ]
        ordered = ordered_rotation_characters(characters)
        self.assertEqual([c["character_name"] for c in ordered],
                         ["Beard of Oz", "Farm One"])
        # Frosty as active main fails closed: no switch, no run.
        characters[0]["is_active"] = 0
        characters[1]["is_active"] = 1
        with self.assertRaises(RuntimeError):
            ordered_rotation_characters(characters)


class ProtectedApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        os.environ["MONKEY_BOT_DB"] = str(self.root / "frosty-test.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "frosty-test-token"
        os.environ["MONKEY_BOT_AUTOMATION_SCHEDULER"] = "0"
        self.context = TestClient(
            app, headers={"Authorization": "Bearer frosty-test-token"})
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        for key in ("MONKEY_BOT_DB", "MONKEY_BOT_API_TOKEN",
                    "MONKEY_BOT_AUTOMATION_SCHEDULER"):
            os.environ.pop(key, None)
        self.temp.cleanup()

    def _instance(self, name, index, bot_enabled=1):
        console = self.root / "LDPlayer9" / "ldconsole.exe"
        console.parent.mkdir(parents=True, exist_ok=True)
        console.write_text("test console", encoding="utf-8")
        # Disk-truth fleet: a discovered LDPlayer slot must still have
        # its vms/leidian<N> folder or it is dropped as stale.
        (console.parent / "vms" / f"leidian{index}").mkdir(
            parents=True, exist_ok=True)
        created = self.client.post("/api/instances", json={
            "name": name, "provider": "LDPlayer"})
        self.assertEqual(created.status_code, 201, created.text)
        instance_id = created.json()["id"]
        with connect() as db:
            db.execute(
                """UPDATE android_instances SET emulator_engine='LDPlayer',
                   emulator_index=?,adb_port=?,console_path=?,
                   emulator_state='running',status='online',bot_enabled=?
                   WHERE id=?""",
                (index, 5555 + index * 2, str(console), bot_enabled,
                 instance_id))
        return instance_id

    def test_list_forces_frosty_bot_off_and_names_bot_on(self):
        frosty_id = self._instance(FROSTY, 12)
        oz_id = self._instance(OZ, 2)
        with connect() as db:
            db.execute(
                """INSERT INTO automation_tasks
                   (id,nest_id,routine_key,instance_id,status,created_at,
                    updated_at,available_at)
                   VALUES ('task-f','nest-f','daily_quest',?,'queued',?,?,?)""",
                (frosty_id, NOW, NOW, NOW))
        listed = self.client.get("/api/instances")
        self.assertEqual(listed.status_code, 200, listed.text)
        by_id = {row["id"]: row for row in listed.json()}
        self.assertTrue(by_id[frosty_id]["protected_manual"])
        self.assertFalse(by_id[frosty_id]["bot_enabled"])
        self.assertTrue(by_id[oz_id]["bot_enabled"])
        with connect() as db:
            self.assertEqual(db.execute(
                "SELECT bot_enabled FROM android_instances WHERE id=?",
                (frosty_id,)).fetchone()[0], 0)
            self.assertEqual(db.execute(
                "SELECT status FROM automation_tasks WHERE id='task-f'"
            ).fetchone()[0], "cancelled")
        state = self.client.get("/api/state")
        self.assertEqual(state.status_code, 200, state.text)
        self.assertEqual(state.json()["counts"]["bots_on_label"],
                         "1 — Beard of Oz")
        self.assertEqual(state.json()["counts"]["bots_on_names"],
                         ["Beard of Oz"])

    def test_start_bot_and_rotation_refuse_frosty(self):
        frosty_id = self._instance(FROSTY, 12)
        started = self.client.post(f"/api/instances/{frosty_id}/start-bot")
        self.assertEqual(started.status_code, 409, started.text)
        self.assertIn("protected_manual_slot", started.text)
        rotation = self.client.post("/api/rotation/start", json={
            "instance_ids": [frosty_id], "max_concurrent_slots": 1})
        self.assertEqual(rotation.status_code, 409, rotation.text)
        self.assertIn("protected_manual_slot", rotation.text)
        with connect() as db:
            self.assertEqual(db.execute(
                "SELECT bot_enabled FROM android_instances WHERE id=?",
                (frosty_id,)).fetchone()[0], 0)
        # Scheduler itself refuses, before any platform/launch check.
        with self.assertRaises(RuntimeError) as caught:
            RotationScheduler().start([frosty_id], 1)
        self.assertIn("protected_manual_slot", str(caught.exception))

    def test_frosty_character_cannot_be_included(self):
        oz_id = self._instance(OZ, 2)
        with connect() as db:
            for char_id, name, active in (
                    ("char-oz", "Beard of Oz", 1),
                    ("char-frosty", "BeardsFrostyNutSack", 0)):
                db.execute(
                    """INSERT INTO instance_characters
                       (id,instance_id,sort_order,game_state,character_name,
                        is_active,include_in_rotation,discovered_at,updated_at)
                       VALUES (?,?,0,'374',?,?,0,?,?)""",
                    (char_id, oz_id, name, active, NOW, NOW))
        patched = self.client.patch(
            f"/api/instances/{oz_id}/characters/char-frosty/include",
            json={"include_in_rotation": True})
        self.assertEqual(patched.status_code, 409, patched.text)
        put = self.client.put(
            f"/api/instances/{oz_id}/characters/rotation",
            json={"included_character_ids": ["char-oz", "char-frosty"]})
        self.assertEqual(put.status_code, 200, put.text)
        self.assertEqual(put.json()["included_count"], 1)

    def test_ui_selector_and_label_contract(self):
        html = (Path(__file__).resolve().parents[1]
                / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("function isProtectedSlot", html)
        self.assertIn("function preferredSlot", html)
        self.assertIn("botsOnLabel()", html)
        self.assertIn("BOT OFF \\u2014 PROTECTED", html)
        self.assertIn("never selected or run", html)


if __name__ == "__main__":
    unittest.main()
