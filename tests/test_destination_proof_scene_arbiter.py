"""Tech audit P0/P2: destination proof + one scene arbiter.

Includes replay fixtures of the six 2026-12-24 live failures; none may
report SUCCESS. Not live proof -- Antonio's PC run is the verdict.
"""
import unittest

from app.destination_proof import (
    WIRING_TODO, evaluate_routine, filter_tap_targets, ooda_success,
    prove_deep_scan_speed, prove_entry, prove_exit,
)
from app.scene_arbiter import arbitrate_scene


def obs(*labels, **kw):
    frame = {"regions": [{"label": label, "confidence": 0.95} for label in labels]}
    frame.update(kw)
    return frame


NEST = obs("Quests", "Specialized Ant", "Queen", "More")


class SceneArbiterTests(unittest.TestCase):
    def test_new_scenes_proven_by_two_evidences(self):
        cases = {
            "alliance": ("Alliance", "Alliance Help", "Donate"),
            "mail": ("Mail", "System Mail", "Reports"),
            "bag": ("Bag", "Inventory", "Speedups"),
            "snail": ("Snail", "Interact"),
            "peanut": ("Peanut", "Watering"),
            "daisy": ("Daisy", "Collect"),
            "commander_info": ("Commander Info", "Talent", "Achievement"),
        }
        for scene, labels in cases.items():
            with self.subTest(scene=scene):
                verdict = arbitrate_scene(obs(*labels))
                self.assertEqual(verdict["scene"], scene)
                self.assertGreaterEqual(len(verdict["evidences"]), 2)
                self.assertLess(verdict["confidence"], 1.0)  # honest, never 1.0

    def test_single_evidence_and_badges_fail_closed(self):
        self.assertEqual(arbitrate_scene(obs("Alliance"))["scene"], "unknown")
        badge_only = {"regions": [
            {"label": "Alliance", "source": "notification_badge", "confidence": 1.0},
            {"label": "Alliance Help", "source": "notification_badge", "confidence": 1.0}]}
        self.assertEqual(arbitrate_scene(badge_only)["scene"], "unknown")

    def test_bottom_nav_chrome_is_not_destination(self):
        frame = {"width": 1000, "height": 1000, "regions": [
            {"label": "Alliance", "confidence": 0.99, "left": 700, "top": 920,
             "width": 80, "height": 40},
            {"label": "Mail", "confidence": 0.99, "left": 580, "top": 920,
             "width": 80, "height": 40},
            {"label": "Bag", "confidence": 0.99, "left": 460, "top": 920,
             "width": 80, "height": 40},
            {"label": "Quests", "confidence": 0.99, "left": 220, "top": 920,
             "width": 80, "height": 40},
            {"label": "Specialized Ant", "confidence": 0.95, "left": 80, "top": 920,
             "width": 100, "height": 40},
            {"label": "Queen", "confidence": 0.95, "left": 400, "top": 300,
             "width": 80, "height": 40}]}
        self.assertEqual(arbitrate_scene(frame)["scene"], "nest_overview")

    def test_ambiguous_margin_is_unknown(self):
        verdict = arbitrate_scene(obs("Snail", "Interact", "Peanut", "Watering"))
        self.assertEqual(verdict["scene"], "unknown")
        self.assertTrue(verdict["fail_closed"])

    def test_level_text_alone_proves_nothing(self):
        # Level-agnostic: queen/building levels are never anchors.
        self.assertEqual(
            arbitrate_scene(obs("Queen Level 42", "Level 30"))["scene"], "unknown")


class Replay20261224Tests(unittest.TestCase):
    """The six bundle failures: none may report SUCCESS."""

    def test_1_alliance_ocr_stall_single_tab(self):
        result = evaluate_routine("alliance", entry=obs("Alliance"),
                                  outcome=obs("Alliance"), exit_frame=NEST)
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "destination_not_proven")

    def test_2_deep_scan_speed_title_only(self):
        result = evaluate_routine("deep_scan", entry=obs("Bag", "Speed"),
                                  outcome=obs("Speed"), exit_frame=NEST)
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "deep_scan_speed_not_proven")

    def test_3_mail_return_not_proven_drawer(self):
        drawer = obs("Manage Characters", "Construction", "Settings")
        result = evaluate_routine(
            "mail", entry=obs("Mail", "System Mail", "Reports"),
            outcome=obs("Mail", "System Mail", "Claimed"), exit_frame=drawer)
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "return_to_nest_not_proven")
        self.assertFalse(prove_exit(drawer)["proven"])

    def test_4_base_rewards_badge_loop_step_limit(self):
        badges = {"regions": [{"label": "Claim", "source": "notification_badge",
                               "confidence": 1.0}]}
        result = evaluate_routine("base_rewards", entry=badges, outcome=badges,
                                  exit_frame=NEST, step_limit_reached=True,
                                  history=[obs("Mail", "System Mail", "Claimed")])
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "step_limit_reached")
        self.assertEqual(filter_tap_targets(badges["regions"]), [])

    def test_5_snail_peanut_daisy_noop_on_nest(self):
        for routine in ("snail", "peanut", "daisy"):
            with self.subTest(routine=routine):
                result = evaluate_routine(routine, entry=NEST, outcome=NEST,
                                          exit_frame=NEST)
                self.assertFalse(result["success"])

    def test_6_building_upgrade_commander_loop(self):
        commander = obs("Commander Info", "Talent", "Achievement")
        result = evaluate_routine("building_upgrade", entry=commander,
                                  outcome=commander, exit_frame=NEST)
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "wrong_destination_commander_info")


