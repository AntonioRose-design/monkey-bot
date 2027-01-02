"""Alliance Tech donation proof + routine speed regressions.

2026-12-24 live failures: Daily Quest Go opened Alliance hub, counted
the donate task visited, never opened Alliance Tech, never donated.
Contract: destination proof -> exact safe Donate tap -> outcome
evidence, fail-closed named [alliance_tech_*] codes, auto-labeled.
Speed: fast-first post-tap settle, template-skip, verified-anchor
cache, tighter wait polls -- destination proof / spend guards /
fail-closed unchanged, measured with a fake clock harness.
"""
import unittest
from unittest.mock import patch

from PIL import Image

from app.auto_explorer import (
    alliance_hub_proof,
    alliance_tech_already_done,
    alliance_tech_donate_region,
    alliance_tech_donation_outcome,
    alliance_tech_screen_proof,
)
from app.telemetry import failure_code_for
from app.wait_for_condition import (
    DEFAULT_INITIAL_INTERVAL_SECONDS,
    DEFAULT_MAX_INTERVAL_SECONDS,
    wait_for_condition,
)


def _region(label, left=100, top=100, width=200, height=50, confidence=95):
    return {"label": label, "left": left, "top": top, "width": width,
            "height": height, "confidence": confidence}


HUB = [_region("Alliance Tech", 100, 300), _region("Alliance Help", 400, 300),
       _region("Gift Level", 100, 500), _region("Territory", 400, 500),
       _region("Member", 100, 700), _region("Shop", 400, 700)]
TECH = [_region("Alliance Tech", 300, 80), _region("Recommended", 100, 200),
        _region("Donate", 400, 900), _region("Contribution 3/10", 100, 900)]


class AllianceProofHelperTests(unittest.TestCase):
    def test_hub_tile_alone_is_not_tech_screen_proof(self):
        self.assertFalse(alliance_tech_screen_proof(
            "Alliance Tech Alliance Help Gift Level", HUB)["proven"])
        self.assertTrue(alliance_hub_proof(
            "Alliance Tech Alliance Help Gift Level", HUB)["proven"])

    def test_tech_screen_proof_needs_second_evidence(self):
        self.assertTrue(alliance_tech_screen_proof(
            "Alliance Tech Recommended Donate", TECH)["proven"])

    def test_donate_region_exact_safe_and_diamond_row_rejected(self):
        self.assertIsNotNone(alliance_tech_donate_region(TECH))
        diamond_row = TECH + [_region("💎 50", 650, 900)]
        self.assertIsNone(alliance_tech_donate_region(diamond_row))
        resource_row = TECH + [_region("10,000", 650, 900)]
        self.assertIsNotNone(alliance_tech_donate_region(resource_row))
        self.assertIsNone(alliance_tech_donate_region(
            [_region("Donate Now Please", 400, 900)]))

    def test_already_done_and_outcome_level_agnostic(self):
        self.assertTrue(alliance_tech_already_done(
            "Donation limit reached", []))
        self.assertTrue(alliance_tech_already_done(
            "Contribution 7/7", [_region("Contribution 7/7")]))
        self.assertTrue(alliance_tech_donation_outcome(
            "Contribution 3/10", "Contribution 4/10", [])["proven"])
        self.assertFalse(alliance_tech_donation_outcome(
            "Alliance Tech Donate", "Alliance Tech Recommended", [])["proven"])

    def test_failure_codes_not_generic(self):
        for code in ("alliance_tech_destination_unverified",
                     "alliance_tech_entry_not_found",
                     "alliance_tech_donate_not_found",
                     "alliance_tech_donation_unverified",
                     "alliance_tech_diamond_blocked",
                     "alliance_tech_insufficient_resources"):
            self.assertEqual(failure_code_for(f"[{code}] expected x"), code)


def _inspection(regions, scene="alliance"):
    text = " ".join(r["label"] for r in regions)
    return {"image": Image.new("RGB", (1080, 1920), (10, 10, 10)),
            "regions": regions, "text": text, "fingerprint": text,
            "vision_intelligence_v4": {"scene": scene, "confidence": 0.9},
            "vision_intelligence": {"screen_state": scene,
                                    "screen_confidence": 0.9,
                                    "blocked": False, "ambiguous": False,
                                    "overlay": {"blocked": False}}}


