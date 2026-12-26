"""Exit-game guard + empty-OCR recapture + universal badge (2026-12-25).

Live Beard of Oz: Daily Quest pressed Android Back at the nest HUD
(scene unknown, HUD "First Top-up" copy tripping the diamond-prompt
detector) and raised "Would you like to exit the game?" Cancel/OK.
Back at HUD/unknown is now forbidden fail-closed; the exit prompt is a
confirm dialog dismissible by exact Cancel only, never OK/Back.
"""
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from app.agent_loop import classify_screen, goal_for, run_ooda
from app.dev_verified import compute_badge
from app.failure_dataset import refine_failure_scene
from app.ocr_second_pass import empty_ocr_fallback_words
from app.popup_interrupter import (
    BACK_KEY, CONFIRM, DISMISS, NONE, PARK, classify_popup, decide_popup,
    is_exit_game_prompt,
)
from app.runtime_worker import DirectADBExecutor


def region(label, left=100, top=100, width=220, height=44, confidence=95):
    return {"label": label, "left": left, "top": top, "width": width,
            "height": height, "confidence": confidence}


def frame(text, scene, regions=(), fingerprint="fp"):
    return {"text": text, "regions": list(regions),
            "image": Image.new("RGB", (1080, 1920), (20, 20, 20)),
            "vision_intelligence_v4": {"scene": scene, "confidence": 0.92},
            "fingerprint": fingerprint}


HUD_TEXT = ("VIP6 First Top-up 1st Top-up Rebate Queen "
            "Specialized Ant Quests Bag Mail Alliance More")


def hud_frame(scene="unknown"):
    return frame(HUD_TEXT, scene,
                 [region("Quests", top=1750), region("Bag", top=1750),
                  region("Mail", top=1750), region("Alliance", top=1750),
                  region("More", top=1750)])


class ExitGuardTests(unittest.TestCase):
    def test_hud_with_topup_copy_is_not_a_popup(self):
        for scene in ("unknown", "nest_overview", "left_drawer_open"):
            self.assertEqual(classify_popup(hud_frame(scene)), NONE, scene)
            self.assertNotEqual(decide_popup(hud_frame(scene)).action,
                                BACK_KEY, scene)

    def test_exit_prompt_is_confirm_cancel_only_never_ok(self):
        prompt = frame("Would you like to exit the game? Cancel OK",
                       "modal_dialog",
                       [region("Cancel", left=200, top=1000),
                        region("OK", left=700, top=1000)])
        self.assertEqual(classify_popup(prompt), CONFIRM)
        decision = decide_popup(prompt)
        self.assertEqual(decision.action, DISMISS)
        self.assertEqual(decision.control_label, "cancel")

    def test_offer_back_key_requires_proven_modal_scene(self):
        offer_unknown = frame("Special Offer Top-up $4.99", "unknown")
        self.assertNotEqual(decide_popup(offer_unknown).action, BACK_KEY)
        offer_modal = frame("Special Offer Top-up $4.99",
                            "monetization_overlay")
        self.assertEqual(decide_popup(offer_modal).action, BACK_KEY)

    def test_daily_quest_never_backs_at_hud_or_unknown(self):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._daily_quest_android_back = Mock(
            side_effect=AssertionError("Back at HUD/unknown"))
        for scene in ("unknown", "nest_overview"):
            result = executor._clear_daily_quest_blocker(
                "slot-1", "adb", "serial", hud_frame(scene), [])
            self.assertIsNotNone(result)

    def test_empty_ocr_recaptures_before_entry_not_found(self):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor.vision_intelligence_v4 = Mock()
        executor.vision_intelligence_v4.choose_match_method.return_value = {
            "reliability": 0.9, "score": 0.9}
        executor._invalidate_perception = Mock()
        empty = frame("", "unknown", fingerprint="empty")
        hud = hud_frame("nest_overview")
        executor._capture_inspection = Mock(return_value=hud)
        executor._tap_verified_region = Mock(return_value=frame(
            "Daily Quest 90/150 Activity Points Help Ally 10x Go",
            "daily_quest",
            [region("Daily Quest"), region("Go", top=500)]))
        with patch("app.runtime_worker.record_execution_log"):
            result = executor._ensure_daily_quest_page(
                "slot-1", "adb", "serial", empty, [])
        executor._invalidate_perception.assert_called()
        self.assertTrue(executor._daily_quest_page_visible(result))