class DestinationProofTests(unittest.TestCase):
    def test_full_success_and_verified_noop(self):
        ok = evaluate_routine(
            "alliance", entry=obs("Alliance", "Alliance Help"),
            outcome=obs("Alliance", "Alliance Help", "Helped"), exit_frame=NEST)
        self.assertTrue(ok["success"], ok)
        noop = evaluate_routine(
            "daisy", entry=obs("Daisy", "Collect"),
            outcome=obs("Daisy", "Collect", "Already Collected"), exit_frame=NEST)
        self.assertTrue(noop["success"], noop)
        self.assertEqual(noop["code"], "verified_noop")

    def test_entry_without_outcome_is_not_success(self):
        result = evaluate_routine("snail", entry=obs("Snail", "Interact"),
                                  outcome=obs("Snail", "Interact"), exit_frame=NEST)
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "outcome_not_proven")

    def test_ooda_history_never_counts_and_step_limit_fails(self):
        history = [obs("Claimed", "Gold Claimed")]
        self.assertFalse(ooda_success(obs("Mail"), ["claimed"], history=history)["success"])
        self.assertTrue(ooda_success(obs("Claimed"), ["claimed"], history=history)["success"])
        self.assertFalse(ooda_success(obs("Claimed"), ["claimed"],
                                      step_limit_reached=True)["success"])

    def test_stale_run_frame_rejected(self):
        stale = obs("Alliance", "Alliance Help", "Helped", run_id="old-run")
        result = evaluate_routine("alliance", entry=stale, outcome=stale,
                                  exit_frame=NEST, run_id="current-run")
        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "stale_frame_evidence")

    def test_deep_scan_gold_tab_or_parsed_rows(self):
        self.assertTrue(prove_deep_scan_speed(
            {"regions": [{"label": "Speed", "state": "gold"}]})["proven"])
        self.assertTrue(prove_deep_scan_speed(
            obs("30 min speedup", "1 hour construction speedup"))["proven"])
        self.assertFalse(prove_deep_scan_speed(obs("Speed", "30 min speedup"))["proven"])
        # DeepScan tally rows prove the Speed tab; a title alone cannot.
        self.assertTrue(prove_deep_scan_speed(
            {"text": "Resource and Speed Tally Generic Speed 1d 2hrs "
                     "Building Speed 1d"})["proven"])
        self.assertFalse(prove_deep_scan_speed(
            {"text": "Resource and Speed Tally Generic Speed 1d"})["proven"])

    def test_forbidden_targets_and_shield_never_gated(self):
        candidates = [
            {"label": "Train Now", "x_pct": 0.1, "y_pct": 0.9},
            {"label": "Claim", "source": "notification_badge"},
            {"label": "Commander", "x_pct": 0.06, "y_pct": 0.06},
            {"label": "Shield", "x_pct": 0.5, "y_pct": 0.5},
            {"label": "Upgrade", "x_pct": 0.5, "y_pct": 0.8},
        ]
        kept = [c["label"] for c in filter_tap_targets(candidates)]
        self.assertEqual(kept, ["Shield", "Upgrade"])

    def test_wiring_todo_names_204(self):
        self.assertIn("#204", WIRING_TODO)
        self.assertIn("evaluate_routine", WIRING_TODO)
        self.assertIn("filter_tap_targets", WIRING_TODO)
        self.assertIn("prove_deep_scan_speed", WIRING_TODO)
        self.assertTrue(prove_entry("mail", obs("Mail", "Reports", "System Mail"))["proven"])


class VisionV4WiringTests(unittest.TestCase):
    def test_v4_routes_new_scenes_and_does_not_record_on_classify(self):
        from PIL import Image
        from app.vision_intelligence_v4 import VisionIntelligenceV4
        engine = VisionIntelligenceV4()
        regions = [{"label": label, "confidence": 0.95, "left": 400,
                    "top": 300 + i * 60, "width": 160, "height": 40}
                   for i, label in enumerate(("Alliance", "Alliance Help", "Donate"))]
        result = engine.classify("inst-1", Image.new("RGB", (1000, 1000)), regions, "")
        self.assertEqual(result["scene"], "alliance")
        self.assertEqual(engine._signatures, {})  # no training pollution
        self.assertEqual(engine.expected_scene_for_action("alliance", "nest_overview"),
                         "alliance")
        self.assertEqual(engine.expected_scene_for_action("mail", "nest_overview"), "mail")
        self.assertEqual(engine.expected_scene_for_action("bag", "nest_overview"), "bag")


if __name__ == "__main__":
    unittest.main()
