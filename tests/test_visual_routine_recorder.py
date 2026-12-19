import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import cv2  # noqa: F401
    import numpy as np
except ImportError:
    cv2 = None
    np = None

from app import visual_routine_recorder as recorder


@unittest.skipIf(np is None, "NumPy is required")
class VisualRoutineRecorderTests(unittest.TestCase):
    def test_recording_persists_normalized_step_and_template(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(recorder, "ROOT", root), \
                 patch.object(recorder, "DATA_FILE", root / "recorded_routines.json"), \
                 patch.object(recorder, "TEMPLATE_DIR", root / "routine_templates"):
                rng = np.random.default_rng(42)
                before = rng.integers(0, 255, (360, 640, 3), dtype=np.uint8)
                after = before.copy()
                after[10:30, 10:30] = 0
                step = recorder.append_step(
                    "daily_login_rewards", before, after, 320, 180, wait_ms=650
                )
                self.assertAlmostEqual(step["norm_x"], 320 / 639, places=5)
                self.assertAlmostEqual(step["norm_y"], 180 / 359, places=5)
                self.assertEqual(step["wait_ms"], 650)
                self.assertEqual(len(step["before_hash"]), 64)
                self.assertEqual(len(step["after_hash"]), 64)
                template = root / step["template_path"]
                self.assertTrue(template.exists())
                saved = recorder.get_recording("daily_login_rewards")
                self.assertEqual(len(saved["steps"]), 1)
                self.assertIsNotNone(recorder.match_step(before, step, threshold=0.8))

    def test_delete_recording_removes_templates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(recorder, "ROOT", root), \
                 patch.object(recorder, "DATA_FILE", root / "recorded_routines.json"), \
                 patch.object(recorder, "TEMPLATE_DIR", root / "routine_templates"):
                frame = np.random.default_rng(7).integers(
                    0, 255, (160, 240, 3), dtype=np.uint8
                )
                step = recorder.append_step("alliance_tech", frame, frame.copy(), 120, 80)
                template = root / step["template_path"]
                self.assertTrue(template.exists())
                self.assertTrue(recorder.delete_recording("alliance_tech"))
                self.assertFalse(template.exists())
                self.assertIsNone(recorder.get_recording("alliance_tech"))


if __name__ == "__main__":
    unittest.main()
