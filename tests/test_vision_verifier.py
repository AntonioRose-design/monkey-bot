import json
from io import BytesIO
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image

from app import vision_verifier as verifier


class VisionVerifierTests(unittest.TestCase):
    def test_screen_state_classifier_recognizes_navigation_screens_and_popups(self):
        self.assertEqual(verifier.classify_screen_state({
            "text": "Guide | Rank | Settings",
        }), "More Drawer Open")
        self.assertEqual(verifier.classify_screen_state({
            "text": "Account Switch Character",
        }), "Account")
        self.assertEqual(verifier.classify_screen_state({
            "text": "S374 Queen Level 15 Alliance ABC New Character",
        }), "Character List")
        self.assertEqual(verifier.classify_screen_state({
            "vision_intelligence_v4": {"scene": "world_map"},
        }), "World Map")
        self.assertEqual(verifier.classify_screen_state({
            "vision_intelligence_v4": {"scene": "modal_dialog"},
        }), "Popup Overlay")

    def test_verified_nest_hud_overrides_false_v4_modal_classification(self):
        self.assertEqual(verifier.classify_screen_state({
            "vision_intelligence_v4": {"scene": "modal_dialog", "confidence": 0.91},
            "vision_intelligence": {"screen_state": "nest_hud", "screen_confidence": 0.92},
        }), "Main Nest")
        self.assertEqual(verifier.classify_screen_state({
            "vision_intelligence_v4": {"scene": "modal_dialog", "confidence": 0.91},
            "vision_intelligence": {"screen_state": "world_map", "screen_confidence": 0.92},
        }), "Popup Overlay")

    def test_nest_hud_events_anchor_is_bounded_and_scene_gated(self):
        class Frame:
            width = 1080
            height = 2400

        anchor = verifier.nest_hud_events_anchor({
            "image": Frame(),
            "vision_intelligence_v4": {"scene": "nest_hud"},
        })
        self.assertEqual(anchor["label"], "Entrance")
        self.assertEqual(anchor["match_method"], "nest_hud_spatial_memory_anchor")
        self.assertLess(anchor["left"] + anchor["width"], 1080)
        self.assertLess(anchor["top"] + anchor["height"], 2400)
        self.assertIsNone(verifier.nest_hud_events_anchor({
            "image": Frame(),
            "vision_intelligence_v4": {"scene": "events_modal"},
        }))
        self.assertIsNone(verifier.nest_hud_events_anchor({
            "image": Frame(),
            "vision_intelligence_v4": {"scene": "unknown"},
        }))

    def test_daily_supply_leaf_anchor_requires_both_badges_and_nest_scene(self):
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (1080, 2400), "black")
        draw = ImageDraw.Draw(image)
        draw.ellipse((800, 1400, 818, 1418), fill=(230, 35, 35))
        draw.ellipse((825, 1390, 848, 1413), fill=(245, 180, 35))
        draw.rectangle((834, 1395, 839, 1405), fill=(255, 225, 80))
        draw.ellipse((834, 1408, 839, 1413), fill=(255, 225, 80))
        found = verifier.daily_supply_leaf_anchor({
            "image": image, "vision_intelligence_v4": {"scene": "nest_hud"},
        })
        self.assertIsNotNone(found)
        self.assertEqual(found["anchor_id"], "ant_legion.nest_hud.daily_supply_leaf.events_entry")
        self.assertEqual(found["match_method"], "nest_hud_daily_supply_leaf_visual_badge")
        self.assertAlmostEqual((found["left"] + found["width"] / 2) / image.width, 0.78, delta=0.01)
        self.assertAlmostEqual((found["top"] + found["height"] / 2) / image.height, 0.63, delta=0.02)
        self.assertIsNone(verifier.daily_supply_leaf_anchor({
            "image": image, "vision_intelligence_v4": {"scene": "events_modal"},
        }))
        self.assertIsNone(verifier.daily_supply_leaf_anchor({
            "image": Image.new("RGB", (1080, 2400), "black"),
            "vision_intelligence_v4": {"scene": "nest_hud"},
        }))

    def test_ocr_target_resolution_uses_individual_word_bounds(self):
        found = verifier.ocr_target_candidates(
            [{"label": "Guide | Rank | Settings", "left": 10, "top": 20,
              "width": 300, "height": 30, "confidence": 98}],
            "Settings",
            raw_regions=[
                {"text": "Guide", "left": 10, "top": 20, "width": 50, "height": 30, "confidence": 98},
                {"text": "|", "left": 65, "top": 20, "width": 8, "height": 30, "confidence": 98},
                {"text": "Rank", "left": 80, "top": 20, "width": 45, "height": 30, "confidence": 98},
                {"text": "|", "left": 130, "top": 20, "width": 8, "height": 30, "confidence": 98},
                {"text": "Settings", "left": 145, "top": 20, "width": 75, "height": 30, "confidence": 98},
            ],
        )
        # The individual word itself is the tap target, not the full grouped drawer line.
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["left"], 145)
        self.assertEqual(found[0]["width"], 75)

    def test_safe_popup_dismissal_only_returns_exact_safe_controls(self):
        self.assertEqual(verifier.safe_popup_dismissal_candidate([
            {"label": "Tap to continue", "confidence": 92},
            {"label": "Confirm", "confidence": 99},
        ])['label'], "Tap to continue")
        self.assertIsNone(verifier.safe_popup_dismissal_candidate([
            {"label": "Confirm purchase", "confidence": 99},
        ]))

    def test_fuzzy_ocr_recovery_rejects_spend_labels_and_matches_safe_text(self):
        found = verifier.fuzzy_ocr_selector([
            {"label": "Event Cnter", "left": 10, "top": 20},
            {"label": "Buy Diamonds"},
        ], "Event Center")
        self.assertEqual(found['label'], "Event Cnter")
        self.assertIsNone(verifier.fuzzy_ocr_selector([{"label": "Diamond purchase"}], "Diamond"))

    def test_verified_offsets_persist_and_unverified_offsets_do_not(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(verifier, "_DATA", Path(folder) / "selectors.json"):
            self.assertFalse(verifier.persist_verified_offset("nest_hud", "Buy", 2, 2, verified=True))
            self.assertFalse(verifier.persist_verified_offset("nest_hud", "Research", 2, 2, verified=False))
            result = verifier.sync_verified_selector("nest_hud", "Research", 3, -2,
                                                     ["one", "two"], verified=True)
            self.assertTrue(result['synced'])
            saved = json.loads((Path(folder) / "selectors.json").read_text(encoding="utf-8"))
            self.assertEqual(saved['selectors']['nest_hud|research'],
                             {"dx": 3, "dy": -2, "verified": True})
            self.assertEqual(result['instances'], ["one", "two"])

    def test_gaussian_tap_dispersion_is_bounded_inside_target(self):
        class FarRng:
            @staticmethod
            def gauss(_mean, _sigma):
                return 99
        self.assertEqual(verifier.bounded_gaussian_offset(1, 3, rng=FarRng), (3, 3))
        self.assertEqual(verifier.disperse_verified_point(50, 50, (49, 49, 51, 51), rng=FarRng), (51, 51))

    def test_state_assertion_requires_a_real_transition(self):
        same = {"fingerprint": "a", "scene": "nest_hud"}
        self.assertFalse(verifier.verify_action_transition(same, same, "world_map")['verified'])
        after = {"fingerprint": "b", "scene": "world_map"}
        self.assertTrue(verifier.verify_action_transition(same, after, "world_map")['verified'])

    def test_live_audit_fails_closed_for_routines_outside_free_claim_allowlist(self):
        result = verifier._live_safe_routine_audit("slot-1", "gather_resources")
        self.assertFalse(result["auto_confirm"])
        self.assertEqual(result["scorecard"][0]["status"], "FAILED")
        self.assertIn("allowlist", result["scorecard"][0]["evidence"])
        self.assertIn("repair_bundle", result["scorecard"][0])

    def test_read_only_routine_audit_marks_live_steps_not_run(self):
        image = Image.new("RGB", (64, 96), "black")
        stream = BytesIO()
        image.save(stream, format="PNG")
        with patch("app.ui_brain._capture_instance", return_value=("adb", "serial", stream.getvalue())), \
             patch("app.ui_brain._screen_from_bytes", return_value=image), \
             patch("app.ui_brain._ocr_scan", return_value=([], "Nest", "ok")):
            result = verifier.autonomous_routine_self_test(
                verifier.RoutineAuditRequest(instance_id="slot-1", execute_live=False)
            )
        self.assertEqual(result["scorecard"][0]["status"], "PASS")
        self.assertEqual(result["scorecard"][1]["status"], "NOT RUN")
        self.assertFalse(result["execute_live"])


if __name__ == "__main__":
    unittest.main()
