"""Beard spec: main account first, switch only after all routines succeed.

Execution-path tests for the character rotation loop: scan logs the
roster/main account and never switches; the already-active character
runs every selected routine first; only complete success switches to
the next character and repeats; any failure stops in place with a
named code, no advance, no emulator close.
"""
import os
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from app.character_switcher import (
    next_sequential_character_index, sequential_character_order,
    summarize_scan_roster)
from app.database import connect, initialize_database
from app.rotation_scheduler import RotationScheduler, ordered_rotation_characters
from app.runtime_worker import DirectADBExecutor, enqueue_due_tasks

CHARACTERS = [
    {"id": "c1", "character_name": "Alpha", "game_state": "S374 State",
     "is_active": 0, "sort_order": 0},
    {"id": "c2", "character_name": "Bravo", "game_state": "S374 State",
     "is_active": 1, "sort_order": 1},
    {"id": "c3", "character_name": "Charlie", "game_state": "S514 State",
     "is_active": 0, "sort_order": 2},
]
ROUTINES = ["daily_quests", "mail", "switch_characters"]


class RotationOrderTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        env = patch.dict(os.environ, {
            "MONKEY_BOT_DB": str(Path(self.folder.name) / "rotation.sqlite3")})
        env.start()
        self.addCleanup(env.stop)
        initialize_database()
        now = datetime.now(timezone.utc).isoformat()
        with connect() as db:
            db.execute(
                "INSERT INTO android_instances(id,name,status,bot_enabled,"
                "emulator_engine,emulator_state,created_at,updated_at) VALUES"
                "('slot-1','Slot 1','online',1,'LDPlayer','running',?,?)",
                (now, now))
            db.execute(
                "INSERT INTO network_guard_states(instance_id,connected,"
                "checked_at,updated_at) VALUES('slot-1',1,?,?)", (now, now))
            for character in CHARACTERS:
                db.execute(
                    "INSERT INTO instance_characters(id,instance_id,sort_order,"
                    "game_state,character_name,is_active,include_in_rotation,"
                    "discovered_at,updated_at) VALUES(?,?,?,?,?,?,1,?,?)",
                    (character["id"], "slot-1", character["sort_order"],
                     character["game_state"], character["character_name"],
                     character["is_active"], now, now))
                for routine in ROUTINES:
                    db.execute(
                        "INSERT INTO nest_routine_profiles(nest_id,routine_key,"
                        "enabled,sub_options_json,cooldown_hours,updated_at) "
                        "VALUES(?,?,1,'{}',0,?)",
                        ("character:" + character["id"], routine, now))
        self.events = []
        self.fail_routine_for = None  # (character_id, routine_key)
        self.switch_results = None

    def run_roster(self, characters=None):
        scheduler = RotationScheduler.__new__(RotationScheduler)
        scheduler._lock = threading.RLock()
        scheduler._character_completed = {}
        scheduler._slot_paused = lambda instance_id: False
        events = self.events
        fail_for = self.fail_routine_for

        def switch_to(instance_id, adb_path, serial, state, name):
            events.append(("switch", state, name))
            if self.switch_results is not None:
                result = self.switch_results.pop(0)
                if isinstance(result, Exception):
                    raise result
                return result
            with connect() as db:
                before = db.execute(
                    "SELECT game_state,character_name FROM instance_characters "
                    "WHERE instance_id=? AND is_active=1", (instance_id,)).fetchone()
            return {"verified": True, "switched": True, "already_active": False,
                    "proof": {"identity_before": [before["game_state"], before["character_name"]],
                              "identity_after": [state, name]}}

        def start_runtime(instance_id):
            # Simulate the direct runtime draining this character's queue.
            with connect() as db:
                active = db.execute(
                    "SELECT id,character_name FROM instance_characters "
                    "WHERE instance_id=? AND is_active=1", (instance_id,)).fetchone()
                tasks = db.execute(
                    "SELECT id,routine_key FROM automation_tasks "
                    "WHERE instance_id=? AND nest_id=? AND status='queued' "
                    "ORDER BY routine_key",
                    (instance_id, "character:" + active["id"])).fetchall()
                for task in tasks:
                    events.append(("routine", active["character_name"],
                                   task["routine_key"]))
                    failed = fail_for == (active["id"], task["routine_key"])
                    db.execute(
                        "UPDATE automation_tasks SET status=?,last_error=?,"
                        "updated_at=? WHERE id=?",
                        ("failed" if failed else "completed",
                         "[test_failure] routine failed" if failed else None,
                         datetime.now(timezone.utc).isoformat(), task["id"]))
            return {"active": True}

        switcher = Mock()
        switcher.switch_to.side_effect = switch_to
        row = {"console_path": "C:/LDPlayer/ldconsole.exe", "emulator_index": 0}
        with patch("app.rotation_scheduler.CharacterSwitcher",
                   return_value=switcher), \
                patch("app.rotation_scheduler.record_execution_log") as record, \
                patch("app.rotation_scheduler.start_direct_runtime",
                      side_effect=start_runtime), \
                patch("app.rotation_scheduler.stop_direct_runtime",
                      return_value=True), \
                patch("app.rotation_scheduler.start_watchdog",
                      return_value={"active": False}), \
                patch("app.main.harvester") as harvester:
            harvester.start.side_effect = RuntimeError("no harvester")
            result = scheduler._run_character_roster(
                "slot-1", row, characters or [dict(c) for c in CHARACTERS],
                "adb", "serial", 5555, threading.Event(), threading.Event())
        self.record = record
        return result

    def test_main_account_runs_all_routines_before_any_switch_then_repeats(self):
        result = self.run_roster()
        self.assertEqual(result["main_account"], ["S374 State", "Bravo"])
        self.assertEqual(result["run_order"],
                         [["S374 State", "Bravo"], ["S514 State", "Charlie"],
                          ["S374 State", "Alpha"]])
        self.assertEqual(result["completed_count"], 3)
        self.assertFalse(result["emulator_closed"])
        # Bravo (already active) first with NO switch; switch only after
        # both selected routines succeed; same routines repeat per
        # character; switch_characters itself is never queued as a task.
        self.assertEqual(self.events, [
            ("routine", "Bravo", "daily_quests"),
            ("routine", "Bravo", "mail"),
            ("switch", "S514 State", "Charlie"),
            ("routine", "Charlie", "daily_quests"),
            ("routine", "Charlie", "mail"),
            ("switch", "S374 State", "Alpha"),
            ("routine", "Alpha", "daily_quests"),
            ("routine", "Alpha", "mail"),
        ])
        logs = [str(call.args[3]) for call in self.record.call_args_list]
        self.assertTrue(any("[rotation_main_account] Main emulator account "
                            "is Bravo (S374 State)" in line for line in logs))
        self.assertTrue(any("[rotation_switch_deferred]" in line for line in logs))

    def test_routine_failure_stops_on_character_without_switching(self):
        self.fail_routine_for = ("c2", "mail")
        with self.assertRaises(RuntimeError) as caught:
            self.run_roster()
        self.assertIn("[rotation_routines_incomplete_no_switch]",
                      str(caught.exception))
        self.assertIn("mail=failed", str(caught.exception))
        # No switch was attempted and no other character ran anything.
        self.assertFalse(any(event[0] == "switch" for event in self.events))
        self.assertTrue(all(event[1] == "Bravo" for event in self.events))

    def test_switch_failure_after_success_stops_without_advancing(self):
        self.switch_results = [{"verified": False, "reason": "card not found"}]
        with self.assertRaises(RuntimeError) as caught:
            self.run_roster()
        self.assertIn("[rotation_switch_identity_unproven_no_advance]",
                      str(caught.exception))
        # Bravo finished, one switch attempted, Charlie/Alpha never ran.
        self.assertEqual([e for e in self.events if e[0] == "switch"],
                         [("switch", "S514 State", "Charlie")])
        self.assertTrue(all(e[1] == "Bravo" for e in self.events
                            if e[0] == "routine"))

    def test_unproven_or_ambiguous_active_identity_fails_closed(self):
        for characters, code in (
            ([dict(c, is_active=0) for c in CHARACTERS],
             "rotation_active_character_unproven"),
            ([dict(c, is_active=1) for c in CHARACTERS],
             "rotation_active_character_unproven"),
            ([CHARACTERS[1], dict(CHARACTERS[1], id="c9")],
             "rotation_character_identity_ambiguous"),
        ):
            with self.assertRaises(RuntimeError) as caught:
                ordered_rotation_characters(characters)
            self.assertIn(code, str(caught.exception))
        # Near-identical names are different characters, never merged.
        ordered = ordered_rotation_characters([
            {"id": "a", "character_name": "Beard", "game_state": "S374 State",
             "is_active": 1},
            {"id": "b", "character_name": "BeardY", "game_state": "S374 State",
             "is_active": 0},
        ])
        self.assertEqual([c["character_name"] for c in ordered],
                         ["Beard", "BeardY"])


    def test_sequential_order_down_then_up_no_wrap_jump(self):
        # Beard: from the one it is on all the way down, then vice
        # versa back up; bottom start goes all the way up.  No
        # bottom -> top wrap jump, no out-of-order characters.
        self.assertEqual(sequential_character_order(6, 0),
                         [0, 1, 2, 3, 4, 5])
        self.assertEqual(sequential_character_order(6, 2),
                         [2, 3, 4, 5, 1, 0])
        self.assertEqual(sequential_character_order(6, 5),
                         [5, 4, 3, 2, 1, 0])
        roster = [
            {"id": str(i), "character_name": name,
             "game_state": "S374 State", "is_active": int(i == 2)}
            for i, name in enumerate(
                ["A", "B", "C", "D", "E", "F"])]
        self.assertEqual(
            [c["character_name"]
             for c in ordered_rotation_characters(roster)],
            ["C", "D", "E", "F", "B", "A"])

    def test_next_switch_steps_down_or_up_from_bottom(self):
        self.assertEqual(next_sequential_character_index(6, 0), 1)
        self.assertEqual(next_sequential_character_index(6, 4), 5)
        # At the bottom it steps back up, never wraps to the top.
        self.assertEqual(next_sequential_character_index(6, 5), 4)
        self.assertIsNone(next_sequential_character_index(1, 0))

    def test_switch_routine_at_bottom_targets_one_up_not_top(self):
        switcher = Mock()
        switcher.scan_all.return_value = [
            {"game_state": "S374", "character_name": name,
             "is_active": name == "Charlie", "sort_order": i}
            for i, name in enumerate(["Alpha", "Bravo", "Charlie"])]
        switcher.switch_to.return_value = {
            "switched": True, "already_active": False, "verified": True,
            "game_state": "S374", "character_name": "Bravo",
            "proof": {"identity_before": ["S374", "Charlie"],
                      "identity_after": ["S374", "Bravo"]}}
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._switcher_factory = lambda: switcher
        with patch("app.runtime_worker.record_execution_log"):
            result = executor._execute_switch_characters(
                "slot-1", "adb", "serial", {}, None)
        self.assertTrue(result["success"], result)
        switcher.switch_to.assert_called_once_with(
            "slot-1", "adb", "serial", "S374", "Bravo")

    def test_close_refused_for_instance_with_character_roster(self):
        # Beard of Oz close/reopen guard: a roster instance is never
        # closed by rotation, whatever path asks.
        scheduler = RotationScheduler.__new__(RotationScheduler)
        # Main's never-close guard refuses by returning False (no
        # quit command, emulator left running) rather than raising.
        self.assertFalse(scheduler._close_ldplayer(
            "slot-1", "C:/LDPlayer/ldconsole.exe", 2))
        with connect() as db:
            row = db.execute(
                "SELECT status,emulator_state FROM android_instances "
                "WHERE id='slot-1'").fetchone()
        self.assertEqual((row["status"], row["emulator_state"]),
                         ("online", "running"))

    def test_scheduler_never_queues_switch_characters(self):
        # Even with switch_characters enabled+due for the active
        # character, enqueue creates only the real routines.
        enqueue_due_tasks()
        with connect() as db:
            keys = [row["routine_key"] for row in db.execute(
                "SELECT routine_key FROM automation_tasks ORDER BY routine_key")]
        self.assertEqual(keys, ["daily_quests", "mail"])


class ScanNeverSwitchesTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        env = patch.dict(os.environ, {
            "MONKEY_BOT_DB": str(Path(self.folder.name) / "scan.sqlite3")})
        env.start()
        self.addCleanup(env.stop)
        initialize_database()
        now = datetime.now(timezone.utc).isoformat()
        with connect() as db:
            db.execute(
                "INSERT INTO android_instances(id,name,status,bot_enabled,"
                "emulator_engine,emulator_state,created_at,updated_at) VALUES"
                "('slot-1','Slot 1','online',1,'LDPlayer','running',?,?)",
                (now, now))

    def test_scan_logs_main_account_and_never_switches(self):
        cards = [
            {"game_state": "S374 State", "character_name": "Alpha",
             "queen_level": 10, "is_active": False, "sort_order": 0},
            {"game_state": "S374 State", "character_name": "Bravo",
             "queen_level": 20, "is_active": True, "sort_order": 1},
        ]
        executor = DirectADBExecutor(harvester=object())
        with patch("app.character_switcher.CharacterSwitcher.scan_all",
                   return_value=cards) as scan, \
                patch("app.character_switcher.CharacterSwitcher.switch_to") as switch, \
                patch.object(executor, "_capture_inspection",
                             return_value={"text": "Queen Level 20"}):
            result = executor._execute_scan_characters(
                "slot-1", "adb.exe", "127.0.0.1:5561")
        scan.assert_called_once()
        switch.assert_not_called()
        self.assertTrue(result["success"])
        self.assertEqual(result["main_account"], ["S374 State", "Bravo"])
        self.assertFalse(result["switched"])
        self.assertFalse(result["emulator_closed"])
        with connect() as db:
            logs = [row["message"] for row in db.execute(
                "SELECT message FROM execution_logs")]
        self.assertTrue(any("[scan_characters_main_account] Main emulator "
                            "account is Bravo" in line for line in logs))

    def test_scan_without_proven_active_fails_named_and_saves_nothing(self):
        cards = [{"game_state": "S374 State", "character_name": "Alpha",
                  "queen_level": 10, "is_active": False, "sort_order": 0}]
        with self.assertRaises(RuntimeError) as caught:
            summarize_scan_roster(cards)
        self.assertIn("[scan_characters_active_identity_unproven]",
                      str(caught.exception))
        executor = DirectADBExecutor(harvester=object())
        with patch("app.character_switcher.CharacterSwitcher.scan_all",
                   return_value=cards), \
                patch.object(executor, "_capture_inspection",
                             return_value={"text": ""}):
            with self.assertRaises(RuntimeError):
                executor._execute_scan_characters(
                    "slot-1", "adb.exe", "127.0.0.1:5561")
        with connect() as db:
            count = db.execute(
                "SELECT COUNT(*) AS total FROM instance_characters").fetchone()
        self.assertEqual(count["total"], 0)


if __name__ == "__main__":
    unittest.main()
