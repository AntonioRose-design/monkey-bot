"""Bundle 2026-12-24 second routines front: switch/drawer/proof guards."""
import unittest

from app.agent_loop import goal_for, rank_candidates, run_ooda
from app.character_switcher import CharacterSwitcher
from app.destination_proof import filter_tap_targets
from app.gameplay_suite import _destination_proof, strict_shield_timer_seconds
from app.routines import mail


def obs(text, regions, fp="a", scene="nest_hud"):
    return {"text": text, "regions": regions, "fingerprint": fp, "scene": scene}


class ShieldTimerTests(unittest.TestCase):
    def test_foreign_timer_ignored(self):
        self.assertIsNone(strict_shield_timer_seconds("March 2h 15m\nQueue 30m"))
        self.assertIsNone(strict_shield_timer_seconds(""))

    def test_shield_line_timer(self):
        self.assertEqual(strict_shield_timer_seconds("Peace Shield 1h 20m"), 4800)
        self.assertEqual(strict_shield_timer_seconds("Shield 00:25:00"), 1500)
        self.assertEqual(strict_shield_timer_seconds("Shield 12:30"), 750)


class AgentLoopTests(unittest.TestCase):
    def test_landmark_badge_never_tapped(self):
        o = obs("Mail inbox", [{"label": "3", "source": "spatial_landmark",
                                "left": 100, "top": 100, "width": 20, "height": 20}])
        self.assertEqual(rank_candidates(o, goal_for("base_rewards"), set()), [])

    def test_jitter_tried_coord_excluded(self):
        o = obs("Mail Claim", [{"label": "Claim", "left": 105, "top": 103,
                                "width": 80, "height": 40}])
        self.assertEqual(
            rank_candidates(o, goal_for("base_rewards"), {(145, 123)}), [])

    def test_no_safe_named_code_with_observed(self):
        frame = obs("Alliance", [], "x", scene="sub_menu")
        result = run_ooda(goal_for("alliance_tasks"), observe=lambda: frame,
                          act=lambda c, ch: frame, scroll=lambda c: None,
                          back=lambda c, ch: frame)
        self.assertFalse(result.success)
        self.assertIn("alliance_tasks_no_safe_untried_action", result.reason)


class DestinationProofTests(unittest.TestCase):
    def test_shield_never_gated(self):
        kept = filter_tap_targets(
            [{"label": "Peace Shield", "x_pct": 0.05, "y_pct": 0.05},
             {"label": "3", "source": "spatial_landmark",
              "x_pct": 0.5, "y_pct": 0.5}])
        self.assertEqual([k["label"] for k in kept], ["Peace Shield"])

    def test_title_alone_not_proof(self):
        self.assertFalse(_destination_proof(
            {"text": "Merchant", "regions": []}, ("Merchant",), ("Exchange",))["proven"])
        self.assertTrue(_destination_proof(
            {"text": "Merchant Exchange", "regions": []},
            ("Merchant",), ("Exchange",))["proven"])


class _Img:
    width = 1080
    height = 1920


class ScrollGuardTests(unittest.TestCase):
    def _switcher(self, after):
        sw = CharacterSwitcher(sleeper=lambda s: None)
        sw._adb = lambda *a, **k: b""
        sw._capture = lambda *a, **k: after
        return sw

    def test_scroll_into_dialog_fails_closed(self):
        before = {"image": _Img(), "fingerprint": "a", "text": "Queen Level",
                  "lines": [{"text": "Queen Level"}]}
        after = {"image": _Img(), "fingerprint": "b",
                 "text": "Switch Confirm Beard Legion 2",
                 "lines": [{"text": "Switch"}, {"text": "Confirm"}]}
        with self.assertRaisesRegex(RuntimeError, "character_scroll_misclick_guard"):
            self._switcher(after)._scroll_down("adb", "s", before)

    def test_scroll_staying_on_roster_ok(self):
        before = {"image": _Img(), "fingerprint": "a", "text": "Queen Level",
                  "lines": [{"text": "Queen Level"}]}
        after = {"image": _Img(), "fingerprint": "b", "text": "S374 State Queen Level",
                 "lines": [{"text": "S374 State"}, {"text": "Queen Level"}]}
        self.assertIs(self._switcher(after)._scroll_down("adb", "s", before), after)


