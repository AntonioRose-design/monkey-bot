"""Measured Dev Verified badge: states, progress, transition history.

The badge used to be a declared catalog flag (Scan Characters and Daily
Login).  It is now earned by measurement from structured telemetry:
>=98% success over >=50 completed runs in a rolling 7-day window.

States
------
verified     Measured thresholds met right now.
provisional  Legacy declared badge, not yet enough measured data to
             confirm or refute it.  Scan Characters / Daily Login keep
             a (visually distinct) badge instead of losing it overnight;
             once >=50 runs exist, measurement decides.
revoked      Was verified (measured, or declared with enough data to
             judge) and dropped below thresholds.  Auto-revoked with a
             recorded reason; re-earns automatically when thresholds
             are met again.
unverified   No badge, not enough data or rate too low.

State is derived from telemetry on every read; transitions are persisted
to ``dev_verified_badge_history`` so revocations/grants are auditable and
"was verified" survives window aging.  History writes are best-effort in
callers that must not fail (profile rendering); the plain functions raise.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from .database import connect

log = logging.getLogger("monkey_bot.dev_verified")

DEV_VERIFIED_MIN_SUCCESS_RATE = 0.98
DEV_VERIFIED_MIN_RUNS_7D = 50
DEV_VERIFIED_WINDOW_DAYS = 7

# Routines carrying the legacy declared badge.  They render as
# provisional until measurement confirms (verified) or refutes (revoked).
DECLARED_DEV_VERIFIED = frozenset({"scan_characters", "daily_login_rewards"})

BADGE_STATES = ("verified", "provisional", "revoked", "unverified")

_BADGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS dev_verified_badge_history (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 routine_key TEXT NOT NULL,
 from_state TEXT,
 to_state TEXT NOT NULL,
 reason TEXT NOT NULL,
 success_rate_7d REAL,
 runs_7d INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS dev_verified_badge_history_routine
 ON dev_verified_badge_history(routine_key, id DESC);
"""


def ensure_badge_schema(db) -> None:
    db.executescript(_BADGE_SCHEMA)


def _now(now: datetime | None = None) -> datetime:
    current = now or datetime.now(timezone.utc)
    return current if current.tzinfo else current.replace(tzinfo=timezone.utc)


def compute_badge(
    routine_key: str,
    *,
    runs_7d: int = 0,
    success_rate_7d: float | None = None,
    declared: bool | None = None,
    previous_state: str | None = None,
) -> dict:
    """Pure badge derivation for one routine.  No I/O."""
    if declared is None:
        declared = routine_key in DECLARED_DEV_VERIFIED
    runs = max(0, int(runs_7d or 0))
    rate = success_rate_7d
    enough_data = runs >= DEV_VERIFIED_MIN_RUNS_7D
    eligible = bool(
        enough_data and rate is not None
        and rate >= DEV_VERIFIED_MIN_SUCCESS_RATE
    )
    runs_needed = max(0, DEV_VERIFIED_MIN_RUNS_7D - runs)

    if eligible:
        state = "verified"
        reason = (
            f"measured {rate:.1%} success over {runs} runs in "
            f"{DEV_VERIFIED_WINDOW_DAYS}d "
            f"(threshold {DEV_VERIFIED_MIN_SUCCESS_RATE:.0%} / "
            f"{DEV_VERIFIED_MIN_RUNS_7D} runs)"
        )
    elif previous_state == "verified":
        state = "revoked"
        if not enough_data:
            reason = (
                f"auto-revoked: only {runs}/{DEV_VERIFIED_MIN_RUNS_7D} runs "
                f"in {DEV_VERIFIED_WINDOW_DAYS}d window"
            )
        else:
            reason = (
                f"auto-revoked: {rate:.1%} success over {runs} runs in "
                f"{DEV_VERIFIED_WINDOW_DAYS}d, below "
                f"{DEV_VERIFIED_MIN_SUCCESS_RATE:.0%} threshold"
            )
    elif declared and enough_data:
        # Enough evidence to judge the declared badge, and it fails.
        state = "revoked"
        reason = (
            f"declared badge revoked by measurement: {rate:.1%} success "
            f"over {runs} runs in {DEV_VERIFIED_WINDOW_DAYS}d, below "
            f"{DEV_VERIFIED_MIN_SUCCESS_RATE:.0%} threshold"
        )
    elif declared:
        state = "provisional"
        reason = (
            f"declared by dev, awaiting measurement: {runs}/"
            f"{DEV_VERIFIED_MIN_RUNS_7D} runs in {DEV_VERIFIED_WINDOW_DAYS}d"
            + (f", currently {rate:.1%}" if rate is not None else "")
        )
    elif previous_state == "revoked":
        state = "revoked"
        reason = (
            f"badge revoked; re-earn at {DEV_VERIFIED_MIN_SUCCESS_RATE:.0%} "
            f"over {DEV_VERIFIED_MIN_RUNS_7D} runs in "
            f"{DEV_VERIFIED_WINDOW_DAYS}d (currently {runs} runs"
            + (f", {rate:.1%}" if rate is not None else "") + ")"
        )
    else:
        state = "unverified"
        if runs_needed:
            reason = (
                f"needs {runs_needed} more runs in {DEV_VERIFIED_WINDOW_DAYS}d "
                f"({runs}/{DEV_VERIFIED_MIN_RUNS_7D})"
                + (f", currently {rate:.1%}" if rate is not None else "")
            )
        else:
            reason = (
                f"{rate:.1%} success over {runs} runs in "
                f"{DEV_VERIFIED_WINDOW_DAYS}d, below "
                f"{DEV_VERIFIED_MIN_SUCCESS_RATE:.0%} threshold"
            )

    return {
        "routine_key": routine_key,
        # Beard spec: ONE universal badge per routine, earned across
        # all profiles/instances/characters -- never per-profile.  Stats
        # are aggregated by routine_key only (telemetry.routine_stats
        # with no instance/account filter) and the same badge renders
        # in every profile matrix.
        "scope": "universal_per_routine",
        "earned_across_profiles": True,
        "state": state,
        "declared": bool(declared),
        "eligible": eligible,
        "reason": reason,
        "success_rate_7d": rate,
        "runs_7d": runs,
        "window_days": DEV_VERIFIED_WINDOW_DAYS,
        "thresholds": {
            "min_success_rate_7d": DEV_VERIFIED_MIN_SUCCESS_RATE,
            "min_runs_7d": DEV_VERIFIED_MIN_RUNS_7D,
        },
        "progress": {
            "runs_7d": runs,
            "runs_required": DEV_VERIFIED_MIN_RUNS_7D,
            "runs_needed": runs_needed,
            "success_rate_7d": rate,
            "success_rate_required": DEV_VERIFIED_MIN_SUCCESS_RATE,
            # Fraction of the run-count requirement met (0..1); rate is
            # reported separately because it can move either direction.
            "runs_fraction": min(1.0, runs / DEV_VERIFIED_MIN_RUNS_7D),
            "near_badge": bool(
                state in ("unverified", "provisional", "revoked")
                and runs >= DEV_VERIFIED_MIN_RUNS_7D // 2
            ),
        },
    }


