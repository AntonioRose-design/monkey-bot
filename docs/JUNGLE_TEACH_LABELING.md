# Jungle Vision / Teach Mode consumption + failure labeling

Audit items P3/P5. Not live-proven: proven by unit/endpoint tests only until
Antonio runs it on his PC.

## Teach anchors are now consumed (advisory only)

- In-process API for routines: `brain.teach_anchors(label, screen_dhash=...,
  ocr_labels=[...])` (`app/ui_brain.py` → `app/teach_consumer.py`).
- HTTP: `GET /api/ui-brain/teach/anchors?label=Claim&screen_dhash=<16hex>&ocr_labels=Claim,Mail`.
- Every candidate carries `advisory_only: true`, `tap_authority: false`,
  `requires_live_corroboration: true`,
  `requires_transition_verification: true`. A routine must corroborate the
  control on the current frame (OCR/template at the anchor) before tapping
  and verify the scene moved afterwards
  (`app.teach_consumer.verify_transition`); same-scene claims need outcome
  evidence. Spend-like labels are filtered in the consumer even if a stale
  graph contains them; existing spend guards stay authoritative.
- Wired into the navigation path: `runtime_worker._teach_advisory_query`
  feeds `agent_loop.run_ooda` (reorders OCR-corroborated candidates only)
  and navigation misses in `runtime_worker.navigate_to_screen` /
  `gameplay_suite` surface the advisory hint in the failure message.
  Zero blind taps: a hint alone never taps.

## Failure labeling (P3)

- UI: `/static/failure-labeling.html`, linked as LABEL FAILURE from the
  Jungle Vision X-Ray panel in `index.html`.
- API: `POST /api/ui-brain/failure-labels` (optional `instance_id` captures
  the live frame), `GET /api/ui-brain/failure-labels`,
  `GET /api/ui-brain/failure-labels/export` (secret-scrubbed evidence zip).
- Storage: `data/failure_dataset/manifest.jsonl` + `screenshots/`, deduped
  by sha256. Verified labels are the golden-regression cases
  (`FailureDataset.golden_cases()`): a labeled failure must never report
  SUCCESS again. Spend-like controls can only be labeled `do_not_tap`.

## X-Ray polling while routines run

`GET /api/ui-brain/xray-polling-policy?routine_running=true` returns
`{paused: true, interval_ms: 5000}` (idle: 1500 ms; Teach Mode stays live).
Frontend wiring: `index.html` `refreshVisionXray()` polls this policy
(cached 5 s, local mirror as fail-open fallback), spaces X-Ray polls to
the policy interval while a routine runs, and shows PAUSED · ROUTINE
RUNNING in the panel. Policy logic is in
`app/failure_dataset.xray_polling_policy`.

## YOLO

Shadow only, AGPL, no model shipping — see `docs/REMOTE_RELAY_FREE_PLAN.md`
and `docs/HUD_YOLO.md`.
