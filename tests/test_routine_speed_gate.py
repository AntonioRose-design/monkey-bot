"""Speed gate: every routine on a timing budget (Beard, 2027-01-02).

Live shape: Scan Characters slower than a snail, blocked then
continued, finished with no capture. Then Antonio expanded it: every
routine peak performance, near-instant not too fast, exact identity
and safety unchanged.

Mutation cases are named: reintroducing a fixed sleep floor, full
OCR per poll, preview contention, a duplicate queen capture, replay
taps for a dedicated routine, or a slow run reading clean must each
fail here.
"""
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.adb_transport import CaptureDeferred, capture_png, capture_priority_state
from app.automation import CATALOG, ON_DEMAND_ROUTINES
from app.character_switcher import CharacterSwitcher, cropped_fingerprint
from app.routine_timing import ROUTINE_BUDGETS_MS, assess_timing, budget_for
from app.run_verdict import build_verdict


def _timing(first=600, step=700, total=8000):
    return {"first_action_ms": first, "total_ms": total,
            "steps": [{"name": "tap:More", "kind": "tap",
                       "duration_ms": step}]}


class BudgetTableTests(unittest.TestCase):
    def test_every_catalog_routine_has_a_budget(self):
        keys = set(CATALOG) | set(ON_DEMAND_ROUTINES)
        self.assertEqual(keys - set(ROUTINE_BUDGETS_MS), set())
        self.assertEqual(len(keys), 50)

    def test_scan_and_switch_budgets_match_live_bar(self):
        scan = budget_for("scan_characters", {"characters_scanned": 6})
        self.assertEqual(scan["first_action"], 2000)
        self.assertEqual(scan["tap_scene_typical"], 1500)
        self.assertEqual(scan["total_typical"], 15000)
        switch = budget_for("switch_characters", {})
        self.assertEqual(switch["total_typical"], 20000)
        self.assertEqual(switch["total_hard"], 35000)

    def test_slow_verdict_never_clean_fast_for_any_routine(self):
        for key in ("scan_characters", "mail", "arena", "daily_quest"):
            with self.subTest(routine=key):
                info = assess_timing(key, 999_000, {"timing": _timing()})
                self.assertIn(info["speed_class"], ("slow", "slow_step"))
                self.assertFalse(info["clean_fast"])

    def test_unmeasured_timing_is_not_clean_fast(self):
        info = assess_timing("mail", 1000, {})
        self.assertFalse(info["clean_fast"])
        self.assertTrue(any(s["name"].endswith("unmeasured")
                            for s in info["slow_steps"]))

    def test_fast_measured_run_is_clean_fast(self):
        info = assess_timing("scan_characters", 9000,
                             {"characters_scanned": 6, "timing": _timing()})
        self.assertEqual(info["speed_class"], "clean_fast")
        self.assertTrue(info["clean_fast"])

    def test_slow_step_named_over_hard_step_budget(self):
        info = assess_timing("mail", 9000,
                             {"timing": _timing(step=6000)})
        self.assertEqual(info["speed_class"], "slow_step")
        self.assertTrue(any(s["name"] == "tap:More"
                            for s in info["slow_steps"]))

    def test_blocked_then_recovered_never_clean(self):
        verdict = build_verdict(
            run_id="r", routine_key="scan_characters", instance_id="oz",
            outcome="success", label="ok", duration_ms=9000,
            result={"characters_scanned": 6, "timing": _timing(),
                    "blocked_then_recovered": True})
        self.assertEqual(verdict["label"], "blocked_then_recovered")
        self.assertFalse(verdict["proof_credit"])
        self.assertEqual(verdict["streak_after"], 0)

    def test_slow_scan_verdict_label_and_no_credit(self):
        verdict = build_verdict(
            run_id="r", routine_key="scan_characters", instance_id="oz",
            outcome="success", label="ok", duration_ms=67000,
            result={"characters_scanned": 6,
                    "timing": _timing(first=5000, step=6000, total=67000)})
        self.assertEqual(verdict["label"], "slow_step")
        self.assertFalse(verdict["clean_fast"])
        self.assertFalse(verdict["proof_credit"])