class _Machine:
    last_frame = _Img()
    press_back_callback = None

    def __init__(self, regions):
        self._regions = regions

    def _frame(self):
        pass

    def inspect_callback(self):
        return self._regions

    def tap_ocr_target(self, terms, **kwargs):
        return None


class MailTests(unittest.TestCase):
    def test_no_mail_entry_fails_closed_named(self):
        machine = _Machine([{"label": "Quests", "top": 1800, "height": 40}])
        with self.assertRaisesRegex(RuntimeError, "mail_entry_not_found"):
            mail.run(machine, {})


if __name__ == "__main__":
    unittest.main()


class MacroReplayGateTests(unittest.TestCase):
    def test_spend_step_rejected_and_three_clean_promotes(self):
        from app.macro_replay_gate import ReplayGate, validate_macro
        bad = validate_macro("arena", [{"label": "Buy Diamonds", "x_pct": .5,
                                        "y_pct": .5, "expected": "shop"}])
        self.assertFalse(bad["valid"])
        macro = validate_macro("arena", [{"label": "Challenge", "x_pct": .5,
                                          "y_pct": .8, "expected": "result"}])
        self.assertTrue(macro["valid"])
        gate = ReplayGate()
        for streak in (1, 2):
            verdict = gate.record_run("arena", macro["macro_hash"], success=True,
                                      destination_proven=True, spend=0)
            self.assertEqual(verdict["clean_streak"], streak)
            self.assertFalse(verdict["promoted"])
        verdict = gate.record_run("arena", macro["macro_hash"], success=True,
                                  destination_proven=True, spend=0)
        self.assertTrue(verdict["promoted"])
        dirty = gate.record_run("arena", macro["macro_hash"], success=True,
                                destination_proven=True, spend=10)
        self.assertEqual(dirty["clean_streak"], 0)
        self.assertFalse(dirty["promoted"])


class SwitchIdentityGuardTests(unittest.TestCase):
    def test_identity_codes_present_in_switch_path(self):
        import inspect
        from app.character_switcher import CharacterSwitcher
        source = inspect.getsource(CharacterSwitcher.switch_to)
        for code in ("character_identity_unproven",
                     "character_same_character_loop_guard",
                     "identity_before", "identity_after"):
            self.assertIn(code, source)
        self.assertNotIn("quit", source.casefold())


class CiRegressionTests(unittest.TestCase):
    def test_alliance_bare_tile_and_surface_kept_exact_phrases_first(self):
        goal = goal_for("alliance_tasks")
        self.assertIn("alliance", goal.target_signals)
        self.assertIn("alliance", goal.surface_signals)
        self.assertLess(goal.target_signals.index("alliance help"),
                        goal.target_signals.index("alliance"))

    def test_shield_timer_days_and_flyer_hours(self):
        self.assertEqual(strict_shield_timer_seconds("Shield 3d"), 3 * 86400)
        self.assertEqual(
            strict_shield_timer_seconds("Peace Shield 1d 2h 5m"),
            86400 + 7200 + 300)
        from app.routines import auto_shield

        class ShieldMachine:
            def _frame(self):
                pass

            def inspect_callback(self):
                return [{"label": "Peace Shield 1h 20m"}]

        result = auto_shield.run(ShieldMachine(), {"below_minutes": 30})
        self.assertTrue(result["success"])
        self.assertFalse(result["shield_applied"])
        self.assertEqual(result["remaining_minutes"], 80)

    def test_progress_claim_repeat_reaches_step_limit_failure(self):
        # Each tap changes the fingerprint (progress), so the jitter
        # tried-exclusion must not stop the loop after one claim; the
        # bounded loop still ends as a named step-limit failure.
        frames = [
            obs("Mail System Mail Claim",
                [{"label": "Claim", "left": 300 + i, "top": 100,
                  "width": 80, "height": 40}], str(i))
            for i in range(20)]
        it = iter(frames)
        result = run_ooda(
            goal_for("base_rewards"), observe=lambda: next(it),
            act=lambda _b, _c: next(it), scroll=lambda _f: None,
            back=lambda _b, _c: next(it))
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "step_limit_reached")
