"""Vision Intelligence 7.0 threat reflex monitor with inventory-only shield safety."""
from __future__ import annotations
import json, logging, os, re, time, urllib.request
from pathlib import Path
from typing import Any, Callable
from fastapi import APIRouter
router=APIRouter(tags=["vision-7-threat"])
log=logging.getLogger(__name__)
DATA=Path(__file__).resolve().parents[1]/"data"/"vision7_threat_profiles.json"
_last_alert_at: dict[str,float] = {}
_SIGNATURES=("incoming scout","scouted","rally incoming","rally against you","under attack","incoming attack","attack warning","enemy march")
def detect_threat(frame_text: str, edge_flash: bool=False, alert_indicator: bool=False) -> dict[str,Any]:
    text=str(frame_text or "").casefold()
    signature=next((s for s in _SIGNATURES if s in text),None) or ("attack_edge_flash" if edge_flash else None)
    confirmed=bool(signature and (alert_indicator or edge_flash or any(x in text for x in ("incoming","under attack","rally"))))
    return {"threat_confirmed":confirmed,"signature":signature,"edge_flash":bool(edge_flash),"alert_indicator":bool(alert_indicator)}
def _load_profiles():
    try: return json.loads(DATA.read_text(encoding="utf-8"))
    except (OSError,ValueError): return {}
def _discord_alert(message: str):
    url=os.getenv("VISION7_DISCORD_WEBHOOK_URL","").strip()
    if not url: log.warning("Vision 7.0 CRITICAL threat alert: Discord webhook is not configured."); return False
    body=json.dumps({"content":message[:1800]}).encode()
    req=urllib.request.Request(url,data=body,headers={"Content-Type":"application/json"},method="POST")
    try:
        with urllib.request.urlopen(req,timeout=8): return True
    except Exception as exc:
        log.error("Vision 7.0 threat webhook failed: %s",str(exc)[:160]); return False
def handle_threat(instance_id: str, frame_text: str, profile: dict[str,Any], *,
                  edge_flash: bool=False, alert_indicator: bool=False,
                  pause_routines: Callable[[str],Any] | None=None,
                  recall_marches: Callable[[str],Any] | None=None,
                  shield_timer_active: bool=False,
                  webhook: Callable[[str],Any] | None=None) -> dict[str,Any]:
    detected=detect_threat(frame_text,edge_flash,alert_indicator)
    if not detected["threat_confirmed"]: return {**detected,"actions":[]}
    actions=[]
    if pause_routines: pause_routines(instance_id); actions.append("non_critical_routines_paused")
    if profile.get("auto_recall_on_attack") and recall_marches:
        try:
            recalled=recall_marches(instance_id)
            actions.append("exposed_marches_recalled" if recalled is True else "march_recall_not_verified_no_tap")
        except Exception as exc:
            log.warning("Vision 7.0 guarded march recall did not complete for %s: %s",instance_id,str(exc)[:160])
            actions.append("march_recall_failed_no_unverified_tap")
    # Peace Shields remain inventory-only. Never spend/activate one autonomously.
    if profile.get("auto_shield_on_attack") and not shield_timer_active:
        actions.append("shield_activation_blocked_inventory_only_manual_action_required")
    now=time.monotonic()
    should_alert=now-_last_alert_at.get(str(instance_id),0.0) >= 60.0
    log.critical("Vision 7.0 CRITICAL threat detected for instance %s (%s)",instance_id,detected["signature"])
    if should_alert:
        alert=f"🚨 CRITICAL — Ant Legion threat detected on {instance_id}: {detected['signature']}. Routines paused; inspect exposed marches and Peace Shield inventory."
        sent=(webhook or _discord_alert)(alert)
        _last_alert_at[str(instance_id)]=now
        actions.append("discord_alert_sent" if sent else "discord_alert_not_confirmed")
    else:
        actions.append("duplicate_alert_suppressed")
    return {**detected,"actions":actions,"severity":"CRITICAL"}
@router.get("/api/vision7/threat/status")
def threat_status(): return {"engine":"Vision Intelligence 7.0 Threat Guard","profiles":_load_profiles(),"shield_policy":"inventory_only_manual_activation"}
@router.post("/api/vision7/threat/profile/{instance_id}")
def set_threat_profile(instance_id: str, payload: dict):
    current=_load_profiles()
    current[instance_id]={"auto_recall_on_attack":bool(payload.get("auto_recall_on_attack",False)),
      "auto_shield_on_attack":bool(payload.get("auto_shield_on_attack",False))}
    DATA.parent.mkdir(parents=True,exist_ok=True); DATA.write_text(json.dumps(current,indent=2)+"\n",encoding="utf-8")
    return {"instance_id":instance_id,"profile":current[instance_id],"shield_policy":"inventory_only_manual_activation"}
