"""Daily Farm audit regressions (post-#176).

Live blockers traced 2026-12-23: bright-panel false close-X taps in
traceback, OODA already-done claimed from any sub-menu, stranded
sub-menu with no OCR Back, wasteful non-claim taps before scrolling,
Collect Resources already-done treated as failure, Event Center sweep
ending stranded in its menu, talent-prep failure stranding in
Commander Info.
"""
import unittest
from unittest import mock

from PIL import Image, ImageDraw

from app.agent_loop import goal_for, run_ooda
from app.vision_detectors import detect_close_x, detect_visual_cues


def region(label, x, y, **extra):
    return {"label": label, "left": x, "top": y, "width": 40, "height": 30,
            "confidence": 96, **extra}


class CloseXContrastTests(unittest.TestCase):
    def test_bright_uniform_and_panel_are_not_close_x(self):
        # All-white frame previously yielded 12 false close_x cues; the
        # traceback path taps cues[0], i.e. an arbitrary bright panel point.
        for size in ((320, 180), (640, 360), (1280, 720)):
            with self.subTest(size=size):
                self.assertEqual(
                    detect_close_x(Image.new("RGB", size, (255, 255, 255))), [])
                self.assertEqual(
                    detect_close_x(Image.new("RGB", size, (242, 240, 235))), [])

    def test_edge_and_small_images_never_crash_any_detector(self):
        for size in ((1, 1), (8, 8), (17, 17), (19, 19), (20, 100),
                     (100, 20), (63, 47), (321, 181)):
            with self.subTest(size=size):
                cues = detect_visual_cues(Image.new("RGB", size, (255, 255, 255)))
                self.assertIsInstance(cues["close_x"], list)

    def test_real_glyph_on_dark_and_gold_still_detected(self):
        for bg in ((25, 30, 40), (230, 180, 60), (200, 40, 40)):
            with self.subTest(bg=bg):
                image = Image.new("RGB", (640, 360), bg)
                draw = ImageDraw.Draw(image)
                draw.line((580, 28, 612, 60), fill=(245, 245, 245), width=5)
                draw.line((612, 28, 580, 60), fill=(245, 245, 245), width=5)
                self.assertTrue(
                    any(d["kind"] == "close_x" for d in detect_close_x(image)))


class OodaStrandedAndAlreadyDoneTests(unittest.TestCase):
    def test_wrong_submenu_is_not_already_done(self):
        # Stranded in Commander Info (a sub-menu, but not the quest
        # surface): backing to nest must NOT claim already-done; the
        # loop must then enter Quests from the HUD and check there.
        frames = {
            "commander": {"text": "Commander Info Gear Gene Cell",
                          "fingerprint": "c", "regions": []},
            "nest": {"text": "Nest Quests Mail Alliance", "fingerprint": "h",
                     "scene": "nest_overview", "screen_state": "nest_hud",
                     "regions": [region("Quests", 10, 200)]},
            "quests": {"text": "Quests Daily Quest Completed",
                       "fingerprint": "q", "regions": [region("X", 100, 10)]},
        }
        state = {"frame": frames["commander"]}
        backs = []

        def back(_before, candidate):
            backs.append(candidate["label"])
            state["frame"] = frames["nest"]
            return state["frame"]

        def act(_before, candidate):
            state["frame"] = frames["quests"]
            return state["frame"]

        result = run_ooda(goal_for("quest_rewards"),
                          observe=lambda: state["frame"], act=act,
                          scroll=lambda _f: None, back=back)
        self.assertTrue(result.success)
        self.assertEqual(result.reason, "already_done_no_claimable")
        # No OCR Back existed in Commander Info: Android Back recovery used.
        self.assertIn("Android Back", backs)

    def test_scroll_before_nonclaim_taps_in_submenu(self):
        # Claim below the fold: scroll once before tapping signal-only
        # labels (each tap is a full verified-tap vision cycle and can
        # strand the routine in a neighbouring menu).
        menu = {"text": "Mail Inbox System Mail", "fingerprint": "m1",
                "regions": [region("Mail", 300, 10),
                            region("System Mail", 300, 60)]}
        scrolled = {"text": "Mail Inbox System Mail Claim", "fingerprint": "m2",
                    "regions": [region("Mail", 300, 10),
                                region("System Mail", 300, 60),
                                region("Claim", 300, 100)]}
        # Outcome evidence on the destination frame's text; only the
        # Close control remains tappable, so the loop backs to nest.
        claimed = {"text": "Mail System Mail Claimed", "fingerprint": "m3",
                   "regions": [region("X", 500, 10)]}
        nest = {"text": "Nest Quests Specialized Ant Queen More",
                "fingerprint": "h",
                "scene": "nest_overview", "screen_state": "nest_hud",
                "regions": [region("Quests", 100, 900),
                            region("Specialized Ant", 200, 900),
                            region("Queen", 300, 400),
                            region("More", 500, 900)]}
        tapped = []

        def act(_before, candidate):
            tapped.append(candidate["label"])
            return claimed

        result = run_ooda(goal_for("base_rewards"), observe=lambda: menu,
                          act=act, scroll=lambda _f: scrolled,
                          back=lambda _f, _c: nest)
        self.assertTrue(result.success)
        self.assertEqual(tapped, ["Claim"])

    def test_nonclaim_submenu_taps_are_capped(self):
        menu = {"text": "Alliance Help Gift Tasks Shop Members",
                "fingerprint": "a",
                "regions": [region("Alliance", 10, 10), region("Gift", 10, 60),
                            region("Help", 10, 110), region("Alliance", 10, 160)]}
        nest = {"text": "Nest Alliance Mail", "fingerprint": "h",
                "scene": "nest_overview", "screen_state": "nest_hud",
                "regions": [region("Alliance", 10, 200)]}
        tapped = []

        def act(_before, candidate):
            tapped.append(candidate["label"])
            return menu  # same menu every time; labels repeat at new coords

        run_ooda(goal_for("alliance_tasks"), observe=lambda: menu,
                          act=act, scroll=lambda _f: None,
                          back=lambda _f, _c: nest)
        # Help is claim-like (CLAIM_RE) so it may tap once; signal-only
        # labels must not be tapped repeatedly / unboundedly.
        self.assertLessEqual(len(tapped), 3)
        self.assertEqual(len(tapped), len(set(tapped)))


