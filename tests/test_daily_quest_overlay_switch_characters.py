"""Beard of Oz Daily Quest overlay no-op + Switch Characters routine.

Live shape (2026-12-25): Daily Quest exited in <45s from a monetization
overlay / left drawer with no destination and no action, yet reported a
clean pass.  The overlay frame OCR contains "Daily Quest" (behind/inside
the offer), the old page check accepted that text alone, no Go rows were
found, every task was skipped, and "already done" + drawer-as-nest made
it a false success.

These tests drive the real _execute_daily_quest / _ensure_daily_quest_page
execution path with scripted frames (no ADB/emulator): safe dismissal is
visual-X / Android-Back only, never a purchase control, and success needs
destination proof plus outcome evidence -- or a named failure.
"""
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from app.popup_interrupter import OFFER, classify_popup
from app.runtime_worker import DirectADBExecutor, classify_failure
from app.telemetry import failure_code_for


def region(label, left=100, top=100, width=220, height=44, confidence=95):
    return {"label": label, "left": left, "top": top, "width": width,
            "height": height, "confidence": confidence}


def frame(text, scene, regions=(), fingerprint="fp"):
    return {
        "text": text,
        "regions": list(regions),
        "image": Image.new("RGB", (1080, 1920), (20, 20, 20)),
        "vision_intelligence_v4": {"scene": scene, "confidence": 0.92},
        "fingerprint": fingerprint,
    }


def overlay_frame(fingerprint="overlay"):
    # Monetization overlay whose OCR still contains "Daily Quest".
    return frame(
        "Daily Quest Special Offer Buy Now $4.99 Diamond Pack",
        "monetization_overlay",
        [region("Daily Quest", left=60, top=80),
         region("Buy Now", left=400, top=900, width=280, height=70),
         region("Close X", left=980, top=60, width=60, height=60)],
        fingerprint,
    )


def drawer_frame(fingerprint="drawer"):
    return frame(
        "Daily Quest SVIP Privilege Card Monthly Pass $9.99 Manage Char. Settings",
        "left_drawer_open",
        [region("Daily Quest", left=60, top=300),
         region("Manage Char.", left=60, top=420),
         region("Settings", left=60, top=520)],
        fingerprint,
    )


def nest_frame(fingerprint="nest"):
    return frame(
        "Queen Power Mail Alliance Quests Bag More",
        "nest_overview",
        [region("Quests", left=700, top=1750, width=140),
         region("Mail", left=120, top=1750, width=120),
         region("Alliance", left=320, top=1750, width=160)],
        fingerprint,
    )


def quests_tab_frame(fingerprint="quests-tab"):
    # Quest menu with the Daily Quest *tab* only: not the Daily Quest page.
    return frame(
        "Quests Daily Quest Advanced Quest Reward",
        "quest_menu",
        [region("Daily Quest", left=80, top=220),
         region("Advanced Quest", left=420, top=220, width=260),
         region("Reward", left=760, top=220, width=160)],
        fingerprint,
    )


def daily_quest_page(fingerprint="dq", *, go=True, completed=False):
    regions = [region("Daily Quest", left=60, top=80),
               region("Back", left=40, top=1750, width=120)]
    text = "Daily Quest 90/150 Activity Points"
    if go:
        regions += [
            region("Help Ally 10x", left=80, top=500, width=360),
            region("Go", left=880, top=500, width=120),
        ]
        text += " Help Ally 10x Go"
    if completed:
        regions += [region("Help Ally 10x", left=80, top=500, width=360),
                    region("Completed", left=820, top=500, width=180)]
        text += " Help Ally 10x Completed 150/150"
    return frame(text, "daily_quest", regions, fingerprint)


