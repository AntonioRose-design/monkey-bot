#!/usr/bin/env python3
"""Evaluate the HUD ONNX model on held-out real frames + hard negatives.

Reports per-frame detections at the live popup gate (popup_close_x,
confidence >= 0.80, cx >= 0.72W, cy <= 0.28H), false positives on
non-game screenshots, and CPU inference ms/frame. This is the shadow-mode
evidence tool: zero gate false positives on negatives is required before
the model earns any tap authority (see docs/HUD_YOLO.md).

Usage:
    python tools/eval_hud_detector.py --model assets/models/hud_yolo11n.onnx \
        --frames <dir of real game frames> --negatives <dir of screenshots>
"""
from __future__ import annotations

import argparse
import statistics
import time
from pathlib import Path

from PIL import Image

from app.yolo_detector import YoloHudDetector

GATE_CONF = 0.80


def _gate_hits(detections):
    return [d for d in detections if d.label == "popup_close_x"
            and d.confidence >= GATE_CONF
            and (d.x1 + d.x2) / 2 >= 0.72 and (d.y1 + d.y2) / 2 <= 0.28]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path,
                        default=Path("assets/models/hud_yolo11n.onnx"))
    parser.add_argument("--frames", type=Path, required=True)
    parser.add_argument("--negatives", type=Path, default=None)
    parser.add_argument("--negative-limit", type=int, default=60)
    args = parser.parse_args()
    detector = YoloHudDetector(args.model)
    if not detector.available:
        raise SystemExit(f"model not loadable: {args.model} "
                         "(missing file or onnxruntime)")
    print(f"model {args.model} ({args.model.stat().st_size / 1e6:.2f} MB)")
    times = []
    for path in sorted(args.frames.iterdir()):
        if path.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
            continue
        frame = Image.open(path).convert("RGB")
        start = time.perf_counter()
        detections = detector.detect(frame)
        times.append((time.perf_counter() - start) * 1000)
        summary = ", ".join(
            f"{d.label} {d.confidence:.2f} "
            f"@({(d.x1+d.x2)/2:.2f},{(d.y1+d.y2)/2:.2f})"
            for d in detections) or "none"
        print(f"{path.name}: gate_hits={len(_gate_hits(detections))} "
              f"[{summary}]")
    if args.negatives and args.negatives.is_dir():
        negatives = sorted(
            p for p in args.negatives.iterdir()
            if p.suffix.lower() in {".png", ".jpg", ".jpeg"}
        )[:args.negative_limit]
        gate_fp = any_fp = 0
        for path in negatives:
            detections = detector.detect(Image.open(path).convert("RGB"))
            gate_fp += bool(_gate_hits(detections))
            any_fp += bool(detections)
        print(f"negatives: {len(negatives)} images, "
              f"gate false positives on {gate_fp}, "
              f"any detection >=0.35 on {any_fp}")
    if times:
        print(f"inference ms/frame: median {statistics.median(times):.1f}, "
              f"mean {statistics.mean(times):.1f}, max {max(times):.1f}")


if __name__ == "__main__":
    main()
