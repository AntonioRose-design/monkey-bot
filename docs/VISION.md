# Vision architecture — MonkeyBot

Ceiling roadmap T1/T2 (perception consolidation + confidence calibration).
PR 1 added the unified facade; PR 2 wires it into the live runtime
capture path. No stack is deleted yet. Migration is incremental and
golden-screen-gated.

## Inventory at PR 1 (2026-12-20, main `c3eeff1`)

| Module | LOC | Role today | Confidence dialect |
| --- | ---: | --- | --- |
| `vision_intelligence.py` (v1) | 520 | Screen-state anchors, overlay/blocked analysis, tap assessment + audit DB | 0-1 scene/target scores; OCR regions percent |
| `vision_intelligence_v3.py` | 986 | Temporal: frame buffer, freeze watchdog, landmark heal/learn, post-tap verify | 0-1 similarities |
| `vision_intelligence_v4.py` | 1,101 | Semantic scene classifier, transition verify, safe tap point, match-method reliability | 0-1 scene; region percent normalized internally |
| `vision_intelligence_v5.py` | 335 | Route learning/recovery, incident reports, update-required detection | n/a (route evidence) |
| `vision_intelligence_v7.py` | 23 | Feature gate for tactical/threat features | n/a |
| `vision_verifier.py` | 657 | Fail-closed selector recovery, safe popup candidate, routine audit | percent (≥80 floor) |
| `vision_detectors.py` | 757 | Pixel detectors: close-X, red dots, attack border, tiles, badges | geometry, mostly unscored |
| `yolo_detector.py` | 94 | Optional YOLO11n HUD glyphs incl. `popup_close_x` | 0-1, detector floor 0.35; regions emitted percent |
| `screen_inspector.py` | 130 | RapidOCR adapter, fast nest-HUD classify, frame hash, HUD resources | percent |
| `ui_brain.py` | ~1,400 | OCR scan entry, screen graph/classify, traceback-to-nest | percent regions, 0-100 node confidence |

Callers: `runtime_worker` loads v1+v3+v4 together and calls the verifier
and detectors inline; `main` mounts v3/v4/v5/v7 + verifier routers;
`auto_harvester`, `character_switcher`, `fleet_command`, `gameplay_suite`,
`agent_loop` each import pieces directly. Duplication: three perceptual
hashes (v3, v4, screen_inspector), three `_normal`/`_confidence` helpers,
two safe-dismiss implementations (verifier ≥80, v4 ≥0.70), OCR caching
ad hoc per caller (stale-region risk), full-screen OCR per poll.

## Target architecture

One `Perception` facade (`app/perception.py`), tiered roles:

1. **Template/YOLO glyphs** — known icons, fast and exact.
2. **OCR** — text and numbers (full frame, or ROI crop when polling).
3. **Scene classifier** (v4 semantics) — context for arbitration.
4. **VLM advisor** — last resort, never tap authority.

The facade delegates to existing stacks, normalizes confidence, returns
typed `PerceptionResult` (scene, calibrated confidence, regions,
evidence, latency, fingerprint, cache status), and owns caching:
fingerprint-keyed TTL cache so unchanged frames skip OCR and changed
frames can never serve stale regions. Executors call
`perception.invalidate()` at tap boundaries.

## Confidence contract (single scale)

