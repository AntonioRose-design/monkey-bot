# Model slot

`hud_yolo11n.onnx` in this directory is the loader slot read by
`app/yolo_detector.py`. The filename is kept for compatibility; the
current model for the slot is a YOLO26n export (default detect head,
`[1, 12, 8400]` for the 8 HUD classes — never export with
`nms=True/False`).

The model is **AGPL-3.0** (Ultralytics YOLO26) and **shadow/eval only**
until Antonio's licensing call for closed paid use. See
`docs/HUD_YOLO.md` for dataset honesty, metrics, and the live test.

If the file is absent, MonkeyBot runs exactly as before (detector
reports unavailable, no detections). Regenerate with
`tools/make_hud_dataset.py` + `tools/train_hud_detector.py`.
