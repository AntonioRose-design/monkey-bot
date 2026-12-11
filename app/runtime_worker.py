"""Persistent routine queue producer. No emulator UI driver is included."""
import asyncio
import json
import logging
import os
from datetime import datetime,timedelta,timezone
from uuid import uuid4
from .database import connect
from .network_guard import refresh_direct_pc_states
from .execution_logs import record_execution_log
from .automation import CATALOG
log=logging.getLogger("monkey_bot.runtime_worker")
def parse(value):
    if not value:return None
    try:
        dt=datetime.fromisoformat(value.replace("Z","+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo and dt.utcoffset() is not None else None
    except (TypeError,ValueError):return None
def enqueue_due_tasks(current=None):
    current=(current or datetime.now(timezone.utc)).astimezone(timezone.utc); ts=current.isoformat(); count=0
    queued_events=[]
    expired_events=[]
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        refresh_direct_pc_states(db)
        expired=db.execute("SELECT id,instance_id,routine_key,attempt_count,max_attempts FROM automation_tasks WHERE status='claimed' AND lease_expires_at<=?",(ts,)).fetchall()
        for task in expired:
            terminal=int(task["attempt_count"])>=int(task["max_attempts"])
            db.execute("UPDATE automation_tasks SET status=?,claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,available_at=?,last_error=?,updated_at=? WHERE id=?",
                ("failed" if terminal else "queued",(current+timedelta(seconds=30)).isoformat(),"Agent lease expired before completion.",ts,task["id"]))
            expired_events.append((task["instance_id"],task["routine_key"],terminal))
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
            if str(profile["nest_id"]).startswith("instance:"):
                instance_id=str(profile["nest_id"])[len("instance:"):]
                instance=db.execute("""SELECT i.id FROM android_instances i
                    JOIN network_guard_states ng ON ng.instance_id=i.id AND ng.connected=1 AND ng.checked_at>=?
                    WHERE i.id=? AND i.emulator_engine='LDPlayer' AND i.status='online'
                      AND i.bot_enabled=1 LIMIT 1""",(fresh_after,instance_id)).fetchone()
            else:
                account=db.execute("SELECT id FROM accounts WHERE account_reference=? OR id=? LIMIT 1",(profile["nest_id"],profile["nest_id"])).fetchone()
                if not account:continue
                instance=db.execute("""SELECT i.id FROM assignments a JOIN android_instances i ON i.id=a.instance_id
                    JOIN network_guard_states ng ON ng.instance_id=i.id AND ng.connected=1 AND ng.checked_at>=?
                    WHERE a.account_id=? AND a.released_at IS NULL AND i.status='online' AND i.bot_enabled=1 ORDER BY a.assigned_at DESC LIMIT 1""",(fresh_after,account["id"],)).fetchone()
            if not instance:continue
            db.execute("""INSERT INTO automation_tasks(id,nest_id,routine_key,instance_id,status,payload_json,attempt_count,max_attempts,created_at,updated_at,available_at)
                VALUES(?,?,?,?, 'queued',?,0,3,?,?,?)""",
                (str(uuid4()),profile["nest_id"],profile["routine_key"],instance["id"],json.dumps({"source":"routine_scheduler"}),ts,ts,ts))
            queued_events.append((instance["id"],profile["routine_key"]))
            count+=1
    for instance_id,routine_key,terminal in expired_events:
        label=CATALOG.get(routine_key,(routine_key,))[0]
        record_execution_log(instance_id,label,"ERROR" if terminal else "WARN",
            "Agent lease expired; task reached its attempt limit." if terminal else
            "Agent lease expired before completion; task was returned to the retry queue.")
    for instance_id,routine_key in queued_events:
        label=CATALOG.get(routine_key,(routine_key,))[0]
        record_execution_log(instance_id,label,"INFO","Routine queued by the scheduler; awaiting an execution agent.")
    return count
async def scheduler_loop():
    try:interval=max(5,min(300,int(os.getenv("MONKEY_BOT_SCHEDULER_INTERVAL_SECONDS","15"))))
    except ValueError:interval=15
    while True:
        try:await asyncio.to_thread(enqueue_due_tasks)
        except asyncio.CancelledError:raise
        except Exception as exc:
            log.exception("Routine scheduler cycle failed")
            try:
                record_execution_log(None,"Routine Scheduler","ERROR",f"Scheduler cycle failed: {exc}")
            except Exception:
                log.exception("Could not persist routine scheduler failure event")
        await asyncio.sleep(interval)

# Direct Windows host executor -------------------------------------------------

import random
import re
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from .emulator_scanner import resolve_ldplayer_adb_serial
from .process_utils import run_hidden

DIRECT_EXECUTOR_AGENT = "monkeybot-desktop-adb"
LABEL_CONFIDENCE_MINIMUM = 78.0
TEMPLATE_CONFIDENCE_MINIMUM = 0.52

# Only routines with a deterministic visible-control path are enabled here.
# The remaining catalog routines stay queued-but-blocked with an explicit reason
# rather than guessing screen coordinates or spending premium currency.
def shield_timer_seconds(screen_text: str) -> int | None:
    text = str(screen_text or "").casefold()
    hour_match = re.search(r"\b(\d+)\s*h(?:ours?)?\b", text)
    minute_match = re.search(r"\b(\d+)\s*m(?:in(?:ute)?s?)?\b", text)
    if hour_match or minute_match:
        hours = int(hour_match.group(1)) if hour_match else 0
        minutes = int(minute_match.group(1)) if minute_match else 0
        return hours * 3600 + minutes * 60
    clock_match = re.search(r"\b(\d{1,3}):(\d{2})\b", text)
    if clock_match:
        return int(clock_match.group(1)) * 60 + int(clock_match.group(2))
    return None


def routine_action_plan(routine_key: str, options: dict, screen_text: str = "") -> list[tuple[str, ...]] | None:
    if routine_key in {"daily_login_rewards", "base_rewards", "quest_rewards",
                       "alliance_tasks", "collect_resources", "rank_rewards"}:
        return [("Free", "Claim")]
    if routine_key == "building_upgrading" or routine_key == "research":
        # Collection only: no upgrade/research start buttons are tapped.
        return [("Free", "Claim")]
    if routine_key == "hatch_special_ants":
        if options.get("free_hatchery_only") is not True or options.get("block_diamond_spend") is not True:
            return None
        return [("Free Hatch", "Free")]
    if routine_key == "train_ants":
        tier = str(options.get("troop_tier", "T1"))
        troop_type = str(options.get("troop_type", "Melee"))
        if not re.fullmatch(r"T(?:[1-9]|1[0-4])", tier) or troop_type not in {"Melee", "Ranged", "Haste", "Mover"}:
            return None
        return [("Train",), (tier,), (troop_type,), ("Train",)]
    if routine_key == "shield":
        if options.get("auto_shield") is not True:
            return None
        threshold = int(options.get("auto_shield_below_minutes", 30)) * 60
        timer_seconds = shield_timer_seconds(screen_text)
        return [("Shield",)] if timer_seconds is not None and timer_seconds <= threshold else None
    if routine_key == "heal_wounded":
        if not options.get("healing_pool_only") or not options.get("block_diamond_spend"):
            return None
        if not re.search(r"healing\s+pool|\bfree\b", screen_text, re.IGNORECASE):
            return None
        return [("Heal",)]
    if routine_key == "daisy":
        resource = str(options.get("daisy_resource", "Food"))
        if resource not in {"Food", "Leaf", "Water", "Fungi"}:
            return None
        return [("Daisy",), (resource,), ("Free", "Claim")]
    if routine_key in {"snail", "peanut", "pheromone"}:
        return [(routine_key.title(),), ("Free", "Claim")]
    if routine_key == "gather_resources":
        level = int(options.get("preferred_tile_level", 1))
        if not 1 <= level <= 7 or options.get("collection_tile_guard") is not True:
            return None
        return [(f"Level {level}",), ("Gather", "March")]
    if routine_key == "showdown_sweep":
        return [("Sweep",)] if re.search(r"quest", screen_text, re.IGNORECASE) else None
    # Dark Cavern, quiz, rallies, arena and exploratory combat remain explicit
    # human-confirmation workflows. No autonomous confirmation or guessed taps.
    return None


def has_diamond_purchase_prompt(screen_text: str) -> bool:
    text = str(screen_text or "").casefold()
    has_currency = bool(re.search(r"\bdiamonds?\b|\bgems?\b|💎", text))
    has_purchase_context = bool(re.search(
        r"\b(confirm|purchase|buy|spend|cost|use|pay|insufficient)\b", text
    ))
    return has_currency and has_purchase_context


def tile_is_verified_empty(screen_text: str) -> bool:
    text = str(screen_text or "").casefold()
    if re.search(r"(?<!un)\boccupied\b", text):
        return False
    return bool(re.search(r"\bunoccupied\b|\bempty\b|\bempty tile\b", text))


class DirectADBExecutor:
    """Fail-closed ADB tap executor using live OCR and harvested visual templates."""

    def __init__(
        self,
        harvester=None,
        sleeper: Callable[[float], None] = time.sleep,
        random_source=None,
    ):
        from .auto_harvester import AutoHarvester
        self.harvester = harvester or AutoHarvester()
        self._sleep = sleeper
        self._random = random_source or random.Random()

    @staticmethod
    def _quiet_flags() -> int:
        return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    def _tap(self, adb_path: str, adb_serial: str | int, x: int, y: int) -> None:
        serial = (
            str(adb_serial).strip() if isinstance(adb_serial, str)
            else f"127.0.0.1:{int(adb_serial)}"
        )
        result = run_hidden(
            [adb_path, "-s", serial, "shell", "input", "tap", str(int(x)), str(int(y))],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=8, check=False,
        )
        if result.returncode != 0:
            raise RuntimeError((result.stderr or result.stdout or "ADB tap command failed.").strip()[:250])

    def _best_region(self, inspection: dict, labels: tuple[str, ...]) -> dict | None:
        choices = []
        for region in inspection.get("regions", []):
            if region.get("label") not in labels:
                continue
            confidence = float(region.get("confidence") or 0)
            template_score = region.get("template_score")
            if confidence < LABEL_CONFIDENCE_MINIMUM and (
                template_score is None or float(template_score) < TEMPLATE_CONFIDENCE_MINIMUM
            ):
                continue
            choices.append(region)
        if not choices:
            return None
        return max(
            choices,
            key=lambda item: (
                float(item.get("template_score") or 0),
                float(item.get("confidence") or 0),
            ),
        )

    def _dismiss_safety_popup(self, adb_path: str, adb_serial: str | int, instance_id: str, inspection: dict) -> bool:
        text = str(inspection.get("text") or "")
        warning_visible = bool(re.search(
            r"network error|connection lost|reconnect|notice|popup|announcement|confirm|purchase|diamond|gem|buy|spend",
            text, re.IGNORECASE,
        ))
        close_region = self._best_region(inspection, ("Close X",))
        back_region = self._best_region(inspection, ("Back",)) if warning_visible else None
        region = close_region or back_region
        if not region:
            return False
        x = int(region["left"]) + int(region["width"]) // 2
        y = int(region["top"]) + int(region["height"]) // 2
        x += self._random.randint(-4, 4)
        y += self._random.randint(-4, 4)
        self._tap(adb_path, adb_serial, x, y)
        record_execution_log(instance_id, "Popup Safety", "WARN",
            f"Dismissed a detected safety popup using {region['label']} at ({x},{y}).")
        self._sleep(self._random.uniform(0.8, 2.2))
        return True

    def execute(self, task: dict, instance: dict, options: dict, stop_event: threading.Event | None = None) -> dict:
        instance_id = str(instance["id"])
        routine_key = str(task["routine_key"])
        adb_path = find_adb_for_console(str(instance["console_path"]))
        adb_serial = resolve_ldplayer_adb_serial(
            str(instance["console_path"]), int(instance["emulator_index"]),
            adb_path=adb_path, known_serial=instance.get("endpoint"),
        )
        record_execution_log(instance_id, CATALOG[routine_key][0], "INFO",
            f"Direct Windows ADB execution started on confirmed serial {adb_serial}.")
        plan = None
        taps = []
        previous_fingerprint = None

        for step_index in range(5):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Direct execution stopped by operator.")
            png = self.harvester._capture_png(adb_path, adb_serial)
            inspection = self.harvester.inspect_live_frame(instance_id, png)
            text = str(inspection.get("text") or "")

            if has_diamond_purchase_prompt(text):
                if self._dismiss_safety_popup(adb_path, adb_serial, instance_id, inspection):
                    continue
                raise RuntimeError("HARD BLOCK: diamond/gem purchase confirmation detected; no purchase control was tapped.")
            if self._dismiss_safety_popup(adb_path, adb_serial, instance_id, inspection):
                continue

            # Gather is the only tile-moving routine. It requires a visible,
            # explicit Empty / Unoccupied marker and rejects Occupied.
            if routine_key == "gather_resources" and not tile_is_verified_empty(text):
                raise RuntimeError("Collection Tile Guard: no explicit empty/unoccupied tile proof; gather was skipped.")

            if plan is None:
                plan = routine_action_plan(routine_key, options, text)
            if not plan:
                raise RuntimeError(
                    f"{routine_key} has no safe direct action plan (human confirmation or unsupported screen flow)."
                )
            if step_index >= len(plan):
                break

            step_candidates = plan[step_index]
            # Once the path has started, a missing next control means the UI
            # differs from the known path. Stop instead of tapping a guessed UI.
            region = self._best_region(inspection, step_candidates)
            if region is None:
                raise RuntimeError(
                    f"Could not verify step {step_index + 1}/{len(plan)} ({' / '.join(step_candidates)}) "
                    "with live OCR/template confidence."
                )
            if routine_key == "showdown_sweep":
                minimum = max(85.0, float(options.get("minimum_ocr_confidence", 0.85)) * 100.0)
                if float(region.get("confidence") or 0) < minimum:
                    raise RuntimeError("Showdown OCR preflight confidence is below the configured threshold.")

            if routine_key == "heal_wounded" and region["label"] == "Heal":
                if not re.search(r"healing\s+pool|\bfree\b", text, re.IGNORECASE):
                    raise RuntimeError("Healing Pool guard: no visible Healing Pool / Free evidence; heal blocked.")

            x = int(region["left"]) + int(region["width"]) // 2
            y = int(region["top"]) + int(region["height"]) // 2
            x = max(0, x + self._random.randint(-4, 4))
            y = max(0, y + self._random.randint(-4, 4))
            self._tap(adb_path, adb_serial, x, y)
            taps.append({"label": region["label"], "x": x, "y": y, "confidence": region["confidence"],
                         "template_score": region.get("template_score")})
            record_execution_log(instance_id, CATALOG[routine_key][0], "INFO",
                f"ADB tap {len(taps)}: {region['label']} at ({x},{y}); OCR {region['confidence']}%, "
                f"template {region.get('template_score') if region.get('template_score') is not None else 'not yet harvested'}.")
            self._sleep(self._random.uniform(0.8, 2.2))

            after_png = self.harvester._capture_png(adb_path, adb_serial)
            after = self.harvester.inspect_live_frame(instance_id, after_png)
            if after["fingerprint"] == inspection["fingerprint"]:
                raise RuntimeError(f"Screen did not change after tapping {region['label']}; stopping without marking routine complete.")
            previous_fingerprint = after["fingerprint"]
            record_execution_log(instance_id, CATALOG[routine_key][0], "INFO",
                f"Screen transition verified after {region['label']}: {previous_fingerprint[:12]}.")

            if routine_key == "gather_resources" and step_index == 0:
                # A level selector is navigation, not a gather. Continue and
                # re-check occupancy in the next screenshot before movement.
                continue

        if not taps or (plan and len(taps) < len(plan)):
            raise RuntimeError("Routine did not complete its verified action path.")
        record_execution_log(instance_id, CATALOG[routine_key][0], "SUCCESS",
            f"Direct ADB routine completed with {len(taps)} verified tap(s); final screen {previous_fingerprint or 'changed'}.")
        return {"executor": "windows_adb", "verified": True, "tap_count": len(taps),
                "taps": taps, "final_fingerprint": previous_fingerprint}


def _claim_direct_task(task_id: str, agent_id: str) -> dict | None:
    from .automation import safe_options
    current = datetime.now(timezone.utc)
    ts = current.isoformat()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        task = db.execute("SELECT * FROM automation_tasks WHERE id=?", (task_id,)).fetchone()
        if not task or task["status"] != "queued":
            return None
        instance = db.execute("""SELECT * FROM android_instances WHERE id=?""", (task["instance_id"],)).fetchone()
        if not instance or instance["status"] != "online" or not instance["bot_enabled"]:
            db.execute("UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=? WHERE id=?",
                       ("Desktop executor requires an online, bot-enabled LDPlayer slot.", ts, task_id))
            return None
        network = db.execute("SELECT connected,checked_at FROM network_guard_states WHERE instance_id=?",
                             (task["instance_id"],)).fetchone()
        checked = parse(network["checked_at"]) if network else None
        age = (current - checked).total_seconds() if checked else None
        if not network or not network["connected"] or age is None or age < 0 or age > 90:
            db.execute("UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=? WHERE id=?",
                       ("Network Guard is not freshly verified; direct ADB input blocked.", ts, task_id))
            return None
        profile = db.execute("SELECT * FROM nest_routine_profiles WHERE nest_id=? AND routine_key=?",
                             (task["nest_id"], task["routine_key"])).fetchone()
        if not profile or not profile["enabled"]:
            db.execute("UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=? WHERE id=?",
                       ("Routine is disabled or its profile is missing.", ts, task_id))
            return None
        last = parse(profile["last_run_at"])
        if last and current < last + timedelta(hours=int(profile["cooldown_hours"])):
            db.execute("UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=? WHERE id=?",
                       ("Routine cooldown has not elapsed.", ts, task_id))
            return None
        defaults = CATALOG.get(task["routine_key"])
        if not defaults:
            db.execute("UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=? WHERE id=?",
                       ("Unknown routine key blocked by direct executor.", ts, task_id))
            return None
        try:
            supplied = json.loads(profile["sub_options_json"] or "{}")
        except (ValueError, TypeError):
            supplied = {}
        options = safe_options(task["routine_key"], supplied)
        try:
            rules_row = db.execute("SELECT execution_rules_json FROM nest_execution_rules WHERE nest_id=?",
                                   (task["nest_id"],)).fetchone()
            rules = json.loads(rules_row["execution_rules_json"] or "{}") if rules_row else {}
        except (ValueError, TypeError):
            rules = {}
        lease = (current + timedelta(minutes=5)).isoformat()
        db.execute("""UPDATE automation_tasks SET status='claimed',claimed_by=?,claimed_at=?,
            lease_expires_at=?,attempt_count=attempt_count+1,updated_at=? WHERE id=?""",
            (agent_id, ts, lease, ts, task_id))
        return {"task": dict(task), "instance": dict(instance), "options": options, "rules": rules}


def _finish_direct_task(task_id: str, context: dict, result: dict) -> None:
    ts = datetime.now(timezone.utc).isoformat()
    task = context["task"]
    with connect() as db:
        db.execute("""UPDATE automation_tasks SET status='completed',completed_at=?,updated_at=?,
            claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,payload_json=? WHERE id=?""",
            (ts, ts, json.dumps({"source": "windows_adb_executor", "result": result}), task_id))
        db.execute("""UPDATE nest_routine_profiles SET last_run_at=?,last_status='completed',updated_at=?
            WHERE nest_id=? AND routine_key=?""",
            (ts, ts, task["nest_id"], task["routine_key"]))


def _block_direct_task(task_id: str, error: str, apply_cooldown: bool = True) -> None:
    ts = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        task = db.execute("SELECT nest_id,routine_key FROM automation_tasks WHERE id=?", (task_id,)).fetchone()
        db.execute("""UPDATE automation_tasks SET status='blocked',last_error=?,claimed_by=NULL,
            claimed_at=NULL,lease_expires_at=NULL,updated_at=? WHERE id=?""",
            (str(error)[:1000], ts, task_id))
        if task and apply_cooldown:
            db.execute("""UPDATE nest_routine_profiles SET last_run_at=?,last_status='blocked',updated_at=?
                WHERE nest_id=? AND routine_key=?""",
                (ts, ts, task["nest_id"], task["routine_key"]))


class DirectRuntimeManager:
    """One local ADB task consumer per explicitly started LDPlayer slot."""

    def __init__(self, executor: DirectADBExecutor | None = None):
        self.executor = executor or DirectADBExecutor()
        self._workers: dict[str, tuple[threading.Event, threading.Thread]] = {}
        self._lock = threading.RLock()

    @staticmethod
    def enabled() -> bool:
        return (os.name == "nt" and os.getenv("MONKEY_BOT_DESKTOP", "").strip() == "1"
                and os.getenv("MONKEY_BOT_DIRECT_RUNTIME", "1").strip().lower() not in {"0", "false", "off", "no"})

    def start(self, instance_id: str) -> dict:
        if not self.enabled():
            return {"instance_id": instance_id, "active": False, "mode": "agent_queue"}
        with connect() as db:
            slot = db.execute("""SELECT emulator_engine,emulator_index,console_path
                FROM android_instances WHERE id=?""", (instance_id,)).fetchone()
        if not slot or slot["emulator_engine"] != "LDPlayer" or slot["emulator_index"] is None or not slot["console_path"]:
            return {"instance_id": instance_id, "active": False, "mode": "agent_queue"}
        with self._lock:
            current = self._workers.get(instance_id)
            if current and current[1].is_alive():
                return {"instance_id": instance_id, "active": True, "mode": "windows_adb"}
            stop_event = threading.Event()
            thread = threading.Thread(target=self._run, args=(instance_id, stop_event),
                                      name=f"monkey-adb-{instance_id[:8]}", daemon=True)
            self._workers[instance_id] = (stop_event, thread)
            thread.start()
        return {"instance_id": instance_id, "active": True, "mode": "windows_adb"}

    def stop(self, instance_id: str, timeout: float = 25.0) -> bool:
        with self._lock:
            worker = self._workers.get(instance_id)
            if not worker:
                return True
            worker[0].set()
        if worker[1] is not threading.current_thread():
            worker[1].join(timeout=timeout)
        return not worker[1].is_alive()

    def stop_all(self) -> None:
        with self._lock:
            workers = list(self._workers.values())
            for stop_event, _thread in workers:
                stop_event.set()
        for _stop_event, thread in workers:
            if thread is not threading.current_thread():
                thread.join(timeout=25.0)

    def active_instances(self) -> list[str]:
        with self._lock:
            return [key for key, (_event, thread) in self._workers.items() if thread.is_alive()]

    def _run(self, instance_id: str, stop_event: threading.Event) -> None:
        agent_id = f"{DIRECT_EXECUTOR_AGENT}:{socket.gethostname()}"
        record_execution_log(instance_id, "Direct ADB Runtime", "INFO",
                             "Windows host-side runtime worker started; no external Android agent is required.")
        while not stop_event.is_set():
            try:
                with connect() as db:
                    instance = db.execute("SELECT bot_enabled,status FROM android_instances WHERE id=?",
                                          (instance_id,)).fetchone()
                    task = db.execute("""SELECT id FROM automation_tasks WHERE instance_id=?
                        AND status='queued' AND available_at<=? ORDER BY created_at,id LIMIT 1""",
                        (instance_id, datetime.now(timezone.utc).isoformat())).fetchone()
                if not instance or not instance["bot_enabled"] or instance["status"] != "online":
                    break
                if task:
                    context = _claim_direct_task(task["id"], agent_id)
                    if not context:
                        stop_event.wait(0.4)
                        continue
                    try:
                        result = self.executor.execute(
                            context["task"], context["instance"], context["options"], stop_event
                        )
                        _finish_direct_task(task["id"], context, result)
                    except Exception as exc:
                        _block_direct_task(task["id"], str(exc), apply_cooldown=not stop_event.is_set())
                        record_execution_log(instance_id, CATALOG[context["task"]["routine_key"]][0],
                                             "WARN", f"Direct ADB routine blocked: {exc}")
                else:
                    # The app-level scheduler remains the sole queue producer.
                    # This worker only consumes tasks already made due for this slot.
                    stop_event.wait(2.0)
            except Exception as exc:
                log.exception("Direct ADB runtime worker failed for %s", instance_id)
                record_execution_log(instance_id, "Direct ADB Runtime", "ERROR", str(exc)[:800])
                stop_event.wait(3.0)
        record_execution_log(instance_id, "Direct ADB Runtime", "INFO", "Windows host-side runtime worker stopped.")


direct_runtime_manager = DirectRuntimeManager()


def start_direct_runtime(instance_id: str) -> dict:
    return direct_runtime_manager.start(instance_id)


def stop_direct_runtime(instance_id: str, timeout: float = 25.0) -> bool:
    return direct_runtime_manager.stop(instance_id, timeout=timeout)

