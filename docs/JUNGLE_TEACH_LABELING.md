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

## Failure labeling is AUTOMATIC (P3, Antonio 2026-12-24)

No manual Label Failure step. Every routine failure that reaches
`DirectADBExecutor.execute()` (exception or `success=False`, all entry
paths: main loop, Run-Now, unwrapped flows) is labeled by the executor
itself into the failure dataset:

- scene (last captured frame; `unknown_no_frame` when failure preceded
  any capture — the label is still written),
- expected (routine goal + success evidence) vs observed (scene + OCR
  labels + error-reported observation),
- named `failure_code` + `failure_class`, error text, instance/task ids,
- OCR evidence (bounded text + labeled regions with confidence and
  normalized positions, secret-scrubbed),
- the failure frame PNG (downscaled to 960px wide) when one was captured.

Auto records are `source: "automatic"`, `label_kind: "auto_failure"`,
always `verified: false` / `golden_regression: false` / no correct
control claimed / never tap authority. Deduped by sha256; newest 300 auto
frames kept (manifest records stay; manual/golden frames never pruned).
Labeling is best-effort: it never masks or replaces the routine failure.
Opt out only via `MONKEY_BOT_AUTO_FAILURE_LABELING=0`; dataset root via
`MONKEY_BOT_FAILURE_DATASET_DIR` (default beside the database).

- UI: `/static/failure-labeling.html`, linked as AUTO-LABELED FAILURES
  from the Jungle Vision X-Ray panel. It lists auto labels on load; the
  manual form is collapsed and optional (correction / golden verification
  only).
- API: `GET /api/ui-brain/failure-labels` (labels + auto/manual/golden
  counts), `GET /api/ui-brain/failure-labels/export` (secret-scrubbed
  evidence zip), `POST /api/ui-brain/failure-labels` (optional manual
  correction; `instance_id` captures the live frame).
- Storage: `failure_dataset/manifest.jsonl` + `screenshots/`. Verified
  manual labels are the golden-regression cases
  (`FailureDataset.golden_cases()`): a labeled failure must never report
  SUCCESS again. Spend-like controls can only be labeled `do_not_tap`.

## Queue / BOT state honesty (2026-12-24 live stall)

"Rotation started for 6 characters, Daily Quest queued, BOT OFF" was
three state machines disagreeing. The contract now:

- Rotation thread alive != running. `GET /api/rotation/status` carries
  `running`, `queued_count` and `admission {admitted, failure_code,
  message}`. Host budget 0 is `host_budget_zero` (telemetry loss:
  `host_telemetry_unavailable`): slots stay queued with that named code,
  BOT stays OFF until a slot is admitted, admission is re-checked every
  loop and starts automatically when RAM frees (minimum-one admission
  already covers >= 1 guest of free RAM). Transitions are logged.
- Start Bot (roster) returns `execution_started: false`,
  `status: "queued_waiting_host"`, `failure_code` and a NOT-running
  message when queued behind admission; legacy start returns
  `direct_runtime_unavailable` when no direct runtime started. Run-Now
  likewise names `direct_runtime_unavailable` / `queued_waiting_dispatch`.
- Fleet status: rotation-queued slots are `Queued` with
  `bot_state: "BOT QUEUED"`, `waiting_code` and `waiting_reason`; a live
  rotation waiting on admission is not `global_paused`. Routine status
  names `bot_off` for queued work that cannot run.
- Explicit Matrix run-now tasks are dispatch candidates for their slot
  regardless of which character is active, so a queued manual routine
  runs (tier-0 priority, BOT OFF exempt) or fails with a named code
  instead of stranding behind the active-character nest filter.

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

## Alliance Tech donation proof (2026-12-24 13:14 live failure)

Daily Quest Go for "Donate for alliance tech" opened the Alliance hub
and counted the task visited; Alliance Tech was never opened and
nothing donated. Both donate paths (Daily Quest executor and the
alliance_support flyer) now fail closed: Alliance hub proof -> exact
Alliance Tech tile -> Alliance Tech destination proof (title plus
Recommended/Donate/contribution evidence; the hub tile alone never
counts) -> exact safe Donate tap (resource contribution only;
diamond/gem/cash markers on or beside the control reject) -> per-tap
outcome evidence (donated / contribution / counter increase / limit).
Already-done is a verified no-op. Named codes:
`alliance_tech_destination_unverified`, `alliance_tech_entry_not_found`,
`alliance_tech_donate_not_found`, `alliance_tech_donation_unverified`,
`alliance_tech_diamond_blocked`, `alliance_tech_insufficient_resources`.
Every failure auto-labels through the execute() funnel. Level-agnostic.

## Routine speed (2026-12-24: "almost instant", measured)

No safety weakening: destination proof, spend guards and fail-closed
named codes are unchanged. What changed:

- Fast-first post-tap settle: fast OCR polls first; settled requires
  the same proof (expected destination matched by OCR scene evidence,
  or same-scene fingerprint change) with no popup/spend markers.
  Ambiguous frames escalate to full-capture polls for the remaining
  deadline. `post_tap_wait {path, polls, elapsed_ms}` is recorded.
- Template scoring skipped for high-confidence non-canonical OCR
  regions (never tap targets); canonical/low-confidence regions still
  scored. Brain + V4 classify run concurrently on full captures.
- Verified-anchor cache per slot/session: a previously verified tap
  re-corroborated by current-frame OCR within +-2% skips template tier
  routing; mismatch invalidates; cached coords are never tapped
  without current-frame corroboration.
- Wait poll intervals 120/400ms -> 40/180ms (capture-bound).
- Measurement: every inspection carries `timing_ms {capture_total,
  path, inspect_total, template_scoring, template_regions_scored/
  skipped, ocr_cache_hit}`; `run_finished` telemetry carries
  capture_count/total/avg/fast/full. Before/after on Antonio's PC is
  read from those fields, not estimated.
