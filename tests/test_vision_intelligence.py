import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from app.vision_intelligence import VisionIntelligence


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "vision_replay.json"


def _replay_frame(case):
    recipe = case["image"]
    image = Image.new(
        "RGB", (recipe["width"], recipe["height"]),
        tuple(recipe["background"]),
    )
    if recipe.get("spinner"):
        draw = ImageDraw.Draw(image)
        cx, cy = image.width // 2, image.height // 2
        radius = round(min(image.width, image.height) * 0.045)
        import math
        for index in range(12):
            angle = index * math.pi / 6
            x = round(cx + radius * math.cos(angle))
            y = round(cy + radius * math.sin(angle))
            draw.ellipse((x - 2, y - 2, x + 2, y + 2), fill=(245, 245, 245))
    return image


def _fixtures():
    payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    if payload.get("version") != 1:
        raise AssertionError("Unsupported screen replay fixture version.")
    return payload["cases"]


class VisionIntelligenceReplayTests(unittest.TestCase):
    def test_saved_screen_state_replays_match_expected_fail_closed_outcome(self):
        for case in _fixtures():
            with self.subTest(case=case["id"]), tempfile.TemporaryDirectory() as temp:
                engine = VisionIntelligence(db_path=Path(temp) / "vision.sqlite3")
                analysis = engine.analyze(
                    _replay_frame(case), case["regions"], case["screen_text"],
                )
                self.assertEqual(analysis["screen_state"], case["expected_state"])
                self.assertEqual(analysis["blocked"], not case["expected_allow"])
                if case["tap_label"]:
                    region = next(item for item in case["regions"] if item["label"] == case["tap_label"])
                    decision = engine.assess_tap(analysis, region)
                    self.assertEqual(decision["allowed"], case["expected_allow"])
                    self.assertEqual(decision["decision"], "ALLOW" if case["expected_allow"] else "DENY")

    def test_recognition_breakdown_combines_ocr_templates_graph_and_proportional_hud(self):
        case = next(item for item in _fixtures() if item["id"] == "research_lab_ready")
        with tempfile.TemporaryDirectory() as temp:
            engine = VisionIntelligence(db_path=Path(temp) / "vision.sqlite3")
            result = engine.analyze(_replay_frame(case), case["regions"], case["screen_text"])
            candidate = next(item for item in result["screen_candidates"] if item["screen_state"] == "research_lab")
            self.assertGreater(candidate["ocr_score"], 0)
            self.assertGreater(candidate["template_score"], 0)
            self.assertGreater(candidate["graph_score"], 0)
            self.assertGreater(candidate["proportional_hud_score"], 0)
            control = next(item for item in result["candidate_controls"] if item["label"] == "Start Research")
            self.assertAlmostEqual(control["template_score"], 0.91)
            self.assertGreater(control["proportional_hud_score"], 0)

    def test_gift_center_template_promotes_competing_low_confidence_candidate(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = VisionIntelligence(db_path=Path(temp) / "vision.sqlite3")
            engine._static_graph = {"nodes": {
                "gift_center": {"anchors": ["gift center"]},
                "daily_quest": {"anchors": ["daily quest"]},
            }}
            image = Image.new("RGB", (960, 540), (18, 22, 30))
            regions = [
                {"label": "Gift Center", "left": 30, "top": 30, "width": 150, "height": 28,
                 "confidence": 90, "template_score": 0.791},
                {"label": "Daily Quest", "left": 40, "top": 90, "width": 130, "height": 26,
                 "confidence": 90, "template_score": 0.78},
                {"label": "Claim", "left": 420, "top": 380, "width": 100, "height": 35,
                 "confidence": 95},
            ]
            analysis = engine.analyze(image, regions, "Gift Center Daily Quest")
            self.assertEqual(analysis["screen_state"], "gift_center")
            self.assertTrue(analysis["gift_center_verified"])
            self.assertFalse(analysis["ambiguous"])
            self.assertFalse(analysis["blocked"])
            decision = engine.assess_tap(analysis, regions[-1])
            self.assertTrue(decision["allowed"], decision)

    def test_low_confidence_control_is_denied_even_on_recognized_screen(self):
        case = next(item for item in _fixtures() if item["id"] == "research_lab_ready")
        with tempfile.TemporaryDirectory() as temp:
            engine = VisionIntelligence(db_path=Path(temp) / "vision.sqlite3")
            analysis = engine.analyze(_replay_frame(case), case["regions"], case["screen_text"])
            weak = dict(case["regions"][-1], confidence=8, template_score=None)
            decision = engine.assess_tap(analysis, weak)
            self.assertFalse(decision["allowed"])
            self.assertIn("target_confidence_below_threshold", decision["reason"])

    def test_unknown_screen_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = VisionIntelligence(db_path=Path(temp) / "vision.sqlite3")
            analysis = engine.analyze(Image.new("RGB", (800, 480), "black"), [], "Unrecognized interface")
            decision = engine.assess_tap(analysis, {"label": "Start", "confidence": 99})
            self.assertEqual(analysis["screen_state"], "unknown")
            self.assertFalse(decision["allowed"])
            self.assertIn("screen_not_confident", decision["reason"])

    def test_recognition_decision_audit_persists_candidate_breakdown(self):
        case = next(item for item in _fixtures() if item["id"] == "research_lab_ready")
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "vision.sqlite3"
            engine = VisionIntelligence(db_path=db_path)
            analysis = engine.analyze(_replay_frame(case), case["regions"], case["screen_text"])
            region = case["regions"][-1]
            decision = engine.assess_tap(analysis, region)
            engine.audit_decision("slot-1", analysis, region, decision["decision"], decision["reason"])
            from app.database import connect
            with connect(db_path) as db:
                row = db.execute("SELECT * FROM vision_recognition_audit").fetchone()
            self.assertEqual(row["screen_state"], "research_lab")
            self.assertEqual(row["decision"], "ALLOW")
            details = json.loads(row["recognition_json"])
            self.assertEqual(details["chosen_target"]["label"], "Start Research")
            self.assertTrue(details["screen_candidates"])