class _ExecutorHarness:
    """DirectADBExecutor donate method with scripted frames/taps."""

    def __init__(self, frames):
        from app.runtime_worker import DirectADBExecutor
        self.executor = DirectADBExecutor.__new__(DirectADBExecutor)
        self.frames = list(frames)
        self.taps = []
        ex = self.executor
        ex._best_region = lambda insp, labels: next(
            (r for r in insp["regions"] if r["label"] in labels), None)

        def tap(instance_id, routine_label, adb_path, adb_serial, inspection,
                region, taps, stop_event=None, **kwargs):
            self.taps.append(region["label"])
            taps.append({"label": region["label"]})
            return self.frames.pop(0) if self.frames else inspection
        ex._tap_verified_region = tap
        ex._capture_inspection = lambda *a, **k: (
            self.frames.pop(0) if self.frames else _inspection(HUB))
        ex._check_stop = lambda stop_event: None

    def donate(self, first):
        return self.executor._complete_alliance_tech_donation(
            "1", "Daily Quest", "adb", "serial", first, [],
            stop_event=None)


class AllianceDonateExecutorTests(unittest.TestCase):
    def test_hub_to_tech_to_donate_outcome(self):
        after_donate = _inspection(
            [_region("Alliance Tech", 300, 80),
             _region("Recommended", 100, 200),
             _region("Donation limit reached", 300, 900)],
            scene="alliance_tech")
        harness = _ExecutorHarness([_inspection(TECH, "alliance_tech"),
                                    after_donate])
        _, result = harness.donate(_inspection(HUB))
        self.assertEqual(harness.taps, ["Alliance Tech", "Donate"])
        self.assertEqual(result["donations"], 1)
        self.assertTrue(result["outcome_evidence"])

    def test_hub_without_tile_fails_closed_no_tap(self):
        harness = _ExecutorHarness([])
        with self.assertRaisesRegex(RuntimeError,
                                    "alliance_tech_entry_not_found"):
            harness.donate(_inspection(
                [r for r in HUB if r["label"] != "Alliance Tech"]))
        self.assertEqual(harness.taps, [])

    def test_tile_tap_destination_unverified(self):
        harness = _ExecutorHarness([_inspection(HUB), _inspection(HUB)])
        with self.assertRaisesRegex(
                RuntimeError, "alliance_tech_destination_unverified"):
            harness.donate(_inspection(HUB))
        self.assertEqual(harness.taps, ["Alliance Tech"])

    def test_tech_proven_no_donate_not_done(self):
        tech_no_donate = [_region("Alliance Tech", 300, 80),
                          _region("Recommended", 100, 200),
                          _region("Contribution", 100, 900)]
        harness = _ExecutorHarness([_inspection(tech_no_donate,
                                                "alliance_tech")])
        with self.assertRaisesRegex(RuntimeError,
                                    "alliance_tech_donate_not_found"):
            harness.donate(_inspection(HUB))

    def test_donate_tap_no_outcome_unverified(self):
        harness = _ExecutorHarness([_inspection(TECH, "alliance_tech"),
                                    _inspection(TECH, "alliance_tech"),
                                    _inspection(TECH, "alliance_tech")])
        with self.assertRaisesRegex(
                RuntimeError, "alliance_tech_donation_unverified"):
            harness.donate(_inspection(HUB))

    def test_already_done_verified_noop(self):
        tech_done = [_region("Alliance Tech", 300, 80),
                     _region("Recommended", 100, 200),
                     _region("Donation limit reached", 300, 900)]
        harness = _ExecutorHarness([_inspection(tech_done, "alliance_tech")])
        _, result = harness.donate(_inspection(HUB))
        self.assertEqual(result["donations"], 0)
        self.assertTrue(result["already_done"])
        self.assertEqual(harness.taps, ["Alliance Tech"])


class AllianceFlyerTests(unittest.TestCase):
    def test_flyer_fails_closed_without_tech_tile(self):
        from app.routines import alliance
        machine = _FakeMachine([HUB[1:], HUB[1:]])
        with self.assertRaisesRegex(RuntimeError,
                                    "alliance_tech_entry_not_found"):
            alliance._donate_tech(machine, {})


