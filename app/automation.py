"""Routine profile, queue, capacity, and screen telemetry routes."""
from __future__ import annotations
import base64
import binascii
import hashlib
import hmac
import json
import re
import unicodedata
from pathlib import Path
from datetime import datetime,timedelta,timezone
from typing import Any,Literal
from uuid import uuid4
from fastapi import APIRouter,HTTPException,Query,Request
from pydantic import BaseModel,Field
from .database import connect
from .alerts_webhook import send_discord_alert
from .network_guard import host_network_mode, probe_host_exit_ip

router=APIRouter(tags=["automation"])
NETWORK_REPORT_MAX_AGE_SECONDS=90
def now_dt(): return datetime.now(timezone.utc)
def stamp(): return now_dt().isoformat()

def refresh_host_network_guard():
    """Sync host egress health into slot reports; failed sticky-proxy probes revoke leases."""
    mode = host_network_mode()
    if mode == "manual":
        return {
            "mode": mode, "direct_pc_allowed": False, "sticky_proxy_configured": False,
            "host_network_status": "unverified", "host_exit_ip": None,
            "host_network_checked_at": None,
            "host_network_details": "Host direct mode is disabled; per-slot network reports remain required.",
        }
    report = probe_host_exit_ip(mode)
    connected = report.get("status") == "healthy" and bool(report.get("exit_ip"))
    checked_at = report.get("checked_at") or stamp()
    details = report.get("details") or ("Host egress verified." if connected else "Host egress verification failed.")
    with connect() as db:
        rows = db.execute("SELECT id FROM android_instances").fetchall()
        for row in rows:
            db.execute("""INSERT INTO network_guard_states(instance_id,connected,details,checked_at,updated_at)
                VALUES(?,?,?,?,?) ON CONFLICT(instance_id) DO UPDATE SET
                connected=excluded.connected,details=excluded.details,
                checked_at=excluded.checked_at,updated_at=excluded.updated_at""",
                (row["id"], int(connected), details, checked_at, stamp()))
        if not connected:
            db.execute("""UPDATE automation_tasks SET status='blocked',
                last_error='Host egress verification failed; network kill-switch revoked the task lease.',
                claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,updated_at=?
                WHERE status IN ('claimed','running')""", (checked_at,))
    return {
        "mode": mode, "direct_pc_allowed": mode == "direct_pc",
        "sticky_proxy_configured": mode == "sticky_proxy",
        "host_network_status": "healthy" if connected else "paused",
        "host_exit_ip": report.get("exit_ip") if connected else None,
        "host_network_checked_at": checked_at, "host_network_details": details,
    }

def parse_time(value):
    if not value: return None
    try:
        d=datetime.fromisoformat(value.replace("Z","+00:00"))
        return d.astimezone(timezone.utc) if d.tzinfo and d.utcoffset() is not None else None
    except (TypeError,ValueError): return None

CATALOG={
"daily_login_rewards":("Daily Login Rewards","Daily & Base",{"claim_available_only":True}),
"base_rewards":("Base Rewards","Daily & Base",{"claim_available_only":True}),
"quest_rewards":("Quest Rewards","Daily & Base",{"claim_available_only":True}),
"alliance_tasks":("Alliance Tasks","Daily & Base",{"respect_daily_cap":True}),
"building_upgrading":("Building Upgrading","Daily & Base",{"avoid_premium_speedups":True}),
"research":("Research","Daily & Base",{"avoid_premium_speedups":True}),
"talents":("Talents","Daily & Base",{"use_free_actions_only":True}),
"shield":("Shield","Daily & Base",{"auto_shield":False,"auto_shield_below_minutes":30}),
"hatch_special_ants":("Hatch Special Ants","Ants & Troops",{"free_hatchery_only":True,"block_diamond_spend":True}),
"train_ants":("Train Ants","Ants & Troops",{"avoid_premium_speedups":True}),
"heal_wounded":("Heal Wounded","Ants & Troops",{"healing_pool_only":True,"block_diamond_spend":True}),
"daisy":("Daisy","Ants & Troops",{"claim_free_rewards_only":True}),
"snail":("Snail","Ants & Troops",{"claim_available_only":True,"avoid_premium_purchases":True}),
"peanut":("Peanut","Ants & Troops",{"claim_free_rewards_only":True,"block_paid_actions":True}),
"pheromone":("Pheromone","Ants & Troops",{"claim_free_rewards_only":True,"respect_daily_cap":True}),
"gather_resources":("Gather Resources","World Map & Combat",{"collection_tile_guard":True,"skip_occupied_tiles":True}),
"collect_resources":("Collect Resources","World Map & Combat",{"claim_available_only":True}),
"mantis_gathering":("Mantis Gathering","World Map & Combat",{"prefer_empty_tiles":True}),
"hunt_predator":("Hunt Predator","World Map & Combat",{"respect_stamina_budget":True}),
"host_rally":("Host Rally","World Map & Combat",{"require_confirmation":True,"respect_stamina_budget":True}),
"join_rally":("Join Rally","World Map & Combat",{"require_confirmation":True,"respect_stamina_budget":True}),
"adventure":("Adventure","World Map & Combat",{"avoid_premium_purchases":True}),
"arena":("Arena","World Map & Combat",{"require_confirmation":True}),
"rank_rewards":("Rank Rewards","World Map & Combat",{"claim_available_only":True}),
"showdown_sweep":("Showdown Sweep","World Map & Combat",{"ocr_quest_preflight":True,"minimum_ocr_confidence":0.85}),
"dark_cavern":("Dark Cavern","World Map & Combat",{"require_confirmation":True,"avoid_premium_purchases":True}),
"in_game_quiz":("In-Game Quiz","World Map & Combat",{"verified_answer_lookup_only":True,"require_human_confirmation":True}),
}
DEFAULT_EXECUTION_RULES={
    "daily_sleep_window":{"enabled":False,"start_time":"23:00","end_time":"07:00"},
    "periodic_rest_break":{"enabled":False,"rest_minutes":15,"every_hours":4},
    "always_wake_for_shield":True,
    "action_pacing":{"min_seconds":0.5,"max_seconds":1.5},
    "auto_dismiss_popups_and_reconnect":False,
    "block_all_diamond_confirmation_prompts":True,
    "strict_occupied_tile_guard":True,
}

