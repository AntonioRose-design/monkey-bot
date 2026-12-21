"""Global popup interrupter: policy, budget, capture hook, weak paths."""
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from app.popup_interrupter import (
    ANNOUNCEMENT, BACK_KEY, CONFIRM, DISMISS, NONE, OFFER, PARK, RECONNECT,
    REWARD, SYSTEM, UNKNOWN_MODAL, WAIT, PopupBlockedError, PopupBudget,
    classify_popup, decide_popup,
)
from app.runtime_worker import DirectADBExecutor, classify_failure


def region(label, left=400, top=800, width=160, height=60, confidence=95):
    return {"label": label, "left": left, "top": top, "width": width,
            "height": height, "confidence": confidence}


def inspection(text="", scene="modal_dialog", regions=(), **extra):
    frame = {
        "text": text,
        "regions": list(regions),
        "image": Image.new("RGB", (1080, 1920), (20, 20, 20)),
        "vision_intelligence_v4": {"scene": scene, "confidence": 0.9},
        "fingerprint": extra.pop("fingerprint", "fp-1"),
    }
    frame.update(extra)
    return frame


class ClassificationPolicyTests(unittest.TestCase):
    def test_announcement_with_confirm_word_and_exact_close_dismisses(self):
        # Regression: "confirm" anywhere used to blanket-withhold.
        frame = inspection(
            "Announcement: confirm your event registration",
            regions=[region("Close"), region("Confirm", top=900)],
        )
        self.assertEqual(classify_popup(frame), ANNOUNCEMENT)
        decision = decide_popup(frame)
        self.assertEqual(decision.action, DISMISS)
        self.assertEqual(decision.control_label, "close")

    def test_reward_exact_tap_to_continue_dismisses(self):
        frame = inspection("Congratulations! Tap to Continue",
                           regions=[region("Tap to Continue")])
        self.assertEqual(classify_popup(frame), REWARD)
        self.assertEqual(decide_popup(frame).action, DISMISS)

    def test_reward_ok_substring_never_dismisses(self):
        frame = inspection("Congratulations", regions=[region("OK"),
                                                       region("Book Now")])
        decision = decide_popup(frame)
        self.assertEqual(decision.action, PARK)

    def test_offer_never_taps_labeled_buttons(self):
        frame = inspection(
            "Special Offer! Buy Now $4.99 Diamond Pack",
            scene="monetization_overlay",
            regions=[region("Buy Now"), region("Close", left=400, top=900),
                     region("Confirm Purchase", top=1000)],
        )
        self.assertEqual(classify_popup(frame), OFFER)
        decision = decide_popup(frame)
        # Center-screen labeled Close is not a visual top-right X.
        self.assertEqual(decision.action, BACK_KEY)

    def test_offer_visual_top_right_x_dismisses(self):
        frame = inspection(
            "SVIP Privilege Card Special Offer",
            scene="monetization_overlay",
            regions=[region("Close X", left=980, top=60, width=60, height=60),
                     region("Buy", top=900)],
        )
        decision = decide_popup(frame)
        self.assertEqual(decision.action, DISMISS)
        self.assertEqual(decision.control_label, "close x")

    def test_offer_universal_close_detector_dismisses(self):
        frame = inspection(
            "Limited Time Offer", scene="monetization_overlay",
            regions=[region("Purchase", top=900)],
            universal_navigation={"close": [{"center_x": 1010, "center_y": 80}]},
        )
        decision = decide_popup(frame)
        self.assertEqual(decision.action, DISMISS)

    def test_offer_without_back_key_parks_transient(self):
        frame = inspection("Special Offer Buy", scene="monetization_overlay",
                           regions=[region("Buy")])
        decision = decide_popup(frame, allow_back_key=False)
        self.assertEqual(decision.action, PARK)
        self.assertEqual(decision.failure_class, "transient")

    def test_confirm_never_auto_confirms(self):
        frame = inspection("Are you sure? Confirm Cancel",
                           regions=[region("Confirm"), region("Cancel", top=900)])
        self.assertEqual(classify_popup(frame), CONFIRM)
        decision = decide_popup(frame)
        self.assertEqual(decision.action, DISMISS)
        self.assertEqual(decision.control_label, "cancel")

    def test_confirm_without_cancel_parks(self):
        frame = inspection("Are you sure? Confirm",
                           regions=[region("Confirm")])
        self.assertEqual(decide_popup(frame).action, PARK)

    def test_reconnect_exact_control_and_wait(self):
        frame = inspection("Connection lost. Reconnect",
                           scene="reconnect_or_loading",
                           regions=[region("Reconnect")])
        self.assertEqual(classify_popup(frame), RECONNECT)
        self.assertEqual(decide_popup(frame).action, DISMISS)
        waiting = inspection("Loading", scene="reconnect_or_loading")
        self.assertEqual(decide_popup(waiting).action, WAIT)

    def test_system_never_taps(self):
        frame = inspection("Ant Legion isn't responding Close app",
                           scene="system_dialog",
                           regions=[region("Close")])
        self.assertEqual(classify_popup(frame), SYSTEM)
        self.assertEqual(decide_popup(frame).action, PARK)

    def test_unknown_modal_one_back_attempt(self):
        frame = inspection("Mystery dialog", regions=[region("Whatever")])
        self.assertEqual(classify_popup(frame), UNKNOWN_MODAL)
        self.assertEqual(decide_popup(frame).action, BACK_KEY)

    def test_normal_screen_is_not_popup(self):
        frame = inspection("Queen Power Food Leaf Mail Alliance",
                           scene="nest_overview",
                           regions=[region("Mail"), region("Alliance")])
        self.assertEqual(classify_popup(frame), NONE)
        self.assertEqual(decide_popup(frame).action, "none")

    def test_low_confidence_control_parks(self):
        frame = inspection("Announcement", regions=[region("Close", confidence=50)])
        self.assertEqual(decide_popup(frame).action, PARK)

    def test_budget_caps_and_fingerprint_progress(self):
        budget = PopupBudget(max_dismissals=3)
        frame = inspection("Announcement", regions=[region("Close")],
                           fingerprint="a")
        self.assertEqual(decide_popup(frame, budget=budget).action, DISMISS)
        budget.record("a")
        # Same fingerprint again = no progress.
        self.assertEqual(decide_popup(frame, budget=budget).action, PARK)
        budget.record("b")
        budget.record("c")
        frame2 = inspection("Announcement", regions=[region("Close")],
                            fingerprint="d")
        self.assertEqual(decide_popup(frame2, budget=budget).action, PARK)

    def test_parked_popup_classifies_transient(self):
        for cls in (OFFER, UNKNOWN_MODAL, SYSTEM, CONFIRM):
            error = PopupBlockedError(cls, "no safe control")
            self.assertEqual(classify_failure(str(error)), "transient", cls)


