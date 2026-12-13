"""Adaptive Event Intelligence: observed objective states and reset-aware priority."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .database import connect
from .event_center_suite import EVENT_MODULES_BY_TAB, EVENT_OPTION_KEYS

router = APIRouter(tags=["event-intelligence"])
EVENT_RESET_PRIORITY_SECONDS = 4 * 60 * 60


def parse_reset_countdown(screen_text: str) -> int | None:
    """Parse explicit reset/end countdown text. Missing timers remain unknown."""
    text = str(screen_text or "")
    patterns = (
        r"\b(?:reset|ends?|ending|refresh(?:es)?)\s*(?:in|after|:)?\s*(?P<days>\d{1,3})\s*d(?:ays?)?\s*(?P<hours>\d{1,2})\s*h(?:ours?)?\s*(?P<minutes>\d{1,2})\s*m?",
        r"\b(?:reset|ends?|ending|refresh(?:es)?)\s*(?:in|after|:)?\s*(?P<hours>\d{1,3})\s*h(?:ours?)?\s*(?P<minutes>\d{1,2})\s*m?",
        r"\b(?:reset|ends?|ending|refresh(?:es)?)\s*(?:in|after|:)?\s*(?P<minutes>\d{1,4})\s*m(?:in(?:ute)?s?)?\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            values = match.groupdict()
            seconds = int(values.get("days") or 0) * 86400
            seconds += int(values.get("hours") or 0) * 3600
            seconds += int(values.get("minutes") or 0) * 60
            if 0 < seconds <= 366 * 86400:
                return seconds
    clock = re.search(r"\b(?:reset|ends?|ending)\s*(?:in|after|:)?\s*(\d{1,3}):(\d{2})(?::(\d{2}))?\b", text, re.I)
    if clock:
        first, second, third = clock.groups()
        seconds = int(first) * (3600 if third is None else 60) + int(second) * (60 if third is None else 1)
        if third is not None:
            seconds += int(third)
        return seconds if 0 < seconds <= 366 * 86400 else None
    return None


def classify_objective_status(
    screen_text: str,
    detail: dict[str, Any] | None = None,
    resource_blocked: bool = False,
    enabled: bool = True,
) -> tuple[str, str]:
    """Classify only evidence present on the current event screen/result."""
    detail = detail if isinstance(detail, dict) else {}
    combined = " ".join((
        str(screen_text or ""),
        str(detail.get("status") or ""),
        str(detail.get("reason") or ""),
    )).casefold()
    if not enabled:
        return "Disabled in Matrix", "This event's individual Matrix toggle is off."
    raw_status = str(detail.get("status") or "").casefold().replace("-", "_").replace(" ", "_")
    if raw_status in {"locked", "unlocked_required", "not_available"} or re.search(r"\b(?:locked|unlock|not available|coming soon)\b", combined):
        return "Locked", "The event objective is visibly locked or unavailable."
    if resource_blocked or re.search(r"resource guardian|reserve floor|insufficient (?:food|leaf|water|fungus|resource)", combined):
        return "Blocked by Resource Guardian", str(detail.get("reason") or "Resource Guardian reserve/cost preflight blocked this objective.")
    if raw_status in {"completed", "complete", "done", "success", "claimed"} or re.search(r"\b(?:completed|complete|all rewards claimed|claimed all|finished)\b", combined):
        return "Completed", str(detail.get("reason") or "The event screen/result explicitly indicates completion.")
    if raw_status in {"in_progress", "available", "ready", "scanned", "partial"} or re.search(r"\b(?:available|claim|attempts? left|free\s*\d+\s*/|in progress|progress)\b", combined):
        return "In Progress", str(detail.get("reason") or "An active, incomplete objective was observed.")
    return "Available / Incomplete", str(detail.get("reason") or "Event card was visible; completion could not be confirmed.")


def observe_event(
    instance_id: str,
    event_name: str,
    tab_name: str,
    screen_text: str,
    detail: dict[str, Any] | None = None,
    enabled: bool = True,
    observed_at: datetime | None = None,
) -> dict[str, Any]:
    observed_at = (observed_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    detail = detail if isinstance(detail, dict) else {}
    reset_seconds = parse_reset_countdown(screen_text)
    detail_reason = str(detail.get("reason") or "").casefold()
    detail_status = str(detail.get("status") or "").casefold()
    resource_blocked = (
        detail_status == "resource_blocked"
        or "resource guardian" in detail_reason
        or "reserve floor" in detail_reason
        or "insufficient resource" in detail_reason
    )
    status, reason = classify_objective_status(screen_text, detail, resource_blocked, enabled)
    reset_at = (observed_at + timedelta(seconds=reset_seconds)).isoformat() if reset_seconds is not None else None
    progress = detail.get("progress")
    if progress is None:
        progress = detail.get("completed_count")
    if progress is not None:
        progress = str(progress)[:80]
    with connect() as db:
        db.execute(
            """INSERT INTO event_intelligence_state
               (instance_id,event_name,tab_name,status,reason,reset_at,remaining_seconds,
                progress,enabled,observed_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(instance_id,event_name) DO UPDATE SET
                 tab_name=excluded.tab_name,status=excluded.status,reason=excluded.reason,
                 reset_at=COALESCE(excluded.reset_at,event_intelligence_state.reset_at),
                 remaining_seconds=COALESCE(excluded.remaining_seconds,event_intelligence_state.remaining_seconds),
                 progress=COALESCE(excluded.progress,event_intelligence_state.progress),
                 enabled=excluded.enabled,observed_at=excluded.observed_at""",
            (instance_id, event_name, tab_name, status, reason, reset_at, reset_seconds,
             progress, int(bool(enabled)), observed_at.isoformat()),
        )
    return {
        "event_name": event_name, "tab_name": tab_name, "status": status,
        "reason": reason, "reset_at": reset_at, "remaining_seconds": reset_seconds,
        "progress": progress, "enabled": bool(enabled), "observed_at": observed_at.isoformat(),
    }


def get_event_intelligence(instance_id: str) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    expected = [
        {"event_name": name, "tab_name": tab, "status": "Awaiting live scan",
         "reason": "No objective screen has been captured for this event yet.",
         "reset_at": None, "remaining_seconds": None, "progress": None, "enabled": True}
        for tab, names in EVENT_MODULES_BY_TAB.items() for name in names
    ]
    with connect() as db:
        rows = db.execute(
            """SELECT event_name,tab_name,status,reason,reset_at,remaining_seconds,
                      progress,enabled,observed_at
               FROM event_intelligence_state WHERE instance_id=? ORDER BY tab_name,event_name""",
            (instance_id,),
        ).fetchall()
    saved = {row["event_name"]: dict(row) for row in rows}
    events = []
    for item in expected:
        record = saved.get(item["event_name"], item)
        reset_at = record.get("reset_at")
        if reset_at:
            try:
                parsed = datetime.fromisoformat(str(reset_at).replace("Z", "+00:00"))
                remaining = max(0, int((parsed.astimezone(timezone.utc) - now).total_seconds()))
            except (TypeError, ValueError):
                remaining = None
        else:
            remaining = record.get("remaining_seconds")
        events.append({**record, "remaining_seconds": remaining})
    return {
        "instance_id": instance_id,
        "events": events,
        "summary": {
            "completed": sum(item["status"] == "Completed" for item in events),
            "in_progress": sum(item["status"] in {"In Progress", "Available / Incomplete"} for item in events),
            "locked": sum(item["status"] == "Locked" for item in events),
            "resource_blocked": sum(item["status"] == "Blocked by Resource Guardian" for item in events),
        },
    }


class EventObservationInput(BaseModel):
    instance_id: str = Field(min_length=1, max_length=120)
    event_name: str = Field(min_length=1, max_length=100)
    tab_name: str = Field(min_length=1, max_length=40)
    screen_text: str = Field(default="", max_length=12000)
    detail: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


@router.get("/api/event-intelligence")
def api_event_intelligence(instance_id: str):
    with connect() as db:
        exists = db.execute("SELECT id FROM android_instances WHERE id=?", (instance_id,)).fetchone()
    if not exists:
        raise HTTPException(404, "Android emulator instance not found.")
    return get_event_intelligence(instance_id)


@router.post("/api/event-intelligence/observe")
def api_observe_event(payload: EventObservationInput):
    valid_names = {name for names in EVENT_MODULES_BY_TAB.values() for name in names}
    if payload.event_name not in valid_names or payload.tab_name not in EVENT_MODULES_BY_TAB:
        raise HTTPException(422, "Unknown Event Center tab or objective.")
    return observe_event(
        payload.instance_id, payload.event_name, payload.tab_name,
        payload.screen_text, payload.detail, payload.enabled,
    )


def event_reset_boost_for_instance(db, instance_id: str, now: datetime | None = None) -> bool:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    try:
        rows = db.execute(
            """SELECT status,reset_at,enabled FROM event_intelligence_state
               WHERE instance_id=?""", (instance_id,)
        ).fetchall()
    except Exception:
        return False
    for row in rows:
        if not row["enabled"] or row["status"] not in {"In Progress", "Available / Incomplete"}:
            continue
        raw = row["reset_at"]
        if not raw:
            continue
        try:
            reset_at = datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone(timezone.utc)
        except (TypeError, ValueError):
            continue
        if 0 < (reset_at - now).total_seconds() < EVENT_RESET_PRIORITY_SECONDS:
            return True
    return False
