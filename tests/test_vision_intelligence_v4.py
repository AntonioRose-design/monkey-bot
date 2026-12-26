import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from app.vision_intelligence_v4 import (
    SCENES, VisionIntelligenceV4, classify_semantic_scene,
    multi_scale_pyramid_match, safe_tap_point,
)


def box(label, left, top, width=70, height=24, confidence=96):
    return {
        "label": label, "left": left, "top": top,
        "width": width, "height": height, "confidence": confidence,
    }


class VisionIntelligenceV4Tests(unittest.TestCase):
    def test_semantic_classifier_covers_all_requested_scene_families(self):
        image = Image.new("RGB", (960, 540), (20, 25, 32))
        cases = [
            ("nest_overview", [
                box("Queen", 25, 18), box("Food", 120, 18), box("Leaf", 210, 18),
                box("Alliance", 20, 500), box("Quests", 800, 500),
            ]),
            ("left_drawer_open", [
                box("Build", 24, 160), box("Melee Soldier Habitat", 80, 210, 190),
                box("Go", 780, 210, 56), box("Rally Ground", 80, 270, 140),
                box("Go", 780, 270, 56),
            ]),
            ("modal_dialog", [
                box("Notice", 390, 185, 150), box("Cancel", 395, 325, 90),
                box("OK", 510, 325, 60),
            ]),
            ("world_map", [
                box("World Map", 30, 20), box("Coordinates", 370, 22, 110),
                box("Search Bar", 350, 455, 150), box("Gather Resources", 690, 450, 150),
            ]),
            ("combat_dispatch", [
                box("Troop Formation", 350, 80, 180), box("March Queue", 350, 130, 130),
                box("Dispatch Troops", 570, 430, 140),
            ]),
            ("event_minigame", [
                box("Specialized Ant Operation", 300, 20, 240),
                box("Stage 2", 390, 95), box("Score", 410, 430),
            ]),
            ("reconnect_or_loading", [
                box("Reconnecting to Server", 330, 250, 280, 36),
            ]),
            ("monetization_overlay", [
                box("Diamond", 380, 180, 100), box("$4.99", 490, 180, 70),
                box("Buy Now", 420, 320, 120),
            ]),
        ]
        for expected, regions in cases:
            with self.subTest(scene=expected):
                result = classify_semantic_scene(image, regions)
                self.assertEqual(result["scene"], expected, result)
                self.assertGreaterEqual(result["confidence"], 0.70)
                self.assertIn("signature", result)
        # Tech audit P2 added alliance/mail/bag/snail/peanut/daisy/
        # commander_info/building_detail destination scenes;
        # alliance_member_log added 2026-12-25 (Member Log cascade).
        self.assertEqual(len(SCENES), 21)

    def test_remote_currency_hud_labels_do_not_classify_an_unrelated_center_control_as_store(self):
        image = Image.new("RGB", (960, 540), (18, 22, 30))
        regions = [
            box("Shop", 420, 250, 80, 26),
            box("Diamond", 820, 12, 62, 22),
            box("Top-up", 870, 120, 65, 24),
            box("Pass", 440, 12, 50, 20),
        ]
        result = classify_semantic_scene(image, regions)
        self.assertNotEqual(result["scene"], "monetization_overlay")

    def test_classifier_does_not_record_training_signature_on_classify(self):
        # Tech audit P2: record-on-classify trained on its own guess.
        image = Image.new("RGB", (320, 200), (18, 22, 30))
        ImageDraw.Draw(image).rectangle((20, 20, 80, 60), fill=(180, 170, 80))
        engine = VisionIntelligenceV4()
        first = engine.classify("slot-a", image, [box("Queen", 30, 20), box("Food", 120, 20)])
        second = engine.classify("slot-a", image.copy(), [box("Queen", 30, 20), box("Food", 120, 20)])
        self.assertEqual(first["scene"], "nest_overview")
        self.assertEqual(second["scene"], "nest_overview")
        self.assertNotIn("signature_support", second)
        self.assertEqual(engine._signatures, {})

    def test_multiscale_pyramid_matching_handles_same_and_scaled_template(self):
        source = Image.new("RGB", (260, 180), (16, 20, 28))
        draw = ImageDraw.Draw(source)
        draw.rounded_rectangle((85, 70, 135, 100), radius=5, fill=(230, 190, 40))
        draw.rectangle((94, 78, 105, 92), fill=(30, 42, 60))
        region = {"left": 85, "top": 70, "width": 50, "height": 30}
        template = source.crop((74, 60, 146, 111))
        same = multi_scale_pyramid_match(source, region, template)
        self.assertGreater(same["score"], 0.75)
        self.assertEqual(same["method"], "Template")

        scaled = Image.new("RGB", (325, 225), (16, 20, 28))
        scaled_draw = ImageDraw.Draw(scaled)
        scaled_draw.rounded_rectangle((106, 87, 169, 125), radius=6, fill=(230, 190, 40))
        scaled_draw.rectangle((117, 97, 131, 115), fill=(30, 42, 60))
        scaled_region = {"left": 106, "top": 87, "width": 63, "height": 38}
        scaled_template = template.resize((90, 64), Image.Resampling.LANCZOS)
        result = multi_scale_pyramid_match(scaled, scaled_region, scaled_template)
        self.assertGreater(result["score"], 0.68)
        self.assertIn(result["scale"], (0.75, 0.85, 0.95, 1.0, 1.1, 1.2, 1.35))

    def test_building_detail_is_classified_as_nest_and_go_from_drawer_predicts_it(self):
        image = Image.new("RGB", (960, 540), (18, 22, 30))
        regions = [
            box("Melee Soldier Habitat", 330, 24, 260, 30),
            box("Upgrade Building", 380, 180, 180, 28),
            box("Required Materials", 340, 230, 180, 25),
            box("Queen Level", 30, 18, 110, 22),
        ]
        result = classify_semantic_scene(image, regions)
        self.assertEqual(result["scene"], "nest_overview")
        engine = VisionIntelligenceV4()
        self.assertEqual(
            engine.expected_scene_for_action("Go", "left_drawer_open"),
            "nest_overview",
        )

    def test_safe_tap_uses_inset_interior_and_respects_currency_buffer(self):
        target = box("Go", 100, 100, 120, 80)
        far_diamond = box("💎", 270, 110, 25, 24)
        safe = safe_tap_point(target, 500, 400, [target, far_diamond])
        self.assertTrue(safe["safe"], safe)
        engine_safe = VisionIntelligenceV4().safe_tap_point(
            target, 500, 400, [target, far_diamond],
        )
        self.assertTrue(engine_safe["safe"], engine_safe)
        self.assertGreaterEqual(safe["x"], 124)
        self.assertLessEqual(safe["x"], 196)
        self.assertGreaterEqual(safe["y"], 116)
        self.assertLessEqual(safe["y"], 164)

        nearby_diamond = box("💎", 208, 115, 20, 22)
        denied = safe_tap_point(target, 500, 400, [target, nearby_diamond])
        self.assertFalse(denied["safe"])
        self.assertEqual(denied["reason"], "currency_danger_within_safety_buffer")

    def test_safe_popup_candidates_only_include_clear_verified_dismiss_controls(self):
        engine = VisionIntelligenceV4()
        regions = [
            box("Close X", 870, 18, 32, 30, 98),
            box("Buy Now", 410, 250, 110, 35, 99),
            box("Attack", 100, 400, 100, 35, 97),
        ]
        candidates = engine.safe_dismiss_candidates(regions, 960, 540)
        self.assertEqual([item["label"] for item in candidates], ["Close X"])
        crowded = [
            box("Close X", 870, 18, 32, 30, 98),
            box("💎", 860, 48, 20, 20, 99),
        ]
        self.assertEqual(engine.safe_dismiss_candidates(crowded, 960, 540), [])

    def test_runtime_scene_alias_uses_gift_center_ocr_and_matched_anchors(self):
        from app.runtime_worker import _inspection_scene
        base = {"vision_intelligence_v4": {"scene": "left_drawer_open"}}
        self.assertEqual(_inspection_scene({**base, "text": "Gift Center"}), "gift_center")
        anchored = {
            **base,
            "vision_intelligence": {
                "recognition_breakdown": {
                    "selected_candidate": {"matched_anchors": ["gift center"]}
                }
            },
        }
        self.assertEqual(_inspection_scene(anchored), "gift_center")

    def test_gift_center_ocr_normalizes_drawer_and_ladybug_expects_same_scene(self):
        image = Image.new("RGB", (960, 540), (18, 22, 30))
        regions = [
            box("Build", 24, 160), box("Melee Soldier Habitat", 80, 210, 190),
            box("Go", 780, 210, 56), box("Rally Ground", 80, 270, 140),
            box("Gift Center", 300, 35, 150, 28),
        ]
        result = classify_semantic_scene(image, regions)
        self.assertEqual(result["scene"], "gift_center", result)
        engine = VisionIntelligenceV4()
        self.assertEqual(
            engine.expected_scene_for_action("Gift Center Ladybug", "nest_overview"),
            "same_scene",
        )
        self.assertEqual(
            engine.expected_scene_for_action("Gift Center Ladybug", "nest_overview", explicit="nest_overview"),
            "same_scene",
        )

    def test_expected_scene_prediction_detects_interruption_and_misdirection(self):
        engine = VisionIntelligenceV4()
        self.assertEqual(engine.expected_scene_for_action("More", "nest_overview"), "left_drawer_open")
        self.assertEqual(engine.expected_scene_for_action("World Map", "nest_overview"), "world_map")
        engine.record_planned_transition("slot-1", "More", "nest_overview", "left_drawer_open")
        plan = engine.planned_transition("slot-1")
        self.assertEqual(plan["expected_scene"], "left_drawer_open")
        good = engine.verify_transition("left_drawer_open", "left_drawer_open", "nest_overview", 0.91)
        self.assertFalse(good["unexpected"])
        popup = engine.verify_transition("left_drawer_open", "monetization_overlay", "nest_overview", 0.98)
        self.assertTrue(popup["unexpected"])
        self.assertTrue(popup["interruption"])
        wrong = engine.verify_transition("world_map", "combat_dispatch", "nest_overview", 0.94)
        self.assertTrue(wrong["unexpected"])
        # Passive / generic same-scene observation remains uncertain, not a
        # successful transition. A named destination (e.g. world_map) is strict.
        uncertain = engine.verify_transition("same_scene", "unknown", "nest_overview", 0.0)
        self.assertTrue(uncertain["uncertain"])
        self.assertFalse(uncertain["unexpected"])

    def test_strict_expected_scene_rejects_unclassified_destination_but_generic_same_scene_is_uncertain(self):
        engine = VisionIntelligenceV4()
        strict = engine.verify_transition("world_map", "unknown", "nest_overview", 0.0)
        self.assertTrue(strict["uncertain"])
        self.assertTrue(strict["unexpected"])
        passive = engine.verify_transition("same_scene", "unknown", "nest_overview", 0.0)
        self.assertTrue(passive["uncertain"])
        self.assertFalse(passive["unexpected"])

    def test_same_scene_accepts_expected_nest_drawer_layout_transition(self):
        engine = VisionIntelligenceV4()
        result = engine.verify_transition("same_scene", "nest_overview", "left_drawer_open", 0.88)
        self.assertTrue(result["matched"])
        self.assertFalse(result["unexpected"])

    def test_landmark_anchor_scores_require_same_semantic_label_and_nearby_geometry(self):
        image = Image.new("RGB", (400, 300), "black")
        graph = {"nodes": {"nest_hud": {"spatial_landmarks": [{
            "label": "Quests", "x_pct": 0.75, "y_pct": 0.883333,
            "screen_width": 400, "screen_height": 300,
        }]}}}
        regions = [
            {"label": "Quests", "left": 272, "top": 251, "width": 40, "height": 18, "confidence": 75},
            box("Alliance", 20, 256, 60, 18),
        ]
        engine = VisionIntelligenceV4()
        engine.annotate_landmark_scores(image, regions, graph, "nest_overview")
        self.assertGreater(regions[0]["landmark_anchor_score"], 0.80)
        self.assertNotIn("landmark_anchor_score", regions[1])
        choice = engine.choose_match_method(regions[0], "nest_overview")
        self.assertEqual(choice["method"], "Landmark Anchor")
        tap_region = engine.target_region_for_method(
            regions[0], choice["method"], image.width, image.height,
        )
        self.assertEqual((tap_region["left"], tap_region["top"]), (280, 256))

    def test_template_reliability_updates_ui_graph_and_changes_future_method_priority(self):
        with tempfile.TemporaryDirectory() as folder:
            graph_path = Path(folder) / "ui_graph.json"
            graph_path.write_text(json.dumps({"nodes": {}, "tap_reliability": {}}), encoding="utf-8")
            engine = VisionIntelligenceV4(graph_path)
            region = {
                "label": "Go", "template_file": "go-template.png",
                "template_score": 0.94, "confidence": 90,
                "landmark_anchor_score": 0.88,
            }
            for _ in range(10):
                engine.record_tap_outcome("nest_hud", region, "Template", True)
                engine.record_tap_outcome("nest_hud", region, "OCR", False)
                engine.record_tap_outcome("nest_hud", region, "Landmark Anchor", False)
            choice = engine.choose_match_method(region, "left_drawer_open")
            self.assertEqual(choice["method"], "Template")
            self.assertGreater(choice["reliability"], 0.9)
            payload = json.loads(graph_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["vision_intelligence_v4_schema"], 1)
            stored = next(iter(payload["tap_reliability"].values()))
            self.assertEqual(stored["Template"]["success_rate"], 1.0)
            self.assertEqual(stored["OCR"]["failures"], 10)


if __name__ == "__main__":
    unittest.main()


class GiftCenterTransitionTests(unittest.TestCase):
    def test_ladybug_template_hitbox_bypasses_only_currency_buffer(self):
        from app.vision_intelligence_v4 import safe_tap_point
        target = {
            "label": "Gift Center Ladybug", "left": 800, "top": 300,
            "width": 64, "height": 64, "confidence": 94,
            "source": "opencv_template:nest_hud_ladybug",
            "bypass_currency_buffer": True,
        }
        danger = [box("$4.99", 850, 300, 70, 40)]
        point = safe_tap_point(target, 1080, 1920, danger)
        self.assertTrue(point["safe"])
        self.assertTrue(point["bypass_currency_buffer"])

    def test_same_scene_accepts_gift_center_drawer_and_modal_destinations(self):
        from app.vision_intelligence_v4 import _scene_compatibility
        for actual in ("left_drawer_open", "gift_center", "popup_dialog", "modal_open", "modal_dialog"):
            self.assertTrue(_scene_compatibility("same_scene", actual, "nest_overview"))
        self.assertFalse(_scene_compatibility("same_scene", "monetization_overlay", "nest_overview"))
