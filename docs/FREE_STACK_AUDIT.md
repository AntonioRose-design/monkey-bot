# Free stack audit (2026-12-24) — live vs merged, honestly

Merged/green is NOT live-proven. Live = Antonio pulled, restarted, ran
the routine, bundle/screenshot proves it. Everything below is code
state until that retest.

| Layer | State | Where |
|---|---|---|
| Template/icon first | Tier-1 harvested template, tier-2 learned anchor corroborated by current OCR, tier-3 live OCR/HSV; template scoring skipped for high-conf non-canonical regions | template_matcher.select_anchor_tier, auto_harvester |
| Cached coords per resolution | Verified-anchor cache per slot+scene+label, resolution-checked, +-2% current-frame OCR corroboration, mismatch invalidates, never blind | runtime_worker._best_region/_tap_verified_region |
| RapidOCR ROI only | ROI presets (bottom_nav/header/lower_panel/center_modal), crop-only OCR mapped to full frame; full OCR only when ROI inconclusive | app/roi_ocr.py, ocr_second_pass |
| No full OCR every step | Fast-first post-tap settle (fast OCR proof, full escalation), exact-pixel OCR/template/universal caches, startup-frame reuse | runtime_worker._wait_post_tap, perception cache |
| YOLO shadow->gate | Shadow only; gate criteria codified (license, >=20 real frames/class, recall>=0.90 at 0.80 gate, 0 spend/hard-negative FP, <=150ms/frame). Current: recall under gate, AGPL undecided -> SHADOW | app/yolo_gate.py, docs/HUD_YOLO.md |
| Screen graph | UI brain graph nodes/anchors/spatial landmarks, scene arbiter evidences, destination proof contracts | ui_brain, scene_arbiter, destination_proof |
| ADB direct | ADB socket client first, subprocess fallback; per-serial clients | adb_transport, auto_harvester._capture_png |
| Parallel | Template scoring pool, Brain+V4 classify concurrent, universal badge/nav scans concurrent, rotation slots threaded | auto_harvester, runtime_worker |
| Measurement | timing_ms per inspection, post_tap_wait, run capture summary | runtime_worker, telemetry |

Speed guardrail: not too fast -- destination proof, spend guards and
fail-closed named codes outrank every shortcut above. A shortcut that
cannot prove its frame escalates to the full path.

## Deterministic macro + 3-clean-replay gate

Paid macro tools sell deterministic replay; MonkeyBot steals the
pattern free: routine = deterministic macro of verified steps
(target + destination proof + outcome + spend guard, no blind
coordinates, `app/macro_replay_gate.validate_macro`). PROVEN requires
3 consecutive clean live replays (`ReplayGate`); failure resets the
streak and auto-labels. Merged/green/one lucky run is not proof.
