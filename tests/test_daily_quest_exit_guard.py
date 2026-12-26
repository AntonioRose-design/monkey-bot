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

from app.dev_verified import compute_badge
from app.popup_interrupter import (
    BACK_KEY, CONFIRM, DISMISS, NONE, classify_popup, decide_popup,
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


class UniversalBadgeTests(unittest.TestCase):
    def test_badge_is_universal_per_routine_across_profiles(self):
        badge = compute_badge("daily_quest", runs_7d=60,
                              success_rate_7d=1.0)
        self.assertEqual(badge["state"], "verified")
        self.assertEqual(badge["scope"], "universal_per_routine")
        self.assertTrue(badge["earned_across_profiles"])


if __name__ == "__main__":
    unittest.main()
