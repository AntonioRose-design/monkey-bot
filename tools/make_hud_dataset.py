#!/usr/bin/env python3
"""Build a synthetic YOLO HUD dataset by copy-paste from real seed crops.

Honesty box (read before trusting any metric from this data):
- Only 7 pure Ant Legion frames exist (6x 900x1600 from 2026-12-21 plus one
  720x1600). Seed crops below are hand-specified boxes on those frames,
  verified visually. There is exactly ONE real instance each of
  popup_close_x, ladybug_gift, mail_icon, alliance_icon, quest_icon.
- gold_claim_btn has ZERO real instances. It is never synthesized and never
  labeled; the class stays in the contract but the model cannot learn it
  until real claim-button frames are captured. Gold "Train Now" / "OK"
  buttons are pasted as unlabeled HARD NEGATIVES so the model learns gold
  buttons are not claim/close targets.
- Real frames are held out for validation only; they are never pasted into
  training images as full frames and never used as backgrounds.
- Backgrounds are non-game UI screenshots (hard negatives) cropped to
  portrait, plus dark gradients. Synthetic precision/recall therefore
  measures copy-paste fit, NOT live-game accuracy. Live proof needs real
  popup frames from Antonio's runs (see docs/HUD_YOLO.md).

Usage:
    python tools/make_hud_dataset.py --frames <dir with the 7 game frames> \
        --negatives <dir with non-game screenshots> --output data/hud_yolo
"""
from __future__ import annotations

import argparse
import io
import json
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

CLASSES = ("ladybug_gift", "red_dot", "gold_claim_btn", "in_game_back",
           "popup_close_x", "mail_icon", "alliance_icon", "quest_icon")

# Hand-specified seed boxes, normalized (x1, y1, x2, y2) on the named frame.
# popup_close_x: white X, top-right of the "Auto Use" popup (194740).
# ladybug_gift: ladybug icon, right event column of nest HUD (194442).
# in_game_back: white back arrow, top-left (194721; same in 194725/194731).
# mail/alliance/quest: bottom-bar icons of nest HUD (194442).
# red_dot: red "!" badge circle above Quests (194442) -- a badge, not a
#   plain dot; the only clean red-circle seed available. Provisional.
SEEDS = {
    "popup_close_x": ("Screenshot_20261221-194740.png",
                      (0.885, 0.188, 0.930, 0.218)),
    "ladybug_gift": ("Screenshot_20261221-194442.png",
                     (0.880, 0.138, 0.975, 0.172)),
    "in_game_back": ("Screenshot_20261221-194721.png",
                     (0.030, 0.010, 0.125, 0.042)),
    "mail_icon": ("Screenshot_20261221-194442.png",
                  (0.601, 0.928, 0.671, 0.978)),
    "alliance_icon": ("Screenshot_20261221-194442.png",
                      (0.699, 0.928, 0.762, 0.978)),
    "quest_icon": ("Screenshot_20261221-194442.png",
                   (0.391, 0.925, 0.475, 0.978)),
    "red_dot": ("Screenshot_20261221-194442.png",
                (0.358, 0.930, 0.402, 0.965)),
}
# Paste a context-expanded crop (border/tab around the glyph) while the
# label stays tight on the glyph. v1 pasted the tight crop only and the
# model scored 0.20 on the one real popup X (inside an ornate bordered
# tab, blurred surround) -- context is part of the real appearance.
CONTEXT = {"popup_close_x": 2.4, "in_game_back": 1.7, "ladybug_gift": 1.5,
           "mail_icon": 1.5, "alliance_icon": 1.5, "quest_icon": 1.5,
           "red_dot": 1.6}
# Unlabeled hard-negative buttons (gold spend / confirm / green train).
NEGATIVE_SEEDS = {
    "train_now_gold": ("Screenshot_20261221-194721.png",
                       (0.110, 0.914, 0.455, 0.976)),
    "train_green": ("Screenshot_20261221-194721.png",
                    (0.543, 0.914, 0.888, 0.976)),
    "ok_gold": ("Screenshot_20261221-194740.png",
                (0.530, 0.729, 0.875, 0.792)),
}
GAME_FRAMES = {
    "Screenshot_20231219_104039_Ant_Legion.jpg",
    "Screenshot_20261221-194340.png", "Screenshot_20261221-194442.png",
    "Screenshot_20261221-194721.png", "Screenshot_20261221-194725.png",
    "Screenshot_20261221-194731.png", "Screenshot_20261221-194740.png",
}
# Plausible paste zones per class: (x_lo, x_hi, y_lo, y_hi) for box centre.
ZONES = {
    "popup_close_x": (0.78, 0.95, 0.04, 0.30),
    "in_game_back": (0.03, 0.14, 0.01, 0.08),
    "ladybug_gift": (0.80, 0.95, 0.06, 0.45),
    "mail_icon": (0.45, 0.85, 0.90, 0.97),
    "alliance_icon": (0.55, 0.92, 0.90, 0.97),
    "quest_icon": (0.25, 0.65, 0.90, 0.97),
    "red_dot": (0.05, 0.95, 0.03, 0.97),
}
CANVAS = (720, 1280)  # portrait, same 9:16 family as the real frames