All confidences are calibrated **0-1**. Percent inputs divide by 100;
unit inputs pass through; a measured reliability rate blends
`0.70 * evidence + 0.30 * reliability` (v4's existing weighting).

| Band | Meaning |
| --- | --- |
| ≥ 0.90 `ACT` | Evidence sufficient |
| 0.70-0.90 `VERIFY` | Needs a second independent check |
| < 0.70 `PARK` | Do not tap; retry later |
| ≥ 0.80 safe-control floor | Exact-label dismissal controls (safety-critical park floor) |

Constants live in `app/perception.py` only
(`ACT_CONFIDENCE`, `VERIFY_CONFIDENCE`, `SAFE_CONTROL_MIN_CONFIDENCE`).
Popup interrupter, vision verifier and v4 safe-dismiss already consume
them; the historical 80 vs 0.70 split is now one scale with two named
thresholds. Low-confidence decisions emit a
`perception_low_confidence` telemetry event via the facade's event sink.

Calibration from outcomes (roadmap T2): telemetry already records
predicted confidence indirectly via failure codes; next step is logging
predicted-vs-verified per tier and proposing threshold changes for
Antonio's approval. Thresholds never auto-tune silently.

## Golden screens

`tests/golden/cases.json` + `tests/test_perception_golden.py`: fixture
inspections with expected scene/popup/safe-control decisions, including
failure injection (offer popup, low-confidence close, unknown modal).
Real captures extend the same file — see `tests/golden/README.md`.
No vision PR merges if a golden decision regresses.

## Migration plan

- **PR 1 (this):** facade, calibration contract, cache/ROI speed path,
  golden harness, opt-in adoption in popup interrupter +
  wait-for-condition, undefined-name bug fixed in `vision_verifier`
  (`_ocr_scan` import). No behavior change at historical thresholds.
- **PR 2 (this):** runtime capture/inspection runs through the facade.
  Every `runtime_worker` raw capture (full + fast, all return paths) is
  annotated by a per-slot `Perception`: calibrated region confidence,
  scene decision, facade cache, and deduped `perception_low_confidence`
  telemetry into the active routine run. The harvester's ad-hoc OCR
  cache is now the facade `PerceptionCache` (per-instance,
  fingerprint-keyed, 2.5s TTL, copy-isolated regions), so wait-loop
  polls of an unchanged frame skip OCR and a changed frame can never
  serve stale regions; verified taps and popup dismissals/back
  invalidate both caches. YOLO `popup_close_x` enters the dismissal
  path only when a model file is present (`assets/models/hud_yolo11n.onnx`,
  never downloaded), inference runs only on popup-plausible frames,
  and the detection passes the 0.80 safe floor in the top-right
  quadrant — then it merges as an exact `Close X` region
  (`yolo_label` preserved). Duplicate hashes/helpers retire behind
  facade functions with byte-identical values: `frame_hash64`
  (screen_inspector), `perceptual_dhash`/`hash_similarity` (v3/v4),
  label normalization (popup/v1) and confidence normalization (v1/v4;
  NaN/inf now park at 0). Deliberately kept: v4's punctuation-stripping
  `_normal` (different semantics), the harvester/ui_brain center-crop
  dHashes (persisted dedup/graph fingerprints), and full-frame capture
  in generic wait loops (predicates + popup safety need the whole
  frame; ROI polling stays a facade capability for known-area polls).
- **PR 3:** fold v1 overlay analysis and v3 temporal signals into
  facade evidence, retire v5/v7 routers or re-home them, delete dead
  code, calibration report from telemetry outcomes.

Each PR is gated by the golden harness plus the full suite; stacks are
deleted only after their callers migrate and golden screens prove parity.

## Vision step cost profile (2026-12-23)

Measured locally (synthetic 900x1600 frame, 220x70 region) against the
20-45s/step live reports: OCR/capture are not the dominant term once
#175's caches hit. Template scoring was: `inspect_live_frame` scores
every OCR region against up to 20 harvested templates, and each
`multi_scale_pyramid_match` re-opened the template file and ran
pure-Python per-pixel CLAHE on it plus on the identical candidate crop
at 7 scales (~90ms per CLAHE on a button crop; ~16.6s for one region x
20 templates on the measurement VM, score unchanged after the fix).
Fixes, all score-preserving: numpy CLAHE byte-identical to the Python
reference (kept as fallback/test oracle), template edge signatures
cached by (path, mtime, size), candidate signatures cached by exact
crop-pixel hash, exact-integer correlation, and the OpenCV template
pyramid cache changed from clear-on-insert (held one pyramid, thrashed
on alternating templates) to a bounded LRU. Same benchmark after:
~51ms warm / ~164ms cold for one region x 20 templates. Remaining
known costs: full-frame RapidOCR on changed frames, ADB capture, and
fixed settle sleeps in routines; scene-threshold calibration still
waits on predicted-vs-verified telemetry (PR 3), no thresholds changed.
