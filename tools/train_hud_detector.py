#!/usr/bin/env python3
"""Export screenshots to YOLO format and train the HUD detector (YOLO26n) to ONNX.

LICENSE: Ultralytics YOLO26 weights/code are AGPL-3.0. The exported model is
shadow/eval only until Antonio makes the licensing call for closed paid use
(repo is GPLv3; see docs/HUD_YOLO.md). Do not ship it commercially silently.
Export uses the DEFAULT detect head ([1,12,8400] for 8 classes); never
nms=True/False, which would change the loader contract in app/yolo_detector.py.

Expected annotations are YOLO text files beside images or in labels/<split>.
Each line: class_id x_center y_center width height (normalized 0..1).
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
from pathlib import Path

CLASSES=("ladybug_gift","red_dot","gold_claim_btn","in_game_back",
         "popup_close_x","mail_icon","alliance_icon","quest_icon")


def _auto_label_sidecar(image: Path) -> str:
    """Convert Auto-Capture & Learn OCR/template button boxes into YOLO labels."""
    sidecar = image.with_suffix(".json")
    if not sidecar.is_file():
        return ""
    try:
        metadata = json.loads(sidecar.read_text(encoding="utf-8"))
        width, height = int(metadata.get("width") or 0), int(metadata.get("height") or 0)
        buttons = metadata.get("buttons") or []
    except (OSError, ValueError, TypeError):
        return ""
    if width <= 0 or height <= 0 or not isinstance(buttons, list):
        return ""
    aliases = (
        (("ladybug", "gift"), 0), (("red", "dot", "badge"), 1),
        (("claim", "free"), 2), (("back",), 3), (("close", "popup"), 4),
        (("mail",), 5), (("alliance",), 6), (("quest",), 7),
    )
    rows = []
    for button in buttons:
        if not isinstance(button, dict):
            continue
        label = str(button.get("label") or "").casefold()
        class_id = next((idx for words, idx in aliases if any(word in label for word in words)), None)
        bounds = button.get("bounds") or {}
        try:
            left, top = float(bounds["left"]), float(bounds["top"])
            box_w, box_h = float(bounds["width"]), float(bounds["height"])
            confidence = float(button.get("confidence") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if class_id is None or confidence < 70 or box_w <= 0 or box_h <= 0:
            continue
        cx, cy = (left + box_w / 2) / width, (top + box_h / 2) / height
        nw, nh = box_w / width, box_h / height
        if 0 <= cx <= 1 and 0 <= cy <= 1 and 0 < nw <= 1 and 0 < nh <= 1:
            rows.append(f"{class_id} {cx:.6f} {cy:.6f} {nw:.6f} {nh:.6f}")
    return "\n".join(rows)


def export_dataset(source: Path, destination: Path, *, validation_ratio=0.2, seed=42,
                   auto_label_sidecars=False):
    images=sorted(p for p in source.rglob("*") if p.suffix.lower() in {".png",".jpg",".jpeg",".webp"})
    if not images: raise FileNotFoundError(f"No captured images found under {source}")
    annotated=[]
    for image in images:
        label=image.with_suffix(".txt")
        content=label.read_text(encoding="utf-8") if label.is_file() else ""
        if not content.strip() and auto_label_sidecars:
            content=_auto_label_sidecar(image)
        if content.strip(): annotated.append((image,content))
    if not annotated:
        raise ValueError("No YOLO annotations found. Add .txt labels or enable --auto-label-sidecars for Auto-Capture metadata.")
    random.Random(seed).shuffle(annotated)
    split=max(1,round(len(annotated)*float(validation_ratio))) if len(annotated)>1 else 0
    validation=annotated[:split] if split else annotated; training=annotated[split:] or annotated
    for name,rows in (("train",training),("val",validation)):
        (destination/"images"/name).mkdir(parents=True,exist_ok=True)
        (destination/"labels"/name).mkdir(parents=True,exist_ok=True)
        for image,label_content in rows:
            shutil.copy2(image,destination/"images"/name/image.name)
            (destination/"labels"/name/(image.stem+".txt")).write_text(label_content+"\n",encoding="utf-8")
    yaml="path: .\ntrain: images/train\nval: images/val\nnames:\n"+''.join(f"  {i}: {name}\n" for i,name in enumerate(CLASSES))
    (destination/"data.yaml").write_text(yaml,encoding="utf-8")
    return len(training),len(validation)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--source",type=Path,default=None,help="Auto-Capture & Learn image/YOLO-label export")
    parser.add_argument("--output",type=Path,default=Path("data/hud_yolo"))
    parser.add_argument("--epochs",type=int,default=80)
    parser.add_argument("--imgsz",type=int,default=640)
    parser.add_argument("--weights",default="yolo26n.pt")
    parser.add_argument("--batch",type=int,default=4)
    parser.add_argument("--workers",type=int,default=0)
    parser.add_argument("--device",default="cpu")
    parser.add_argument("--freeze",type=int,default=0,help="freeze first N layers (CPU timebox)")
    parser.add_argument("--dataset",type=Path,default=None,help="pre-built YOLO dataset dir with data.yaml (e.g. from tools/make_hud_dataset.py); skips export")
    parser.add_argument("--export",action="store_true",help="Only export dataset; do not train")
    parser.add_argument("--auto-label-sidecars",action="store_true",help="Generate starter YOLO labels from Auto-Capture & Learn button sidecars (review before production training)")
    args=parser.parse_args()
    if args.dataset:
        args.output=args.dataset
        print(f"Using pre-built dataset at {args.output}")
    else:
        train_count,val_count=export_dataset(args.source,args.output,auto_label_sidecars=args.auto_label_sidecars)
        print(f"Exported {train_count} train / {val_count} validation samples to {args.output}")
    if args.auto_label_sidecars: print("Auto-generated labels are starter annotations; review them before production training.")
    if args.export:return
    try: from ultralytics import YOLO
    except ImportError as exc: raise SystemExit("Install optional training dependencies: pip install ultralytics") from exc
    model=YOLO(args.weights)
    result=model.train(data=str(args.output/"data.yaml"),epochs=args.epochs,imgsz=args.imgsz,batch=args.batch,workers=args.workers,device=args.device,project=str(args.output/"runs"),name="hud_yolo26n",fliplr=0.0,mosaic=0.0,erasing=0.0,save_period=1,patience=15,freeze=args.freeze or None)  # HUD glyphs are not flip-invariant; mosaic would destroy zone priors
    best=Path(result.save_dir)/"weights"/"best.pt"
    if best.is_file(): model=YOLO(str(best))
    exported=model.export(format="onnx",imgsz=args.imgsz)  # default head, no nms=
    target=Path("assets/models/hud_yolo11n.onnx"); target.parent.mkdir(parents=True,exist_ok=True)
    shutil.copy2(exported,target)
    print(f"ONNX model exported to {target}")


if __name__=="__main__": main()
