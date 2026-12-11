"""Persistent routine queue producer. No emulator UI driver is included."""
import asyncio
import json
import logging
import os
from datetime import datetime,timedelta,timezone
from uuid import uuid4
from .database import connect
from .network_guard import persist_host_network_state
log=logging.getLogger("monkey_bot.runtime_worker")
def parse(value):
    if not value:return None
    try:
        dt=datetime.fromisoformat(value.replace("Z","+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo and dt.utcoffset() is not None else None
    except (TypeError,ValueError):return None
def enqueue_due_tasks(current=None, instance_id=None):
    current=(current or datetime.now(timezone.utc)).astimezone(timezone.utc); ts=current.isoformat(); count=0
    # Host-level Direct PC / sticky-proxy health is refreshed before selecting
    # eligible slots. A failed configured proxy remains a hard kill-switch.
    persist_host_network_state()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        expired=db.execute("SELECT id,attempt_count,max_attempts FROM automation_tasks WHERE status='claimed' AND lease_expires_at<=?",(ts,)).fetchall()
        for task in expired:
            terminal=int(task["attempt_count"])>=int(task["max_attempts"])
            db.execute("UPDATE automation_tasks SET status=?,claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,available_at=?,last_error=?,updated_at=? WHERE id=?",
                ("failed" if terminal else "queued",(current+timedelta(seconds=30)).isoformat(),"Agent lease expired before completion.",ts,task["id"]))
        fresh_after=(current-timedelta(seconds=90)).isoformat()
        profiles=db.execute("SELECT * FROM nest_routine_profiles WHERE enabled=1 ORDER BY updated_at").fetchall()
        for profile in profiles:
            # Quiz is a read-only answer lookup in this release, not an emulator task.
            if profile["routine_key"]=="in_game_quiz":continue
            last=parse(profile["last_run_at"])
            if last and current<last+timedelta(hours=int(profile["cooldown_hours"])):continue
            active=db.execute("SELECT id FROM automation_tasks WHERE nest_id=? AND routine_key=? AND status IN ('queued','claimed','running') LIMIT 1",
                (profile["nest_id"],profile["routine_key"])).fetchone()
            if active:continue
            account=db.execute("SELECT id FROM accounts WHERE account_reference=? OR id=? LIMIT 1",(profile["nest_id"],profile["nest_id"])).fetchone()
            if not account:continue
            instance_query="""SELECT i.id FROM assignments a JOIN android_instances i ON i.id=a.instance_id
                JOIN network_guard_states ng ON ng.instance_id=i.id AND ng.connected=1 AND ng.checked_at>=?
                WHERE a.account_id=? AND a.released_at IS NULL AND i.status='online'
                  AND i.bot_state='armed'"""
            instance_values=[fresh_after,account["id"]]
            if instance_id:
                instance_query+=" AND i.id=?"
                instance_values.append(instance_id)
            instance_query+=" ORDER BY a.assigned_at DESC LIMIT 1"
            instance=db.execute(instance_query,instance_values).fetchone()
            if not instance:continue
            db.execute("""INSERT INTO automation_tasks(id,nest_id,routine_key,instance_id,status,payload_json,attempt_count,max_attempts,created_at,updated_at,available_at)
                VALUES(?,?,?,?, 'queued',?,0,3,?,?,?)""",
                (str(uuid4()),profile["nest_id"],profile["routine_key"],instance["id"],json.dumps({"source":"routine_scheduler"}),ts,ts,ts))
            count+=1
    return count
async def scheduler_loop():
    try:interval=max(5,min(300,int(os.getenv("MONKEY_BOT_SCHEDULER_INTERVAL_SECONDS","15"))))
    except ValueError:interval=15
    while True:
        try:await asyncio.to_thread(enqueue_due_tasks)
        except asyncio.CancelledError:raise
        except Exception:log.exception("Routine scheduler cycle failed")
        await asyncio.sleep(interval)
