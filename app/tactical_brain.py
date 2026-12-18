"""Vision Intelligence 7.0 tactical resource and march prioritizer."""
from __future__ import annotations
import re
from typing import Any
from fastapi import APIRouter, HTTPException
from .database import connect
router=APIRouter(tags=["vision-7-tactical"])
RESOURCES=("Food","Water","Leaves","Soil","Honeydew")
def _number(value: str) -> int:
    raw=value.replace(",","").strip().upper()
    mult=1
    if raw.endswith("K"): mult=1_000; raw=raw[:-1]
    elif raw.endswith("M"): mult=1_000_000; raw=raw[:-1]
    elif raw.endswith("B"): mult=1_000_000_000; raw=raw[:-1]
    return int(float(raw)*mult)
def extract_telemetry(text: str) -> dict[str,Any]:
    balances={}
    for name in RESOURCES:
        match=re.search(rf"\b{name}\s*[:：]?\s*([\d,.]+\s*[KMB]?)",text,re.I)
        if match:
            try: balances[name]=_number(match.group(1))
            except ValueError: pass
    queen=re.search(r"Queen\s*(?:Lv\.?|Level)?\s*[:#]?\s*(\d+)",text,re.I)
    req={}
    requirement_block=re.search(r"(?:next\s+)?(?:Queen\s+)?upgrade\s+requirements?\s*[:：]?([^\n]+)",text,re.I)
    requirement_text=requirement_block.group(1) if requirement_block else text
    for name in RESOURCES:
        match=re.search(rf"\b{name}\s*[:：]?\s*([\d,.]+\s*[KMB]?)",requirement_text,re.I)
        if match:
            try: req[name]=_number(match.group(1))
            except ValueError: pass
    slots=re.search(r"(?:March\s+Queue|March|Queue)\s*(?:slots?)?\s*[:：]?\s*(\d+)\s*/\s*(\d+)",text,re.I)
    return {"balances":balances,"queen_level":int(queen.group(1)) if queen else None,
      "upgrade_requirements":req,"march_slots":{"used":int(slots.group(1)),"total":int(slots.group(2))} if slots else None}
def extract_gathering_tiles(text: str) -> list[dict[str,Any]]:
    """Extract only OCR-described resource tiles with an explicit level."""
    found=[]
    for index,line in enumerate(str(text or "").splitlines()):
        resource=next((name for name in RESOURCES if re.search(rf"\b{name}\b",line,re.I)),None)
        level=re.search(r"\b(?:Lv\.?|Level)\s*(\d+)\b",line,re.I)
        if not resource or not level: continue
        lowered=line.casefold()
        if re.search(r"(?<!un)\boccupied\b|alliance member|claimed by ally",lowered): continue
        tile_id=f"{resource.casefold()}-level-{level.group(1)}-{index}"
        found.append({"id":tile_id,"resource":resource,"level":int(level.group(1)),
          "level_weight":float(level.group(1)),"occupied_by_alliance":False,"ocr_line":line[:180]})
    return found

def choose_bottleneck(balances: dict[str,int], requirements: dict[str,int]) -> str | None:
    ratios={name:max(0.0,(need-balances.get(name,0))/need) for name,need in requirements.items() if need>0}
    return max(ratios,key=ratios.get) if ratios else None
def rank_gathering_targets(balances: dict[str,int], requirements: dict[str,int],
                           tiles: list[dict[str,Any]], occupied_by_alliance: set[str] | None=None) -> list[dict[str,Any]]:
    occupied=occupied_by_alliance or set()
    ranked=[]
    for tile in tiles:
        tile_id=str(tile.get("id") or tile.get("coordinates") or "")
        resource=str(tile.get("resource") or "").title()
        if not tile_id or tile_id in occupied or tile.get("occupied_by_alliance") or tile.get("occupied_by") or tile.get("alliance_member"): continue
        need=int(requirements.get(resource,0) or 0)
        if need<=0: continue
        deficit=max(0,(need-int(balances.get(resource,0) or 0))/need)
        level=max(0.0,float(tile.get("level_weight",tile.get("level",1)) or 1))
        ranked.append({**tile,"score":round(deficit*level,6),"deficit_ratio":round(deficit,6)})
    return sorted(ranked,key=lambda x:x["score"],reverse=True)
def parse_event_phase_context(text: str) -> tuple[str | None, str | None]:
    value=str(text or "")
    event=next((name for name in ("Colony Action","Global Ace Ant","Predator") if name.casefold() in value.casefold()),None)
    if not event: return None,None
    upcoming=re.search(r"(?:next|upcoming)\s+phase\s*[:：-]?\s*([a-z ]{3,30})",value,re.I)
    active=re.search(r"\bphase\s*[:：-]?\s*([a-z ]{3,30})",value,re.I)
    if upcoming: return event,"upcoming:"+upcoming.group(1).strip().casefold()
    if active: return event,active.group(1).strip().casefold()
    return event,None

def event_phase_decision(active_event: str | None, phase: str | None, *, override: bool=False) -> dict[str,Any]:
    points={"colony action":{"construction","research","evolution","gathering","combat"},
      "global ace ant":{"construction","research","evolution","hatch","combat"},
      "predator":{"hunt","stamina","combat"}}
    event=(active_event or "").casefold()
    current=(phase or "").casefold()
    if override: return {"hold_items":False,"reason":"operator_override"}
    upcoming=points.get(event,set())
    if current in upcoming: return {"hold_items":False,"reason":"matching_points_phase_active"}
    if current.startswith("upcoming:") and current.split(":",1)[1].strip() in upcoming:
        return {"hold_items":True,"reason":"matching_points_phase_upcoming"}
    return {"hold_items":False,"reason":"no_matching_upcoming_phase"}
def build_tactical_plan(telemetry: dict[str,Any], tiles: list[dict[str,Any]] | None=None,
                        occupied: set[str] | None=None) -> dict[str,Any]:
    balances=telemetry.get("balances") or {}; req=telemetry.get("upgrade_requirements") or {}
    ranked=rank_gathering_targets(balances,req,tiles or [],occupied)
    return {"balances":balances,"queen_level":telemetry.get("queen_level"),
      "upgrade_requirements":req,"bottleneck_resource":choose_bottleneck(balances,req),
      "march_slots":telemetry.get("march_slots"),"next_march_target":ranked[0] if ranked else None,
      "ranked_targets":ranked}
@router.get("/api/vision7/tactical-plan/{instance_id}")
def get_tactical_plan(instance_id: str):
    try:
        with connect() as db:
            row=db.execute("SELECT raw_ocr FROM vision7_frame_telemetry WHERE instance_id=?",(instance_id,)).fetchone()
            if row is None:
                row=db.execute("SELECT raw_ocr FROM nest_ledger WHERE instance_id=?",(instance_id,)).fetchone()
        if row is None: raise HTTPException(404,"No OCR telemetry has been captured for this instance")
        text=row["raw_ocr"] or ""
    except HTTPException: raise
    except Exception as exc: raise HTTPException(503,"Tactical telemetry is unavailable") from exc
    telemetry=extract_telemetry(str(text or ""))
    return {"instance_id":instance_id,**build_tactical_plan(telemetry,extract_gathering_tiles(str(text or "")))}
