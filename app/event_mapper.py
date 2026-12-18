"""Vision Intelligence 7.0 safe event discovery and verified free-path map."""
from __future__ import annotations
import json, re
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any
from fastapi import APIRouter
router=APIRouter(tags=["vision-7-event-mapper"])
DATA=Path(__file__).resolve().parents[1]/"data"/"event_maps.json"
LOCK=RLock()
SAFE=("claim","free","check-in","check in","sign in","collect","red-dot","red dot")
PAID=("top-up","top up","pack","rebate","purchase","diamond","gem","recharge","buy","$","price")
def is_safe_event_action(label: str) -> bool:
    value=re.sub(r"\s+"," ",str(label or "").casefold()).strip()
    if not value or any(word in value for word in PAID): return False
    return any(word in value for word in SAFE)
def discover_safe_actions(regions: list[dict[str,Any]]) -> list[dict[str,Any]]:
    found=[]
    for region in regions or []:
        label=str(region.get("label") or region.get("text") or "")
        if not is_safe_event_action(label): continue
        try: x,y=int(region.get("x",region.get("left"))),int(region.get("y",region.get("top")))
        except (TypeError,ValueError): continue
        found.append({"button_label":label,"x":x,"y":y})
    return found
def record_verified_event_path(event_name: str, tab_sequence: list[str], button_label: str,
                               x: int,y: int, *, post_action_verified: bool,
                               active_instance_ids: list[str] | None=None) -> bool:
    if not post_action_verified or not is_safe_event_action(button_label): return False
    record={"event_name":str(event_name)[:100],"tab_sequence":[str(x)[:80] for x in tab_sequence[:12]],
      "button_label":button_label,"x":int(x),"y":int(y),
      "last_verified":datetime.now(timezone.utc).isoformat(),
      "fleet_instances":list(dict.fromkeys(str(x) for x in (active_instance_ids or [])))}
    with LOCK:
        try: rows=json.loads(DATA.read_text(encoding="utf-8"))
        except (OSError,ValueError): rows={"events":{}}
        rows.setdefault("events",{})[str(event_name).casefold()+"|"+button_label.casefold()]=record
        DATA.parent.mkdir(parents=True,exist_ok=True); tmp=DATA.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows,indent=2)+"\n",encoding="utf-8"); tmp.replace(DATA)
    return True
def get_event_map():
    try: return json.loads(DATA.read_text(encoding="utf-8")).get("events",{})
    except (OSError,ValueError): return {}
@router.get("/api/vision7/events")
def event_map_status(): return {"engine":"Vision Intelligence 7.0 Event Mapper","events":get_event_map(),"allowed_actions":list(SAFE)}
