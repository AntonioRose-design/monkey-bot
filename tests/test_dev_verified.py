"""Measured Dev Verified badge: states, provisional, revoke, progress, API."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app.database import initialize_database
from app.dev_verified import (
    badge_history,
    compute_badge,
    safe_sync_badges,
    sync_badges,
)
from app.telemetry import finish_routine_run, routine_stats, start_routine_run


class ComputeBadgeTests(unittest.TestCase):
    def test_measured_verified(self):
        badge = compute_badge("mail", runs_7d=64, success_rate_7d=0.992)
        self.assertEqual(badge["state"], "verified")
        self.assertTrue(badge["eligible"])
        self.assertIn("99.2%", badge["reason"])

    def test_declared_provisional_until_enough_data(self):
        for key in ("scan_characters", "daily_login_rewards"):
            badge = compute_badge(key, runs_7d=0, success_rate_7d=None)
            self.assertEqual(badge["state"], "provisional", key)
            self.assertTrue(badge["declared"])
            badge = compute_badge(key, runs_7d=49, success_rate_7d=0.90)
            self.assertEqual(badge["state"], "provisional", key)

    def test_declared_confirmed_by_measurement(self):
        badge = compute_badge(
            "scan_characters", runs_7d=50, success_rate_7d=0.98)
        self.assertEqual(badge["state"], "verified")

    def test_declared_revoked_when_measurement_refutes(self):
        badge = compute_badge(
            "daily_login_rewards", runs_7d=60, success_rate_7d=0.90)
        self.assertEqual(badge["state"], "revoked")
        self.assertIn("revoked by measurement", badge["reason"])

    def test_auto_revoke_after_verified(self):
        badge = compute_badge(
            "mail", runs_7d=60, success_rate_7d=0.95,
            previous_state="verified")
        self.assertEqual(badge["state"], "revoked")
        self.assertIn("auto-revoked", badge["reason"])
        # Window aging below run minimum also revokes.
        badge = compute_badge(
            "mail", runs_7d=10, success_rate_7d=1.0,
            previous_state="verified")
        self.assertEqual(badge["state"], "revoked")

    def test_revoked_stays_revoked_and_reearns(self):
        badge = compute_badge(
            "mail", runs_7d=60, success_rate_7d=0.95,
            previous_state="revoked")
        self.assertEqual(badge["state"], "revoked")
        badge = compute_badge(
            "mail", runs_7d=60, success_rate_7d=0.99,
            previous_state="revoked")
        self.assertEqual(badge["state"], "verified")

    def test_unverified_and_progress_math(self):
        badge = compute_badge("mail", runs_7d=37, success_rate_7d=0.962)
        self.assertEqual(badge["state"], "unverified")
        progress = badge["progress"]
        self.assertEqual(progress["runs_needed"], 13)
        self.assertAlmostEqual(progress["runs_fraction"], 37 / 50)
        self.assertTrue(progress["near_badge"])
        self.assertIn("13 more runs", badge["reason"])
        badge = compute_badge("mail", runs_7d=3, success_rate_7d=1.0)
        self.assertFalse(badge["progress"]["near_badge"])


class BadgeSyncTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.db_path = Path(self.folder.name) / "badge.sqlite3"
        self.env = patch.dict(os.environ, {"MONKEY_BOT_DB": str(self.db_path)})
        self.env.start()
        initialize_database()

    def tearDown(self):
        self.env.stop()
        self.folder.cleanup()

    def insert_runs(self, routine_key, successes, failures):
        now = datetime.now(timezone.utc)
        for index in range(successes + failures):
            started = now - timedelta(minutes=index + 1)
            run_id = start_routine_run(
                routine_key=routine_key, instance_id="slot-1",
                task_id=f"task-{routine_key}-{index}", now=started)
            outcome = "success" if index < successes else "transient_failure"
            finish_routine_run(
                run_id, outcome,
                failure_class=None if outcome == "success" else "transient",
                failure_code=None if outcome == "success" else "ocr_miss",
                duration_ms=1000, now=started + timedelta(seconds=1))

    def test_transition_history_recorded_once(self):
        stats = {"mail": {"runs_7d": 50, "success_rate_7d": 1.0}}
        badges = sync_badges(stats, ["mail"])
        self.assertEqual(badges["mail"]["state"], "verified")
        sync_badges(stats, ["mail"])  # no change, no duplicate row
        history = badge_history("mail")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["to_state"], "verified")
        self.assertIsNone(history[0]["from_state"])

        stats = {"mail": {"runs_7d": 60, "success_rate_7d": 0.90}}
        badges = sync_badges(stats, ["mail"])
        self.assertEqual(badges["mail"]["state"], "revoked")
        history = badge_history("mail")
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["from_state"], "verified")
        self.assertEqual(history[0]["to_state"], "revoked")
        self.assertIn("auto-revoked", history[0]["reason"])

    def test_stats_api_includes_badge(self):
        self.insert_runs("mail", successes=49, failures=1)  # 98% of 50
        self.insert_runs("scan_characters", successes=5, failures=0)
        stats = {entry["routine_key"]: entry for entry in routine_stats()}
        self.assertEqual(stats["mail"]["dev_verified"]["state"], "verified")
        self.assertEqual(
            stats["scan_characters"]["dev_verified"]["state"], "provisional")
        self.assertIn("progress", stats["mail"]["dev_verified"])

    def test_profile_catalog_includes_badge_for_all_routines(self):
        from app.automation import CATALOG, profile_data
        from app.database import connect
        with connect() as db:
            data = profile_data(db, "nest-1", {"label": "Nest 1"})
        by_key = {r["routine_key"]: r for r in data["routines"]}
        self.assertEqual(set(by_key), set(CATALOG))
        self.assertEqual(
            by_key["scan_characters"]["dev_verified"]["state"], "provisional")
        self.assertEqual(
            by_key["daily_login_rewards"]["dev_verified"]["state"],
            "provisional")
        self.assertEqual(
            by_key["mail"]["dev_verified"]["state"], "unverified")
        self.assertTrue(by_key["scan_characters"]["verified_by_dev"])

    def test_safe_sync_falls_back_without_history(self):
        with patch("app.dev_verified.connect", side_effect=RuntimeError("db")):
            badges = safe_sync_badges({}, ["scan_characters", "mail"])
        self.assertEqual(badges["scan_characters"]["state"], "provisional")
        self.assertEqual(badges["mail"]["state"], "unverified")


if __name__ == "__main__":
    unittest.main()