class ExitPromptHardGuardTests(unittest.TestCase):
    def test_exit_prompt_without_cancel_parks_never_ok_or_back(self):
        # Cancel not OCR-located: park.  OK / labeled Back / Android
        # Back are all forbidden on the exit-game prompt.
        prompt = frame("Would you like to exit the game? OK Back",
                       "modal_dialog",
                       [region("OK", left=700, top=1000),
                        region("Back", left=200, top=1000)])
        self.assertTrue(is_exit_game_prompt(prompt))
        decision = decide_popup(prompt)
        self.assertEqual(decision.action, PARK)
        self.assertIsNone(decision.control)

    def test_agent_loop_never_android_backs_at_unknown_or_hud(self):
        for obs in (
                {"text": "", "fingerprint": "u", "regions": []},
                {"text": HUD_TEXT, "fingerprint": "h",
                 "scene": "nest_overview", "regions": []},
                {"text": "Would you like to exit the game? Cancel OK",
                 "fingerprint": "e", "regions": []}):
            backs = []
            result = run_ooda(
                goal_for("base_rewards"), observe=lambda o=obs: o,
                act=lambda b, c: None, scroll=lambda f: None,
                back=lambda b, c: backs.append(c) or None, max_steps=4)
            self.assertFalse(result.success)
            self.assertEqual(backs, [], obs["text"])
        self.assertEqual(classify_screen(
            {"text": "Would you like to exit the game?"}), "popup_modal")

    def test_agent_loop_still_backs_from_proven_sub_menu(self):
        frames = [
            {"text": "Mail System Mail", "fingerprint": "m",
             "regions": [region("X", 100, 10)]},
            {"text": "Nest Quests Mail Alliance More", "fingerprint": "h",
             "scene": "nest_overview", "regions": []},
        ]
        backs = []
        run_ooda(goal_for("base_rewards"), observe=lambda: frames[0],
                 act=lambda b, c: None, scroll=lambda f: None,
                 back=lambda b, c: backs.append(c) or frames[1],
                 max_steps=4)
        self.assertTrue(backs)


class EmptyOcrFallbackTests(unittest.TestCase):
    def test_bottom_hud_strip_crop_finds_quests_mapped_to_full_frame(self):
        image = Image.new("RGB", (1080, 1920), (20, 20, 20))
        calls = []

        def fake_rapid(enhanced):
            calls.append(enhanced.size)
            if len(calls) < 2:
                return []  # full-frame pass empty, like the live frame
            # Bottom strip at 3x: Quests label inside the crop.
            return [{"text": "Quests", "raw_text": "Quests",
                     "left": 300, "top": 900, "width": 240, "height": 90,
                     "confidence": 95.0, "confidence_known": True,
                     "source": "rapidocr"}]

        words = empty_ocr_fallback_words(image, rapid_fn=fake_rapid)
        self.assertEqual(len(words), 1)
        self.assertEqual(words[0]["ocr_fallback"], "bottom_hud_strip")
        # Mapped back: x=300/3, y=0.74*1920 + 900/3, inside bottom bar.
        self.assertEqual(words[0]["left"], 100)
        self.assertGreater(words[0]["top"], 1920 * 0.74)
        self.assertLess(words[0]["top"], 1920)

    def test_still_empty_returns_empty_fail_closed(self):
        image = Image.new("RGB", (540, 960), (0, 0, 0))
        self.assertEqual(
            empty_ocr_fallback_words(image, rapid_fn=lambda img: []), [])


class FailureLabelRefinementTests(unittest.TestCase):
    def test_unknown_frames_are_named_from_evidence(self):
        self.assertEqual(refine_failure_scene("unknown", ocr_text=""),
                         "unknown_ocr_empty")
        self.assertEqual(
            refine_failure_scene("unknown", ocr_text=HUD_TEXT),
            "nest_hud_ocr_anchors")
        self.assertEqual(
            refine_failure_scene(
                "unknown",
                ocr_text="Would you like to exit the game? Cancel OK"),
            "exit_game_prompt")
        self.assertEqual(
            refine_failure_scene(
                "unknown", ocr_text="Special Offer",
                error="popup interrupter parked a offer popup"),
            "unknown_popup_parked")
        # A proven scene is never overwritten by anchor text.
        self.assertEqual(
            refine_failure_scene("daily_quest", ocr_text=HUD_TEXT),
            "daily_quest")


class UniversalBadgeTests(unittest.TestCase):
    def test_badge_is_universal_per_routine_across_profiles(self):
        badge = compute_badge("daily_quest", runs_7d=60,
                              success_rate_7d=1.0)
        self.assertEqual(badge["state"], "verified")
        self.assertEqual(badge["scope"], "universal_per_routine")
        self.assertTrue(badge["earned_across_profiles"])


if __name__ == "__main__":
    unittest.main()
