"""Nest Fleet Command: per-slot health, controls and exclusive screen-input locks."""
from __future__ import annotations

import os
import threading
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException

from .database import connect
from .fleet_canonical import canonical_fleet, is_named_ldplayer9
from .protected_slots import bots_on_label, display_name, is_protected_instance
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


def recover_slot_after_navigation_failure(instance_id: str, error: str) -> dict[str, Any]:
    """Recover only the failing slot; never stop or mutate another emulator worker."""
    message = str(error or "")[:800]
    lowered = message.casefold()
    navigation_signal = any(term in lowered for term in (
        "screen", "navigation", "traceback", "vision intelligence", "interrupted",
        "adb", "capture", "unexpected", "transition",
    ))
    if not navigation_signal:
        return {"attempted": False, "recovered": False, "reason": "not a navigation failure"}

    result: dict[str, Any] = {"attempted": True, "recovered": False, "method": "traceback_to_nest"}
    slot = None
    with instance_screen_lock(instance_id):
        try:
            from .ui_brain import traceback_to_nest
            traceback = traceback_to_nest(instance_id, max_hops=5)
            result["traceback"] = traceback
            result["recovered"] = bool(traceback.get("recovered"))
        except Exception as recovery_error:
            result["traceback_error"] = str(recovery_error)[:240]

        # Relaunch is deliberately limited to errors that indicate the app or ADB
        # session is gone; ordinary blocked navigation never blindly restarts it.
        relaunch_signal = any(term in lowered for term in (
            "app not running", "application stopped", "process not found",
            "app crashed", "failed to connect", "device offline", "device not found",
        ))
        if not result["recovered"] and relaunch_signal and os.name == "nt":
            try:
                with connect() as db:
                    slot = db.execute(
                        """SELECT emulator_engine,console_path,emulator_index,discovery_key,
                                  adb_status,adb_port,endpoint
                           FROM android_instances WHERE id=?""", (instance_id,)
                    ).fetchone()
                if slot and slot["emulator_engine"] == "LDPlayer" and slot["console_path"] and slot["emulator_index"] is not None:
                    from .emulator_scanner import launch_ant_legion_for_emulator
                    launched = launch_ant_legion_for_emulator(
                        "LDPlayer", slot["console_path"], int(slot["emulator_index"]),
                        str(slot["discovery_key"] or ""), slot["adb_status"],
                        slot["adb_port"], slot["endpoint"],
                    )
                    result["relaunch"] = launched
                    result["method"] = "traceback_then_app_relaunch"
                    result["recovered"] = bool(launched)
            except Exception as launch_error:
                result["relaunch_error"] = str(launch_error)[:240]

    detail = (
        f"Traceback/relaunch recovery {'succeeded' if result['recovered'] else 'did not verify'} "
        f"for this slot after: {message[:240]}"
    )
    try:
        with connect() as db:
            db.execute(
                """INSERT INTO watchdog_events(instance_id,event_type,detail,occurred_at,recovered)
                   VALUES(?,?,?,?,?)""",
                (instance_id, "fleet_navigation_recovery", detail,
                 datetime.now(timezone.utc).isoformat(), int(bool(result["recovered"]))),
            )
        from .execution_logs import record_execution_log
        record_execution_log(
            instance_id, "Nest Fleet Recovery",
            "SUCCESS" if result["recovered"] else "WARN", detail,
        )
        from .self_healing_repair import record_self_heal_event
        record_self_heal_event(
            source="watchdog", serial=str(slot["endpoint"] or "") if slot is not None else "",
            action="fleet_navigation_recovery",
            success=bool(result["recovered"]), message=detail,
            instance_id=instance_id,
        )
    except Exception:
        pass
    try:
        from .vision_intelligence_v3 import vision_v3
        vision_v3.disarm_watchdog(instance_id)
    except Exception:
        pass
    result["reason"] = detail
    return result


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
    rotation_by_instance = {
        str(slot.get("instance_id")): slot
        for slot in rotation.get("slots", [])
        if slot.get("instance_id") and rotation.get("active")
    }
    rotation_slots = {
        key for key, slot in rotation_by_instance.items()
        if slot.get("state") == "running"
    }
    current = datetime.now(timezone.utc)
    try:
        from .vision_intelligence_v3 import vision_v3
    except Exception:
        vision_v3 = None
    with connect() as db:
        rows = db.execute(
            """SELECT id,name,provider,emulator_engine,adb_port,endpoint,status,emulator_state,bot_enabled,
                      last_seen_at,runtime_seen_at,adb_status,adb_message,
                      discovery_key,emulator_index,console_path,explicitly_linked,updated_at
               FROM android_instances
               ORDER BY name"""
        ).fetchall()
        try:
            linked_ids = {str(r[0]) for r in db.execute(
                "SELECT instance_id FROM assignments WHERE released_at IS NULL")}
        except Exception:
            linked_ids = set()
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
            rotation_slot = rotation_by_instance.get(instance_id)
            rotation_state = str(rotation_slot.get("state") or "").casefold() if rotation_slot else ""
            if row["status"] != "online":
                status = "Idle"
            elif worker_running:
                status = "Running"
            elif rotation_state == "queued":
                # In the rotation queue but not admitted/running yet.
                # This is not Paused and not Running: BOT is OFF until
                # admission, with the waiting reason named below.
                status = "Queued"
            elif rotation_state == "paused" or not row["bot_enabled"]:
                status = "Paused"
            elif rotation_state == "cooldown" or (task and task["status"] == "queued" and available_at and available_at > current):
                status = "Cooldown"
            else:
                status = "Idle"
            admission = rotation.get("admission") or {}
            waiting_code = None
            waiting_reason = None
            if rotation_state == "queued":
                waiting_code = str(
                    (rotation_slot or {}).get("failure_code")
                    or admission.get("failure_code") or "rotation_queued")
                waiting_reason = str(
                    (rotation_slot or {}).get("message")
                    or admission.get("message")
                    or "Waiting for a free rotation slot.")[:400]
            elif task and task["status"] == "queued" and not row["bot_enabled"]:
                waiting_code = "bot_off"
                waiting_reason = (
                    "[bot_off] Routine is queued but BOT is OFF; it will "
                    "not run until Start Bot or rotation admission.")
            protected = is_protected_instance(row)
            bot_state = (
                "BOT OFF — PROTECTED" if protected else
                "BOT ON" if row["bot_enabled"] and worker_running else
                "BOT QUEUED" if rotation_state == "queued" else
                "BOT ON — WAITING" if row["bot_enabled"] else
                "BOT PAUSED" if rotation_state == "paused" else "BOT OFF")

            vision = vision_v3.status(instance_id) if vision_v3 is not None else {}
            tactical = vision.get("tactical") or {}
            visual_attention = bool(tactical.get("incoming_attack") or vision.get("freeze_detected"))
            issue_id = int(latest_issue["id"]) if latest_issue else -1
            success_id = int(latest_success["id"]) if latest_success else -1
            if visual_attention or not network_fresh or (latest_issue and issue_id > success_id):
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
                "id": instance_id,
                "instance_id": instance_id,
                "discovery_key": row["discovery_key"],
                "emulator_index": row["emulator_index"],
                "console_path": row["console_path"],
                "explicitly_linked": bool(row["explicitly_linked"]),
                "updated_at": row["updated_at"],
                "name": row["name"],
                "provider": row["provider"],
                "emulator_engine": row["emulator_engine"],
                "adb_port": row["adb_port"],
                "endpoint": row["endpoint"],
                "emulator_status": row["status"],
                "emulator_state": row["emulator_state"],
                "bot_enabled": bool(row["bot_enabled"]) and not protected,
                "protected_manual": protected,
                "bot_state": bot_state,
                "rotation_state": rotation_state or None,
                "queue_position": (rotation_slot or {}).get("queue_position"),
                "waiting_code": waiting_code,
                "waiting_reason": waiting_reason,
                "status": status,
                "current_task": task_label,
                "task_status": task["status"] if task else None,
                "health": health,
                "health_reason": (
                    "Vision Intelligence 3.0 detected an incoming threat or emulator freeze." if visual_attention else
                    "Network Guard is disconnected or stale." if not network_fresh else
                    str(latest_issue["message"])[:220] if latest_issue and issue_id > success_id else
                    "A later successful action followed the last warning/error." if health == "Recovered" else
                    "No current warning or error is recorded."
                ),
                "vision_telemetry": vision,
                "last_successful_action": last_action,
                "last_success_at": latest_success["timestamp"] if latest_success else None,
                "last_seen_at": row["last_seen_at"],
                "runtime_seen_at": row["runtime_seen_at"],
                "adb_status": row["adb_status"],
                "adb_message": row["adb_message"],
                "network_healthy": network_fresh,
            })
    # Same canonical fleet as /api/instances and /api/state, disk truth
    # included: discovered LDPlayer rows whose leidian<N> folder is gone
    # (deleted slots/installs) never count here either, external Nox/
    # generic ADB excluded unless explicitly linked, duplicates collapsed.
    fleet = canonical_fleet(fleet, linked_ids=linked_ids, disk_truth=True)
    for item in fleet:
        item["named_ldplayer9"] = is_named_ldplayer9(item)
    counts = {
        "total": len(fleet),
        "named_ldplayer9": sum(1 for item in fleet if item["named_ldplayer9"]),
        "bot_on": sum(item["bot_enabled"] for item in fleet),
        "bots_on_label": bots_on_label(fleet),
        "bots_on_names": [display_name(item) for item in fleet if item["bot_enabled"]],
        "running": sum(item["status"] == "Running" for item in fleet),
        "queued": sum(item["status"] == "Queued" for item in fleet),
        "paused": sum(item["status"] == "Paused" for item in fleet),
        "idle": sum(item["status"] == "Idle" for item in fleet),
        "cooldown": sum(item["status"] == "Cooldown" for item in fleet),
        "attention": sum(item["health"] == "Attention" for item in fleet),
        "recovered": sum(item["health"] == "Recovered" for item in fleet),
    }
    return {
        "instances": fleet,
        "counts": counts,
        # A live rotation queue waiting on host admission is not a
        # global pause, even though every queued slot is BOT OFF.
        "global_paused": not rotation.get("active") and not any(
            item["bot_enabled"] for item in fleet),
        "rotation": {
            "active": bool(rotation.get("active")),
            "running": bool(rotation.get("running")),
            "queued_count": rotation.get("queued_count"),
            "admission": rotation.get("admission"),
            "failure_code": rotation.get("failure_code"),
        },
    }