def safe_execution_rules(supplied):
    if not isinstance(supplied,dict):
        raise HTTPException(422,"execution_rules must be an object")
    unknown=set(supplied)-set(DEFAULT_EXECUTION_RULES)
    if unknown:
        raise HTTPException(422,"Unsupported execution rule(s): "+", ".join(sorted(unknown)))
    merged={key:(dict(value) if isinstance(value,dict) else value) for key,value in DEFAULT_EXECUTION_RULES.items()}
    for key,value in supplied.items():
        default=DEFAULT_EXECUTION_RULES[key]
        if isinstance(default,dict):
            if not isinstance(value,dict):
                raise HTTPException(422,key+" must be an object")
            extra=set(value)-set(default)
            if extra:
                raise HTTPException(422,"Unsupported "+key+" option(s): "+", ".join(sorted(extra)))
            merged[key].update(value)
        else:
            merged[key]=value
    sleep=merged["daily_sleep_window"]
    if not isinstance(sleep["enabled"],bool):
        raise HTTPException(422,"daily_sleep_window.enabled must be boolean")
    for field in ("start_time","end_time"):
        value=sleep[field]
        if not isinstance(value,str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",value):
            raise HTTPException(422,"daily_sleep_window."+field+" must use HH:MM")
    rest=merged["periodic_rest_break"]
    if not isinstance(rest["enabled"],bool):
        raise HTTPException(422,"periodic_rest_break.enabled must be boolean")
    for field,low,high in (("rest_minutes",5,60),("every_hours",1,12)):
        value=rest[field]
        if isinstance(value,bool) or not isinstance(value,int) or not low<=value<=high:
            raise HTTPException(422,"periodic_rest_break."+field+" is outside its supported range")
    if not isinstance(merged["always_wake_for_shield"],bool):
        raise HTTPException(422,"always_wake_for_shield must be boolean")
    pacing=merged["action_pacing"]
    low,high=pacing["min_seconds"],pacing["max_seconds"]
    for field,value in (("min_seconds",low),("max_seconds",high)):
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not 0.1<=float(value)<=10:
            raise HTTPException(422,"action_pacing."+field+" must be between 0.1 and 10 seconds")
        pacing[field]=float(value)
    if pacing["min_seconds"]>pacing["max_seconds"]:
        raise HTTPException(422,"action_pacing.min_seconds cannot exceed max_seconds")
    for key in ("auto_dismiss_popups_and_reconnect","block_all_diamond_confirmation_prompts","strict_occupied_tile_guard"):
        if not isinstance(merged[key],bool):
            raise HTTPException(422,key+" must be boolean")
    if merged["block_all_diamond_confirmation_prompts"] is not True:
        raise HTTPException(422,"Diamond confirmation prompts must remain blocked.")
    if merged["strict_occupied_tile_guard"] is not True:
        raise HTTPException(422,"Strict occupied-tile guard must remain enabled.")
    return merged

class RoutineRule(BaseModel):
    routine_key:str=Field(min_length=1,max_length=60)
    enabled:bool=False
    cooldown_hours:int=Field(default=24,ge=0,le=720)
    sub_options:dict[str,Any]=Field(default_factory=dict)
class RoutineUpdate(BaseModel):
    routines:list[RoutineRule]=Field(default_factory=list,max_length=27)
    execution_rules:dict[str,Any]|None=None
class ClaimInput(BaseModel):
    agent_id:str=Field(min_length=1,max_length=120)
    instance_id:str=Field(min_length=1,max_length=120)
    target_tile_id:str|None=Field(default=None,max_length=120)
    target_tile_occupied:bool|None=None
    preflight:dict[str,Any]=Field(default_factory=dict)
class AgentInput(BaseModel):
    agent_id:str=Field(min_length=1,max_length=120)
class FailInput(AgentInput):
    error:str=Field(min_length=1,max_length=1000)
class CompleteInput(AgentInput):
    result:dict[str,Any]=Field(default_factory=dict)
class HostMetrics(BaseModel):
    cpu_percent:float|None=Field(default=None,ge=0,le=100)
    ram_total_mb:int|None=Field(default=None,ge=0)
    ram_used_mb:int|None=Field(default=None,ge=0)
    active_ldplayer_slots:int=Field(default=0,ge=0,le=100000)
    max_ldplayer_slots:int=Field(default=0,ge=0,le=100000)
    active_avd_slots:int=Field(default=0,ge=0,le=100000)
    max_avd_slots:int=Field(default=0,ge=0,le=100000)
class ScreenFrame(BaseModel):
    frame_base64:str=Field(min_length=8,max_length=700000)
    mime_type:str
    screen_state:str=Field(min_length=1,max_length=80)
    width:int|None=Field(default=None,ge=1,le=4096)
    height:int|None=Field(default=None,ge=1,le=4096)
    captured_at:str|None=Field(default=None,max_length=40)
    recognized_at:str|None=Field(default=None,max_length=40)
class NetworkHealth(BaseModel):
    connected:bool
    details:str|None=Field(default=None,max_length=300)
    checked_at:str|None=Field(default=None,max_length=40)
class HostAlert(BaseModel):
    event_type:Literal['shield_auto_bubble_failed','emulator_slot_crash']
    instance_id:str|None=Field(default=None,max_length=120)
    details:str|None=Field(default=None,max_length=300)
class QuizLookupInput(BaseModel):
    question:str=Field(min_length=3,max_length=500)

QUIZ_ANSWER_BANK=Path(__file__).with_name('quiz_answers.json')

def find_nest(db,nest_id):
    row=db.execute("SELECT id,label,account_reference FROM accounts WHERE account_reference=? OR id=? LIMIT 1",(nest_id,nest_id)).fetchone()
    if not row: raise HTTPException(404,"Nest is not mirrored in Monkey Bot. Mirror the AccountMaster nest first.")
    return row

def safe_options(key,supplied):
    defaults=CATALOG[key][2]
    unknown=set(supplied)-set(defaults)
    if unknown: raise HTTPException(422,"Unsupported sub-option(s): "+", ".join(sorted(unknown)))
    merged=dict(defaults)
    for name,value in supplied.items():
        default=defaults[name]
        if isinstance(default,bool) and not isinstance(value,bool): raise HTTPException(422,name+" must be boolean")
        if isinstance(default,int) and not isinstance(default,bool):
            if isinstance(value,bool) or not isinstance(value,int): raise HTTPException(422,name+" must be integer")
            if name=="auto_shield_below_minutes" and not 1<=value<=1440: raise HTTPException(422,name+" must be 1–1440")
        if isinstance(default,float):
            if isinstance(value,bool) or not isinstance(value,(float,int)) or not .5<=float(value)<=1: raise HTTPException(422,name+" must be 0.5–1.0")
        merged[name]=value
    if key=="gather_resources" and (merged["collection_tile_guard"] is not True or merged["skip_occupied_tiles"] is not True):
        raise HTTPException(422,"Gather Resources must keep the occupied-tile safety guard enabled.")
    if key=="hatch_special_ants" and not all(merged[x] for x in ("free_hatchery_only","block_diamond_spend")):
        raise HTTPException(422,"Hatch Special Ants must remain free-only and block diamond spending.")
    if key=="heal_wounded" and not all(merged[x] for x in ("healing_pool_only","block_diamond_spend")):
        raise HTTPException(422,"Heal Wounded must use the Healing Pool and block diamond spending.")
    locked_options={
        "snail":("claim_available_only","avoid_premium_purchases"),
        "peanut":("claim_free_rewards_only","block_paid_actions"),
        "pheromone":("claim_free_rewards_only","respect_daily_cap"),
        "dark_cavern":("require_confirmation","avoid_premium_purchases"),
        "in_game_quiz":("verified_answer_lookup_only","require_human_confirmation"),
    }
    if key in locked_options and not all(merged[name] is True for name in locked_options[key]):
        raise HTTPException(422,"This routine's free-only and human-confirmation guardrails cannot be disabled.")
    return merged

def profile_data(db,nest_id,account):
    rows=db.execute("SELECT * FROM nest_routine_profiles WHERE nest_id=?",(nest_id,)).fetchall()
    stored={r["routine_key"]:r for r in rows}
    current=now_dt()
    routines=[]
    for key,(label,group,defaults) in CATALOG.items():
        row=stored.get(key); options=dict(defaults)
        enabled=False; cooldown=24; last=None; last_status=None
        if row:
            enabled=bool(row["enabled"]); cooldown=int(row["cooldown_hours"]); last=row["last_run_at"]; last_status=row["last_status"]
            try: options.update(json.loads(row["sub_options_json"] or "{}"))
            except (ValueError,TypeError): pass
        last_dt=parse_time(last); next_dt=last_dt+timedelta(hours=cooldown) if last_dt else None
        remaining=max(0,int((next_dt-current).total_seconds())) if next_dt else 0
        routines.append({"routine_key":key,"label":label,"group":group,"enabled":enabled,"sub_options":options,
            "cooldown_hours":cooldown,"last_run_at":last,"next_available_at":next_dt.isoformat() if next_dt else None,
            "remaining_seconds":remaining,"cooldown_state":"Cooldown" if remaining else "Ready","last_status":last_status})
    rules_row=db.execute("SELECT execution_rules_json FROM nest_execution_rules WHERE nest_id=?",(nest_id,)).fetchone()
    execution_rules={key:(dict(value) if isinstance(value,dict) else value) for key,value in DEFAULT_EXECUTION_RULES.items()}
    if rules_row:
        try:
            saved=json.loads(rules_row["execution_rules_json"] or "{}")
            execution_rules=safe_execution_rules(saved)
        except (ValueError,TypeError,HTTPException):
            pass
    return {"nest_id":nest_id,"nest_label":account["label"],"routine_count":len(routines),"routines":routines,"execution_rules":execution_rules}

def normalize_quiz_text(value:str)->str:
    value=unicodedata.normalize('NFKC',str(value or '')).casefold()
    value=re.sub(r"[^\w\s]"," ",value,flags=re.UNICODE)
    return " ".join(value.split())

def load_quiz_bank():
    try:
        data=json.loads(QUIZ_ANSWER_BANK.read_text(encoding='utf-8'))
        return data if isinstance(data,dict) and isinstance(data.get('entries'),list) else {"bank_status":"invalid","entries":[]}
    except (OSError,ValueError,TypeError):
        return {"bank_status":"unavailable","entries":[]}

@router.get("/api/quiz/status")
def quiz_bank_status():
    """Return bank coverage metadata without exposing question content."""
    bank = load_quiz_bank()
    verified_count = sum(
        1 for entry in bank.get('entries', [])
        if isinstance(entry, dict) and entry.get('verified') is True
    )
    return {
        "bank_status": bank.get("bank_status", "unknown"),
        "source": bank.get("source", "unknown"),
        "source_revision": bank.get("source_revision"),
        "verified_count": verified_count,
        "entry_count": len(bank.get("entries", [])),
        "require_human_confirmation": True,
    }


@router.post("/api/quiz/lookup")
def quiz_lookup(payload:QuizLookupInput):
    bank=load_quiz_bank(); needle=normalize_quiz_text(payload.question)
    verified_count = sum(
        1 for entry in bank.get('entries', [])
        if isinstance(entry, dict) and entry.get('verified') is True
    )
    if not needle or not bank.get('entries'):
        return {"matched":False,"status":"bank_empty" if not bank.get('entries') else "no_match","answer":None,
            "bank_status":bank.get('bank_status','unknown'),"verified_count":verified_count,
            "require_human_confirmation":True}
    matches=[]
    for entry in bank.get('entries',[]):
        if not isinstance(entry,dict) or entry.get('verified') is not True: continue
        candidates=[entry.get('question',''),*(entry.get('aliases') or [])]
        if needle in [normalize_quiz_text(value) for value in candidates if isinstance(value,str)]: matches.append(entry)
    if len(matches)!=1:
        return {"matched":False,"status":"ambiguous" if matches else "no_match","answer":None,
            "bank_status":bank.get('bank_status','unknown'),"verified_count":verified_count,
            "require_human_confirmation":True}
    match=matches[0]
    return {"matched":True,"status":"exact_match","question":match.get('question'),"answer":match.get('answer'),
        "verified":True,"source":match.get('source'),"bank_status":bank.get('bank_status','unknown'),
        "require_human_confirmation":True}

@router.get("/api/nests/{nest_id}/routines")
def get_routines(nest_id:str):
    with connect() as db: return profile_data(db,nest_id,find_nest(db,nest_id))

@router.put("/api/nests/{nest_id}/routines")
def put_routines(nest_id:str,payload:RoutineUpdate):
    seen=set()
    with connect() as db:
        account=find_nest(db,nest_id); ts=stamp()
        for rule in payload.routines:
            key=rule.routine_key
            if key not in CATALOG: raise HTTPException(422,"Unknown routine: "+key)
            if key in seen: raise HTTPException(422,"Duplicate routine: "+key)
            seen.add(key); options=safe_options(key,rule.sub_options)
            db.execute("""INSERT INTO nest_routine_profiles
                (nest_id,routine_key,enabled,sub_options_json,cooldown_hours,updated_at) VALUES(?,?,?,?,?,?)
                ON CONFLICT(nest_id,routine_key) DO UPDATE SET enabled=excluded.enabled,
                sub_options_json=excluded.sub_options_json,cooldown_hours=excluded.cooldown_hours,updated_at=excluded.updated_at""",
                (nest_id,key,int(rule.enabled),json.dumps(options,separators=(",",":")),rule.cooldown_hours,ts))
        if payload.execution_rules is not None:
            execution_rules=safe_execution_rules(payload.execution_rules)
            db.execute("""INSERT INTO nest_execution_rules(nest_id,execution_rules_json,updated_at)
                VALUES(?,?,?) ON CONFLICT(nest_id) DO UPDATE SET
                execution_rules_json=excluded.execution_rules_json,updated_at=excluded.updated_at""",
                (nest_id,json.dumps(execution_rules,separators=(",",":")),ts))
        return profile_data(db,nest_id,account)

@router.get("/api/tasks")
def get_tasks(status:str|None=Query(default=None),nest_id:str|None=None,limit:int=Query(default=80,ge=1,le=200)):
    allowed={"queued","claimed","running","completed","failed","blocked","cancelled"}
    if status and status not in allowed: raise HTTPException(422,"Invalid task status")
    sql="""SELECT t.*,a.label AS nest_label FROM automation_tasks t
        LEFT JOIN accounts a ON a.account_reference=t.nest_id OR a.id=t.nest_id"""
    clauses=[]; values=[]
    if status: clauses.append("t.status=?"); values.append(status)
    if nest_id: clauses.append("t.nest_id=?"); values.append(nest_id)
    if clauses: sql+=" WHERE "+" AND ".join(clauses)
    sql+=" ORDER BY t.created_at DESC LIMIT ?"; values.append(limit)
    with connect() as db: rows=db.execute(sql,values).fetchall()
    result=[]
    for row in rows:
        item=dict(row)
        try: item["payload"]=json.loads(item.pop("payload_json") or "{}")
        except (ValueError,TypeError): item["payload"]={}
        result.append(item)
    return result

@router.post("/api/tasks/{task_id}/claim")
def claim_task(task_id:str,payload:ClaimInput):
    refresh_host_network_guard()
    current=now_dt(); blocked=None; result=None
    with connect() as db:
        task=db.execute("SELECT * FROM automation_tasks WHERE id=?",(task_id,)).fetchone()
        if not task: raise HTTPException(404,"Task not found")
        if task["status"]!="queued": raise HTTPException(409,"Task is not queued")
        due=parse_time(task["available_at"])
        if due and due>current: raise HTTPException(409,"Task is waiting for retry window")
        if task["instance_id"]!=payload.instance_id: raise HTTPException(409,"Task belongs to a different emulator instance")
        assigned=db.execute("SELECT status,bot_enabled FROM android_instances WHERE id=?",(payload.instance_id,)).fetchone()
        if not assigned or assigned["status"]!="online": raise HTTPException(409,"Assigned emulator is not online")
        if not assigned["bot_enabled"]: raise HTTPException(409,"Monkey Bot is stopped for this emulator slot.")
        network=db.execute("SELECT connected,checked_at FROM network_guard_states WHERE instance_id=?",(payload.instance_id,)).fetchone()
        network_checked=parse_time(network["checked_at"]) if network else None
        network_age=(current-network_checked).total_seconds() if network_checked else None
        if not network or not network["connected"] or network_age is None or network_age < 0 or network_age > NETWORK_REPORT_MAX_AGE_SECONDS:
            raise HTTPException(409,"Network guard is not freshly verified healthy; slot tasks remain paused.")
        rule=db.execute("SELECT * FROM nest_routine_profiles WHERE nest_id=? AND routine_key=?",(task["nest_id"],task["routine_key"])).fetchone()
        if not rule or not rule["enabled"]: raise HTTPException(409,"Routine is disabled or missing")
        last=parse_time(rule["last_run_at"])
        if last and current<last+timedelta(hours=int(rule["cooldown_hours"])): raise HTTPException(409,"Routine cooldown has not elapsed")
        opts=dict(CATALOG[task["routine_key"]][2])
        try: opts.update(json.loads(rule["sub_options_json"] or "{}"))
        except (ValueError,TypeError): pass
        if task["routine_key"]=="gather_resources" and opts.get("collection_tile_guard",True):
            if not payload.target_tile_id or payload.target_tile_occupied is None: raise HTTPException(409,"Tile preflight requires tile ID and verified occupancy")
            if payload.target_tile_occupied: blocked="Occupied tile blocked by collection tile guard."
        if task["routine_key"]=="dark_cavern" and opts.get("require_confirmation",True) and payload.preflight.get("operator_confirmed") is not True:
            blocked="Dark Cavern requires explicit operator confirmation before the task can be claimed."
        if task["routine_key"]=="showdown_sweep" and opts.get("ocr_quest_preflight",True):
            p=payload.preflight; score=p.get("ocr_confidence")
            if p.get("quest_visible") is not True or p.get("sweep_available") is not True or isinstance(score,bool) or not isinstance(score,(int,float)) or float(score)<float(opts["minimum_ocr_confidence"]):
                blocked="Showdown OCR preflight did not verify quest visibility, sweep availability, and confidence."
        ts=current.isoformat()
        if blocked:
            db.execute("UPDATE automation_tasks SET status='blocked',last_error=?,updated_at=? WHERE id=?",(blocked,ts,task_id))
        else:
            lease=(current+timedelta(minutes=5)).isoformat()
            db.execute("UPDATE automation_tasks SET status='claimed',claimed_by=?,claimed_at=?,lease_expires_at=?,attempt_count=attempt_count+1,updated_at=? WHERE id=?",
                (payload.agent_id,ts,lease,ts,task_id))
            row=db.execute("SELECT * FROM automation_tasks WHERE id=?",(task_id,)).fetchone()
            result={**dict(row),"claim":payload.dict(),"payload":json.loads(row["payload_json"] or "{}")}
    if blocked: raise HTTPException(409,blocked)
    return result

@router.post("/api/tasks/{task_id}/heartbeat")
def task_heartbeat(task_id:str,payload:AgentInput):
    refresh_host_network_guard()
    current=now_dt(); lease=(current+timedelta(minutes=5)).isoformat(); error=None
    with connect() as db:
        task=db.execute("SELECT instance_id,status,claimed_by FROM automation_tasks WHERE id=?",(task_id,)).fetchone()
        if not task or task["status"] not in ("claimed","running") or task["claimed_by"]!=payload.agent_id:
            error="Task lease is missing or owned by another agent"
        else:
            slot=db.execute("SELECT bot_enabled FROM android_instances WHERE id=?",(task["instance_id"],)).fetchone()
            if not slot or not slot["bot_enabled"]:
                db.execute("""UPDATE automation_tasks SET status='cancelled',last_error='Monkey Bot stopped; task lease revoked.',
                    claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,updated_at=? WHERE id=?""",
                    (current.isoformat(),task_id))
                error="Monkey Bot was stopped for this slot; the task lease was cancelled."
            else:
                network=db.execute("SELECT connected,checked_at FROM network_guard_states WHERE instance_id=?",(task["instance_id"],)).fetchone()
                checked=parse_time(network["checked_at"]) if network else None
                age=(current-checked).total_seconds() if checked else None
                if not network or not network["connected"] or age is None or age < 0 or age > NETWORK_REPORT_MAX_AGE_SECONDS:
                    db.execute("""UPDATE automation_tasks SET status='blocked',last_error='Network guard is disconnected or stale; task lease revoked.',
                        claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,updated_at=? WHERE id=?""",(current.isoformat(),task_id))
                    error="Network guard is disconnected or stale; the task lease was revoked."
                else:
                    db.execute("UPDATE automation_tasks SET lease_expires_at=?,updated_at=? WHERE id=?",
                        (lease,current.isoformat(),task_id))
    if error: raise HTTPException(409,error)
    return {"task_id":task_id,"lease_expires_at":lease}

@router.post("/api/tasks/{task_id}/complete")
def task_complete(task_id:str,payload:CompleteInput):
    ts=stamp()
    with connect() as db:
        task=db.execute("SELECT * FROM automation_tasks WHERE id=?",(task_id,)).fetchone()
        if not task: raise HTTPException(404,"Task not found")
        if task["status"] not in ("claimed","running") or task["claimed_by"]!=payload.agent_id: raise HTTPException(409,"Only lease owner can complete this task")
        db.execute("UPDATE automation_tasks SET status='completed',completed_at=?,updated_at=?,lease_expires_at=NULL,payload_json=? WHERE id=?",
            (ts,ts,json.dumps({"source":"routine_scheduler","result":payload.result}),task_id))
        db.execute("UPDATE nest_routine_profiles SET last_run_at=?,last_status='completed',updated_at=? WHERE nest_id=? AND routine_key=?",
            (ts,ts,task["nest_id"],task["routine_key"]))
        return dict(db.execute("SELECT * FROM automation_tasks WHERE id=?",(task_id,)).fetchone())

@router.post("/api/tasks/{task_id}/fail")
def task_fail(task_id:str,payload:FailInput):
    ts=now_dt()
    with connect() as db:
        task=db.execute("SELECT * FROM automation_tasks WHERE id=?",(task_id,)).fetchone()
        if not task: raise HTTPException(404,"Task not found")
        if task["status"] not in ("claimed","running") or task["claimed_by"]!=payload.agent_id: raise HTTPException(409,"Only lease owner can fail this task")
        terminal=int(task["attempt_count"])>=int(task["max_attempts"])
        retry=(ts+timedelta(seconds=min(900,30*2**max(0,int(task["attempt_count"])-1)))).isoformat()
        db.execute("UPDATE automation_tasks SET status=?,last_error=?,available_at=?,updated_at=?,claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL WHERE id=?",
            ("failed" if terminal else "queued",payload.error,retry,ts.isoformat(),task_id))
        return dict(db.execute("SELECT * FROM automation_tasks WHERE id=?",(task_id,)).fetchone())

def _queue_enabled_routines_for_slot(db, instance_id: str, nest_id: str, current=None) -> int:
    current = (current or now_dt()).astimezone(timezone.utc)
    ts = current.isoformat()
    profiles = db.execute(
        "SELECT * FROM nest_routine_profiles WHERE nest_id=? AND enabled=1 ORDER BY updated_at",
        (nest_id,),
    ).fetchall()
    queued = 0
    for profile in profiles:
        if profile["routine_key"] == "in_game_quiz":
            continue
        last = parse_time(profile["last_run_at"])
        if last and current < last + timedelta(hours=int(profile["cooldown_hours"])):
            continue
        active = db.execute("""SELECT id FROM automation_tasks
            WHERE nest_id=? AND routine_key=? AND status IN ('queued','claimed','running') LIMIT 1""",
            (nest_id, profile["routine_key"]),
        ).fetchone()
        if active:
            continue
        db.execute("""INSERT INTO automation_tasks
            (id,nest_id,routine_key,instance_id,status,payload_json,attempt_count,max_attempts,
             created_at,updated_at,available_at)
            VALUES(?,?,?,?, 'queued',?,0,3,?,?,?)""",
            (str(uuid4()), nest_id, profile["routine_key"], instance_id,
             json.dumps({"source":"manual_start_bot","execution_mode":"queue_only"}),
             ts, ts, ts),
        )
        queued += 1
    return queued


@router.post("/api/instances/{instance_id}/start-bot")
def start_bot(instance_id: str):
    """Enable this slot and immediately queue its assigned nest's due Matrix routines."""
    host = refresh_host_network_guard()
    current = now_dt()
    with connect() as db:
        instance = db.execute("SELECT id,name,status FROM android_instances WHERE id=?",
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, "Android instance not found")
        if instance["status"] != "online":
            raise HTTPException(409, "Start Bot requires an online emulator slot.")
        assignment = db.execute("""SELECT a.account_id,ac.account_reference,ac.id AS canonical_account_id
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            WHERE a.instance_id=? AND a.released_at IS NULL ORDER BY a.assigned_at DESC LIMIT 1""",
            (instance_id,),
        ).fetchone()
        if not assignment:
            raise HTTPException(409, "Assign an AccountMaster nest to this emulator before starting its bot.")
        nest_id = assignment["account_reference"] or assignment["canonical_account_id"]
        if host["mode"] != "manual" and host["host_network_status"] != "healthy":
            raise HTTPException(409, "Host network verification failed; the network kill-switch is holding this slot paused.")
        network = db.execute("SELECT connected,checked_at FROM network_guard_states WHERE instance_id=?",
                             (instance_id,)).fetchone()
        checked = parse_time(network["checked_at"]) if network else None
        age = (current - checked).total_seconds() if checked else None
        if not network or not network["connected"] or age is None or age < 0 or age > NETWORK_REPORT_MAX_AGE_SECONDS:
            raise HTTPException(409, "Network Guard is not freshly healthy for this slot; tasks remain paused.")
        db.execute("UPDATE android_instances SET bot_enabled=1,updated_at=? WHERE id=?",
                   (stamp(), instance_id))
        queued = _queue_enabled_routines_for_slot(db, instance_id, nest_id, current)
        enabled = db.execute("SELECT COUNT(*) FROM nest_routine_profiles WHERE nest_id=? AND enabled=1",
                             (nest_id,)).fetchone()[0]
    return {
        "instance_id": instance_id, "instance_name": instance["name"],
        "bot_enabled": True, "nest_id": nest_id, "enabled_routines": enabled,
        "queued_tasks": queued, "status": "started", "execution_mode": "queue_only",
        "message": "Eligible routines were queued. A connected Android execution agent is required to perform game UI actions.",
    }


@router.post("/api/instances/{instance_id}/stop-bot")
def stop_bot(instance_id: str):
    """Disable future queueing and cancel outstanding slot work/revoke leases."""
    ts = stamp()
    with connect() as db:
        instance = db.execute("SELECT id,name FROM android_instances WHERE id=?",
                               (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, "Android instance not found")
        db.execute("UPDATE android_instances SET bot_enabled=0,updated_at=? WHERE id=?",
                   (ts, instance_id))
        cursor = db.execute("""UPDATE automation_tasks SET status='cancelled',last_error=?,
            claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,updated_at=?
            WHERE instance_id=? AND status IN ('queued','claimed','running')""",
            ("Monkey Bot stopped by operator; any active lease was revoked.", ts, instance_id))
        cancelled = cursor.rowcount
    return {"instance_id":instance_id,"instance_name":instance["name"],
            "bot_enabled":False,"cancelled_tasks":cancelled,"status":"stopped"}


@router.post("/api/instances/{instance_id}/network-health")
def post_network_health(instance_id:str,payload:NetworkHealth,request:Request):
    auth=request.headers.get('authorization','')
    if not auth.startswith('Bearer '): raise HTTPException(401,'Instance bearer token required')
    supplied=hashlib.sha256(auth[7:].encode()).hexdigest(); ts=now_dt()
    checked=ts.isoformat()
    with connect() as db:
        instance=db.execute('SELECT name,heartbeat_token_hash FROM android_instances WHERE id=?',(instance_id,)).fetchone()
        if not instance: raise HTTPException(404,'Instance not found')
        if not instance['heartbeat_token_hash'] or not hmac.compare_digest(supplied,instance['heartbeat_token_hash']):
            raise HTTPException(401,'Invalid instance bearer token')
        previous=db.execute('SELECT connected FROM network_guard_states WHERE instance_id=?',(instance_id,)).fetchone()
        db.execute('''INSERT INTO network_guard_states(instance_id,connected,details,checked_at,updated_at)
            VALUES(?,?,?,?,?) ON CONFLICT(instance_id) DO UPDATE SET connected=excluded.connected,
            details=excluded.details,checked_at=excluded.checked_at,updated_at=excluded.updated_at''',
            (instance_id,int(payload.connected),payload.details,checked,stamp()))
        db.execute('UPDATE android_instances SET runtime_seen_at=?,updated_at=? WHERE id=?',(checked,stamp(),instance_id))
        if not payload.connected:
            db.execute("""UPDATE automation_tasks SET status='blocked',last_error='Network guard disconnected; task lease revoked.',
                claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,updated_at=?
                WHERE instance_id=? AND status IN ('claimed','running')""",(checked,instance_id))
    newly_paused=not payload.connected and (not previous or bool(previous['connected']))
    delivery=None
    if newly_paused:
        delivery=send_discord_alert('network_guard_paused',instance_name=instance['name'],details=payload.details or 'The slot reported that its network connection is down. Task claims are paused.')
    return {"instance_id":instance_id,"connected":payload.connected,"status":"healthy" if payload.connected else "paused",
        "task_execution_paused":not payload.connected,"task_execution":"eligible" if payload.connected else "paused",
        "checked_at":checked,"alert":delivery}

@router.get("/api/network/status")
def network_status():
    host = refresh_host_network_guard()
    with connect() as db:
        rows=db.execute('''SELECT i.id,i.name,i.host_id,i.status AS instance_status,n.connected,n.details,n.checked_at
            FROM android_instances i LEFT JOIN network_guard_states n ON n.instance_id=i.id ORDER BY i.name''').fetchall()
    slots=[]
    for row in rows:
        data=dict(row); connected=None if data['connected'] is None else bool(data['connected'])
        checked=parse_time(data.get("checked_at")); age=(now_dt()-checked).total_seconds() if checked else None
        stale=age is None or age < 0 or age > NETWORK_REPORT_MAX_AGE_SECONDS
        effective="unknown" if connected is None or stale else ("healthy" if connected else "paused")
        data.update({"connected":connected,"report_age_seconds":int(age) if age is not None and age >= 0 else None,
            "report_stale":stale,"guard_status":effective,"task_execution_paused":effective != "healthy"})
        slots.append(data)
    for slot in slots:
        slot["guard_mode"] = host["mode"] if host["mode"] != "manual" else "per_slot_report"
    return {
        "slots": slots,
        "mode": host["mode"],
        "direct_pc_allowed": host["direct_pc_allowed"],
        "sticky_proxy_configured": host["sticky_proxy_configured"],
        "host_network_status": host["host_network_status"],
        "host_exit_ip": host["host_exit_ip"],
        "host_network_checked_at": host["host_network_checked_at"],
        "host_network_details": host["host_network_details"],
        "summary": {
            "total": len(slots),
            "healthy": sum(s["guard_status"] == "healthy" for s in slots),
            "paused": sum(s["guard_status"] == "paused" for s in slots),
            "unverified": sum(s["guard_status"] == "unknown" for s in slots),
        },
    }

@router.post("/api/hosts/{host_id}/alerts")
def host_alert(host_id:str,payload:HostAlert,request:Request):
    with connect() as db:
        verify_host(db,host_id,request)
        host=db.execute('SELECT name FROM compute_hosts WHERE id=?',(host_id,)).fetchone()
        instance=None
        if payload.instance_id:
            instance=db.execute('SELECT name,host_id FROM android_instances WHERE id=?',(payload.instance_id,)).fetchone()
            if not instance or instance['host_id']!=host_id: raise HTTPException(404,'Instance is not attached to this host')
    title='Shield (Auto-Bubble) Failed' if payload.event_type=='shield_auto_bubble_failed' else 'Emulator Slot Crash'
    delivery=send_discord_alert(payload.event_type,host_name=host['name'],instance_name=instance['name'] if instance else None,details=payload.details or '')
    return {"accepted":True,"event_type":payload.event_type,"delivery":delivery}

@router.post("/api/alerts/test")
def test_discord_alert():
    delivery=send_discord_alert('test_alert',details='Test alert from the Swarm Command Monkey Bot console.')
    return {"accepted":True,"delivery":delivery}

@router.get("/api/host/capacity")
def get_capacity():
    with connect() as db:
        rows=db.execute("""SELECT h.id,h.name,h.status,h.capacity_slots,h.active_guests,
            m.cpu_percent,m.ram_total_mb,m.ram_used_mb,m.active_ldplayer_slots,m.max_ldplayer_slots,
            m.active_avd_slots,m.max_avd_slots,m.recorded_at FROM compute_hosts h
            LEFT JOIN host_metrics m ON m.host_id=h.id ORDER BY h.name""").fetchall()
    hosts=[dict(r) for r in rows]
    cpu=[r["cpu_percent"] for r in hosts if r["cpu_percent"] is not None]
    return {"hosts":hosts,"summary":{"host_count":len(hosts),"cpu_percent_avg":round(sum(cpu)/len(cpu),1) if cpu else None,
        "active_slots":sum(r["active_guests"] or 0 for r in hosts),"max_slots":sum(r["capacity_slots"] or 0 for r in hosts),
        "active_ldplayer_slots":sum(r["active_ldplayer_slots"] or 0 for r in hosts),
        "max_ldplayer_slots":sum(r["max_ldplayer_slots"] or 0 for r in hosts),
        "active_avd_slots":sum(r["active_avd_slots"] or 0 for r in hosts),
        "max_avd_slots":sum(r["max_avd_slots"] or 0 for r in hosts)}}

def verify_host(db,host_id,request):
    auth=request.headers.get("authorization","")
    if not auth.startswith("Bearer "): raise HTTPException(401,"Host bearer token required")
    row=db.execute("SELECT heartbeat_token_hash FROM compute_hosts WHERE id=?",(host_id,)).fetchone()
    if not row: raise HTTPException(404,"Host not found")
    supplied=hashlib.sha256(auth[7:].encode()).hexdigest()
    if not row["heartbeat_token_hash"] or not hmac.compare_digest(supplied,row["heartbeat_token_hash"]): raise HTTPException(401,"Invalid host bearer token")

@router.post("/api/hosts/{host_id}/metrics")
def post_metrics(host_id:str,payload:HostMetrics,request:Request):
    if payload.ram_total_mb is not None and payload.ram_used_mb is not None and payload.ram_used_mb>payload.ram_total_mb: raise HTTPException(422,"RAM used cannot exceed total")
    if payload.active_ldplayer_slots>payload.max_ldplayer_slots or payload.active_avd_slots>payload.max_avd_slots: raise HTTPException(422,"Active emulator slots cannot exceed maximum")
    ts=stamp()
    with connect() as db:
        verify_host(db,host_id,request)
        db.execute("""INSERT INTO host_metrics(host_id,cpu_percent,ram_total_mb,ram_used_mb,active_ldplayer_slots,max_ldplayer_slots,active_avd_slots,max_avd_slots,recorded_at)
            VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(host_id) DO UPDATE SET cpu_percent=excluded.cpu_percent,
            ram_total_mb=excluded.ram_total_mb,ram_used_mb=excluded.ram_used_mb,
            active_ldplayer_slots=excluded.active_ldplayer_slots,max_ldplayer_slots=excluded.max_ldplayer_slots,
            active_avd_slots=excluded.active_avd_slots,max_avd_slots=excluded.max_avd_slots,recorded_at=excluded.recorded_at""",
            (host_id,payload.cpu_percent,payload.ram_total_mb,payload.ram_used_mb,payload.active_ldplayer_slots,payload.max_ldplayer_slots,
             payload.active_avd_slots,payload.max_avd_slots,ts))
        db.execute("UPDATE compute_hosts SET status='ready',last_seen_at=?,updated_at=? WHERE id=?",(ts,ts,host_id))
    return {"host_id":host_id,"recorded_at":ts,"status":"accepted"}

@router.post("/api/instances/{instance_id}/screen")
def post_screen(instance_id:str,payload:ScreenFrame,request:Request):
    if payload.mime_type not in ("image/jpeg","image/webp"): raise HTTPException(415,"Only JPEG and WebP thumbnails are accepted")
    try: frame=base64.b64decode(payload.frame_base64,validate=True)
    except (binascii.Error,ValueError) as exc: raise HTTPException(422,"Invalid frame_base64") from exc
    if not frame or len(frame)>512*1024: raise HTTPException(413,"Frame must be at most 512 KiB")
    valid=frame.startswith(b"\xff\xd8\xff") if payload.mime_type=="image/jpeg" else len(frame)>=12 and frame[:4]==b"RIFF" and frame[8:12]==b"WEBP"
    if not valid: raise HTTPException(415,"Frame signature does not match MIME type")
    auth=request.headers.get("authorization","")
    if not auth.startswith("Bearer "): raise HTTPException(401,"Instance bearer token required")
    token_hash=hashlib.sha256(auth[7:].encode()).hexdigest(); ts=payload.captured_at or stamp()
    with connect() as db:
        inst=db.execute("SELECT heartbeat_token_hash FROM android_instances WHERE id=?",(instance_id,)).fetchone()
        if not inst: raise HTTPException(404,"Instance not found")
        if not inst["heartbeat_token_hash"] or not hmac.compare_digest(token_hash,inst["heartbeat_token_hash"]): raise HTTPException(401,"Invalid instance bearer token")
        db.execute("""INSERT INTO instance_screen_frames(instance_id,frame,mime_type,screen_state,width,height,captured_at,recognized_at)
            VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(instance_id) DO UPDATE SET frame=excluded.frame,mime_type=excluded.mime_type,
            screen_state=excluded.screen_state,width=excluded.width,height=excluded.height,captured_at=excluded.captured_at,recognized_at=excluded.recognized_at""",
            (instance_id,frame,payload.mime_type,payload.screen_state,payload.width,payload.height,ts,payload.recognized_at))
        db.execute("UPDATE android_instances SET runtime_seen_at=?,updated_at=? WHERE id=?",(ts,stamp(),instance_id))
    return {"instance_id":instance_id,"captured_at":ts,"screen_state":payload.screen_state}

@router.get("/api/instances/{instance_id}/screen")
def get_screen(instance_id:str):
    with connect() as db:
        row=db.execute("""SELECT f.frame,f.mime_type,f.screen_state,f.width,f.height,f.captured_at,f.recognized_at,i.name
            FROM instance_screen_frames f JOIN android_instances i ON i.id=f.instance_id WHERE f.instance_id=?""",(instance_id,)).fetchone()
    if not row: raise HTTPException(404,"No screen frame has been reported by this agent")
    return {"instance_id":instance_id,"instance_name":row["name"],"mime_type":row["mime_type"],"screen_state":row["screen_state"],
        "width":row["width"],"height":row["height"],"captured_at":row["captured_at"],"recognized_at":row["recognized_at"],
        "frame_base64":base64.b64encode(row["frame"]).decode("ascii")}
