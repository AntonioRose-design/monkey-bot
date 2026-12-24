"""Execution-path tests for the YOLO HUD letterbox preprocessing.

A mocked ONNX session captures the tensor the loader actually feeds the
model and returns a crafted [1, 12, 8400]-shaped output, proving the
pad/unpad coordinate mapping end to end (not just that code exists).
"""
import unittest

import numpy as np
from PIL import Image

from app.yolo_detector import (CLASSES, PAD_VALUE, YoloHudDetector,
                               letterbox_image, letterbox_params)

CLOSE_X = CLASSES.index("popup_close_x")


def _output(rows):
    """rows: (cx, cy, w, h, class_id, score) in 640 letterbox pixels."""
    array = np.zeros((1, 4 + len(CLASSES), 8400), dtype=np.float32)
    for i, (cx, cy, w, h, class_id, score) in enumerate(rows):
        array[0, :4, i] = (cx, cy, w, h)
        array[0, 4 + class_id, i] = score
    return array


class _FakeSession:
    def __init__(self, output):
        self.output = output
        self.tensor = None

    def get_inputs(self):
        return [type("Meta", (), {"name": "images"})()]

    def run(self, _outputs, feeds):
        self.tensor = feeds["images"]
        return [self.output]


class LetterboxTests(unittest.TestCase):
    def test_portrait_params(self):
        # 900x1600 -> scale 0.4, content 360x640, 140px side padding.
        self.assertEqual(letterbox_params(900, 1600, 640),
                         (0.4, 140, 0, 360, 640))

    def test_square_frame_is_unpadded(self):
        self.assertEqual(letterbox_params(640, 640, 640),
                         (1.0, 0, 0, 640, 640))

    def test_tensor_is_padded_grey_and_aspect_preserved(self):
        frame = Image.new("RGB", (900, 1600), (10, 200, 30))
        canvas = letterbox_image(frame, 640)
        self.assertEqual(canvas.size, (640, 640))
        self.assertEqual(canvas.getpixel((0, 320)), (PAD_VALUE,) * 3)
        self.assertEqual(canvas.getpixel((639, 320)), (PAD_VALUE,) * 3)
        self.assertEqual(canvas.getpixel((320, 320)), (10, 200, 30))

    def test_detect_unpads_box_to_original_frame(self):
        # Close-X centred at x_norm 0.90, y_norm 0.20 of a 900x1600 frame
        # sits at letterbox cx = 140 + 0.90*360 = 464, cy = 0.20*640 = 128.
        session = _FakeSession(_output([(464, 128, 36, 32, CLOSE_X, 0.9)]))
        detector = YoloHudDetector(session=session)
        detections = detector.detect(Image.new("RGB", (900, 1600)))
        self.assertEqual(session.tensor.shape, (1, 3, 640, 640))
        self.assertEqual(len(detections), 1)
        det = detections[0]
        self.assertEqual(det.label, "popup_close_x")
        self.assertAlmostEqual((det.x1 + det.x2) / 2, 0.90, places=3)
        self.assertAlmostEqual((det.y1 + det.y2) / 2, 0.20, places=3)
        # Width unpads through scale: 36 letterbox px = 90 frame px = 0.10.
        self.assertAlmostEqual(det.x2 - det.x1, 0.10, places=3)
        region = det.to_region(900, 1600)
        self.assertAlmostEqual(region["x_norm"], 0.90, places=3)
        self.assertAlmostEqual(region["y_norm"], 0.20, places=3)

    def test_landscape_frame_unpads_vertically(self):
        # 1600x900 -> scale 0.4, content 640x360, pad_y 140.
        # Centre (0.5, 0.5) is letterbox (320, 320).
        session = _FakeSession(_output([(320, 320, 64, 36, CLOSE_X, 0.9)]))
        detector = YoloHudDetector(session=session)
        det = detector.detect(Image.new("RGB", (1600, 900)))[0]
        self.assertAlmostEqual((det.x1 + det.x2) / 2, 0.5, places=3)
        self.assertAlmostEqual((det.y1 + det.y2) / 2, 0.5, places=3)
        self.assertAlmostEqual(det.y2 - det.y1, 0.10, places=3)

    def test_floor_and_iou_threshold_are_honoured(self):
        rows = [(320, 320, 60, 60, CLOSE_X, 0.90),
                (330, 320, 60, 60, CLOSE_X, 0.80),   # IoU ~0.71 with first
                (100, 100, 40, 40, CLOSE_X, 0.30)]   # below 0.35 floor
        strict = YoloHudDetector(session=_FakeSession(_output(rows)),
                                 iou_threshold=0.45)
        self.assertEqual(len(strict.detect(Image.new("RGB", (640, 640)))), 1)
        lax = YoloHudDetector(session=_FakeSession(_output(rows)),
                              iou_threshold=0.90)
        self.assertEqual(len(lax.detect(Image.new("RGB", (640, 640)))), 2)

    def test_absent_model_falls_back_to_no_detections(self):
        detector = YoloHudDetector(model_path="/nonexistent/hud.onnx")
        self.assertFalse(detector.available)
        self.assertEqual(detector.detect(Image.new("RGB", (900, 1600))), [])


if __name__ == "__main__":
    unittest.main()
