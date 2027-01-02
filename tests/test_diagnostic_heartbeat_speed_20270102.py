"""2027-01-02 diagnostic: false stall PASS, wait overshoot, recaptures."""
import time
import unittest
from PIL import Image
from app import run_verdict
from app.character_switcher import CharacterSwitcher
from app.routines.base import BaseRoutineStateMachine


class HeartbeatFenceTests(unittest.TestCase):
    def tearDown(self):
        run_verdict.clear_heartbeat("oz")

    def test_progress_age_resets_step_age_grows(self):
        run_verdict.beat("oz", "capture")
        entry = run_verdict._heartbeats["oz"]
        entry["at"] -= 40
        entry["step_started_at"] -= 70
        run_verdict.beat("oz", "capture", "fast 900ms")
        hb = run_verdict.heartbeat("oz")
        self.assertLess(hb["age_seconds"], 1)
        self.assertGreaterEqual(hb["step_age_seconds"], 70)
        self.assertFalse(hb["stalled"])
        self.assertEqual(hb["progress_count"], 2)

    def test_fenced_late_finish_never_passes_or_streaks(self):
        run_verdict.fence_run("oz", "routine_timeout_no_heartbeat")
        v = run_verdict.build_verdict(
            run_id="r1", routine_key="scan_characters", instance_id="oz",
            outcome="success", label="ok", duration_ms=80800,
            result={"characters_scanned": 6, "roster": [1]*6})
        self.assertEqual(v["verdict"], "fail")
        self.assertEqual(v["label"], "routine_timeout_no_heartbeat")
        self.assertEqual(v["streak_after"], 0)
        self.assertFalse(v["proof_credit"])


class SwitcherWaitTests(unittest.TestCase):
    def test_wait_deadline_includes_capture_time(self):
        sw = CharacterSwitcher(sleeper=lambda s: time.sleep(0.01))
        calls = []
        def slow_capture(*a):
            calls.append(1); time.sleep(0.2)
            return {"text": "loading", "lines": []}
        sw._capture = slow_capture
        started = time.monotonic()
        result = sw._wait_for_scene(
            {"text": "loading", "lines": []}, lambda f: False,
            "adb", "serial", timeout=0.5)
        self.assertIsNone(result)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertLessEqual(len(calls), 3)

    def test_progress_and_deadline_boundary(self):
        seen = []
        class Deadline:
            def check(self, where): seen.append(where)
        sw = CharacterSwitcher(progress_callback=seen.append,
                               deadline_context=Deadline())
        sw._progress("scan_roster")
        self.assertEqual(seen, ["scan_roster", "scan_roster"])


class FrameReuseTests(unittest.TestCase):
    def test_frame_reuse_and_tap_invalidation(self):
        captures = []
        taps = []
        def capture():
            captures.append(1)
            return Image.new("RGB", (100, 200))
        machine = BaseRoutineStateMachine(
            "alliance_support", capture=capture,
            tap=lambda x, y, label: taps.append((x, y, label)),
            swipe=lambda *a, **k: None,
            inspect=lambda: [{"label": "Alliance Tech", "left": 10,
                              "top": 10, "width": 20, "height": 10,
                              "confidence": 95}])
        machine._frame(); machine._frame()
        self.assertEqual(len(captures), 1)
        machine.tap_normalized(0.5, 0.5, "Alliance Tech")
        self.assertEqual(len(captures), 1)  # no dimension recapture
        machine._frame()
        self.assertEqual(len(captures), 2)  # tap invalidated
        machine.tap_normalized(0.5, 0.5, "again")
        machine.tap_normalized(0.5, 0.5, "third")
        self.assertEqual(len(captures), 3)  # second tap saw fresh frame


if __name__ == "__main__":
    unittest.main()
