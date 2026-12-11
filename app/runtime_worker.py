"""Persistent routine queue producer and explicit per-instance bot control.

The scheduler creates durable queue records only. A separately installed host
agent is required to claim tasks and perform any game UI actions.
"""
import asyncio
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from .database import connect
from .network_guard import direct_pc_policy, evaluate_network_guard

log = logging.getLogger("monkey_bot.runtime_worker")


def parse(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo and dt.utcoffset() is not None else None
    except (TypeError, ValueError):
        return None


def slot_network_ready(db, instance, current=None, policy=None) -> bool:
    current = current or datetime.now(timezone.utc)
    row = db.execute(
        "SELECT connected,proxy_connected,details,checked_at FROM network_guard_states WHERE instance_id=?",
        (instance["id"],),
    ).fetchone()
    report = dict(row) if row else None
    policy = policy or direct_pc_policy()
    return evaluate_network_guard(dict(instance), report, now=current, policy=policy)["guard_status"] == "healthy"


def enqueue_enabled_routines_for_slot(db, instance_id: str, nest_id: str, current: datetime, source: str = "routine_scheduler") -> list[str]:
    """Queue due enabled routines for one running instance/nest; never duplicate active tasks."""
    ts = current.astimezone(timezone.utc).isoformat()
    profiles = db.execute(
        "SELECT * FROM nest_routine_profiles WHERE nest_id=? AND enabled=1 ORDER BY updated_at",
        (nest_id,),
    ).fetchall()
    queued_ids: list[str] = []
    for profile in profiles:
        routine_key = profile["routine_key"]
        # Quiz remains a lookup-only inspector, not an automated game action.
        if routine_key == "in_game_quiz":
            continue
        last = parse(profile["last_run_at"])
        if last and current < last + timedelta(hours=int(profile["cooldown_hours"])):
            continue
        active = db.execute(
            """SELECT id FROM automation_tasks
               WHERE nest_id=? AND routine_key=? AND instance_id=?
                 AND status IN ('queued','claimed','running') LIMIT 1""",
            (nest_id, routine_key, instance_id),
        ).fetchone()
        if active:
            continue
        task_id = str(uuid4())
        db.execute(
            """INSERT INTO automation_tasks
               (id,nest_id,routine_key,instance_id,status,payload_json,attempt_count,max_attempts,
                created_at,updated_at,available_at)
               VALUES(?,?,?,?, 'queued',?,0,3,?,?,?)""",
            (
                task_id, nest_id, routine_key, instance_id,
                json.dumps({"source": source}),
                ts, ts, ts,
            ),
        )
        queued_ids.append(task_id)
    return queued_ids


def enqueue_instance_tasks(instance_id: str, nest_id: str, current=None, source: str = "start_bot") -> dict:
    """Immediately queue all due enabled routines for an assigned running slot."""
    current = (current or datetime.now(timezone.utc)).astimezone(timezone.utc)
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        instance = db.execute(
            "SELECT id,status,emulator_state,bot_state FROM android_instances WHERE id=?",
            (instance_id,),
        ).fetchone()
        if not instance:
            raise ValueError("Android emulator instance not found.")
        if instance["status"] != "online" or instance["emulator_state"] != "running":
            raise ValueError("The emulator must be fully running before Start Bot.")
        if instance["bot_state"] != "running":
            raise ValueError("Start Bot must be activated before queueing routines.")
        assignment = db.execute(
            """SELECT a.account_id,ac.account_reference,ac.id
               FROM assignments a JOIN accounts ac ON ac.id=a.account_id
               WHERE a.instance_id=? AND a.released_at IS NULL LIMIT 1""",
            (instance_id,),
        ).fetchone()
        if not assignment:
            raise ValueError("Assign an AccountMaster nest to this emulator before Start Bot.")
        assigned_nest_id = assignment["account_reference"] or assignment["id"]
        if assigned_nest_id != nest_id:
            raise ValueError("The selected nest is not assigned to this emulator.")
        if not slot_network_ready(db, instance):
            raise ValueError("Network guard is not ready. Tasks remain paused.")
        queued_ids = enqueue_enabled_routines_for_slot(db, instance_id, nest_id, current, source=source)
    return {"queued": len(queued_ids), "task_ids": queued_ids, "nest_id": nest_id, "instance_id": instance_id}


def enqueue_due_tasks(current=None):
    current = (current or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ts = current.isoformat()
    count = 0
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        expired = db.execute(
            "SELECT id,attempt_count,max_attempts FROM automation_tasks WHERE status='claimed' AND lease_expires_at<=?",
            (ts,),
        ).fetchall()
        for task in expired:
            terminal = int(task["attempt_count"]) >= int(task["max_attempts"])
            db.execute(
                """UPDATE automation_tasks SET status=?,claimed_by=NULL,claimed_at=NULL,
                   lease_expires_at=NULL,available_at=?,last_error=?,updated_at=? WHERE id=?""",
                (
                    "failed" if terminal else "queued",
                    (current + timedelta(seconds=30)).isoformat(),
                    "Agent lease expired before completion.",
                    ts,
                    task["id"],
                ),
            )
        instances = db.execute(
            """SELECT i.id,i.status,i.emulator_state,i.bot_state,a.account_id,
                      ac.account_reference,ac.id AS account_row_id
               FROM assignments a
               JOIN android_instances i ON i.id=a.instance_id
               JOIN accounts ac ON ac.id=a.account_id
               WHERE a.released_at IS NULL AND i.status='online'
                 AND i.emulator_state='running' AND i.bot_state='running'
               ORDER BY a.assigned_at DESC"""
        ).fetchall()
        policy = direct_pc_policy()
        for instance in instances:
            if not slot_network_ready(db, instance, current, policy=policy):
                continue
            nest_id = instance["account_reference"] or instance["account_row_id"]
            count += len(enqueue_enabled_routines_for_slot(db, instance["id"], nest_id, current))
    return count


async def scheduler_loop():
    try:
        interval = max(5, min(300, int(os.getenv("MONKEY_BOT_SCHEDULER_INTERVAL_SECONDS", "15"))))
    except ValueError:
        interval = 15
    while True:
        try:
            await asyncio.to_thread(enqueue_due_tasks)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Routine scheduler cycle failed")
        await asyncio.sleep(interval)