def _crop(frame: Image.Image, box) -> Image.Image:
    w, h = frame.size
    return frame.crop((int(box[0] * w), int(box[1] * h),
                       int(box[2] * w), int(box[3] * h)))


def _feathered(crop: Image.Image) -> Image.Image:
    mask = Image.new("L", crop.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, crop.size[0] - 1, crop.size[1] - 1),
        radius=max(2, min(crop.size) // 6), fill=255)
    return mask.filter(ImageFilter.GaussianBlur(1.5))


def _background(rng: random.Random, negatives: list[Path]) -> Image.Image:
    if rng.random() < 0.35:
        # Procedural game-popup-like background: dark field, bordered panel.
        img = Image.new("RGB", CANVAS,
                        tuple(rng.randint(5, 35) for _ in range(3)))
        draw = ImageDraw.Draw(img)
        px, py = rng.randint(20, 90), rng.randint(120, 420)
        pw, ph = CANVAS[0] - 2 * px, rng.randint(420, 900)
        draw.rounded_rectangle((px, py, px + pw, py + ph), radius=18,
                               fill=tuple(rng.randint(18, 55) for _ in range(3)),
                               outline=(120, 105, 60), width=3)
        draw.rectangle((px, py, px + pw, py + rng.randint(50, 90)),
                       fill=tuple(rng.randint(25, 70) for _ in range(3)))
        for _ in range(rng.randint(3, 9)):  # fake text/grid rows
            ry = rng.randint(py + 110, py + ph - 40)
            draw.rectangle((px + 25, ry, px + rng.randint(200, pw - 25),
                            ry + rng.randint(8, 22)),
                           fill=tuple(rng.randint(40, 95) for _ in range(3)))
        return img
    if negatives and rng.random() < 0.8:
        src = Image.open(rng.choice(negatives)).convert("RGB")
        # Random portrait crop, then resize to canvas.
        w, h = src.size
        cw = min(w, int(h * 9 / 16))
        x = rng.randint(0, max(0, w - cw))
        y = rng.randint(0, max(0, h - int(cw * 16 / 9))) if h > cw * 16 / 9 else 0
        crop = src.crop((x, y, x + cw, min(h, y + int(cw * 16 / 9))))
        img = crop.resize(CANVAS)
    else:
        top = tuple(rng.randint(8, 60) for _ in range(3))
        bottom = tuple(rng.randint(8, 80) for _ in range(3))
        img = Image.new("RGB", CANVAS)
        draw = ImageDraw.Draw(img)
        for row in range(CANVAS[1]):
            t = row / CANVAS[1]
            draw.line([(0, row), (CANVAS[0], row)],
                      fill=tuple(int(top[i] + (bottom[i] - top[i]) * t)
                                 for i in range(3)))
    if rng.random() < 0.5:
        img = ImageEnhance.Brightness(img).enhance(rng.uniform(0.6, 1.15))
    return img


def _paste(img, crop, rng, zone, inset=(0.0, 0.0, 1.0, 1.0)):
    """Paste crop with centre in zone; return tight-label xyxy or None.

    inset is the glyph box as fractions of the (context-expanded) crop.
    """
    scale = rng.uniform(0.8, 1.3) * CANVAS[0] / 900
    nw = max(8, int(crop.size[0] * scale))
    nh = max(8, int(crop.size[1] * scale))
    if nw >= CANVAS[0] or nh >= CANVAS[1]:
        return None
    patch = crop.resize((nw, nh))
    patch = ImageEnhance.Brightness(patch).enhance(rng.uniform(0.8, 1.2))
    patch = ImageEnhance.Color(patch).enhance(rng.uniform(0.85, 1.15))
    cx = rng.uniform(zone[0], zone[1]) * CANVAS[0]
    cy = rng.uniform(zone[2], zone[3]) * CANVAS[1]
    x = int(min(max(cx - nw / 2, 0), CANVAS[0] - nw))
    y = int(min(max(cy - nh / 2, 0), CANVAS[1] - nh))
    img.paste(patch, (x, y), _feathered(patch))
    return ((x + inset[0] * nw) / CANVAS[0], (y + inset[1] * nh) / CANVAS[1],
            (x + inset[2] * nw) / CANVAS[0], (y + inset[3] * nh) / CANVAS[1])


def _jpeg_roundtrip(img: Image.Image, rng: random.Random) -> Image.Image:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=rng.randint(55, 92))
    buf.seek(0)
    return Image.open(buf).convert("RGB")


