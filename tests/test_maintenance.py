"""Unit tests for the standalone instance maintenance helper."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.database import connect, initialize_database
from app.maintenance import reconcile_stale_instances


class ReconcileStaleInstancesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "maintenance.sqlite3"
        initialize_database(self.db_path)

    def tearDown(self):
        self.temp.cleanup()

    def add_instance(self, instance_id, name, status="online", last_seen_at=None):
        now = datetime.now(timezone.utc).isoformat()
        with connect(self.db_path) as db:
            db.execute(
                """INSERT INTO android_instances
                   (id, name, status, created_at, updated_at, last_seen_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (instance_id, name, status, now, now, last_seen_at),
            )

    def test_marks_only_stale_heartbeat_instances_offline(self):
        now = datetime.now(timezone.utc)
        stale_time = (now - timedelta(seconds=600)).isoformat()
        fresh_time = (now - timedelta(seconds=60)).isoformat()
        self.add_instance("stale", "android-stale", last_seen_at=stale_time)
        self.add_instance("fresh", "android-fresh", last_seen_at=fresh_time)
        self.add_instance("never-seen", "android-never-seen", last_seen_at=None)

        result = reconcile_stale_instances(300, self.db_path)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["stale_after_seconds"], 300)
        self.assertEqual(result["count"], 1)
        self.assertEqual([row["id"] for row in result["marked_offline"]], ["stale"])
        with connect(self.db_path) as db:
            statuses = {
                row["id"]: row["status"]
                for row in db.execute("SELECT id, status FROM android_instances")
            }
        self.assertEqual(statuses, {
            "stale": "offline",
            "fresh": "online",
            "never-seen": "online",
        })

    def test_does_not_change_non_online_instances(self):
        old_time = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        self.add_instance("offline", "android-offline", status="offline",
                          last_seen_at=old_time)
        result = reconcile_stale_instances(300, self.db_path)
        self.assertEqual(result["count"], 0)
        with connect(self.db_path) as db:
            status = db.execute(
                "SELECT status FROM android_instances WHERE id='offline'"
            ).fetchone()["status"]
        self.assertEqual(status, "offline")

    def test_rejects_threshold_outside_supported_range(self):
        for threshold in (29, 86401, 0, -1):
            with self.subTest(threshold=threshold):
                with self.assertRaisesRegex(
                    ValueError, "between 30 and 86400"
                ):
                    reconcile_stale_instances(threshold, self.db_path)


if __name__ == "__main__":
    unittest.main()
