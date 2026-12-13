import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from app.vision_intelligence_v3 import (
    VisionIntelligenceV3, capture_relative_geometry, detect_grid_cells,
    detect_map_pins, detect_progress_bars, detect_tactical_signals,
    perceptual_dhash, resolution_matches, merge_ocr_regions,
)


class _Brain:
    def __init__(self, nodes=None):
        self._nodes = nodes or {}
        self.saved = []

    def graph(self):
        return {"nodes": self._nodes}

    def record_spatial_landmark(self, node_id, landmark):
        node = self._nodes.setdefault(node_id, {})
        items = node.setdefault("spatial_landmarks", [])
        items[:] = [item for item in items if item.get("label") != landmark["label"]]
        items.append(dict(landmark))
        self.saved.append((node_id, dict(landmark)))
        return {"saved": True, "node_id": node_id, "landmark": dict(landmark)}


class VisionIntelligenceV3Tests(unittest.TestCase):
    def test_relative_geometry_records_header_and_sibling_relationships(self):
        regions = [
            {"label": "Healing Pool", "left": 280, "top": 40, "width": 180, "height": 32},
            {"label": "Heal Now", "left": 420, "top": 260, "width": 100, "height": 42},
        ]
        geometry = capture_relative_geometry(
            "Primary Heal", {"left": 250, "top": 240, "width": 130, "height": 45},
            regions, 800, 480,
        )
        self.assertEqual({item["relative_to"] for item in geometry}, {"Healing Pool", "Heal Now"})
        self.assertIn("below", {item["relation"] for item in geometry})
        self.assertIn("left", {item["relation"] for item in geometry})

    def test_known_screen_anchors_seed_spatial_memory_once_per_resolution(self):
        image = Image.new("RGB", (320, 180), (20, 24, 30))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((45, 12, 140, 40), radius=4, fill=(60, 70, 90))
        draw.rounded_rectangle((45, 98, 115, 126), radius=4, fill=(40, 130, 180))
        brain = _Brain({"healing_pool": {
            "anchors": ["Healing Pool", "Heal Now"],
            "spatial_landmarks": [],
        }})
        regions = [
            {"label": "Healing", "left": 50, "top": 18, "width": 50, "height": 18, "confidence": 96},
            {"label": "Pool", "left": 105, "top": 18, "width": 30, "height": 18, "confidence": 94},
            {"label": "Heal", "left": 50, "top": 104, "width": 28, "height": 18, "confidence": 96},
            {"label": "Now", "left": 83, "top": 104, "width": 28, "height": 18, "confidence": 95},
        ]
        engine = VisionIntelligenceV3()
        first = engine.learn_known_screen_anchors(
            "healing_pool", image, regions, brain=brain,
        )
        self.assertEqual(first["learned"], 2)
        self.assertEqual(set(first["labels"]), {"Healing Pool", "Heal Now"})
        landmarks = brain.graph()["nodes"]["healing_pool"]["spatial_landmarks"]
        header = next(item for item in landmarks if item["label"] == "Healing Pool")
        self.assertTrue(header["relative_geometry"])
        self.assertIn("Heal Now", {item["relative_to"] for item in header["relative_geometry"]})
        self.assertGreater(header["template_width_pct"], header["width_pct"])
        self.assertGreater(header["template_height_pct"], header["height_pct"])
        second = engine.learn_known_screen_anchors(
            "healing_pool", image, regions, brain=brain,
        )
        self.assertEqual(second["learned"], 0)
        self.assertEqual(len(brain.graph()["nodes"]["healing_pool"]["spatial_landmarks"]), 2)

    def test_teach_mode_creates_normalized_landmark_and_dhash(self):
        image = Image.new("RGB", (800, 480), (20, 24, 30))
        ImageDraw.Draw(image).rounded_rectangle((350, 220, 430, 280), radius=8, fill=(35, 180, 70))
        brain = _Brain()
        engine = VisionIntelligenceV3(graph_path=Path(tempfile.gettempdir()) / "unused-ui-graph.json")
        saved = engine.register_taught_action(
            {"action_id": "teach-1", "node_id": "healing_pool", "label": "Heal Now",
             "x_pct": 0.4875, "y_pct": 0.5208},
            image,
            [{"label": "Healing Pool", "left": 300, "top": 40, "width": 180, "height": 35}],
            brain=brain,
        )
        self.assertTrue(saved["saved"])
        landmark = brain.saved[0][1]
        self.assertEqual(landmark["source"], "teach_mode")
        self.assertEqual(len(landmark["template_dhash"]), 16)
        self.assertEqual(landmark["screen_width"], 800)
        self.assertTrue(landmark["relative_geometry"])

    def test_layout_healing_requires_guardian_approval(self):
        image = Image.new("RGB", (800, 480), (20, 24, 30))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((350, 220, 414, 284), radius=8, fill=(35, 180, 70))
        template = image.crop((350, 220, 414, 284))
        landmark = {
            "label": "Heal Now", "x_pct": 0.4775, "y_pct": 0.525,
            "screen_width": 800, "screen_height": 480,
            "template_dhash": perceptual_dhash(template),
            "color_histogram": __import__("app.vision_intelligence_v3", fromlist=["_color_histogram"])._color_histogram(template),
            "relative_geometry": [],
        }
        brain = _Brain({"healing_pool": {"spatial_landmarks": [landmark]}})
        shifted = Image.new("RGB", (800, 480), (20, 24, 30))
        ImageDraw.Draw(shifted).rounded_rectangle((400, 240, 464, 304), radius=8, fill=(35, 180, 70))
        region = {"label": "Heal Now", "left": 400, "top": 240, "width": 64, "height": 64,
                  "confidence": 99, "template_score": 0.99}
        engine = VisionIntelligenceV3()
        denied = engine.heal_landmark("healing_pool", "Heal Now", shifted, [region], brain=brain)
        self.assertFalse(denied["healed"])
        self.assertEqual(denied["reason"], "resource_guardian_not_approved")

    def test_layout_healing_accepts_corroborated_shift_within_twelve_percent(self):
        from app.vision_intelligence_v3 import _color_histogram
        source = Image.new("RGB", (800, 480), (20, 24, 30))
        ImageDraw.Draw(source).rounded_rectangle((300, 210, 364, 274), radius=8, fill=(35, 180, 70))
        crop = source.crop((300, 210, 364, 274))
        landmark = {
            "label": "Heal Now", "x_pct": 0.415, "y_pct": 0.504,
            "screen_width": 800, "screen_height": 480,
            "width_pct": 0.08, "height_pct": 64 / 480,
            "template_dhash": perceptual_dhash(crop),
            "color_histogram": _color_histogram(crop), "relative_geometry": [],
        }
        brain = _Brain({"healing_pool": {"spatial_landmarks": [landmark]}})
        shifted = Image.new("RGB", (800, 480), (20, 24, 30))
        ImageDraw.Draw(shifted).rounded_rectangle((360, 230, 424, 294), radius=8, fill=(35, 180, 70))
        region = {"label": "Heal Now", "left": 360, "top": 230, "width": 64, "height": 64,
                  "confidence": 99}
        result = VisionIntelligenceV3().heal_landmark(
            "healing_pool", "Heal Now", shifted, [region],
            guardian_approved=True, brain=brain,
        )
        self.assertTrue(result["healed"], result)
        self.assertEqual(result["event"], "Vision 3.0 Self-Healed Layout Shift")
        self.assertAlmostEqual(result["new"]["x_pct"], 0.49, places=3)

    def test_layout_healing_rejects_shift_over_twelve_percent_and_unmatched_resolution(self):
        landmark = {"label": "Heal Now", "x_pct": 0.30, "y_pct": 0.50,
                    "screen_width": 800, "screen_height": 480,
                    "template_dhash": "0"*16, "color_histogram": [0.0]*24,
                    "relative_geometry": []}
        brain = _Brain({"healing_pool": {"spatial_landmarks": [landmark]}})
        image = Image.new("RGB", (800, 480), "black")
        result = VisionIntelligenceV3().heal_landmark(
            "healing_pool", "Heal Now", image,
            [{"label": "Heal Now", "left": 500, "top": 220, "width": 64, "height": 64,
              "confidence": 99, "template_score": 0.99}],
            guardian_approved=True, brain=brain,
        )
        self.assertFalse(result["healed"])
        self.assertEqual(result["reason"], "no_candidate_passed_multi_signal_threshold")
        self.assertFalse(resolution_matches(800, 480, 800, 600))

    def test_three_frame_buffer_detects_transition_and_freeze(self):
        engine = VisionIntelligenceV3(freeze_timeout_seconds=3)
        dark = Image.new("RGB", (320, 180), "black")
        bright = Image.new("RGB", (320, 180), "white")
        first = engine.observe_frame("slot-1", dark, now=0, active=True)
        engine.arm_watchdog("slot-1", now=0)
        second = engine.observe_frame("slot-1", bright, now=1, active=True)
        self.assertEqual(second["temporal_state"], "Transitioning")
        engine.observe_frame("slot-1", bright, now=2, active=True)
        frozen = engine.observe_frame("slot-1", bright, now=4.5, active=True)
        self.assertEqual(frozen["frame_count"], 3)
        self.assertTrue(frozen["freeze_detected"])
        self.assertEqual(frozen["temporal_state"], "Frozen")

    def test_frame_buffer_samples_at_half_second_intervals(self):
        engine = VisionIntelligenceV3()
        dark = Image.new("RGB", (320, 180), "black")
        bright = Image.new("RGB", (320, 180), "white")
        engine.observe_frame("slot-sample", dark, now=0.0)
        skipped = engine.observe_frame("slot-sample", bright, now=0.2)
        self.assertEqual(skipped["frame_count"], 1)
        sampled = engine.observe_frame("slot-sample", bright, now=0.5)
        self.assertEqual(sampled["frame_count"], 2)
        self.assertEqual(sampled["temporal_state"], "Transitioning")

    def test_static_frame_without_armed_action_is_not_called_emulator_freeze(self):
        engine = VisionIntelligenceV3(freeze_timeout_seconds=3)
        frame = Image.new("RGB", (320, 180), "black")
        engine.observe_frame("slot-2", frame, now=1, active=True)
        result = engine.observe_frame("slot-2", frame, now=30, active=True)
        self.assertFalse(result["freeze_detected"])
        self.assertEqual(result["temporal_state"], "Stable")

    def test_tap_transition_verification_and_safe_retry_policy(self):
        engine = VisionIntelligenceV3()
        before = Image.new("RGB", (100, 100), "black")
        after = Image.new("RGB", (100, 100), "white")
        verified = engine.verify_post_tap(before, after)
        self.assertTrue(verified["verified"])
        unchanged = engine.verify_post_tap(before, before)
        self.assertFalse(unchanged["verified"])
        self.assertTrue(engine.retry_is_safe(
            "Open Menu", guardian_allowed=True, same_control_visible=True,
        ))
        self.assertFalse(engine.retry_is_safe(
            "Heal", guardian_allowed=True, same_control_visible=True,
        ))
        self.assertFalse(engine.retry_is_safe(
            "Open Menu", guardian_allowed=False, same_control_visible=True,
        ))

    def test_red_edge_attack_is_high_priority_threat(self):
        image = Image.new("RGB", (640, 360), (15, 20, 25))
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 639, 7), fill=(230, 20, 30))
        draw.rectangle((0, 352, 639, 359), fill=(230, 20, 30))
        draw.rectangle((0, 0, 7, 359), fill=(230, 20, 30))
        result = detect_tactical_signals(image, [], "")
        self.assertTrue(result["incoming_attack"])
        self.assertEqual(result["priority"], "high")

    def test_ocr_phrase_merging_reconstructs_multiword_spatial_and_tactical_labels(self):
        regions = [
            {"label": "Healing", "left": 100, "top": 20, "width": 52, "height": 18, "confidence": 96},
            {"label": "Pool", "left": 158, "top": 20, "width": 32, "height": 18, "confidence": 94},
            {"label": "Alliance", "left": 20, "top": 220, "width": 55, "height": 18, "confidence": 92},
            {"label": "Help", "left": 80, "top": 220, "width": 30, "height": 18, "confidence": 95},
        ]
        merged = merge_ocr_regions(regions)
        labels = {item["label"] for item in merged}
        self.assertIn("Healing Pool", labels)
        self.assertIn("Alliance Help", labels)
        signals = detect_tactical_signals(Image.new("RGB", (240, 300), "black"), regions)
        self.assertEqual(signals["opportunistic_candidates"][0]["kind"], "alliance_help")
        self.assertEqual(signals["opportunistic_candidates"][0]["label"], "Alliance Help")

    def test_tactical_scanner_surfaces_free_help_and_harvest_without_tapping(self):
        image = Image.new("RGB", (320, 180), "black")
        regions = [
            {"label": "Alliance Help", "left": 20, "top": 30, "width": 60, "height": 25, "confidence": 98},
            {"label": "Collect", "left": 100, "top": 50, "width": 60, "height": 25, "confidence": 95},
            {"label": "Help", "left": 200, "top": 50, "width": 40, "height": 20, "confidence": 30},
        ]
        result = detect_tactical_signals(image, regions, "")
        self.assertEqual([item["kind"] for item in result["opportunistic_candidates"]],
                         ["alliance_help", "nest_harvest"])
        self.assertTrue(all(item["tap_policy"] == "defer_to_current_routine_state_path"
                            for item in result["opportunistic_candidates"]))

    def test_grid_parser_returns_cells_dhash_and_badge_states(self):
        image = Image.new("RGB", (200, 200), (20, 24, 30))
        draw = ImageDraw.Draw(image)
        draw.rectangle((5, 5, 95, 95), fill=(120, 80, 30))
        draw.rectangle((105, 5, 195, 95), fill=(30, 80, 120))
        cells = detect_grid_cells(
            image, {"left": 0, "top": 0, "width": 200, "height": 200},
            2, 2, game="bug_flipper",
            regions=[{"label": "Ready", "left": 20, "top": 20, "width": 30, "height": 15},
                     {"label": "Locked", "left": 120, "top": 20, "width": 30, "height": 15}],
        )
        self.assertEqual(len(cells), 4)
        self.assertEqual(cells[0]["badge_state"], "Ready")
        self.assertEqual(cells[1]["badge_state"], "Locked")
        self.assertTrue(all(len(cell["dhash"]) == 16 for cell in cells))

    def test_society_simulation_uses_known_seven_by_nine_shape(self):
        image = Image.new("RGB", (900, 700), (22, 28, 35))
        cells = detect_grid_cells(image, {"left": 20, "top": 35, "width": 855, "height": 630},
                                  game="society_simulation")
        self.assertEqual(len(cells), 63)

    def test_map_pin_parser_returns_normalized_coordinates_and_hash(self):
        image = Image.new("RGB", (640, 360), (20, 25, 35))
        ImageDraw.Draw(image).ellipse((280, 175, 310, 205), fill=(40, 110, 230))
        pins = detect_map_pins(image)
        self.assertTrue(pins)
        self.assertIn("dhash", pins[0])
        self.assertGreater(pins[0]["x_pct"], 0.4)
        self.assertLess(pins[0]["x_pct"], 0.6)

    def test_progress_bar_parser_prefers_ocr_percent_and_returns_bounds(self):
        image = Image.new("RGB", (240, 80), (15, 20, 25))
        draw = ImageDraw.Draw(image)
        draw.rectangle((10, 20, 110, 36), fill=(25, 180, 70))
        draw.rectangle((111, 20, 210, 36), fill=(55, 60, 68))
        bars = detect_progress_bars(image, [
            {"label": "Research Progress 45%", "left": 10, "top": 20, "width": 201, "height": 17}
        ])
        self.assertEqual(bars[0]["progress_pct"], 45)
        self.assertEqual(bars[0]["source"], "ocr_percent")

    def test_status_exposes_confidence_screen_temporal_and_last_verified_action(self):
        engine = VisionIntelligenceV3()
        image = Image.new("RGB", (320, 180), "black")
        engine.observe_frame("slot-3", image, screen_state="healing_pool", confidence=0.91, now=1)
        engine.record_verified_action("slot-3", "Heal Now", "healing_pool")
        result = engine.status("slot-3")
        self.assertEqual(result["confidence_pct"], 91.0)
        self.assertEqual(result["active_screen_state"], "healing_pool")
        self.assertEqual(result["last_verified_action"], "Heal Now")

    def test_resolution_matching_uses_aspect_ratio_for_fleet_reuse(self):
        self.assertTrue(resolution_matches(960, 540, 1280, 720))
        self.assertFalse(resolution_matches(960, 540, 800, 600))


if __name__ == "__main__":
    unittest.main()