def generate(frames_dir: Path, negatives_dir: Path | None, output: Path,
             *, train_count=700, val_count=120, seed=42) -> dict:
    rng = random.Random(seed)
    seeds, insets = {}, {}
    for label, (name, box) in {**SEEDS, **NEGATIVE_SEEDS}.items():
        path = frames_dir / name
        if not path.is_file():
            raise FileNotFoundError(
                f"seed frame missing: {path} (need the 7 real game frames)")
        frame = Image.open(path).convert("RGB")
        factor = CONTEXT.get(label, 1.0)
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        hw = (box[2] - box[0]) / 2 * factor
        hh = (box[3] - box[1]) / 2 * factor
        wide = (max(0.0, cx - hw), max(0.0, cy - hh),
                min(1.0, cx + hw), min(1.0, cy + hh))
        seeds[label] = _crop(frame, wide)
        insets[label] = ((box[0] - wide[0]) / (wide[2] - wide[0]),
                         (box[1] - wide[1]) / (wide[3] - wide[1]),
                         (box[2] - wide[0]) / (wide[2] - wide[0]),
                         (box[3] - wide[1]) / (wide[3] - wide[1]))
    negatives = []
    if negatives_dir and negatives_dir.is_dir():
        negatives = sorted(
            p for p in negatives_dir.iterdir()
            if p.suffix.lower() in {".png", ".jpg", ".jpeg"}
            and p.name not in GAME_FRAMES)
    counts = {name: 0 for name in CLASSES}
    counts["hard_negative_buttons"] = 0
    counts["empty_images"] = 0
    labelled = [name for name in SEEDS]  # gold_claim_btn deliberately absent
    for split, total in (("train", train_count), ("val", val_count)):
        (output / "images" / split).mkdir(parents=True, exist_ok=True)
        (output / "labels" / split).mkdir(parents=True, exist_ok=True)
        for idx in range(total):
            img = _background(rng, negatives)
            rows = []
            if rng.random() < 0.12:
                if split == "train":
                    counts["empty_images"] += 1  # pure hard-negative image
            else:
                # popup_close_x is the only live-gated class: oversample it.
                picks = ["popup_close_x"] if rng.random() < 0.55 else []
                picks += rng.sample(labelled, rng.randint(0, 3))
                for label in dict.fromkeys(picks):
                    box = _paste(img, seeds[label], rng, ZONES[label], insets[label])
                    if box:
                        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
                        rows.append(f"{CLASSES.index(label)} {cx:.6f} "
                                    f"{cy:.6f} {box[2]-box[0]:.6f} "
                                    f"{box[3]-box[1]:.6f}")
                        if split == "train":
                            counts[label] += 1
                if rng.random() < 0.45:  # gold/green button, never labeled
                    neg = rng.choice(list(NEGATIVE_SEEDS))
                    if _paste(img, seeds[neg], rng, (0.2, 0.8, 0.55, 0.95)):
                        if split == "train":
                            counts["hard_negative_buttons"] += 1
            if rng.random() < 0.6:
                img = _jpeg_roundtrip(img, rng)
            stem = f"synth_{split}_{idx:04d}"
            img.save(output / "images" / split / f"{stem}.jpg", quality=90)
            (output / "labels" / split / f"{stem}.txt").write_text(
                "\n".join(rows) + ("\n" if rows else ""), encoding="utf-8")
    (output / "data.yaml").write_text(
        f"path: {output.resolve()}\ntrain: images/train\nval: images/val\nnames:\n"
        + "".join(f"  {i}: {name}\n" for i, name in enumerate(CLASSES)),
        encoding="utf-8")
    (output / "counts.json").write_text(json.dumps(counts, indent=2),
                                        encoding="utf-8")
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=Path, required=True,
                        help="directory holding the 7 real game frames")
    parser.add_argument("--negatives", type=Path, default=None,
                        help="directory of non-game screenshots (backgrounds)")
    parser.add_argument("--output", type=Path, default=Path("data/hud_yolo"))
    parser.add_argument("--train-count", type=int, default=700)
    parser.add_argument("--val-count", type=int, default=120)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    counts = generate(args.frames, args.negatives, args.output,
                      train_count=args.train_count,
                      val_count=args.val_count, seed=args.seed)
    print(json.dumps(counts, indent=2))
    print("gold_claim_btn: 0 instances by design (no real seed exists).")


if __name__ == "__main__":
    main()
