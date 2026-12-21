"""Vision Intelligence 7.0: fail-closed multimodal stuck-screen recovery."""
from __future__ import annotations
import base64, hashlib, json, logging, os, re, urllib.request
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any
from fastapi import APIRouter
router = APIRouter(tags=["vision-7-vlm"])
log = logging.getLogger(__name__)
DATA = Path(__file__).resolve().parents[1] / "data"
CACHE = DATA / "healed_selectors.json"
BLOCKED = ("buy", "$", "diamond", "gem", "top-up", "top up", "recharge", "unbind", "delete", "confirm spend", "purchase")
_lock = RLock()
_failures: dict[str, int] = {}
_failure_goals: dict[str, str] = {}
_attempted: set[str] = set()

def screen_hash(png: bytes) -> str:
    return hashlib.sha256(png).hexdigest()

def blocked_context(labels: list[str]) -> str | None:
    text = " ".join(str(x or "") for x in labels).casefold()
    return next((word for word in BLOCKED if word in text), None)

def validate_vlm_result(payload: Any, nearby_labels: list[str]) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(payload, dict):
        return None, "invalid_structured_response"
    try:
        confidence = float(payload.get("confidence"))
        x, y = int(payload.get("x")), int(payload.get("y"))
    except (TypeError, ValueError, OverflowError):
        return None, "invalid_coordinates_or_confidence"
    label = str(payload.get("target_label") or "").strip()
    reason = str(payload.get("reason") or "").strip()
    if confidence < 0.80: return None, "confidence_below_0.80"
    if payload.get("is_safe") is not True: return None, "provider_marked_unsafe"
    blocked = blocked_context([label, *nearby_labels])
    if blocked: return None, "blocked_context:" + blocked
    if not label or not reason: return None, "missing_target_label_or_reason"
    if not (0 <= x < 540 and 0 <= y < 960): return None, "target_outside_540x960_frame"
    return {**payload, "target_label": label, "reason": reason, "x": x, "y": y, "confidence": confidence}, "accepted"

def _call_provider(png: bytes, screen: str, goal: str) -> dict[str, Any]:
    key = os.getenv("VISION7_VLM_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not key: raise RuntimeError("VLM skipped: configure VISION7_VLM_API_KEY (or OPENAI_API_KEY).")
    endpoint = os.getenv("VISION7_VLM_ENDPOINT", "https://api.openai.com/v1/chat/completions")
    model = os.getenv("VISION7_VLM_MODEL", "gpt-4o-mini")
    image = base64.b64encode(png).decode("ascii")
    body = {"model": model, "temperature": 0, "response_format": {"type":"json_object"},
      "messages":[{"role":"system","content":"Return JSON only with target_label, x, y, confidence, is_safe, reason. Coordinates are in a 540x960 image. Never select purchases, premium currency, deletion, unbinding, or confirmation controls."},
      {"role":"user","content":[{"type":"text","text":f"Current screen classification: {screen}. Active goal: {goal}. Identify one safe actionable control or return an unsafe/no-target result."},{"type":"image_url","image_url":{"url":"data:image/png;base64,"+image}}]}]}
    req=urllib.request.Request(endpoint, data=json.dumps(body).encode(), headers={"Authorization":"Bearer "+key,"Content-Type":"application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=18) as response: data=json.loads(response.read(1024*1024).decode("utf-8"))
    content=data["choices"][0]["message"]["content"]
    return json.loads(content) if isinstance(content,str) else content

def maybe_solve(instance_id: str, png: bytes, screen: str, goal: str, nearby_labels: list[str], *,
                actionable_control_found: bool, provider=None) -> dict[str, Any]:
    """Only invoke provider after two consecutive failed actionable-control checks."""
    if not goal or actionable_control_found:
        _failures[instance_id]=0
        _failure_goals.pop(instance_id,None)
        return {"status":"not_needed","reason":"actionable_control_found_or_no_active_goal"}
    normalized_goal=goal.casefold().strip()
    digest=screen_hash(png)
    cached=lookup_cached(digest, goal)
    if cached:
        _failures[instance_id]=0
        return {"status":"candidate","selector":cached,"screen_hash":digest,"cached":True}
    if _failure_goals.get(instance_id) != normalized_goal:
        _failures[instance_id]=0
        _failure_goals[instance_id]=normalized_goal
    _failures[instance_id]=_failures.get(instance_id,0)+1
    if _failures[instance_id] < 2:
        return {"status":"waiting","checks":_failures[instance_id]}
    attempt_key = digest + "|" + normalized_goal
    if attempt_key in _attempted:
        return {"status":"attempted","reason":"provider_already_queried_for_this_screen_and_goal"}
    try:
        result=(provider or _call_provider)(png,screen,goal)
    except RuntimeError as exc:
        log.warning("%s",exc)
        return {"status":"skipped","reason":str(exc)}
    except Exception as exc:
        log.warning("Vision 7.0 VLM provider failed: %s",str(exc)[:240])
        return {"status":"error","reason":"provider_unavailable"}
    # One provider attempt per exact frame+goal. A rejected answer must not
    # cause repeated multimodal calls while the UI is unchanged; a new frame
    # hash or goal can be evaluated independently.
    _attempted.add(attempt_key)
    accepted, reason=validate_vlm_result(result, nearby_labels)
    if not accepted: return {"status":"rejected","reason":reason}
    return {"status":"candidate","selector":accepted,"screen_hash":digest}

def lookup_cached(digest: str, goal: str) -> dict[str, Any] | None:
    try: rows=json.loads(CACHE.read_text(encoding="utf-8"))
    except (OSError,ValueError): return None
    item=(rows.get("vlm_selectors") or {}).get(digest+"|"+goal.casefold().strip())
    return dict(item) if isinstance(item,dict) else None

def cache_verified_selector(digest: str, goal: str, selector: dict[str, Any], *,
                            post_tap_verified: bool, active_instance_ids: list[str] | None=None) -> bool:
    if not post_tap_verified: return False
    accepted, _=validate_vlm_result(selector, [])
    if not accepted: return False
    record={"screen_hash":digest,"goal":goal,"target_label":accepted["target_label"],
      "x":accepted["x"],"y":accepted["y"],"source":"vlm_7.0",
      "verified_at":datetime.now(timezone.utc).isoformat(),
      "fleet_instances":list(dict.fromkeys(str(x) for x in (active_instance_ids or [])))}
    with _lock:
        try: rows=json.loads(CACHE.read_text(encoding="utf-8"))
        except (OSError,ValueError): rows={}
        rows.setdefault("vlm_selectors",{})[digest+"|"+goal.casefold().strip()]=record
        DATA.mkdir(parents=True,exist_ok=True)
        tmp=CACHE.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows,indent=2)+"\n",encoding="utf-8")
        tmp.replace(CACHE)
    return True

def status() -> dict[str, Any]:
    return {"engine":"Vision Intelligence 7.0 VLM fallback","configured":bool(os.getenv("VISION7_VLM_API_KEY") or os.getenv("OPENAI_API_KEY")),
      "pending_checks":dict(_failures),"cache_entries":len(_read_cache())}
def _read_cache():
    try: return json.loads(CACHE.read_text(encoding="utf-8")).get("vlm_selectors",{})
    except (OSError,ValueError): return {}
