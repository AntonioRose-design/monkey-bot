"""Nest Fleet Command: per-slot health, controls and exclusive screen-input locks."""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException

from .database import connect
from .automation import CATALOG

router = APIRouter(tags=["fleet-command"])
_locks_guard = threading.RLock()
_instance_locks: dict[str, threading.Lock] = {}


def instance_screen_lock(instance_id: str) -> threading.Lock:
    """Return the process-wide exclusive input lock for exactly one emulator slot."""
    key = str(instance_id)
    with _locks_guard:
        lock = _instance_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _instance_locks[key] = lock
        return lock


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def fleet_status() -> dict[str, Any]:
    from .runtime_worker import direct_runtime_manager
    from .rotation_scheduler import rotation_scheduler

    active_workers = set(direct_runtime_manager.active_instances())
    rotation = rotation_scheduler.status()
    rotation_slots = {
        str(slot.get("instance_id")) for slot in rotation.get("slots", [])
        if slot.get("instance_id") and rotation.get("active")
    }
    current = datetime.now(timezone.utc)
    with connect() as db:
        rows = db.execute(
            """SELECT id,name,status,emulator_state,bot_enabled,last_seen_at,runtime_seen_at,
                      adb_status,adb_message
               FROM android_instances
               WHERE provider IS NULL OR provider NOT LIKE '%(retired)'
               ORDER BY name"""
        ).fetchall()
        fleet = []
        for row in rows:
            instance_id = str(row["id"])
            task = db.execute(
                """SELECT routine_key,status,available_at,last_error
                   FROM automation_tasks WHERE instance_id=?
                     AND status IN ('queued','claimed','running')
                   ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'claimed' THEN 1 ELSE 2 END,
                            created_at LIMIT 1""",
                (instance_id,),
            ).fetchone()
            latest_issue = db.execute(
                """SELECT id,timestamp,level,message FROM execution_logs
                   WHERE instance_id=? AND level IN ('WARN','ERROR')
                   ORDER BY id DESC LIMIT 1""", (instance_id,)
            ).fetchone()
            latest_success = db.execute(
                """SELECT id,timestamp,routine,message FROM execution_logs
                   WHERE instance_id=? AND level='SUCCESS'
                   ORDER BY id DESC LIMIT 1""", (instance_id,)
            ).fetchone()
            network = db.execute(
                "SELECT connected,checked_at,details FROM network_guard_states WHERE instance_id=?",
                (instance_id,),
            ).fetchone()
            network_time = _parse_time(network["checked_at"]) if network else None
            network_fresh = bool(
                network and network["connected"] and network_time
                and 0 <= (current - network_time).total_seconds() <= 90
            )
            worker_running = instance_id in active_workers or instance_id in rotation_slots
            available_at = _parse_time(task["available_at"]) if task else None
            if row["status"] != "online":
                status = "Idle"
            elif worker_running:
                status = "Running"
            elif not row["bot_enabled"]:
                status = "Paused"
            elif task and task["status"] == "queued" and available_at and available_at > current:
                status = "Cooldown"
            else:
                status = "Idle"

            issue_id = int(latest_issue["id"]) if latest_issue else -1
            success_id = int(latest_success["id"]) if latest_success else -1
            if not network_fresh or (latest_issue and issue_id > success_id):
                health = "Attention"
            elif latest_issue and success_id > issue_id:
                health = "Recovered"
            else:
                health = "Normal"
            task_label = (
                CATALOG.get(task["routine_key"], (task["routine_key"],))[0]
                if task else "—"
            )
            if task and task["status"] in {"claimed", "running"}:
                task_label += f" • {task['status'].title()}"
            last_action = (
                f"{latest_success['routine']} • {latest_success['timestamp']}"
                if latest_success else "No successful action recorded"
            )
            fleet.append({
                "instance_id": instance_id,
                "name": row["name"],
                "emulator_status": row["status"],
                "emulator_state": row["emulator_state"],
                "bot_enabled": bool(row["bot_enabled"]),
                "status": status,
                "current_task": task_label,
                "task_status": task["status"] if task else None,
                "health": health,
                "health_reason": (
                    "Network Guard is disconnected or stale." if not network_fresh else
                    str(latest_issue["message"])[:220] if latest_issue and issue_id > success_id else
                    "A later successful action followed the last warning/error." if health == "Recovered" else
                    "No current warning or error is recorded."
                ),
                "last_successful_action": last_action,
                "last_success_at": latest_success["timestamp"] if latest_success else None,
                "last_seen_at": row["last_seen_at"],
                "runtime_seen_at": row["runtime_seen_at"],
                "adb_status": row["adb_status"],
                "adb_message": row["adb_message"],
                "network_healthy": network_fresh,
            })
    counts = {
        "running": sum(item["status"] == "Running" for item in fleet),
        "paused": sum(item["status"] == "Paused" for item in fleet),
        "idle": sum(item["status"] == "Idle" for item in fleet),
        "cooldown": sum(item["status"] == "Cooldown" for item in fleet),
        "attention": sum(item["health"] == "Attention" for item in fleet),
        "recovered": sum(item["health"] == "Recovered" for item in fleet),
    }
    return {"instances": fleet, "counts": counts, "global_paused": not any(item["bot_enabled"] for item in fleet)}


@router.get("/api/fleet/status")
def api_fleet_status():
    return fleet_status()


@router.post("/api/fleet/{instance_id}/pause")
def pause_fleet_instance(instance_id: str):
    from .main import stop_instance_bot
    try:
        result = stop_instance_bot(instance_id)
    except HTTPException:
        raise
    return {"instance_id": instance_id, "status": "Paused", "result": result}


@router.post("/api/fleet/{instance_id}/resume")
def resume_fleet_instance(instance_id: str):
    from .main import start_instance_bot
    try:
        result = start_instance_bot(instance_id)
    except HTTPException:
        raise
    return {"instance_id": instance_id, "status": result.get("status", "Running"), "result": result}


@router.post("/api/fleet/emergency-pause")
def emergency_pause_fleet():
    from .main import stop_instance_bot
    with connect() as db:
        rows = db.execute(
            """SELECT id FROM android_instances
               WHERE provider IS NULL OR provider NOT LIKE '%(retired)'"""
        ).fetchall()
    paused: list[str] = []
    failures: list[dict[str, str]] = []
    for row in rows:
        instance_id = str(row["id"])
        try:
            stop_instance_bot(instance_id)
            paused.append(instance_id)
        except HTTPException as exc:
            # A timed-out slot is left isolated; continue pausing all other nests.
            failures.append({"instance_id": instance_id, "reason": str(exc.detail)[:240]})
        except Exception as exc:
            failures.append({"instance_id": instance_id, "reason": str(exc)[:240]})
    return {"status": "Emergency Pause requested", "paused_instance_ids": paused, "failures": failures}
