# Dev Verified badge — measured, not declared

The Dev Verified badge tells users a routine is proven to finish reliably
unattended. It is earned by measurement from structured telemetry
(`routine_runs`), not by declaration.

## Criteria

A routine is **Dev Verified** when, over a rolling 7-day window:

- at least **50 completed runs**, and
- at least **98% success rate**.

Both must hold right now. There is no manual grant.

## States

| State | Meaning | Badge |
|---|---|---|
| `verified` | Measured thresholds met. Shows success rate and run count, e.g. `✓ DEV VERIFIED · 99.2% / 64 runs (7d)`. | Solid green |
| `provisional` | Legacy declared badge (Scan Characters, Daily Login) not yet confirmed or refuted by enough data (<50 runs in 7d). Kept so proven routines don't lose their badge overnight, but visually distinct and labeled provisional. | Dashed amber |
| `revoked` | Was verified — or declared with enough data to judge — and dropped below thresholds. Auto-revoked with a recorded reason. Re-earns automatically when thresholds are met again. | Red |
| `unverified` | No badge. Near-badge routines (≥25 runs in 7d) show progress: runs toward 50 and current rate vs the 98% requirement. | Progress pill only |

## Auto-revoke

Eligibility is recomputed on every read from the rolling window. The moment
a verified routine falls below 98% (or its run count ages below 50), the
badge becomes `revoked` — no operator action, no grace period. Every state
transition is persisted in `dev_verified_badge_history` with timestamp,
reason, success rate, and run count, so grants and revocations are auditable.

## How to read it

- A verified badge is a measured claim about the last 7 days, not a promise.
  Check the rate/run count in the badge and its tooltip for the evidence.
- Provisional means "the dev trusts this routine; measurement hasn't caught
  up yet." Treat it as weaker than verified.
- Revoked means measurement contradicted the badge. The tooltip says why.

## API

- Routine catalog/profile responses include `dev_verified` per routine:
  `state`, `declared`, `eligible`, `reason`, `success_rate_7d`, `runs_7d`,
  `window_days`, `thresholds`, and `progress` (`runs_needed`,
  `runs_fraction`, `near_badge`). `verified_by_dev` remains as the legacy
  declared flag for compatibility.
- `GET /api/telemetry/routines` includes the same `dev_verified` object plus
  `dev_verified_eligible` / `dev_verified_reason` / `dev_verified_thresholds`.

Thresholds live in `app/dev_verified.py`
(`DEV_VERIFIED_MIN_SUCCESS_RATE`, `DEV_VERIFIED_MIN_RUNS_7D`).