class CheapPollTests(unittest.TestCase):
    def _switcher(self):
        sleeps = []
        clock = [100.0]

        def sleeper(seconds):
            sleeps.append(seconds)
            clock[0] += seconds

        switcher = CharacterSwitcher(sleeper=sleeper,
                                     clock=lambda: clock[0])
        return switcher, sleeps, clock

    def test_mutation_full_ocr_per_poll_fails(self):
        """Unchanged frames cost zero OCR; changed frame OCRs once."""
        switcher, sleeps, _clock = self._switcher()
        image = Image.new("RGB", (480, 720), (10, 10, 10))
        current = {"image": image, "lines": [], "text": "Loading",
                   "cheap_fingerprint": cropped_fingerprint(image),
                   "fingerprint": "a"}
        cheap_frames = [
            {"image": image, "cheap_fingerprint": current["cheap_fingerprint"],
             "timing_ms": {"adb": 10, "decode": 1}},
            {"image": image, "cheap_fingerprint": current["cheap_fingerprint"],
             "timing_ms": {"adb": 10, "decode": 1}},
            {"image": Image.new("RGB", (480, 720), (200, 200, 200)),
             "cheap_fingerprint": "changed",
             "timing_ms": {"adb": 10, "decode": 1}},
        ]
        roster = {"image": cheap_frames[2]["image"],
                 "lines": [{"text": "New Character", "confidence": 96,
                            "left": 1, "top": 1, "width": 10, "height": 10}],
                 "text": "New Character", "cheap_fingerprint": "changed",
                 "fingerprint": "b"}
        with patch.object(switcher, "_capture_cheap",
                          side_effect=cheap_frames) as cheap, \
                patch.object(switcher, "_ocr_image",
                             return_value=roster) as ocr:
            result = switcher._wait_for_scene(
                current, switcher._looks_like_roster, "adb", "serial",
                timeout=5.0)
        self.assertIs(result, roster)
        self.assertEqual(cheap.call_count, 3)
        self.assertEqual(ocr.call_count, 1)  # not one OCR per poll

    def test_mutation_fixed_sleep_floor_fails(self):
        """First poll immediate; sleeps only while unchanged, <=0.1s."""
        switcher, sleeps, _clock = self._switcher()
        image = Image.new("RGB", (480, 720), (10, 10, 10))
        line = {"text": "More", "confidence": 98, "left": 400,
                "top": 600, "width": 40, "height": 20}
        inspection = {"image": image, "lines": [line], "text": "More",
                      "cheap_fingerprint": cropped_fingerprint(image),
                      "fingerprint": "a"}
        changed = dict(inspection, cheap_fingerprint="changed",
                       fingerprint="b", text="Settings")
        with patch.object(switcher, "_adb"), \
                patch.object(switcher, "_capture_cheap", return_value={
                    "image": image, "cheap_fingerprint": "changed",
                    "timing_ms": {"adb": 5, "decode": 1}}), \
                patch.object(switcher, "_ocr_image", return_value=changed):
            switcher._begin_run()
            result = switcher._tap_line(
                "adb", "serial", inspection, line, "More",
                settle_seconds=0.4)
        self.assertIs(result, changed)
        self.assertEqual(sleeps, [])  # evidence ready: no floor paid
        summary = switcher.timing_summary()
        self.assertIsNotNone(summary["first_action_ms"])
        self.assertTrue(any(s["name"] == "tap:More"
                            for s in summary["steps"]))


class PreviewPriorityTests(unittest.TestCase):
    def test_mutation_preview_contention_fails(self):
        """Preview defers while a routine capture owns the serial."""
        serial = "127.0.0.1:59991"
        started = threading.Event()
        release = threading.Event()

        class SlowClient:
            def execute(self, _serial, _command, timeout=None):
                started.set()
                release.wait(5)
                raise RuntimeError("device offline")

        def routine_capture():
            try:
                capture_png("adb", serial, attempts=1,
                            socket_client=SlowClient(),
                            sleeper=lambda _s: None)
            except Exception:
                pass

        thread = threading.Thread(target=routine_capture)
        thread.start()
        try:
            self.assertTrue(started.wait(5))
            self.assertEqual(
                capture_priority_state(serial)["routine_active"], 1)
            with self.assertRaises(CaptureDeferred):
                capture_png("adb", serial, attempts=1,
                            socket_client=SlowClient(),
                            sleeper=lambda _s: None, priority="preview")
        finally:
            release.set()
            thread.join(5)


class RuntimeSpeedTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        env = patch.dict(os.environ, {
            "MONKEY_BOT_DB": str(Path(self.folder.name) / "speed.sqlite3")})
        env.start()
        self.addCleanup(env.stop)
        from app.database import connect, initialize_database
        initialize_database()
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        with connect() as db:
            db.execute(
                "INSERT INTO android_instances(id,name,status,bot_enabled,"
                "emulator_engine,emulator_state,created_at,updated_at) VALUES"
                "('slot-speed','Slot','online',1,'LDPlayer','running',?,?)",
                (now, now))

    def _executor(self):
        from app.runtime_worker import DirectADBExecutor
        return DirectADBExecutor(harvester=object())

    def test_mutation_duplicate_queen_capture_fails(self):
        executor = self._executor()
        cards = [
            {"game_state": "S374 State", "character_name": "Alpha",
             "queen_level": 41, "is_active": True, "sort_order": 0},
            {"game_state": "S514 State", "character_name": "Beta",
             "queen_level": 10, "is_active": False, "sort_order": 1},
        ]
        with patch("app.character_switcher.CharacterSwitcher.scan_all",
                   return_value=cards), \
                patch.object(executor, "_capture_inspection") as capture, \
                patch("app.runtime_worker.record_execution_log"):
            result = executor._execute_scan_characters(
                "slot-speed", "adb", "127.0.0.1:5561")
        self.assertTrue(result["success"])
        capture.assert_not_called()  # every card already has queen_level
        self.assertIn("timing", result)

    def test_queen_fallback_only_when_missing(self):
        executor = self._executor()
        cards = [{"game_state": "S374 State", "character_name": "Alpha",
                  "queen_level": None, "is_active": True, "sort_order": 0}]
        with patch("app.character_switcher.CharacterSwitcher.scan_all",
                   return_value=cards), \
                patch.object(executor, "_capture_inspection",
                             return_value={"text": "Queen Level 41"}) as capture, \
                patch("app.runtime_worker.record_execution_log"):
            result = executor._execute_scan_characters(
                "slot-speed", "adb", "127.0.0.1:5561")
        capture.assert_called_once()
        self.assertEqual(result["characters"][0]["queen_level"], 41)

    def test_mutation_replay_taps_for_dedicated_routine_fails(self):
        """Stored recording never executes before scan/switch body."""
        executor = self._executor()
        executor._routine_machines = {}
        task = {"routine_key": "scan_characters"}
        instance = {"id": "slot-speed"}
        with patch.object(executor, "_execute_saved_visual_recording") as replay, \
                patch.object(executor, "_execute_scan_characters",
                             return_value={"success": True}) as scan, \
                patch.object(executor, "_brain_preflight"), \
                patch("app.runtime_worker.record_execution_log"):
            result = executor._execute_unwrapped(
                task, instance, {}, None, None,
                adb_target=("adb", "127.0.0.1:5561"))
        self.assertTrue(result["success"])
        replay.assert_not_called()
        scan.assert_called_once()

    def test_preflight_frame_reused_when_fresh_same_serial(self):
        executor = self._executor()
        image = Image.new("RGB", (480, 720), (10, 10, 10))
        inspection = {"image": image, "text": "More Alliance",
                      "regions": [
                          {"label": "More", "confidence": 0.98,
                           "left": 400, "top": 600, "width": 40, "height": 20},
                          {"label": "Alliance", "confidence": 0.96,
                           "left": 300, "top": 600, "width": 70, "height": 20}]}
        executor._isolation_frames = {
            "slot-speed": (executor._now(), inspection, "127.0.0.1:5561")}
        seeded = executor._seeded_hud_inspection(
            "slot-speed", "127.0.0.1:5561")
        self.assertIsNotNone(seeded)
        self.assertTrue(seeded["seeded_hud_verified"])
        self.assertEqual(seeded["lines"][0]["text"], "More")
        self.assertEqual(seeded["lines"][0]["confidence"], 98.0)
        # Stale frame is never reused.
        executor._isolation_frames = {
            "slot-speed": (executor._now() - 5, inspection, "127.0.0.1:5561")}
        self.assertIsNone(executor._seeded_hud_inspection(
            "slot-speed", "127.0.0.1:5561"))


