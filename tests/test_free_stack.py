import unittest
from PIL import Image
from app.roi_ocr import ocr_roi, map_roi_regions, ROI_PRESETS
from app.yolo_gate import evaluate_shadow_metrics

class RoiOcrTests(unittest.TestCase):
    def test_roi_mapping_to_full_frame(self):
        mapped = map_roi_regions(
            [{"label": "Alliance", "left": 800, "top": 20,
              "width": 120, "height": 30, "confidence": 95}],
            roi_norm=ROI_PRESETS["bottom_nav"], image_size=(1080, 1920))
        self.assertEqual(mapped[0]["top"], 20 + round(0.86 * 1920))
        self.assertEqual(mapped[0]["left"], 800)

    def test_ocr_roi_crops_only(self):
        seen = {}
        def fake_words(crop):
            seen["size"] = crop.size
            return [{"text": "Quests", "left": 400, "top": 10,
                     "width": 90, "height": 30, "confidence": 96}]
        regions = ocr_roi(Image.new("RGB", (1080, 1920)), "bottom_nav",
                          ocr_words=fake_words)
        self.assertLess(seen["size"][1], 1920 * 0.2)
        self.assertEqual(regions[0]["label"], "Quests")

class YoloGateTests(unittest.TestCase):
    def test_current_state_stays_shadow(self):
        verdict = evaluate_shadow_metrics({
            "license_decided": False, "real_frames_per_class": 1,
            "recall_at_gate": 0.0, "spend_false_positives": 0,
            "hard_negative_false_positives": 0, "ms_per_frame": 320})
        self.assertEqual(verdict["verdict"], "shadow")
        self.assertFalse(verdict["tap_authority"])

    def test_gate_only_when_all_clear(self):
        verdict = evaluate_shadow_metrics({
            "license_decided": True, "real_frames_per_class": 25,
            "recall_at_gate": 0.95, "spend_false_positives": 0,
            "hard_negative_false_positives": 0, "ms_per_frame": 90})
        self.assertEqual(verdict["verdict"], "gate")

if __name__ == "__main__":
    unittest.main()
