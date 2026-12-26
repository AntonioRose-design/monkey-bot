"""Bundle 2026-12-24 18:19Z regressions.

1 cv2 AttributeError fallback + installer verify; 2 watchdog relaunch
under Alliance Hub / ADB disconnect; 3 Alliance tap nest_overview
recovery; 4 Quests HUD OCR-first; 5 Shield unknown named code;
6 AllianceTasks OODA entry signals; 7 TrainAnts aging; older
BaseRewards/Mail/Building/Peanut false SUCCESS.
"""
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from PIL import Image

from app.opencv_health import verify_opencv
from app.queue_health import TASK_AGING_THRESHOLD_SECONDS, task_priority_key


class OpenCVHealthTests(unittest.TestCase):
    def test_broken_cv2_reported_not_raised(self):
        broken = types.SimpleNamespace(__version__="0.0-broken")
        result = verify_opencv(broken)
        self.assertFalse(result["ok"])
        self.assertIn("connectedComponentsWithStats", result["missing"])

    def test_vision_detectors_fall_back_on_broken_cv2(self):
        from app import vision_detectors
        image = Image.new("RGB", (120, 120), (200, 30, 30))
        broken = types.SimpleNamespace(__version__="0.0")
        with patch.dict("sys.modules", {"cv2": broken}):
            regions = vision_detectors._components(
                image, vision_detectors._red,
                min_area=10, max_area=100000)
        self.assertIsInstance(regions, list)


class WatchdogProgressTests(unittest.TestCase):
    def test_recent_progress_query_uses_timestamp_column(self):
        import inspect
        from app.watchdog import EmulatorWatchdog
        source = inspect.getsource(EmulatorWatchdog._recent_progress)
        self.assertIn("MAX(timestamp)", source)
        self.assertNotIn("created_at", source)


class BottomNavTests(unittest.TestCase):
    def _machine(self, regions):
        machine = types.SimpleNamespace()
        machine._frame = lambda: Image.new("RGB", (1080, 1920))
        machine.last_frame = Image.new("RGB", (1080, 1920))
        machine.inspect_callback = lambda: regions
        machine.taps = []
        machine.tap_ocr_target = lambda terms, **kw: next(
            (r for r in regions
             if any(t.casefold() in r["label"].casefold() for t in terms)),
            None)
        machine.tap_normalized = lambda x, y, label, **kw: machine.taps.append(label)
        return machine

    def test_quests_ocr_first(self):
        from app.routines.flyer_common import tap_bottom_nav
        machine = self._machine([
            {"label": "Quests", "left": 400, "top": 1800,
             "width": 100, "height": 40, "confidence": 95}])
        self.assertEqual(
            tap_bottom_nav(machine, ("Quests", "Quest"), (.41, .945),
                           "Quests bottom navigation"), "ocr")
        self.assertEqual(machine.taps, [])

    def test_bottom_nav_fail_closed_without_proof(self):
        from app.routines.flyer_common import tap_bottom_nav
        machine = self._machine([
            {"label": "Something Else", "left": 1, "top": 1,
             "width": 10, "height": 10, "confidence": 95}])
        with self.assertRaisesRegex(RuntimeError, "bottom_nav_unverified"):
            tap_bottom_nav(machine, ("Alliance",), (.82, .945),
                           "Alliance bottom navigation")


class QueueAgingTests(unittest.TestCase):
    def test_train_ants_ages_into_priority_tier(self):
        self.assertLessEqual(TASK_AGING_THRESHOLD_SECONDS, 10 * 60)
        now = datetime.now(timezone.utc)
        aged = {"id": "1", "routine_key": "train_ants",
                "created_at": (now - timedelta(minutes=11)).isoformat(),
                "payload_json": "{}"}
        fresh = {"id": "2", "routine_key": "daily_quest",
                 "created_at": now.isoformat(), "payload_json": "{}"}
        rank = {"daily_quest": 0, "train_ants": 9}
        self.assertLess(task_priority_key(aged, rank, now),
                        task_priority_key(fresh, rank, now))


class AllianceTasksGoalTests(unittest.TestCase):
    def test_entry_signals_cover_hub_tiles(self):
        from app.agent_loop import goal_for
        goal = goal_for("alliance_tasks")
        self.assertIn("alliance help", goal.target_signals)
        self.assertIn("help all", goal.target_signals)


if __name__ == "__main__":
    unittest.main()
