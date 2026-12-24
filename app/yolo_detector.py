"""Optional YOLO ONNX HUD detector; no model/runtime is required to import.

Contract (unchanged): 8 classes in ``CLASSES`` order, model slot
``assets/models/hud_yolo11n.onnx`` (the file in the slot may be a newer
YOLO26n export -- see docs/HUD_YOLO.md), input 640x640 RGB /255 NCHW,
output ``[1, 12, 8400]`` (4 box + 8 class scores, default Ultralytics
detect head, no baked-in NMS), detector floor 0.35, class-aware NMS.

Preprocessing is letterbox (aspect-preserving resize + 114-grey padding),
matching how Ultralytics trains/exports, and predicted boxes are unpadded
back to original-frame normalized coordinates. The previous squash-resize
distorted portrait frames (900x1600 -> 640x640) and mismatched training.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

CLASSES = ("ladybug_gift", "red_dot", "gold_claim_btn", "in_game_back",
           "popup_close_x", "mail_icon", "alliance_icon", "quest_icon")

PAD_VALUE = 114


@dataclass(frozen=True)
class HudDetection:
    class_id: int
    label: str
    confidence: float
    x1: float
    y1: float
    x2: float
    y2: float

    def to_region(self, width: int, height: int) -> dict:
        cx, cy = (self.x1 + self.x2) / 2, (self.y1 + self.y2) / 2
        return {"label": self.label, "left": round(self.x1 * width),
                "top": round(self.y1 * height),
                "width": round((self.x2 - self.x1) * width),
                "height": round((self.y2 - self.y1) * height),
                "x_norm": cx, "y_norm": cy,
                "confidence": self.confidence * 100,
                "source": "yolo11n_onnx", "anchor_tier": 0}


def letterbox_params(width: int, height: int, size: int):
    """Return (scale, pad_x, pad_y, new_w, new_h) for letterboxing."""
    scale = min(size / width, size / height)
    new_w, new_h = round(width * scale), round(height * scale)
    pad_x, pad_y = (size - new_w) // 2, (size - new_h) // 2
    return scale, pad_x, pad_y, new_w, new_h


def letterbox_image(frame, size: int):
    """Aspect-preserving resize of a PIL RGB frame onto a padded square."""
    from PIL import Image

    width, height = frame.size
    _, pad_x, pad_y, new_w, new_h = letterbox_params(width, height, size)
    canvas = Image.new("RGB", (size, size), (PAD_VALUE,) * 3)
    canvas.paste(frame.resize((new_w, new_h)), (pad_x, pad_y))
    return canvas


class YoloHudDetector:
    def __init__(self, model_path: str | Path | None = None, *, session=None,
                 input_size=640, confidence=0.35, iou_threshold=0.45):
        self.model_path = (Path(model_path) if model_path else
                           Path(__file__).resolve().parents[1] / "assets"
                           / "models" / "hud_yolo11n.onnx")
        self.input_size = int(input_size)
        self.confidence = float(confidence)
        self.iou_threshold = float(iou_threshold)
        self.session = session
        if self.session is None and self.model_path.is_file():
            try:
                import onnxruntime as ort
                self.session = ort.InferenceSession(
                    str(self.model_path), providers=["CPUExecutionProvider"])
            except (ImportError, RuntimeError, ValueError):
                self.session = None

    @property
    def available(self):
        return self.session is not None

    @staticmethod
    def parse_output(output, *, confidence=0.35, input_size=640,
                     iou_threshold=0.45, orig_width=None, orig_height=None
                     ) -> list[HudDetection]:
        """Decode [1,12,8400] rows; unpad letterbox coords to the frame.

        Without orig dims, coords are normalized to the square input
        (legacy behaviour for square frames / direct callers).
        """
        import numpy as np

        array = np.asarray(output, dtype=np.float32)
        if array.ndim == 3:
            array = array[0]
        if array.ndim != 2:
            return []
        # Ultralytics detect export: [4+classes, anchors] or transposed.
        if array.shape[0] == 4 + len(CLASSES):
            array = array.T
        if array.shape[1] < 4 + len(CLASSES):
            return []
        if orig_width and orig_height:
            scale, pad_x, pad_y, _, _ = letterbox_params(
                int(orig_width), int(orig_height), int(input_size))
        else:
            scale, pad_x, pad_y = 1.0, 0, 0
            orig_width = orig_height = input_size
        detections = []
        for row in array:
            scores = row[4:4 + len(CLASSES)]
            class_id = int(np.argmax(scores))
            score = float(scores[class_id])
            if score < confidence:
                continue
            cx, cy, w, h = map(float, row[:4])
            x1 = max(0.0, (cx - w / 2 - pad_x) / scale / orig_width)
            y1 = max(0.0, (cy - h / 2 - pad_y) / scale / orig_height)
            x2 = min(1.0, (cx + w / 2 - pad_x) / scale / orig_width)
            y2 = min(1.0, (cy + h / 2 - pad_y) / scale / orig_height)
            if x2 <= x1 or y2 <= y1:
                continue
            detections.append(HudDetection(class_id, CLASSES[class_id],
                                           score, x1, y1, x2, y2))
        # Lightweight class-aware NMS at the configured IoU threshold.
        kept: list[HudDetection] = []
        for item in sorted(detections, key=lambda x: x.confidence,
                           reverse=True):
            def iou(other):
                ix1, iy1 = max(item.x1, other.x1), max(item.y1, other.y1)
                ix2, iy2 = min(item.x2, other.x2), min(item.y2, other.y2)
                inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
                union = ((item.x2 - item.x1) * (item.y2 - item.y1)
                         + (other.x2 - other.x1) * (other.y2 - other.y1)
                         - inter)
                return inter / union if union else 0

            if all(item.class_id != old.class_id
                   or iou(old) < iou_threshold for old in kept):
                kept.append(item)
        return kept

    def detect(self, image) -> list[HudDetection]:
        if not self.available:
            return []
        import numpy as np
        from PIL import Image

        frame = (image.convert("RGB") if isinstance(image, Image.Image)
                 else Image.fromarray(image).convert("RGB"))
        original_w, original_h = frame.size
        size = self.input_size
        tensor = np.asarray(letterbox_image(frame, size),
                            dtype=np.float32) / 255.0
        tensor = np.transpose(tensor, (2, 0, 1))[None, ...]
        input_meta = self.session.get_inputs()[0]
        output = self.session.run(None, {input_meta.name: tensor})[0]
        return self.parse_output(output, confidence=self.confidence,
                                 input_size=size,
                                 iou_threshold=self.iou_threshold,
                                 orig_width=original_w,
                                 orig_height=original_h)

    def candidates(self, image) -> list[dict]:
        width, height = image.size
        return [d.to_region(width, height) for d in self.detect(image)]
