# HUD YOLO detector — status, honesty box, live test

Modern detection for HUD glyphs, built 2026-12-24. **Shadow/eval only**
until the two gates below clear. Nothing in this change gives the model
new tap authority: the live path still keeps only `popup_close_x` behind
confidence >= 0.80 + top-right (cx >= 0.72W, cy <= 0.28H), and the
never-Buy guards in popup_interrupter/perception are untouched.

## License gate (Antonio's call, undecided)

Ultralytics YOLO26 code and weights are **AGPL-3.0**. This repo is GPLv3
and MonkeyBot's commercial licensing is undecided. Training/evaluating
locally is fine; shipping the model inside a closed paid product is not
cleared. Do not silently ship it commercially. Options when Antonio
decides: AGPL-compliant distribution, Ultralytics enterprise license, or
retrain on a permissively-licensed architecture.

## What changed

- `app/yolo_detector.py`: squash-resize replaced with letterbox
  (aspect-preserving, 114-grey pad, matching Ultralytics training) and
  boxes unpadded to original-frame coordinates. `iou_threshold` is now
  actually honoured by NMS (was hardcoded 0.45). Contract unchanged:
  8 classes, slot `assets/models/hud_yolo11n.onnx`, 640x640 RGB /255
  NCHW, output `[1, 12, 8400]`, floor 0.35, absent-model fallback `[]`.
  The slot filename keeps the old name for loader compatibility; the
  model trained for the slot is YOLO26n (default detect head — never
  export with `nms=True/False`, that changes the output contract).
- `tools/make_hud_dataset.py`: copy-paste synthetic dataset generator.
- `tools/train_hud_detector.py`: defaults to `yolo26n.pt`, CPU-friendly
  batch/workers/device flags, `--dataset` for a pre-built dataset.
- `tools/eval_hud_detector.py`: held-out real-frame + hard-negative
  evaluation at the live gate, with CPU ms/frame.
- `tests/test_yolo_hud_letterbox.py`: mocked-session execution-path
  tests proving pad/unpad mapping, floor, NMS threshold, fallback.

## Dataset honesty

Real data: **7 pure game frames** (6x 900x1600, 2026-12-21, + 1x
720x1600). One real instance each of popup_close_x, ladybug_gift,
mail_icon, alliance_icon, quest_icon, in_game_back; red_dot seed is a
red "!" badge (provisional). **gold_claim_btn has zero real instances
and is never synthesized or labeled** — the model cannot detect claim
buttons until real claim frames are captured. Gold Train Now / OK and
green Train buttons are pasted unlabeled as hard negatives.

Synthetic train set (700 images, seed 42; 120 val): popup_close_x 399,
red_dot 147, mail_icon 141, alliance_icon 134, quest_icon 133,
ladybug_gift 124, in_game_back 122, gold_claim_btn 0, hard-negative
buttons 275, empty/no-label images 77. Backgrounds are non-game
UI screenshots, procedural dark popup panels, and gradients. Seeds are
pasted with context (border/tab around the glyph, label tight): a v1
tight-crop-only model scored only 0.20 on the one real popup X. Real frames are held out for validation
only, never trained on. Synthetic metrics measure copy-paste fit, not
live-game accuracy. Generated images are not committed; regenerate with:

```
python tools/make_hud_dataset.py --frames <7 game frames dir> \
    --negatives <non-game screenshots dir> --output data/hud_yolo
```

## Training (not a shipped runtime dependency)

Training-only pins used for the first model (sandbox venv, CPU):
torch 2.16.0+cpu, torchvision 0.29.2+cpu, ultralytics 8.4.254, onnxruntime 1.32.0, onnx 1.24.0 (Python 3.12). Runtime stays onnxruntime via the
existing optional/rapidocr path; torch/ultralytics are never required
to run MonkeyBot.

```
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install ultralytics onnxruntime onnx
python tools/train_hud_detector.py --dataset data/hud_yolo \
    --epochs 14 --imgsz 640 --batch 8 --workers 0 --device cpu --freeze 5
# exports ONNX (default head) to assets/models/hud_yolo11n.onnx
```

## Results

First model: YOLO26n fine-tune, imgsz 640, batch 8, freeze 5, stopped
at epoch 3 best under sandbox CPU contention (synthetic val mAP50
0.985, P 0.969 / R 0.950 — copy-paste fit, not live accuracy).
ONNX 9.86 MB, output `[1, 12, 8400]` verified.

Held-out real frames (7, seed sources — not a clean holdout) at the
live gate (popup_close_x >= 0.80, top-right): **0 gate hits**. The one
real popup X (Auto Use, 2026-12-21) is detected at the correct spot
(0.90, 0.21) with confidence **0.76 — just under the 0.80 gate**.
ladybug_gift 0.61 and mail_icon 0.52 on the nest HUD frame; other
classes weak/absent on real frames. **Hard negatives: 0 gate false
positives and 0 detections >= 0.35 on 98 non-game screenshots**
(including gold-button / offer-like UI). No Buy/Train Now false hit
observed — but with recall under gate, this earns **shadow-only**
status, not tap authority. The existing OCR/template + pixel close-X
path remains the live authority; YOLO logs alongside it.

Inference: ~320 ms/frame median CPU in this contended sandbox
(onnxruntime, 900x1600 letterboxed); re-measure on Antonio's PC.
That is far slower than the template cache path in #178 for a single
glyph, but it is one pass for all 8 classes and only needs to run on
popup-suspected frames, not every poll.

## Antonio live test (shadow first)

1. Pull this branch, restart MonkeyBot as usual.
2. Run a routine that hits a popup with a top-right X (e.g. a routine
   that opens Auto Use / an offer popup) and watch the diagnostics /
   shadow telemetry for `yolo11n_onnx` popup_close_x detections.
3. Send the diagnostics bundle + a screenshot of the popup. Success =
   detection at the X with confidence >= 0.80 and no detection on
   Buy/Train Now/offer buttons. Any false hit on a spend button means
   shadow-only stays and the frame becomes a hard negative.
4. Capture 10-20 real popup frames (different popups) and any gold
   Claim button frame — those unlock real training data and the
   gold_claim_btn class.

## Limitations

- One seed instance per class: the model knows one X, one ladybug, one
  of each bottom icon, at copy-paste scales. Different popup art, event
  icons, or resolutions may miss or false-fire.
- red_dot is trained on a "!" badge, not plain dots.
- gold_claim_btn is untrained (0 instances) by design.
- AGPL-3.0 model: shadow/eval until the licensing call.