def make_executor():
    executor = DirectADBExecutor.__new__(DirectADBExecutor)
    executor._resource_guardian_context = {}
    executor._popup_budgets = {}
    executor._popup_capture_guard = set()
    executor._last_inspections = {}
    executor._sleep = lambda _s: None
    clock = {"t": 0.0}

    def _now():
        clock["t"] += 0.2
        return clock["t"]

    executor._now = _now
    executor.resource_guardian = Mock()
    executor.resource_guardian.evaluate_action.return_value = {"allowed": True}
    executor.vision_intelligence_v4 = Mock()
    executor.vision_intelligence_v4.safe_tap_point.return_value = {
        "safe": True, "x": 1010, "y": 90}
    executor.vision_intelligence_v4.choose_match_method.return_value = {
        "method": "OCR", "reliability": 0.9, "score": 0.9}
    executor._tap = Mock()
    executor._invalidate_perception = Mock()
    executor._record_popup_telemetry = Mock()
    return executor


class DailyQuestPageProofTests(unittest.TestCase):
    def test_overlay_and_drawer_text_is_not_daily_quest_page(self):
        executor = make_executor()
        self.assertFalse(executor._daily_quest_page_visible(overlay_frame()))
        self.assertFalse(executor._daily_quest_page_visible(drawer_frame()))
        self.assertFalse(executor._daily_quest_page_visible(quests_tab_frame()))
        self.assertTrue(executor._daily_quest_page_visible(daily_quest_page()))
        self.assertTrue(executor._daily_quest_page_visible(
            daily_quest_page(go=False, completed=True)))

    def test_shop_destination_price_text_is_not_backed_out_of(self):
        executor = make_executor()
        shop = frame("Alliance Shop Diamond Pack $4.99 Free Token Claim",
                     "shop", [region("Alliance Shop"), region("Claim", top=600)])
        result = executor._clear_daily_quest_blocker(
            "slot-1", "adb", "serial", shop, [])
        self.assertIs(result, shop)
        executor._tap.assert_not_called()

    def test_left_drawer_offer_classifies_as_offer(self):
        self.assertEqual(classify_popup(drawer_frame()), OFFER)
        plain_drawer = frame(
            "Manage Char. Settings Guide Rank", "left_drawer_open",
            [region("Manage Char."), region("Settings", top=300)])
        self.assertNotEqual(classify_popup(plain_drawer), OFFER)