def _latest_states(db, routine_keys: list[str]) -> dict[str, str]:
    if not routine_keys:
        return {}
    placeholders = ",".join("?" for _ in routine_keys)
    rows = db.execute(
        "SELECT routine_key, to_state FROM dev_verified_badge_history "
        f"WHERE routine_key IN ({placeholders}) ORDER BY id DESC",
        routine_keys,
    ).fetchall()
    latest: dict[str, str] = {}
    for row in rows:
        latest.setdefault(str(row["routine_key"]), str(row["to_state"]))
    return latest


def sync_badges(
    stats_by_key: dict[str, dict],
    routine_keys: list[str],
    *,
    declared_keys: set[str] | frozenset[str] | None = None,
    now: datetime | None = None,
) -> dict[str, dict]:
    """Compute badges for ``routine_keys``, persisting state transitions.

    ``stats_by_key`` maps routine_key -> telemetry stats dict (may omit
    routines with no runs; they compute as 0 runs).
    """
    declared = DECLARED_DEV_VERIFIED if declared_keys is None else declared_keys
    current = _now(now)
    badges: dict[str, dict] = {}
    with connect() as db:
        ensure_badge_schema(db)
        previous = _latest_states(db, routine_keys)
        for key in routine_keys:
            stats = stats_by_key.get(key) or {}
            badge = compute_badge(
                key,
                runs_7d=int(stats.get("runs_7d") or 0),
                success_rate_7d=stats.get("success_rate_7d"),
                declared=key in declared,
                previous_state=previous.get(key),
            )
            # previous_state stays internal: exposing sync-history
            # metadata made the universal badge payload differ
            # between sequential per-profile calls.
            badges[key] = badge
            if previous.get(key) != badge["state"]:
                db.execute(
                    "INSERT INTO dev_verified_badge_history"
                    "(routine_key,from_state,to_state,reason,"
                    "success_rate_7d,runs_7d,created_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (key, previous.get(key), badge["state"], badge["reason"],
                     badge["success_rate_7d"], badge["runs_7d"],
                     current.isoformat()),
                )
        db.commit()
    return badges


def safe_sync_badges(
    stats_by_key: dict[str, dict],
    routine_keys: list[str],
    **kwargs: Any,
) -> dict[str, dict]:
    """Badge sync that never breaks its caller (profile/UI rendering)."""
    try:
        return sync_badges(stats_by_key, routine_keys, **kwargs)
    except Exception:  # noqa: BLE001 - badge must not break the catalog
        log.exception("dev verified badge sync failed; deriving without history")
        declared = kwargs.get("declared_keys") or DECLARED_DEV_VERIFIED
        return {
            key: compute_badge(
                key,
                runs_7d=int((stats_by_key.get(key) or {}).get("runs_7d") or 0),
                success_rate_7d=(stats_by_key.get(key) or {}).get(
                    "success_rate_7d"),
                declared=key in declared,
            )
            for key in routine_keys
        }


def badge_history(routine_key: str, *, limit: int = 20) -> list[dict]:
    bounded = max(1, min(int(limit), 200))
    with connect() as db:
        ensure_badge_schema(db)
        rows = db.execute(
            "SELECT * FROM dev_verified_badge_history WHERE routine_key=? "
            "ORDER BY id DESC LIMIT ?",
            (routine_key, bounded),
        ).fetchall()
    return [dict(row) for row in rows]
