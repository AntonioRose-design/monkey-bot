import sys
import types
import unittest
from unittest.mock import Mock, patch

from app.vision_intelligence_v5 import (
    ant_legion_update_required_from_ocr,
    detect_ant_legion_update_required,
)


class VisionV5AntLegionUpdateTests(unittest.TestCase):
    def test_explicit_update_required_text_is_detected_case_insensitively(self):
        self.assertTrue(ant_legion_update_required_from_ocr(
            "A new version is available. UPDATE REQUIRED."
        ))
        self.assertTrue(ant_legion_update_required_from_ocr(
            "", [{"label": "Update Required", "left": 10, "top": 10}]
        ))

    def test_generic_update_words_do_not_trigger_an_update(self):
        self.assertFalse(ant_legion_update_required_from_ocr("Update later"))
        self.assertFalse(ant_legion_update_required_from_ocr("New version available"))
        self.assertFalse(ant_legion_update_required_from_ocr(""))

    def test_detector_captures_screen_and_returns_verified_ocr_signal(self):
        ui_brain = types.ModuleType("app.ui_brain")
        ui_brain._capture_instance = Mock(return_value=("adb", "127.0.0.1:5555", b"screen"))
        ui_brain._screen_from_bytes = Mock(return_value="image")
        ui_brain._ocr_scan = Mock(return_value=([{"label": "UPDATE REQUIRED"}], "", "ok"))
        with patch.dict(sys.modules, {"app.ui_brain": ui_brain}):
            result = detect_ant_legion_update_required("monkey-emu-01")
        self.assertTrue(result["detected"])
        self.assertEqual(result["signal"], "update_required")
        ui_brain._capture_instance.assert_called_once_with("monkey-emu-01")

    def test_invalid_instance_is_rejected_without_screen_capture(self):
        ui_brain = types.ModuleType("app.ui_brain")
        ui_brain._capture_instance = Mock()
        with patch.dict(sys.modules, {"app.ui_brain": ui_brain}):
            result = detect_ant_legion_update_required("../other")
        self.assertFalse(result["detected"])
        self.assertEqual(result["reason"], "invalid_instance_id")
        ui_brain._capture_instance.assert_not_called()


if __name__ == "__main__":
    unittest.main()