class DailyQuestExecutionPathTests(unittest.TestCase):
    def run_daily_quest(self, executor, options=None):
        if options is None:
            from app.auto_explorer import DAILY_QUEST_TASKS
            options = {task["key"]: task["key"] == "help_ally"
                       for task in DAILY_QUEST_TASKS}
        with patch("app.runtime_worker.record_execution_log"):
            return executor._execute_daily_quest(
                {"id": "t1", "routine_key": "daily_quest"},
                {"id": "slot-1"}, options,
                None, "adb", "serial")

    def test_overlay_dismissed_by_visual_x_then_destination_and_action(self):
        """Overlay -> visual X (never Buy) -> nest -> Quests -> tab ->
        proven Daily Quest page -> Go destination -> return -> success."""
        executor = make_executor()
        frames = [overlay_frame(), nest_frame("nest-1")]
        executor._capture_inspection = Mock(return_value=frames[0])
        executor._capture_inspection_raw = Mock(side_effect=[nest_frame("nest-1")])
        taps = []

        def tap_verified(_id, _label, _adb, _serial, inspection, region_, taps_, *_a, **_k):
            taps.append(region_["label"])
            taps_.append({"label": region_["label"]})
            if region_["label"] == "Quests":
                return quests_tab_frame()
            if region_["label"] == "Daily Quest":
                return daily_quest_page("dq-1")
            if region_["label"] == "Go":
                return frame("Alliance Help All", "alliance",
                             [region("Alliance"), region("Back", top=1750)],
                             "alliance-1")
            if region_["label"] == "Back":
                # First Back leaves the Go destination for the quest menu,
                # second Back (final exit) leaves Daily Quest for the nest.
                if inspection["fingerprint"] == "alliance-1":
                    return quests_tab_frame("quests-2")
                return nest_frame("nest-final")
            raise AssertionError(region_["label"])

        executor._tap_verified_region = tap_verified
        # _ensure after Go-return re-taps the tab from the quest menu.
        result = self.run_daily_quest(executor)
        self.assertTrue(result["success"], result)
        self.assertTrue(result["destination_proof"]["proven"], result)
        self.assertEqual(result["visited_tasks"], ["help_ally"])
        self.assertNotIn("Buy Now", taps)
        # The only raw tap is the popup interrupter's visual close X.
        executor._tap.assert_called_once()
        x, y = executor._tap.call_args.args[2], executor._tap.call_args.args[3]
        self.assertGreaterEqual(x, 900)
        self.assertLessEqual(y, 200)

    def test_overlay_without_safe_dismissal_is_named_failure_not_success(self):
        executor = make_executor()
        stuck = overlay_frame()
        stuck["regions"] = [r for r in stuck["regions"]
                            if r["label"] != "Close X"]
        executor._capture_inspection = Mock(return_value=stuck)
        executor._capture_inspection_raw = Mock(return_value=dict(stuck))
        executor._tap_verified_region = Mock(
            side_effect=AssertionError("no routine tap may be issued"))
        with patch("app.adb_transport.run_adb_command",
                   return_value=Mock(returncode=0)):
            with self.assertRaises(RuntimeError) as caught:
                self.run_daily_quest(executor)
        message = str(caught.exception)
        self.assertIn("daily_quest_overlay_blocked", message)
        self.assertEqual(failure_code_for(message), "daily_quest_overlay_blocked")
        self.assertEqual(classify_failure(message), "transient")
        executor._tap.assert_not_called()

    def test_no_go_rows_and_no_completed_evidence_is_not_already_done(self):
        executor = make_executor()
        page = daily_quest_page(go=False, completed=False)
        page["text"] = "Daily Quest Activity Points"
        executor._capture_inspection = Mock(return_value=page)
        executor._safe_swipe_page = Mock(return_value=None)
        executor._tap_verified_region = Mock(
            side_effect=lambda *_a, **_k: nest_frame("nest-final"))
        with self.assertRaises(RuntimeError) as caught:
            self.run_daily_quest(executor)
        self.assertIn("daily_quest_outcome_unverified", str(caught.exception))

    def test_completed_page_is_verified_already_done(self):
        executor = make_executor()
        page = daily_quest_page(go=False, completed=True)
        executor._capture_inspection = Mock(return_value=page)
        executor._safe_swipe_page = Mock(return_value=None)
        executor._tap_verified_region = Mock(
            side_effect=lambda *_a, **_k: nest_frame("nest-final"))
        result = self.run_daily_quest(executor)
        self.assertTrue(result["success"], result)
        self.assertTrue(result["already_done"], result)
        self.assertEqual(result["visited_tasks"], [])

    def test_go_staying_on_daily_quest_page_is_not_visited(self):
        executor = make_executor()
        executor._capture_inspection = Mock(return_value=daily_quest_page("dq-1"))
        executor._tap_verified_region = Mock(
            side_effect=lambda *_a, **_k: daily_quest_page("dq-2"))
        with self.assertRaises(RuntimeError) as caught:
            self.run_daily_quest(executor)
        self.assertIn("daily_quest_go_destination_unverified",
                      str(caught.exception))


