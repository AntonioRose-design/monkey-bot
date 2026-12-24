"""Tech-audit finish: P4 fusion, P5 seeded graph, Ollama allowlist, OCR adapter."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.local_vlm_advisor import ALLOWED_MODELS, ollama_status
from app.perception import Perception, annotate_fusion, fuse_evidence, is_badge_region


def _region(label, left, top, width, height, confidence, source="ocr", **extra):
    return {"label": label, "left": left, "top": top, "width": width,
            "height": height, "confidence": confidence, "source": source, **extra}


class FusionTests(unittest.TestCase):
    def test_single_source_capped_and_never_certain(self):
        fused = fuse_evidence([_region("Mail", 0, 0, 80, 40, 100)])
        self.assertLessEqual(fused["confidence"], 0.92)
        self.assertFalse(fused["agreement"])

    def test_ocr_template_agreement_beats_either_alone_but_capped(self):
        ocr = _region("Mail", 0, 0, 80, 40, 80)
        tpl = _region("mail_icon", 0, 0, 80, 40, 0.8, source="opencv_template:mail")
        fused = fuse_evidence([ocr, tpl])
        self.assertGreater(fused["confidence"], 0.8)
        self.assertLessEqual(fused["confidence"], 0.98)
        self.assertEqual(fused["kinds"], ["ocr", "template"])

    def test_unknown_confidence_contributes_zero(self):
        fused = fuse_evidence([_region("Mail", 0, 0, 80, 40, 100,
                                       confidence_known=False)])
        self.assertEqual(fused["confidence"], 0.0)

    def test_badge_is_evidence_never_tap_target(self):
        badge = _region("12", 60, 0, 24, 24, 95)
        self.assertTrue(is_badge_region(badge))
        fused = fuse_evidence([badge])
        self.assertFalse(fused["tap_target"])
        self.assertEqual(fused["confidence"], 0.0)

    def test_annotate_inspection_wires_fusion(self):
        inspection = {"screen_state": "nest_hud", "screen_confidence": 0.9,
                      "regions": [
                          _region("Mail", 0, 0, 80, 40, 80),
                          _region("mail_icon", 2, 2, 76, 36, 0.85,
                                  source="opencv_template:mail"),
                          _region("3", 70, 0, 20, 20, 90),
                      ]}
        Perception().annotate_inspection(inspection)
        mail = inspection["regions"][0]
        self.assertEqual(mail["evidence_kinds"], ["ocr", "template"])
        self.assertGreater(mail["fused_confidence"], 0.8)
        self.assertFalse(inspection["regions"][2]["tap_target"])
        self.assertGreaterEqual(inspection["perception"]["fused_regions"], 1)

    def test_annotate_fusion_counts_agreement(self):
        regions = [_region("Bag", 0, 0, 80, 40, 90),
                   _region("bag", 0, 0, 80, 40, 0.9, source="yolo11n_onnx")]
        self.assertGreaterEqual(annotate_fusion(regions), 1)


class SeededGraphTests(unittest.TestCase):
    def _brain(self, root):
        from app.ui_brain import UIBrain
        return UIBrain(Path(root) / "ui_graph.json", Path(root) / "brain.sqlite3")

    def test_seeded_edges_are_planning_only_until_verified(self):
        with tempfile.TemporaryDirectory() as root:
            brain = self._brain(root)
            graph = brain.graph()
            self.assertGreater(graph["seeded_edge_count"], 0)
            self.assertEqual(graph["verified_edge_count"], 0)
            # Unverified seeded edges cannot drive navigation...
            self.assertEqual(brain.shortest_path("nest_hud", "alliance_hub"), [])
            # ...but planning sees them, stamped no tap authority.
            planned = brain.planned_path("nest_hud", "alliance_shop")
            self.assertEqual([s["to_node"] for s in planned],
                             ["alliance_hub", "alliance_shop"])
            self.assertTrue(all(not s["tap_authority"] for s in planned))
            self.assertTrue(all(s["normalized_x"] is None for s in planned))

    def test_observed_transition_promotes_seeded_edge(self):
        with tempfile.TemporaryDirectory() as root:
            brain = self._brain(root)
            brain.record_transition("nest_hud", "alliance_hub", "Alliance",
                                    success=True)
            path = brain.shortest_path("nest_hud", "alliance_hub")
            self.assertEqual(len(path), 1)
            self.assertTrue(path[0]["verified"])

    def test_failed_transition_never_verifies(self):
        with tempfile.TemporaryDirectory() as root:
            brain = self._brain(root)
            brain.record_transition("nest_hud", "alliance_hub", "Alliance",
                                    success=False)
            self.assertEqual(brain.graph()["verified_edge_count"], 0)


class OllamaAdvisorTests(unittest.TestCase):
    def test_qwen3_vl_is_preferred_allowlisted_model(self):
        self.assertEqual(ALLOWED_MODELS[0], "qwen3-vl")
        payload = {"models": [{"name": "llama3.2-vision:latest"},
                              {"name": "qwen3-vl:4b"}]}
        with patch("app.local_vlm_advisor._local_json", return_value=payload):
            status = ollama_status()
        self.assertEqual(status["model"], "qwen3-vl")
        self.assertTrue(status["advisory_only"])
        self.assertFalse(status["tap_authority"])

    def test_absent_ollama_still_advisory_only(self):
        with patch("app.local_vlm_advisor._local_json", side_effect=OSError):
            status = ollama_status()
        self.assertFalse(status["available"])
        self.assertFalse(status["tap_authority"])


class ScreenInspectorAdapterTests(unittest.TestCase):
    # Post-#213 the fast path delegates to rapidocr_words_compat (one
    # engine singleton in ocr_second_pass); pin that contract, not the
    # pre-#213 (engine, package) tuple shim.
    def test_fast_path_uses_shared_rapidocr_adapter(self):
        from app import screen_inspector
        sentinel = [{"text": "Mail", "left": 0, "top": 0, "width": 10,
                     "height": 10, "confidence": 90.0}]
        with patch("app.ocr_second_pass.rapidocr_words_compat",
                   return_value=sentinel) as run:
            self.assertEqual(screen_inspector.rapidocr_words(object()), sentinel)
        run.assert_called_once()

    def test_no_engine_returns_none_not_empty(self):
        from app import screen_inspector
        with patch("app.ocr_second_pass.rapidocr_words_compat",
                   return_value=None):
            self.assertIsNone(screen_inspector.rapidocr_words(object()))


if __name__ == "__main__":
    unittest.main()
