# MonkeyBot free tech stack — audit finish (2026-12-24)

Free only, no spend. Merged code is **not** live-proven until Antonio runs
it on his PC. Honest baseline: only Scan Characters proven live, Daily
Quest partial; routines, not features, hold the score down. Shield is
never gated. Pet default-off. Train Now / diamond-instant taps forbidden.
Detection is level-agnostic (every nest differs; troops to T14).

## Where each audit item landed

| Item | State |
|---|---|
| P0 destination-proof contracts + 6 failure replays | PR #207 (contracts/arbiter; routine-completion wiring after #204) |
| P1 OCR second pass (ROI upscale/contrast, empty-result Tesseract fix, bounded fuzzy + geometry) | Merged #205 |
| P2 one scene arbiter, missing scenes, negative anchors, margin → unknown | PR #207 |
| P3 failure dataset + golden regression, Jungle Vision X-Ray labeling | Merged #206 (`app/failure_dataset.py`, `docs/JUNGLE_TEACH_LABELING.md`) |
| P4 template/icon fusion, honest confidences | `app/perception.py` `fuse_evidence`/`annotate_fusion`: OCR/template/icon agreement capped 0.98, single source capped 0.92, unknown confidence = 0, badges are evidence never tap targets. Fast nest-HUD confidence is derived from anchor count / measured template score, not a flat 0.95. Remaining fabricated confidences in `runtime_worker.py`/`character_switcher.py` are tracked, not hidden. |
| P5 seeded screen graph, verified learned edges, Teach consumed | Seeded planning edges in `app/ui_brain.py` (`SEEDED_EDGES`, traversal 0, no coordinates, `verified: false`); `shortest_path` refuses unverified edges, `planned_path` is a hint with `tap_authority: false` until a destination is observed. Teach anchors consumed advisory-only (#206). |
| P6 Relay incident evidence | Plan in `docs/REMOTE_RELAY_FREE_PLAN.md`; no hosted relay provisioned, so no incident channel exists yet. Set `DISCORD_OWNER_USER_ID` before any hosted exposure. |

## Packages (Python stays 3.11 — no 3.15)

- **RapidOCR**: code adapter done (`app/ocr_second_pass.py`, all OCR paths
  including the fast screen inspector route through it; prefers
  `rapidocr` 3.x, falls back to legacy). Installer pin stays
  `rapidocr-onnxruntime==1.4.4` until the lock is regenerated for
  `rapidocr==3.10.1` **and** OCR models are re-tested on real frames.
  That lock bump is the one remaining package step; do not hand-edit pins.
- **ONNX Runtime**: explicit `onnxruntime==1.32.0` pin (was transitive).
- **OpenCV**: single headless build 4.14.0.94; GUI build omitted from the
  runtime lock, constrained for resolving installs. No blind OpenCV 5.
- **Installer**: pinned `requirements-runtime.lock` with `--no-deps`, no
  dev tools (playwright/mypy/ruff/coverage) on user PCs.
- **Tesseract**: safest free path chosen — optional winget install
  (`UB-Mannheim.TesseractOCR`, `MONKEYBOT_SKIP_TESSERACT=1` opts out),
  non-fatal on failure. `pytesseract` is only a wrapper; without the exe,
  Tesseract paths report unavailable and RapidOCR carries OCR. Empty
  RapidOCR results no longer suppress the Tesseract fallback.

## Ollama advisory (optional, private, never tap authority)

`app/local_vlm_advisor.py` talks only to `http://127.0.0.1:11434`.
Allowlist: `qwen3-vl` (recommended `qwen3-vl:4b`, ~3.3 GB, Apache-2.0),
`qwen2.5-vl`, `llama3.2-vision`. Caveat: the 4b model needs roughly its
download size in free VRAM/RAM headroom; on a PC already running many
LDPlayer instances it may be slow or OOM, so it is opt-in and MonkeyBot
runs exactly as before without it. Advice is descriptive hints only
(`advisory_only: true`, `tap_authority: false`); OCR/scene proof decides
every tap. **Never send screenshots to free cloud VLMs** (privacy +
rate limits); the cloud VLM path stays off without a paid key Antonio
chooses to configure.

## YOLO (shadow-only, licensing gate explicit)

Ultralytics YOLO code and weights are **AGPL-3.0**; this repo is GPL-3.0
and commercial licensing is undecided, so YOLO is training/shadow/eval
only: no model shipped in the installer, detection never depends on it,
gate stays popup_close_x confidence ≥ 0.80 (measured recall 0.76 — below
gate, do not lower it). Shipping closed/commercial requires Antonio's
licensing call first (AGPL-compliant distribution, enterprise license,
or permissive retrain). See `docs/HUD_YOLO.md`.