if __name__ == "__main__":
    unittest.main()


class DiagnosticRegressionTests(unittest.TestCase):
    """2027-01-02 diagnostic: false heartbeat timeout, late PASS,
    screenshot none, alliance destination, switch dialog."""

    def test_progress_beats_reset_heartbeat_age(self):
        from app import run_verdict
        run_verdict.clear_heartbeat("oz-progress")
        run_verdict.beat("oz-progress", "capture")
        first = run_verdict.heartbeat("oz-progress")
        # Simulate a long scan making progress: age must reset and
        # progress must advance, so the watchdog never reads a stale
        # capture step while work is happening.
        with run_verdict._lock:
            run_verdict._heartbeats["oz-progress"]["at"] -= 50
        self.assertTrue(run_verdict.heartbeat("oz-progress")["stalled"])
        run_verdict.beat("oz-progress", "capture:cheap_poll")
        after = run_verdict.heartbeat("oz-progress")
        self.assertFalse(after["stalled"])
        self.assertLess(after["age_seconds"], 5)
        self.assertEqual(after["progress"], first["progress"] + 1)
        self.assertEqual(after["step"], "capture:cheap_poll")
        run_verdict.clear_heartbeat("oz-progress")

    def test_switcher_captures_and_steps_beat(self):
        from app import run_verdict
        run_verdict.clear_heartbeat("oz-switcher")
        switcher = CharacterSwitcher(sleeper=lambda _s: None)
        switcher._begin_run(instance_id="oz-switcher")
        switcher._record_step("tap:More", switcher._clock(), "tap")
        entry = run_verdict.heartbeat("oz-switcher")
        self.assertIsNotNone(entry)
        self.assertEqual(entry["step"], "tap:More")
        run_verdict.clear_heartbeat("oz-switcher")

    def test_mutation_late_pass_after_terminal_timeout_fails(self):
        verdict = build_verdict(
            run_id="late", routine_key="scan_characters",
            instance_id="oz", outcome="success", label="ok",
            duration_ms=80800,
            result={"characters_scanned": 6,
                    "timing": _timing(first=5280, step=6000, total=80800),
                    "terminal_timeout": True})
        self.assertEqual(verdict["verdict"], "fail")
        self.assertEqual(verdict["label"], "routine_timeout_no_heartbeat")
        self.assertFalse(verdict["proof_credit"])
        self.assertFalse(verdict["clean_fast"])
        self.assertEqual(verdict["streak_after"], 0)

    def test_terminal_fence_consumed_once_for_started_run(self):
        from app import run_verdict
        import time as _time
        started = _time.monotonic()
        run_verdict.mark_terminal_timeout("oz-fence", "routine_timeout_no_heartbeat")
        entry = run_verdict.consume_terminal_timeout(
            "oz-fence", started_monotonic=started)
        self.assertIsNotNone(entry)
        self.assertIsNone(run_verdict.consume_terminal_timeout(
            "oz-fence", started_monotonic=started))
        # A run that starts after a fence is not fenced by it.
        run_verdict.mark_terminal_timeout("oz-fence2", "x")
        self.assertIsNone(run_verdict.consume_terminal_timeout(
            "oz-fence2", started_monotonic=_time.monotonic() + 60))

    def test_switch_dialog_exact_word_sequence_proof(self):
        switcher = CharacterSwitcher(sleeper=lambda _s: None)
        frame = {
            "text": "Switch to Oz Beard farm1 Confirm Cancel",
            "lines": [{"text": "Switch to Oz Beard", "confidence": 95},
                      {"text": "farm1 Confirm", "confidence": 95}],
            "ocr_data": {"text": ["Switch", "to", "Oz", "Beard",
                                  "farm1", "Confirm", "Cancel"]},
        }
        self.assertTrue(switcher._dialog_proof(frame, "Oz Beard farm1"))
        # Near name and case variant never prove.
        self.assertFalse(switcher._dialog_proof(frame, "Oz Beard farm2"))
        self.assertFalse(switcher._dialog_proof(frame, "oz beard farm1"))
        # Missing Switch/Confirm never proves.
        no_confirm = dict(frame, text="Oz Beard farm1 Cancel",
                          lines=[{"text": "Oz Beard farm1 Cancel",
                                  "confidence": 95}],
                          ocr_data={"text": ["Oz", "Beard", "farm1",
                                             "Cancel"]})
        self.assertFalse(switcher._dialog_proof(no_confirm, "Oz Beard farm1"))

    def test_alliance_destination_wait_polls_until_proven(self):
        from app.runtime_worker import DirectADBExecutor
        executor = DirectADBExecutor(harvester=object())
        frames = [{"text": "Loading", "regions": []},
                  {"text": "Alliance Tech Recommended Donate",
                   "regions": []}]
        calls = []
        def fake_wait(instance_id, adb_path, adb_serial, predicate,
                      timeout=8.0, stop_event=None, fast=False,
                      description="condition", record_timeout=True):
            for frame in frames:
                calls.append(frame)
                if predicate(frame):
                    return frame
            from app.wait_for_condition import WaitTimeoutError
            raise WaitTimeoutError(description, timeout=timeout, polls=len(frames))
        with patch.object(executor, "_wait_for_condition", fake_wait):
            result = executor._wait_destination(
                "oz", "adb", "serial", frames[0],
                lambda f: "Alliance Tech" in f["text"],
                timeout=4.0, description="alliance_tech_destination")
        self.assertIs(result, frames[1])
        self.assertEqual(len(calls), 2)

    def test_alliance_destination_timeout_returns_last_frame_no_tap(self):
        from app.runtime_worker import DirectADBExecutor
        from app.wait_for_condition import WaitTimeoutError
        executor = DirectADBExecutor(harvester=object())
        current = {"text": "Unknown", "regions": []}
        def fake_wait(*args, **kwargs):
            raise WaitTimeoutError("x", timeout=4.0, polls=9, last_scene="unknown")
        with patch.object(executor, "_wait_for_condition", fake_wait), \
                patch.object(executor, "_tap") as tap:
            result = executor._wait_destination(
                "oz", "adb", "serial", current,
                lambda f: False, timeout=4.0,
                description="alliance_tech_destination")
        self.assertIs(result, current)
        tap.assert_not_called()

    def test_verdict_screenshot_saved_from_last_frame(self):
        from app.runtime_worker import DirectADBExecutor
        executor = DirectADBExecutor(harvester=object())
        image = Image.new("RGB", (480, 720), (30, 60, 90))
        executor._last_inspections = {"oz-shot": {"image": image,
                                                  "text": "HUD",
                                                  "regions": []}}
        context = {"instance_id": "oz-shot", "run_id": "shot-test-run",
                   "routine_key": "scan_characters",
                   "started_monotonic": __import__("time").monotonic(),
                   "identity": {}}
        captured = {}
        def fake_emit(verdict):
            captured.update(verdict)
            return verdict
        with patch("app.run_verdict.emit_verdict", fake_emit), \
                patch("app.runtime_worker.safe_record_run_event"), \
                patch("app.runtime_worker.safe_finish_routine_run"):
            executor._finish_telemetry_run(
                context, "success",
                metadata={"executor": "character_switcher",
                          "characters_scanned": 6,
                          "timing": _timing()})
        self.assertEqual(captured.get("screenshot"),
                         "shot-test-run_frame.png")
        shot = Path(__file__).resolve().parents[1] / "logs" / "verdicts" / "shot-test-run_frame.png"
        self.assertTrue(shot.is_file())
        shot.unlink()
