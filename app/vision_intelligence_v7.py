"""Vision Intelligence 7.0 engine status and operator control surface."""
from fastapi import APIRouter
from . import vlm_fallback, tactical_brain, threat_guard, event_mapper
router=APIRouter(tags=["vision-7-control"])
_enabled=True

def is_enabled() -> bool:
    return bool(_enabled)

@router.get("/api/vision7/status")
def vision7_status():
    return {"version":"7.0","name":"Vision Intelligence 7.0","enabled":is_enabled(),
      "engines":{"vlm_fallback":vlm_fallback.status(),
        "tactical_brain":{"enabled":True,"route":"/api/vision7/tactical-plan/{instance_id}"},
        "threat_guard":{"enabled":True,"shield_policy":"inventory_only_manual_activation"},
        "event_mapper":{"enabled":True,"mapped_events":len(event_mapper.get_event_map())}}}
@router.post("/api/vision7/control")
def vision7_control(payload: dict):
    global _enabled
    _enabled=bool(payload.get("enabled",True))
    return {"version":"7.0","enabled":is_enabled(),
      "safety":{"premium_spend":False,"peace_shield_activation":"manual_inventory_only",
        "unknown_controls":"fail_closed"}}
