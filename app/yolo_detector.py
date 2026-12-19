"""Optional YOLO11n ONNX HUD detector; no model/runtime is required to import."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

CLASSES = ("ladybug_gift","red_dot","gold_claim_btn","in_game_back",
           "popup_close_x","mail_icon","alliance_icon","quest_icon")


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
        cx,cy=(self.x1+self.x2)/2,(self.y1+self.y2)/2
        return {"label":self.label,"left":round(self.x1*width),"top":round(self.y1*height),
                "width":round((self.x2-self.x1)*width),"height":round((self.y2-self.y1)*height),
                "x_norm":cx,"y_norm":cy,"confidence":self.confidence*100,
                "source":"yolo11n_onnx","anchor_tier":0}


class YoloHudDetector:
    def __init__(self, model_path: str | Path | None = None, *, session=None,
                 input_size=640, confidence=0.35, iou_threshold=0.45):
        self.model_path = Path(model_path) if model_path else Path(__file__).resolve().parents[1]/"assets"/"models"/"hud_yolo11n.onnx"
        self.input_size=int(input_size); self.confidence=float(confidence); self.iou_threshold=float(iou_threshold)
        self.session=session
        if self.session is None and self.model_path.is_file():
            try:
                import onnxruntime as ort
                self.session=ort.InferenceSession(str(self.model_path),providers=["CPUExecutionProvider"])
            except (ImportError,RuntimeError,ValueError):
                self.session=None

    @property
    def available(self):
        return self.session is not None

    @staticmethod
    def parse_output(output, *, confidence=0.35, input_size=640) -> list[HudDetection]:
        import numpy as np
        array=np.asarray(output,dtype=np.float32)
        if array.ndim==3: array=array[0]
        if array.ndim!=2: return []
        # Ultralytics YOLO11 detect export: [4+classes, anchors] or transposed.
        if array.shape[0] == 4+len(CLASSES): array=array.T
        if array.shape[1] < 4+len(CLASSES): return []
        detections=[]
        for row in array:
            scores=row[4:4+len(CLASSES)]
            class_id=int(np.argmax(scores)); score=float(scores[class_id])
            if score < confidence: continue
            cx,cy,w,h=map(float,row[:4])
            x1=max(0.0,(cx-w/2)/input_size); y1=max(0.0,(cy-h/2)/input_size)
            x2=min(1.0,(cx+w/2)/input_size); y2=min(1.0,(cy+h/2)/input_size)
            if x2<=x1 or y2<=y1: continue
            detections.append(HudDetection(class_id,CLASSES[class_id],score,x1,y1,x2,y2))
        # Lightweight class-aware NMS.
        kept=[]
        for item in sorted(detections,key=lambda x:x.confidence,reverse=True):
            def iou(other):
                ix1,iy1=max(item.x1,other.x1),max(item.y1,other.y1)
                ix2,iy2=min(item.x2,other.x2),min(item.y2,other.y2)
                inter=max(0,ix2-ix1)*max(0,iy2-iy1)
                union=(item.x2-item.x1)*(item.y2-item.y1)+(other.x2-other.x1)*(other.y2-other.y1)-inter
                return inter/union if union else 0
            if all(item.class_id!=old.class_id or iou(old)<0.45 for old in kept): kept.append(item)
        return kept

    def detect(self, image) -> list[HudDetection]:
        if not self.available: return []
        import numpy as np
        from PIL import Image
        frame=image.convert("RGB") if isinstance(image,Image.Image) else Image.fromarray(image).convert("RGB")
        original_w,original_h=frame.size
        size=self.input_size
        resized=frame.resize((size,size))
        tensor=np.asarray(resized,dtype=np.float32)/255.0
        tensor=np.transpose(tensor,(2,0,1))[None,...]
        input_meta=self.session.get_inputs()[0]
        output=self.session.run(None,{input_meta.name:tensor})[0]
        return self.parse_output(output,confidence=self.confidence,input_size=size)

    def candidates(self, image) -> list[dict]:
        width,height=image.size
        return [d.to_region(width,height) for d in self.detect(image)]