@router.get("/api/fleet/status")
def api_fleet_status():
    return fleet_status()


@router.post("/api/fleet/{instance_id}/pause")
def pause_fleet_instance(instance_id: str):
    from .main import stop_instance_bot
    from .rotation_scheduler import rotation_scheduler
    if rotation_scheduler.manages_instance(instance_id):
        try:
            result = rotation_scheduler.pause_instance(instance_id)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"instance_id": instance_id, "status": "Paused", "rotation": True, "result": result}
    try:
        result = stop_instance_bot(instance_id)
    except HTTPException:
        raise
    return {"instance_id": instance_id, "status": "Paused", "rotation": False, "result": result}


@router.post("/api/fleet/{instance_id}/resume")
def resume_fleet_instance(instance_id: str):
    from .main import start_instance_bot
    from .rotation_scheduler import rotation_scheduler
    if rotation_scheduler.manages_instance(instance_id):
        try:
            result = rotation_scheduler.resume_instance(instance_id)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"instance_id": instance_id, "status": "Running", "rotation": True, "result": result}
    try:
        result = start_instance_bot(instance_id)
    except HTTPException:
        raise
    return {"instance_id": instance_id, "status": result.get("status", "Running"), "rotation": False, "result": result}


@router.post("/api/fleet/emergency-pause")
def emergency_pause_fleet():
    from .runtime_worker import direct_runtime_manager
    from .rotation_scheduler import rotation_scheduler
    from .execution_logs import record_execution_log

    # Signal all workers first. A blocked slot cannot prevent DB-level pause
    # from being committed for every other nest.
    direct_runtime_manager.stop_all()
    try:
        rotation_scheduler.stop()
    except Exception:
        pass
    timestamp = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        rows = db.execute(
            """SELECT id FROM android_instances
               WHERE provider IS NULL OR provider NOT LIKE '%(retired)'"""
        ).fetchall()
        ids = [str(row["id"]) for row in rows]
        db.execute(
            """UPDATE android_instances SET bot_enabled=0,updated_at=?
               WHERE provider IS NULL OR provider NOT LIKE '%(retired)'""",
            (timestamp,),
        )
        db.execute(
            """UPDATE automation_tasks SET status='cancelled',updated_at=?,
                 last_error='Global Emergency Pause requested from Nest Fleet Command.'
               WHERE status='queued' AND instance_id IN
                 (SELECT id FROM android_instances
                  WHERE provider IS NULL OR provider NOT LIKE '%(retired)')""",
            (timestamp,),
        )
        db.execute(
            """UPDATE automation_tasks SET status='blocked',updated_at=?,
                 claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,
                 last_error='Global Emergency Pause revoked this task lease.'
               WHERE status IN ('claimed','running') AND instance_id IN
                 (SELECT id FROM android_instances
                  WHERE provider IS NULL OR provider NOT LIKE '%(retired)')""",
            (timestamp,),
        )
    for instance_id in ids:
        try:
            record_execution_log(instance_id, "Nest Fleet Command", "WARN",
                                 "Global Emergency Pause disabled this slot and cancelled its queued work.")
        except Exception:
            pass
    return {
        "status": "Paused",
        "paused_instance_ids": ids,
        "failures": [],
        "message": "All bot slots were disabled; queued work was cancelled and active leases were revoked. Emulators remain open.",
    }
