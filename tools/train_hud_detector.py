#!/usr/bin/env python3
"""Export Auto-Capture & Learn screenshots to YOLO format and train YOLO11n ONNX.

Expected annotations are YOLO text files beside images or in labels/<split>.
Each line: class_id x_center y_center width height (normalized 0..1).
"""
from __future__ import annotations

import argparse
import random
import shutil
from pathlib import Path

CLASSES=("ladybug_gift","red_dot","gold_claim_btn","in_game_back",
         "popup_close_x","mail_icon","alliance_icon","quest_icon")


def export_dataset(source: Path, destination: Path, *, validation_ratio=0.2, seed=42):
    images=sorted(p for p in source.rglob("*") if p.suffix.lower() in {".png",".jpg",".jpeg",".webp"})
    if not images: raise FileNotFoundError(f"No captured images found under {source}")
    annotated=[]
    for image in images:
        label=image.with_suffix(".txt")
        if label.is_file(): annotated.append((image,label))
    if not annotated: raise ValueError("No YOLO .txt annotations found; label captured frames before training.")
    random.Random(seed).shuffle(annotated)
    split=max(1,round(len(annotated)*float(validation_ratio))) if len(annotated)>1 else 0
    validation=annotated[:split] if split else annotated; training=annotated[split:] or annotated
    for name,rows in (("train",training),("val",validation)):
        (destination/"images"/name).mkdir(parents=True,exist_ok=True)
        (destination/"labels"/name).mkdir(parents=True,exist_ok=True)
        for image,label in rows:
            shutil.copy2(image,destination/"images"/name/image.name)
            shutil.copy2(label,destination/"labels"/name/(image.stem+".txt"))
    yaml="path: .\ntrain: images/train\nval: images/val\nnames:\n"+''.join(f"  {i}: {name}\n" for i,name in enumerate(CLASSES))
    (destination/"data.yaml").write_text(yaml,encoding="utf-8")
    return len(training),len(validation)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--source",type=Path,required=True,help="Auto-Capture & Learn image/YOLO-label export")
    parser.add_argument("--output",type=Path,default=Path("data/hud_yolo"))
    parser.add_argument("--epochs",type=int,default=80)
    parser.add_argument("--imgsz",type=int,default=640)
    parser.add_argument("--weights",default="yolo11n.pt")
    parser.add_argument("--export",action="store_true",help="Only export dataset; do not train")
    args=parser.parse_args()
    train_count,val_count=export_dataset(args.source,args.output)
    print(f"Exported {train_count} train / {val_count} validation samples to {args.output}")
    if args.export:return
    try: from ultralytics import YOLO
    except ImportError as exc: raise SystemExit("Install optional training dependencies: pip install ultralytics") from exc
    model=YOLO(args.weights)
    result=model.train(data=str(args.output/"data.yaml"),epochs=args.epochs,imgsz=args.imgsz,project=str(args.output/"runs"),name="hud_yolo11n")
    exported=model.export(format="onnx",imgsz=args.imgsz)
    target=Path("assets/models/hud_yolo11n.onnx"); target.parent.mkdir(parents=True,exist_ok=True)
    shutil.copy2(exported,target)
    print(f"ONNX model exported to {target}")


if __name__=="__main__": main()
