import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from app.ui_brain import (
    UIBrain, NODE_NAMES, dhash, hamming_distance, is_blocked_action,
    identify_current_screen, _find_ocr_target, _execute_edge,
)


class UIBrainTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.graph = UIBrain(root / "ui_graph.json", root / "brain.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def test_supported_nodes_match_requested_catalog(self):
        self.assertEqual(set(NODE_NAMES), {
            "nest_hud", "daily_quest", "arena_hub", "arena_legion_war",
            "arena_specialized_duel", "alliance_hub", "alliance_member_log",
            "alliance_shop",
            "katydid_quiz", "event_center", "hatchery", "world_map",
            "building_hub", "research_lab", "scout_post", "combat",
            "shield_inventory", "beast_den", "evolution_cave", "odyssey",
            "mechanical_workshop", "insect_farm", "mantis_cave", "adventure",
            "merchant", "gift_center", "specialized_ant", "snail", "vip_points",
            "dark_cavern", "healing_pool", "loading_screen", "system_dialog",
            "unknown_popup",
        })

    def test_dhash_and_hamming_distance_are_stable(self):
        image = Image.new("RGB", (640, 360), "black")
        draw = ImageDraw.Draw(image)
        draw.rectangle((80, 70, 240, 280), fill="white")
        self.assertEqual(dhash(image), dhash(image.copy()))
        self.assertEqual(hamming_distance(dhash(image), dhash(image)), 0)
        self.assertEqual(hamming_distance("broken", "0000"), 65)

    def test_classification_uses_ocr_anchors_and_persists_node(self):
        image = Image.new("RGB", (800, 450), "navy")
        result = self.graph.classify(image, [
            {"label": "Queen", "left": 20, "top": 20, "width": 50, "height": 20, "confidence": 95},
            {"label": "Quests", "left": 90, "top": 20, "width": 50, "height": 20, "confidence": 95},
            {"label": "Alliance", "left": 160, "top": 20, "width": 60, "height": 20, "confidence": 95},
        ])
        self.assertEqual(result["node_id"], "nest_hud")
        self.assertGreaterEqual(result["confidence"], 70)
        self.assertIn("nest_hud", self.graph.graph()["nodes"])
        payload = json.loads(self.graph.graph_path.read_text(encoding="utf-8"))
        self.assertIn("nest_hud", payload["nodes"])

    def test_vision_v4_tap_reliability_survives_ui_brain_node_updates(self):
        payload = {
            "version": 1,
            "nodes": {},
            "edges": [],
            "learned_actions": [],
            "vision_intelligence_v4_schema": 1,
            "landmark_schema": 1,
            "cross_fleet_resolution_policy": "aspect_ratio_matched_normalized_geometry",
            "tap_reliability": {
                "nest_hud|more|more_template.png": {
                    "Template": {
                        "attempts": 8, "successes": 7, "failures": 1,
                        "success_rate": 0.875,
                    }
                }
            },
        }
        self.graph.graph_path.write_text(json.dumps(payload), encoding="utf-8")
        self.graph.record_node(
            "nest_hud", "0123456789abcdef", 0.92,
            ["queen", "alliance"], 960, 540,
        )
        saved = json.loads(self.graph.graph_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["vision_intelligence_v4_schema"], 1)
        self.assertEqual(saved["landmark_schema"], 1)
        self.assertEqual(saved["cross_fleet_resolution_policy"], "aspect_ratio_matched_normalized_geometry")
        self.assertEqual(
            saved["tap_reliability"]["nest_hud|more|more_template.png"]["Template"]["attempts"],
            8,
        )
        reloaded = UIBrain(self.graph.graph_path, self.graph.db_path)
        self.assertIn("nest_hud|more|more_template.png", reloaded.graph()["tap_reliability"])

    def test_taught_action_persists_normalized_anchor_and_screen_node(self):
        action = self.graph.record_taught_action({
            "label": "Collect Larvae",
            "x_pct": 0.72, "y_pct": 0.18,
            "screen_dhash": "0123456789abcdef",
            "template_dhash": "fedcba9876543210",
            "button_file": "teach_collect_larvae_abc123.png",
            "template_file": "teach_collect_larvae_abc123.png",
            "metadata_file": "teach_collect_larvae_abc123.json",
            "screen_width": 1280, "screen_height": 720,
        })
        self.assertEqual(action["x_pct"], 0.72)
        self.assertEqual(action["y_pct"], 0.18)
        self.assertEqual(action["node_id"], "learned_screen_0123456789abcdef")
        payload = json.loads(self.graph.graph_path.read_text(encoding="utf-8"))
        self.assertIn(action["node_id"], payload["nodes"])
        self.assertEqual(payload["learned_actions"][0]["label"], "Collect Larvae")
        reloaded = UIBrain(self.graph.graph_path, self.graph.db_path)
        self.assertEqual(reloaded.graph()["learned_action_count"], 1)
        self.assertEqual(reloaded.graph()["nodes"][action["node_id"]]["fingerprint"], "0123456789abcdef")

    def test_spatial_landmarks_persist_and_survive_taught_action_updates(self):
        landmark = {
            "label": "Heal Now", "x_pct": 0.62, "y_pct": 0.73,
            "screen_width": 1280, "screen_height": 720,
            "template_dhash": "0123456789abcdef",
            "color_histogram": [1.0] + [0.0] * 23,
            "relative_geometry": [{"relative_to": "Healing Pool", "relation": "below",
                                   "dx_pct": 0.0, "dy_pct": 0.2}],
            "source": "teach_mode",
        }
        saved = self.graph.record_spatial_landmark("healing_pool", landmark)
        self.assertTrue(saved["saved"])
        # Remembering a control does not authorize executing it.
        self.assertTrue(is_blocked_action("Heal Now"))
        first = self.graph.graph()["nodes"]["healing_pool"]["spatial_landmarks"]
        self.assertEqual(first[0]["label"], "Heal Now")
        self.graph.record_node("healing_pool", "0123456789abcdef", 92, ["healing pool"], 1280, 720)
        second = self.graph.graph()["nodes"]["healing_pool"]["spatial_landmarks"]
        self.assertEqual(second[0]["x_pct"], 0.62)
        portrait_variant = dict(landmark)
        portrait_variant.update({
            "x_pct": 0.58, "y_pct": 0.69,
            "screen_width": 1024, "screen_height": 768,
            "aspect_ratio": round(1024 / 768, 6),
        })
        self.graph.record_spatial_landmark("healing_pool", portrait_variant)
        variants = self.graph.graph()["nodes"]["healing_pool"]["spatial_landmarks"]
        self.assertEqual(len(variants), 2)
        self.assertEqual({round(item["aspect_ratio"], 2) for item in variants}, {1.33, 1.78})
        reloaded = UIBrain(self.graph.graph_path, self.graph.db_path)
        self.assertEqual(len(reloaded.graph()["nodes"]["healing_pool"]["spatial_landmarks"]), 2)

    def test_taught_action_rejects_blocked_paid_or_destructive_labels(self):
        with self.assertRaisesRegex(ValueError, "invalid"):
            self.graph.record_taught_action({
                "label": "Buy Diamond Bundle",
                "x_pct": 0.5, "y_pct": 0.5,
                "screen_dhash": "0123456789abcdef",
                "template_dhash": "fedcba9876543210",
                "button_file": "button.png", "metadata_file": "button.json",
                "screen_width": 1280, "screen_height": 720,
            })

    def test_transition_edges_track_counts_and_confidence(self):
        self.graph.record_transition("nest_hud", "daily_quest", "Quests", .13, .08)
        self.graph.record_transition("nest_hud", "daily_quest", "Quests", .13, .08)
        self.graph.record_transition("nest_hud", "daily_quest", "Quests", .13, .08, success=False)
        edge = next(e for e in self.graph.graph()["edges"]
                    if e["from_node"] == "nest_hud" and e["to_node"] == "daily_quest")
        self.assertEqual(edge["traversal_count"], 3)
        self.assertEqual(edge["successes"], 2)
        self.assertEqual(edge["failures"], 1)
        self.assertAlmostEqual(edge["confidence"], 66.67, places=2)

    def test_hash_only_identification_uses_the_full_24_bit_tolerance(self):
        image = Image.new("RGB", (320, 180), "black")
        ImageDraw.Draw(image).rectangle((40, 30, 120, 150), fill="white")
        fingerprint = dhash(image)
        self.graph.record_node("nest_hud", fingerprint, 90, [], 320, 180)
        result = self.graph.classify(image.copy(), [])
        self.assertEqual(result["node_id"], "nest_hud")
        self.assertLessEqual(result["hamming_distance"], 24)

    def test_ocr_recalibration_updates_existing_edge_in_place(self):
        self.graph.record_transition("nest_hud", "daily_quest", "Quests", .1, .1)
        self.assertTrue(self.graph.recalibrate_transition(
            "nest_hud", "daily_quest", "Quests", .72, .18,
        ))
        edges = [e for e in self.graph.graph()["edges"]
                 if e["from_node"] == "nest_hud" and e["to_node"] == "daily_quest"]
        # Seeded planning edge promoted in place, never duplicated.
        self.assertEqual(len(edges), 1)
        self.assertEqual(edges[0]["normalized_x"], .72)
        self.assertEqual(edges[0]["normalized_y"], .18)

    def test_shortest_path_uses_known_safe_edges_and_blocks_monetization(self):
        self.graph.record_transition("nest_hud", "daily_quest", "Quests", .2, .1)
        self.graph.record_transition("daily_quest", "event_center", "Events", .3, .2)
        self.graph.record_transition("nest_hud", "world_map", "$ Buy Gems", .8, .8)
        path = self.graph.shortest_path("nest_hud", "event_center")
        self.assertEqual([edge["tap_label"] for edge in path], ["Quests", "Events"])
        self.assertEqual(self.graph.shortest_path("nest_hud", "world_map"), [])
        self.assertTrue(is_blocked_action("$"))
        self.assertTrue(is_blocked_action("Buy Diamond Bundle"))
        self.assertTrue(is_blocked_action("💎"))
        self.assertTrue(is_blocked_action("Quick Complete"))
        self.assertTrue(is_blocked_action("SVIP Privilege Card"))
        self.assertTrue(is_blocked_action("Permanent SVIP Card"))
        self.assertTrue(is_blocked_action("500 💎 Speed Up Now"))
        for label in ("Growth Weekly Pass", "Ant Growth Supply", "Gardener",
                      "Cell Weekly Pass", "Supply Monthly Card", "Golden Monthly Pass",
                      "Silver Weekly Pass", "Subscribe", "Global Relocate",
                      "State List", "Relocation Rules", "Nest Defense", "Quit",
                      "Reset", "Replace", "Unequip", "Get Materials"):
            with self.subTest(label=label):
                self.assertTrue(is_blocked_action(label))
        self.assertFalse(is_blocked_action("Close X"))

    def test_vlm_observations_persist_but_remain_unverified(self):
        self.graph.record_advisory_hint({
            "available": True, "approved": False, "node_name": "daily_quest",
            "safe_label_hints": [{"label": "Free Claim", "x": .7, "y": .8, "unverified": True}],
        })
        payload = json.loads(self.graph.graph_path.read_text(encoding="utf-8"))
        observation = payload["nodes"]["unknown_popup"]["advisor_observations"][-1]
        self.assertEqual(observation["node_hint"], "daily_quest")
        self.assertTrue(observation["unverified"])
        self.assertTrue(observation["safe_label_hints"][0]["unverified"])
        self.assertEqual(self.graph.shortest_path("unknown_popup", "daily_quest"), [])

    def test_reloaded_graph_preserves_nodes_and_edges(self):
        self.graph.record_node("nest_hud", "0123456789abcdef", 88, ["queen"], 1280, 720)
        self.graph.record_transition("nest_hud", "daily_quest", "Quests", .4, .2)
        reloaded = UIBrain(self.graph.graph_path, self.graph.db_path)
        self.assertIn("nest_hud", reloaded.graph()["nodes"])
        self.assertEqual(reloaded.shortest_path("nest_hud", "daily_quest")[0]["tap_label"], "Quests")

    def test_ui_graph_route_rejects_spending_dispatch_and_routine_actions(self):
        image = Image.new("RGB", (320, 180), "black")
        region = {"label": "March", "left": 200, "top": 100, "width": 50, "height": 20, "confidence": 99}
        for label in ("March", "Attack", "Gather", "Start Research", "Upgrade", "Use", "Speed Up"):
            with self.subTest(label=label), self.assertRaises(RuntimeError):
                _execute_edge(
                    "adb.exe", "127.0.0.1:5555", image,
                    {"tap_label": label, "from_node": "world_map", "to_node": "nest_hud"},
                    [dict(region, label=label)],
                )

    def test_ui_graph_route_allows_menu_navigation_controls(self):
        image = Image.new("RGB", (320, 180), "black")
        region = {"label": "Quests", "left": 200, "top": 100, "width": 50, "height": 20, "confidence": 99}
        with patch("app.ui_brain._adb_tap") as tap:
            _execute_edge(
                "adb.exe", "127.0.0.1:5555", image,
                {"tap_label": "Quests", "from_node": "nest_hud", "to_node": "daily_quest"},
                [region],
            )
        tap.assert_called_once()

    def test_visible_monetization_ocr_blocks_other_graph_actions(self):
        image = Image.new("RGB", (320, 180), "black")
        regions = [
            {"label": "Go", "left": 200, "top": 100, "width": 30, "height": 20, "confidence": 95},
            {"label": "First Top-Up $4.99", "left": 20, "top": 10, "width": 100, "height": 20, "confidence": 95},
        ]
        with patch("app.ui_brain._adb_tap") as tap:
            with self.assertRaisesRegex(RuntimeError, "Monetization content is visible"):
                _execute_edge("adb", "serial", image, {
                    "from_node": "event_center", "to_node": "daily_quest",
                    "tap_label": "Go", "normalized_x": .7, "normalized_y": .6,
                }, regions)
        tap.assert_not_called()

    def test_ocr_relocation_prefers_highest_confidence_label(self):
        found = _find_ocr_target([
            {"label": "Quest", "confidence": 45, "left": 0, "top": 0},
            {"label": "Quests", "confidence": 93, "left": 100, "top": 40},
        ], "Quests")
        self.assertEqual(found["left"], 100)

    def test_identify_current_screen_is_callable_and_returns_classification(self):
        with patch("app.ui_brain._capture_instance", return_value=("adb", "serial", b"png")):
            with patch("app.ui_brain._screen_from_bytes", return_value=Image.new("RGB", (10, 10))):
                with patch("app.ui_brain.brain.identify_image", return_value={"node_id": "nest_hud"}):
                    result = identify_current_screen("instance")
        self.assertEqual(result["node_id"], "nest_hud")


if __name__ == "__main__":
    unittest.main()