class _FakeMachine:
    def __init__(self, frames):
        self.frames = list(frames)
        self.last_frame = Image.new("RGB", (1080, 1920))
        self.press_back_callback = lambda *a: None
        self.taps = []

    def _frame(self):
        return self.last_frame

    @property
    def inspect_callback(self):
        return lambda: self.frames[0] if self.frames else []

    def tap_ocr_target(self, terms, **kwargs):
        regions = self.frames[0] if self.frames else []
        for region in regions:
            if any(t.casefold() in region["label"].casefold() for t in terms):
                self.taps.append(region["label"])
                if len(self.frames) > 1:
                    self.frames.pop(0)
                return region
        return None

    def tap_normalized(self, x, y, label, **kwargs):
        self.taps.append(label)
        if len(self.frames) > 1:
            self.frames.pop(0)

    def wait_until(self, predicate, **kwargs):
        regions = self.frames[0] if self.frames else []
        text = " ".join(r["label"] for r in regions)
        return text, regions


class SpeedHarnessTests(unittest.TestCase):
    def test_wait_poll_intervals_tightened(self):
        self.assertLessEqual(DEFAULT_INITIAL_INTERVAL_SECONDS, 0.05)
        self.assertLessEqual(DEFAULT_MAX_INTERVAL_SECONDS, 0.20)

    def test_wait_returns_first_settled_poll_measured(self):
        clock = [0.0]
        frames = [{"scene": "loading"}, {"scene": "loading"},
                  {"scene": "alliance_tech"}]
        result = wait_for_condition(
            lambda: frames.pop(0),
            lambda insp: insp["scene"] == "alliance_tech",
            timeout=8.0, clock=lambda: clock[0],
            sleep=lambda s: clock.__setitem__(0, clock[0] + s))
        self.assertEqual(result.polls, 3)
        # Two naps: 40ms + 64ms -- no fixed-sleep floor.
        self.assertLess(result.elapsed_seconds, 0.15)

    def test_fast_post_tap_settle_skips_full_capture(self):
        from app.runtime_worker import DirectADBExecutor
        ex = DirectADBExecutor.__new__(DirectADBExecutor)
        ex._clock = lambda: 0.0
        ex._sleep = lambda s: None
        calls = {"fast": 0, "full": 0}
        before = _inspection(HUB)
        after = _inspection(TECH, scene="alliance_tech")

        def fast_capture(*a, **k):
            calls["fast"] += 1
            return after

        def full_capture(*a, **k):
            calls["full"] += 1
            return after
        ex._capture_fast_inspection = fast_capture
        ex._capture_inspection = full_capture
        ex._active_deadline = lambda instance_id: None
        ex._record_telemetry_event = lambda *a, **k: None

        class _V4:
            def verify_transition(self, expected, actual, source, conf):
                return {"matched": actual == expected,
                        "interruption": False}
        ex.vision_intelligence_v4 = _V4()
        result = ex._wait_post_tap(
            "1", "adb", "serial", before=before,
            expected_scene="alliance_tech", source_scene="alliance",
            require_transition=True, timeout=8.0, region_label="Alliance Tech")
        self.assertEqual(calls, {"fast": 1, "full": 0})
        self.assertEqual(result["post_tap_wait"]["path"], "fast")

    def test_fast_settle_ambiguous_escalates_to_full(self):
        from app.runtime_worker import DirectADBExecutor
        ex = DirectADBExecutor.__new__(DirectADBExecutor)
        now = [0.0]
        ex._clock = lambda: now[0]
        ex._sleep = lambda s: now.__setitem__(0, now[0] + s)
        ex._now = lambda: now[0]
        calls = {"fast": 0, "full": 0}
        before = _inspection(HUB)
        unknown = _inspection([_region("Loading")], scene="unknown")
        after = _inspection(TECH, scene="alliance_tech")

        def fast_capture(*a, **k):
            calls["fast"] += 1
            return unknown

        def full_capture(*a, **k):
            calls["full"] += 1
            return after
        ex._capture_fast_inspection = fast_capture
        ex._capture_inspection = full_capture
        ex._active_deadline = lambda instance_id: None
        ex._record_telemetry_event = lambda *a, **k: None

        class _V4:
            def verify_transition(self, expected, actual, source, conf):
                return {"matched": actual == expected,
                        "interruption": False}
        ex.vision_intelligence_v4 = _V4()
        result = ex._wait_post_tap(
            "1", "adb", "serial", before=before,
            expected_scene="alliance_tech", source_scene="alliance",
            require_transition=True, timeout=8.0, region_label="Alliance Tech")
        self.assertGreaterEqual(calls["full"], 1)
        self.assertEqual(result["post_tap_wait"]["path"], "full")

    def test_template_skip_high_confidence_noncanonical(self):
        from app.auto_harvester import AutoHarvester
        harvester = AutoHarvester.__new__(AutoHarvester)
        scored = []
        harvester._template_score = lambda iid, img, region, fingerprint="": (
            scored.append(region["label"]), 0.9)[1]
        import threading
        from app.perception import PerceptionCache
        harvester._lock = threading.Lock()
        harvester._perception_cache = PerceptionCache()
        regions = [_region("Donate", confidence=95),
                   _region("Some Player Name", confidence=99),
                   _region("Blurry Label", confidence=50)]
        with patch.object(AutoHarvester, "_ocr_scan",
                          return_value=(regions, "text", "ok", [])):
            result = harvester.inspect_live_frame(
                "1", _png_bytes())
        self.assertIn("Donate", scored)
        self.assertIn("Blurry Label", scored)
        self.assertNotIn("Some Player Name", scored)
        timing = result["perception"]["timing_ms"]
        self.assertEqual(timing["template_regions_skipped"], 1)
        self.assertIn("inspect_total", timing)


