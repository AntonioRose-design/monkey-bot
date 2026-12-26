import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.fleet_command import instance_screen_lock


class FleetCommandTests(unittest.TestCase):
    def test_same_nest_reuses_one_exclusive_input_lock(self):
        first = instance_screen_lock("emulator-1")
        second = instance_screen_lock("emulator-1")
        other = instance_screen_lock("emulator-2")
        self.assertIs(first, second)
        self.assertIsNot(first, other)
        self.assertTrue(first.acquire(blocking=False))
        try:
            self.assertFalse(second.acquire(blocking=False))
            self.assertTrue(other.acquire(blocking=False))
            other.release()
        finally:
            first.release()


class FleetCanonicalCountTests(unittest.TestCase):
    def test_duplicate_adb_port_is_one_nest_and_counts_agree(self):
        from app.database import connect, initialize_database
        from app.fleet_command import fleet_status
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "fleet.sqlite3"
            with patch.dict(os.environ, {"MONKEY_BOT_DB": str(db_path)}):
                initialize_database()
                now = "2026-12-25T11:00:00+00:00"
                with connect() as db:
                    for row in (
                        ("dup-off", "Nest A copy", "offline", "stopped", 0),
                        ("dup-on", "Nest A", "online", "running", 1),
                        ("solo", "Nest B", "offline", "stopped", 0),
                    ):
                        db.execute(
                            """INSERT INTO android_instances
                               (id,name,provider,emulator_engine,adb_port,
                                status,emulator_state,bot_enabled,
                                created_at,updated_at)
                               VALUES(?,?,'LDPlayer','LDPlayer',5555,
                                      ?,?,?,?,?)""",
                            (row[0], row[1], row[2], row[3], row[4],
                             now, now))
                    db.execute(
                        "UPDATE android_instances SET adb_port=5557 "
                        "WHERE id='solo'")
                with patch(
                        "app.rotation_scheduler.rotation_scheduler.status",
                        return_value={"active": False, "slots": []}), \
                        patch("app.runtime_worker.direct_runtime_manager."
                              "active_instances", return_value=[]):
                    result = fleet_status()
            ids = [item["instance_id"] for item in result["instances"]]
            self.assertEqual(sorted(ids), ["dup-on", "solo"])
            self.assertEqual(result["counts"]["total"], 2)
            self.assertEqual(result["counts"]["bot_on"], 1)


if __name__ == "__main__":
    unittest.main()