class CaptureHookTests(unittest.TestCase):
    def make_executor(self):
        executor = DirectADBExecutor.__new__(DirectADBExecutor)
        executor._resource_guardian_context = {}
        executor._popup_budgets = {}
        executor._popup_capture_guard = set()
        executor._sleep = lambda _s: None
        executor.resource_guardian = Mock()
        executor.resource_guardian.evaluate_action.return_value = {"allowed": True}
        executor.vision_intelligence_v4 = Mock()
        executor.vision_intelligence_v4.safe_tap_point.return_value = {
            "safe": True, "x": 480, "y": 830}
        executor._tap = Mock()
        return executor

    def test_capture_hook_dismisses_and_verifies(self):
        executor = self.make_executor()
        popup = inspection("Announcement Close", regions=[region("Close")],
                           fingerprint="p1")
        clear = inspection("Queen Power", scene="nest_overview",
                           fingerprint="p2")
        executor._capture_inspection_raw = Mock(side_effect=[popup, clear])
        with patch("app.runtime_worker.record_execution_log"):
            result = executor._capture_inspection("slot", "adb", "serial")
        self.assertEqual(result["fingerprint"], "p2")
        self.assertTrue(result["_popup_intercepted"])
        executor._tap.assert_called_once()

    def test_capture_hook_parks_without_raising_and_annotates(self):
        executor = self.make_executor()
        popup = inspection("Special Offer Buy $4.99",
                           scene="monetization_overlay",
                           regions=[region("Buy")], fingerprint="p1")
        clear = inspection("Queen", scene="nest_overview", fingerprint="p2")
        executor._capture_inspection_raw = Mock(side_effect=[popup, clear])
        # Back key path: stub adb transport.
        with patch("app.runtime_worker.record_execution_log"), \
                patch("app.adb_transport.run_adb_command",
                      return_value=Mock(returncode=0)):
            result = executor._capture_inspection("slot", "adb", "serial")
        self.assertEqual(result["fingerprint"], "p2")

    def test_explicit_intercept_raises_transient_when_parked(self):
        executor = self.make_executor()
        popup = inspection("Mystery", regions=[region("Whatever")],
                           fingerprint="p1")
        # Back produces no progress.
        executor._capture_inspection_raw = Mock(return_value=dict(popup))
        with patch("app.runtime_worker.record_execution_log"), \
                patch("app.adb_transport.run_adb_command",
                      return_value=Mock(returncode=0)):
            with self.assertRaises(PopupBlockedError) as caught:
                executor._intercept_v4_popup(
                    "slot", "Routine", "adb", "serial", popup)
        self.assertEqual(classify_failure(str(caught.exception)), "transient")

    def test_recursion_guard_and_opt_out(self):
        executor = self.make_executor()
        popup = inspection("Announcement", regions=[region("Close")])
        executor._capture_inspection_raw = Mock(return_value=popup)
        result = executor._capture_inspection(
            "slot", "adb", "serial", popup_intercept=False)
        self.assertIs(result, popup)
        executor._tap.assert_not_called()
        executor._popup_capture_guard.add("slot")
        result = executor._capture_inspection("slot", "adb", "serial")
        self.assertIs(result, popup)
        executor._tap.assert_not_called()

    def test_disabled_master_flag_respected(self):
        executor = self.make_executor()
        executor._resource_guardian_context["slot"] = {
            "routine_key": "mail",
            "rules": {"auto_dismiss_popups_and_reconnect": False},
        }
        popup = inspection("Announcement", regions=[region("Close")])
        executor._capture_inspection_raw = Mock(return_value=popup)
        result = executor._capture_inspection("slot", "adb", "serial")
        self.assertTrue(result["popup_interrupter"]["disabled"])
        executor._tap.assert_not_called()

    def test_capture_hook_never_auto_cancels_confirm_dialog(self):
        executor = self.make_executor()
        popup = inspection("Are you sure? Confirm Cancel",
                           regions=[region("Confirm"), region("Cancel", top=900)])
        executor._capture_inspection_raw = Mock(return_value=popup)
        result = executor._capture_inspection("slot", "adb", "serial")
        self.assertTrue(result["popup_interrupter"]["parked"])
        executor._tap.assert_not_called()

    def test_stacked_popups_dismiss_within_budget(self):
        executor = self.make_executor()
        first = inspection("Announcement", regions=[region("Close")],
                           fingerprint="s1")
        second = inspection("Congratulations Tap to Continue",
                            regions=[region("Tap to Continue")],
                            fingerprint="s2")
        clear = inspection("Queen", scene="nest_overview", fingerprint="s3")
        executor._capture_inspection_raw = Mock(
            side_effect=[first, second, clear])
        with patch("app.runtime_worker.record_execution_log"):
            result = executor._capture_inspection("slot", "adb", "serial")
        self.assertEqual(result["fingerprint"], "s3")
        self.assertEqual(executor._tap.call_count, 2)
        self.assertEqual(len(result["popup_events"]), 2)


class WeakPathTests(unittest.TestCase):
    def make_machine(self, region_lists):
        from app.routines.base import BaseRoutineStateMachine
        frames = [Image.new("RGB", (1080, 1920)) for _ in range(4)]
        state = {"i": 0}

        def capture():
            frame = frames[min(state["i"], len(frames) - 1)]
            state["i"] += 1
            return frame

        lists = list(region_lists)
        machine = BaseRoutineStateMachine(
            "mail", capture=capture, tap=Mock(), swipe=Mock(),
            inspect=lambda: lists.pop(0) if lists else [],
        )
        machine.last_frame = frames[0]
        return machine

    def test_base_dismiss_exact_reward_control_verified(self):
        machine = self.make_machine([
            [region("Tap to Continue")],
            [region("Mail"), region("System")],
        ])
        self.assertTrue(machine.dismiss_reward_popup())

    def test_base_dismiss_rejects_ok_substring(self):
        machine = self.make_machine([
            [region("Congratulations"), region("OK"), region("Book")],
        ])
        self.assertFalse(machine.dismiss_reward_popup())
        machine.tap_callback.assert_not_called()


if __name__ == "__main__":
    unittest.main()