class SwitchCharactersRoutineTests(unittest.TestCase):
    def test_catalog_licensing_deadline_counts(self):
        from app.automation import CATALOG, safe_options
        from app.licensing import (
            CATALOG_ROUTINE_COUNT, ROUTINE_TIERS, RUNNABLE_ROUTINE_COUNT,
            routine_counts_by_tier)
        from app.routine_deadlines import resolve_deadline_seconds

        self.assertEqual(len(CATALOG), 49)
        label, group, defaults = CATALOG["switch_characters"][:3]
        self.assertEqual(label, "Switch Characters")
        self.assertEqual(group, "Account & Fleet")
        self.assertNotIn("switch_to_next_character", defaults)  # retired dead option
        options = safe_options("switch_characters", {})
        self.assertTrue(options["require_identity_proof"])
        self.assertTrue(options["never_close_or_relaunch_emulator"])
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            safe_options("switch_characters",
                         {"never_close_or_relaunch_emulator": False})
        with self.assertRaises(HTTPException):
            safe_options("switch_characters",
                         {"target_game_state": "S374"})  # name required too
        self.assertEqual(ROUTINE_TIERS["switch_characters"], "STANDARD")
        self.assertEqual(CATALOG_ROUTINE_COUNT, 49)
        self.assertEqual(RUNNABLE_ROUTINE_COUNT, 50)
        self.assertEqual(routine_counts_by_tier(),
                         {"STANDARD": 27, "ELITE": 44, "LEGENDARY_VIP": 50})
        self.assertEqual(resolve_deadline_seconds("switch_characters"), 1800.0)

    def make_switch_executor(self, switcher):
        executor = make_executor()
        executor._switcher_factory = lambda: switcher
        return executor

    def test_next_character_requires_different_identity_proof(self):
        switcher = Mock()
        switcher.scan_all.return_value = [
            {"game_state": "S374", "character_name": "Alpha",
             "is_active": True, "sort_order": 0},
            {"game_state": "S374", "character_name": "Bravo",
             "is_active": False, "sort_order": 1},
        ]
        switcher.switch_to.return_value = {
            "switched": True, "already_active": False, "verified": True,
            "game_state": "S374", "character_name": "Bravo",
            "proof": {"identity_before": ["S374", "Alpha"],
                      "identity_after": ["S374", "Bravo"],
                      "active_check": True, "hud_verified": True},
        }
        executor = self.make_switch_executor(switcher)
        with patch("app.runtime_worker.record_execution_log"):
            result = executor._execute_switch_characters(
                "slot-1", "adb", "serial", {}, None)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["identity_before"], ["S374", "Alpha"])
        self.assertEqual(result["identity_after"], ["S374", "Bravo"])
        switcher.switch_to.assert_called_once_with(
            "slot-1", "adb", "serial", "S374", "Bravo")

    def test_single_character_and_already_active_are_named_failures(self):
        switcher = Mock()
        switcher.scan_all.return_value = [
            {"game_state": "S374", "character_name": "Alpha",
             "is_active": True, "sort_order": 0}]
        executor = self.make_switch_executor(switcher)
        with patch("app.runtime_worker.record_execution_log"):
            with self.assertRaises(RuntimeError) as caught:
                executor._execute_switch_characters(
                    "slot-1", "adb", "serial", {}, None)
        self.assertIn("switch_characters_no_different_character",
                      str(caught.exception))
        switcher.switch_to.assert_not_called()

        switcher2 = Mock()
        switcher2.switch_to.return_value = {
            "switched": False, "already_active": True, "verified": True,
            "game_state": "S374", "character_name": "Alpha",
            "proof": {"identity": ["S374", "Alpha"]}}
        executor2 = self.make_switch_executor(switcher2)
        with patch("app.runtime_worker.record_execution_log"):
            with self.assertRaises(RuntimeError) as caught2:
                executor2._execute_switch_characters(
                    "slot-1", "adb", "serial",
                    {"target_game_state": "S374",
                     "target_character_name": "Alpha",
                     "switch_to_next_character": False}, None)
        self.assertIn("switch_characters_target_already_active",
                      str(caught2.exception))
        self.assertEqual(
            failure_code_for(str(caught2.exception)),
            "switch_characters_target_already_active")

    def test_same_identity_proof_never_counts_as_success(self):
        switcher = Mock()
        switcher.switch_to.return_value = {
            "switched": True, "already_active": False, "verified": True,
            "game_state": "S374", "character_name": "Alpha",
            "proof": {"identity_before": ["S374", "Alpha"],
                      "identity_after": ["S374", "Alpha"]}}
        executor = self.make_switch_executor(switcher)
        with patch("app.runtime_worker.record_execution_log"):
            with self.assertRaises(RuntimeError) as caught:
                executor._execute_switch_characters(
                    "slot-1", "adb", "serial",
                    {"target_game_state": "S374",
                     "target_character_name": "Alpha",
                     "switch_to_next_character": False}, None)
        self.assertIn("switch_characters_identity_unproven",
                      str(caught.exception))


if __name__ == "__main__":
    unittest.main()
