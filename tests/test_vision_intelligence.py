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

class ExpectedScreenAmbiguityTests(unittest.TestCase):
    """Daily Quest frames are legitimately ambiguous (task rows name other
    screens; nest HUD bleeds through the panel) -- live failure was
    screen_not_confident:ambiguous:0.668. Only a caller-declared, anchor-
    verified source screen may resolve that; thresholds do not move."""

    def _engine(self, temp):
        return VisionIntelligence(db_path=Path(temp) / "vision.sqlite3")

    def _daily_quest_analysis(self, engine):
        image = Image.new("RGB", (1280, 720), (18, 22, 30))
        regions = [
            {"label": "Daily Quest", "left": 40, "top": 30, "width": 200,
             "height": 28, "confidence": 90},
            {"label": "Alliance Tech", "left": 40, "top": 120, "width": 220,
             "height": 28, "confidence": 90},
            {"label": "Challenge", "left": 40, "top": 200, "width": 160,
             "height": 28, "confidence": 90},
            {"label": "Go", "left": 1050, "top": 120, "width": 80,
             "height": 34, "confidence": 95},
        ]
        analysis = engine.analyze(
            image, regions, "Daily Quest Alliance Tech Challenge Go",
        )
        return analysis, regions[-1]

    def test_ambiguous_daily_quest_denied_without_expected_screen(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = self._engine(temp)
            analysis, go = self._daily_quest_analysis(engine)
            self.assertEqual(analysis["screen_state"], "ambiguous")
            decision = engine.assess_tap(analysis, go)
            self.assertFalse(decision["allowed"])
            self.assertIn("screen_not_confident:ambiguous:", decision["reason"])

    def test_expected_daily_quest_resolves_ambiguous_go_and_claim(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = self._engine(temp)
            analysis, go = self._daily_quest_analysis(engine)
            for region in (go, {**go, "label": "Claim"}, {**go, "label": "Daily Quest"}):
                decision = engine.assess_tap(
                    analysis, region, expected_screen_state="daily_quest",
                )
                self.assertTrue(decision["allowed"], decision)
                self.assertEqual(
                    decision["reason"],
                    "expected_screen_resolved_ambiguous:daily_quest",
                )

    def test_expected_screen_rejects_non_allowlisted_label(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = self._engine(temp)
            analysis, go = self._daily_quest_analysis(engine)
            for label in ("Buy", "Start", "Use", "Back"):
                decision = engine.assess_tap(
                    analysis, {**go, "label": label},
                    expected_screen_state="daily_quest",
                )
                self.assertFalse(decision["allowed"], label)

    def test_expected_nest_hud_resolves_ambiguous_quests_tap(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = self._engine(temp)
            image = Image.new("RGB", (1280, 720), (18, 22, 30))
            regions = [
                {"label": "Quests", "left": 40, "top": 600, "width": 120,
                 "height": 30, "confidence": 90},
                {"label": "Queen", "left": 40, "top": 30, "width": 100,
                 "height": 28, "confidence": 80},
                {"label": "Daily Quest", "left": 400, "top": 30, "width": 200,
                 "height": 28, "confidence": 90},
            ]
            analysis = engine.analyze(image, regions, "Quests Queen Daily Quest")
            self.assertEqual(analysis["screen_state"], "ambiguous")
            self.assertFalse(engine.assess_tap(analysis, regions[0])["allowed"])
            decision = engine.assess_tap(
                analysis, regions[0], expected_screen_state="nest_hud",
            )
            self.assertTrue(decision["allowed"], decision)

    def _ambiguous(self, candidates, **overrides):
        analysis = {
            "screen_state": "ambiguous",
            "screen_confidence": candidates[0]["confidence"],
            "ambiguous": True, "blocked": True,
            "overlay": {"blocked": False},
            "screen_candidates": candidates,
            "candidate_controls": [],
        }
        analysis.update(overrides)
        return analysis

    def test_expected_screen_requires_exact_daily_quest_anchor(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = self._engine(temp)
            analysis = self._ambiguous([
                {"screen_state": "nest_hud", "confidence": 0.668,
                 "matched_anchors": ["queen", "alliance"]},
                {"screen_state": "daily_quest", "confidence": 0.64,
                 "matched_anchors": ["claim all", "activity points"]},
            ])
            decision = engine.assess_tap(
                analysis, {"label": "Go", "confidence": 95},
                expected_screen_state="daily_quest",
            )
            self.assertFalse(decision["allowed"])

    def test_expected_screen_must_be_top_two_within_margin_and_minimum(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = self._engine(temp)
            go = {"label": "Go", "confidence": 95}
            third = self._ambiguous([
                {"screen_state": "nest_hud", "confidence": 0.668,
                 "matched_anchors": ["queen", "alliance"]},
                {"screen_state": "arena_hub", "confidence": 0.65,
                 "matched_anchors": ["challenge"]},
                {"screen_state": "daily_quest", "confidence": 0.64,
                 "matched_anchors": ["daily quest"]},
            ])
            self.assertFalse(engine.assess_tap(
                third, go, expected_screen_state="daily_quest")["allowed"])
            beyond_margin = self._ambiguous([
                {"screen_state": "nest_hud", "confidence": 0.80,
                 "matched_anchors": ["queen", "alliance"]},
                {"screen_state": "daily_quest", "confidence": 0.64,
                 "matched_anchors": ["daily quest"]},
            ])
            self.assertFalse(engine.assess_tap(
                beyond_margin, go, expected_screen_state="daily_quest")["allowed"])
            below_minimum = self._ambiguous([
                {"screen_state": "nest_hud", "confidence": 0.55,
                 "matched_anchors": ["queen", "alliance"]},
                {"screen_state": "daily_quest", "confidence": 0.47,
                 "matched_anchors": ["daily quest"]},
            ])
            self.assertFalse(engine.assess_tap(
                below_minimum, go, expected_screen_state="daily_quest")["allowed"])

    def test_expected_screen_never_resolves_overlay_unknown_or_weak_target(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = self._engine(temp)
            candidates = [
                {"screen_state": "nest_hud", "confidence": 0.668,
                 "matched_anchors": ["queen", "alliance"]},
                {"screen_state": "daily_quest", "confidence": 0.64,
                 "matched_anchors": ["daily quest"]},
            ]
            go = {"label": "Go", "confidence": 95}
            overlay = self._ambiguous(
                candidates, overlay={"blocked": True, "unexpected_popup": True},
            )
            self.assertFalse(engine.assess_tap(
                overlay, go, expected_screen_state="daily_quest")["allowed"])
            unknown = self._ambiguous(candidates, screen_state="unknown")
            self.assertFalse(engine.assess_tap(
                unknown, go, expected_screen_state="daily_quest")["allowed"])
            weak = engine.assess_tap(
                self._ambiguous(candidates), {"label": "Go", "confidence": 8},
                expected_screen_state="daily_quest",
            )
            self.assertFalse(weak["allowed"])
            self.assertIn("target_confidence_below_threshold", weak["reason"])
            # Undeclared screens cannot be resolved at all.
            self.assertFalse(engine.assess_tap(
                self._ambiguous(candidates), go,
                expected_screen_state="arena_hub")["allowed"])