class CollectResourcesNoopTests(unittest.TestCase):
    def test_claim_available_only_noop_helper(self):
        from app.runtime_worker import already_done_noop_result
        result = already_done_noop_result(
            "collect_resources", "nest_overview", {"claim_available_only": True})
        self.assertIsNotNone(result)
        self.assertTrue(result["success"])
        self.assertTrue(result["already_done"])
        self.assertEqual(result["tap_count"], 0)
        # Not on nest HUD, or option off, or other routine: no free pass.
        self.assertIsNone(already_done_noop_result(
            "collect_resources", "modal_dialog", {"claim_available_only": True}))
        self.assertIsNone(already_done_noop_result(
            "collect_resources", "nest_overview", {"claim_available_only": False}))
        self.assertIsNone(already_done_noop_result(
            "gather_resources", "nest_overview", {"claim_available_only": True}))


class EventCenterReturnTests(unittest.TestCase):
    def test_sweep_returns_to_nest(self):
        from app.runtime_worker import DirectADBExecutor
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        event = {"text": "Event Center Regular Events", "regions": [],
                 "vision_intelligence_v4": {"scene": "event_center"}}
        nest = {"text": "Nest", "regions": [],
                "vision_intelligence_v4": {"scene": "nest_overview"}}
        executor._capture_inspection = lambda *a, **k: event
        executor._has_label = lambda inspection, labels: True
        executor._best_region = lambda inspection, labels: None
        back_calls = []

        def tap_back(*args, **kwargs):
            back_calls.append(args)
            return nest
        executor._tap_back_once = tap_back
        with mock.patch("app.runtime_worker.record_execution_log"):
            result = executor._execute_event_center_sweep(
                {}, {"id": "i1"}, {"regular_events_enabled": True,
                                  "holiday_events_enabled": True},
                None, "adb", "serial")
        self.assertTrue(back_calls)
        self.assertTrue(result["returned_to_nest"])


class TalentPrepExitTests(unittest.TestCase):
    def test_failed_talent_prep_exits_commander_info(self):
        from app import runtime_worker
        from app.runtime_worker import DirectADBExecutor
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._activate_talent_preset = mock.Mock(
            side_effect=RuntimeError("preset locked"))
        executor._exit_commander_info = mock.Mock()
        task = {"nest_id": "n1"}
        with mock.patch.object(runtime_worker, "connect") as connect, \
                mock.patch("app.runtime_worker.record_execution_log"):
            connect.return_value.__enter__.return_value.execute.return_value \
                .fetchone.return_value = None
            with mock.patch("app.automation.safe_options",
                            return_value={"auto_switch_by_task": True}):
                taps = executor._prepare_task_talent_tree(
                    task, "i1", "adb", "serial", "gather_resources", None)
        self.assertEqual(taps, [])
        executor._exit_commander_info.assert_called_once()


if __name__ == "__main__":
    unittest.main()