class FrameReuseTests(unittest.TestCase):
    """Recut of PR 332: 0.6s frame reuse, tap invalidation."""

    def _machine(self, now, captures, taps):
        from app.routines.base import BaseRoutineStateMachine

        def capture():
            captures.append(1)
            return Image.new("RGB", (100, 200))

        return BaseRoutineStateMachine(
            "alliance_support", capture=capture,
            tap=lambda x, y, label: taps.append((x, y, label)),
            swipe=lambda *a, **k: None,
            inspect=lambda: [{"label": "Alliance Tech", "left": 10,
                              "top": 10, "width": 20, "height": 10,
                              "confidence": 95}],
            clock=lambda: now[0])

    def test_reuse_expiry_and_tap_invalidation(self):
        now, captures, taps = [0.0], [], []
        machine = self._machine(now, captures, taps)
        machine._frame()
        machine._frame()
        self.assertEqual(len(captures), 1)  # <=0.6s reuse
        now[0] += 0.7
        machine._frame()
        self.assertEqual(len(captures), 2)  # expired, recaptured
        machine.tap_normalized(0.5, 0.5, "Alliance Tech")
        self.assertEqual(len(captures), 2)  # no dimension recapture
        machine._frame()
        self.assertEqual(len(captures), 3)  # tap invalidated
        machine.tap_normalized(0.5, 0.5, "again")
        machine.tap_normalized(0.5, 0.5, "third")
        self.assertEqual(len(captures), 4)  # second tap saw fresh frame
        self.assertEqual(len(taps), 3)

    def test_tap_after_expiry_recaptures(self):
        now, captures, taps = [0.0], [], []
        machine = self._machine(now, captures, taps)
        machine._frame()
        self.assertEqual(len(captures), 1)
        now[0] += 0.7
        machine.tap_normalized(0.5, 0.5, "Alliance Tech")
        # The held frame expired before the tap, so the tap must
        # recapture fresh instead of reusing stale dimensions.
        self.assertEqual(len(captures), 2)
        self.assertEqual(len(taps), 1)

    def test_wait_polls_and_swipe_never_reuse(self):
        now, captures, taps = [0.0], [], []
        machine = self._machine(now, captures, taps)
        machine._frame()
        machine._text_regions()
        self.assertEqual(len(captures), 2)  # poll path is always fresh
        machine.swipe_normalized(0.5, 0.8, 0.5, 0.3)
        machine._frame()
        self.assertEqual(len(captures), 3)  # swipe invalidated


class AllianceWaitReuseTests(unittest.TestCase):
    def test_donate_reuses_wait_results_no_recapture(self):
        from app.routines import alliance
        from app.routines.flyer_common import frame_text as real_frame_text
        done = [_region("Alliance Tech", 300, 80),
                _region("Recommended", 100, 200),
                _region("Donation limit reached", 300, 900)]
        machine = _FakeMachine([HUB, TECH, done])
        calls = []

        def counting_frame_text(m):
            calls.append(1)
            return real_frame_text(m)

        with patch.object(alliance, "frame_text", counting_frame_text):
            result = alliance._donate_tech(machine, {})
        self.assertEqual(result["donations"], 1)
        # Only the donation loop re-reads; both waits reuse their
        # result instead of paying a frame_text recapture each.
        self.assertEqual(len(calls), 1)


def _png_bytes():
    from io import BytesIO
    buf = BytesIO()
    Image.new("RGB", (320, 180), (5, 5, 5)).save(buf, format="PNG")
    return buf.getvalue()


if __name__ == "__main__":
    unittest.main()
