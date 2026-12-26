"""Goal-based, explainable routine planning for MonkeyBot Commander Intent."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .automation import CATALOG, DEFAULT_EXECUTION_RULES, routine_order_for_profile, safe_execution_rules

router = APIRouter(tags=["commander-intent"])

GOAL_PRESETS: dict[str, dict[str, Any]] = {
    "manual": {
        "label": "Manual Priority Queue",
        "description": "Keep the saved Matrix priority order.",
        "priority": [],
    },
    "daily_objectives": {
        "label": "Complete All Daily Objectives",
        "description": "Finish claimable daily rewards, quests and alliance tasks first.",
        "priority": ["daily_login_rewards", "base_rewards", "quest_rewards", "daily_quest",
                     "alliance_tasks", "collect_resources", "event_center_sweep"],
    },
    "colony_action": {
        "label": "Maximize Colony Action Phase",
        "description": "Prioritize routines that can contribute to the active Colony Action phase.",
        "priority": ["building_upgrading", "research", "train_ants", "hatch_special_ants",
                     "gather_resources", "event_center_sweep"],
    },
    "stamina_reserve": {
        "label": "Keep 100+ Stamina Reserve",
        "description": "Prefer non-stamina tasks and keep verified stamina at or above 100.",
        "priority": ["daily_login_rewards", "base_rewards", "quest_rewards", "daily_quest",
                     "research", "building_upgrading", "event_center_sweep"],
    },
    "eligible_research": {
        "label": "Finish Eligible Research",
        "description": "Put eligible Research Lab work first; premium speedups remain blocked.",
        "priority": ["research", "building_upgrading", "daily_login_rewards", "event_center_sweep"],
    },
    "building_upgrades": {
        "label": "Prioritize Building Upgrades",
        "description": "Prioritize safe building checks and Queen prerequisite progression.",
        "priority": ["building_upgrading", "research", "daily_quest", "event_center_sweep"],
    },
    "event_before_reset": {
        "label": "Complete Active Event Objectives Before Reset",
        "description": "Prioritize feasible incomplete event objectives before their observed reset.",
        "priority": ["event_center_sweep", "daily_quest", "daily_login_rewards", "base_rewards"],
    },
    "resource_reserve": {
        "label": "Preserve Resource Reserve",
        "description": "Protect configured Food, Leaf, Water and Fungus reserve floors.",
        "priority": ["daily_login_rewards", "base_rewards", "quest_rewards", "daily_quest",
                     "alliance_tasks", "event_center_sweep"],
    },
}

STAMINA_ROUTINES = frozenset({
    "gather_resources", "hunt_predator", "host_rally", "join_rally", "pheromone",
})
RESOURCE_SPENDING_ROUTINES = frozenset({
    "building_upgrading", "research", "train_ants", "heal_wounded",
    "supply_caravan",
})
ROUTINE_SCREEN_GROUPS = {
    "event_center_sweep": "event_center",
    "daily_quest": "daily_quest",
    "research": "research_lab",
    "building_upgrading": "building",
    "gather_resources": "world_map",
    "hunt_predator": "world_map",
    "host_rally": "world_map",
    "join_rally": "world_map",
}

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


def _parse_stamina(raw_ocr: str) -> int | None:
    match = re.search(r"\b(?:stamina|stam|sta)\s*[:：-]?\s*([0-9][0-9,]*)", str(raw_ocr or ""), re.I)
    if not match:
        return None
    try:
        return int(match.group(1).replace(",", ""))
    except ValueError:
        return None


def _decode_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def intent_priority_order(intent_id: str, manual_order: list[str] | tuple[str, ...]) -> list[str]:
    """Return a complete deterministic order without changing routine enablement."""
    goal = GOAL_PRESETS.get(str(intent_id or "manual"), GOAL_PRESETS["manual"])
    preferred = list(goal["priority"])
    result = [key for key in preferred if key in CATALOG]
    result.extend(key for key in manual_order if key in CATALOG and key not in result)
    result.extend(key for key in CATALOG if key not in result)
    return result


def event_reset_is_urgent(db, instance_id: str, current: datetime | None = None) -> bool:
    """True only for observed, enabled incomplete events with a known reset under four hours."""
    current = (current or datetime.now(timezone.utc)).astimezone(timezone.utc)
    try:
        rows = db.execute(
            """SELECT status,reset_at,enabled FROM event_intelligence_state
               WHERE instance_id=?""",
            (instance_id,),
        ).fetchall()
    except Exception:
        return False
    for row in rows:
        if not row["enabled"] or row["status"] not in {"In Progress", "Available / Incomplete"}:
            continue
        reset_at = _parse_time(row["reset_at"])
        if reset_at is None:
            continue
        remaining = (reset_at - current).total_seconds()
        if 0 < remaining < 4 * 60 * 60:
            return True
    return False


def build_execution_plan(
    db,
    instance_id: str,
    nest_id: str,
    intent_id: str = "manual",
    current: datetime | None = None,
) -> dict[str, Any]:
    """Build an explainable, per-slot sequential plan from saved rules and observed state."""
    current = (current or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if intent_id not in GOAL_PRESETS:
        intent_id = "manual"
    rows = db.execute(
        "SELECT routine_key,enabled,sub_options_json,cooldown_hours,last_run_at "
        "FROM nest_routine_profiles WHERE nest_id=?",
        (nest_id,),
    ).fetchall()
    stored = {row["routine_key"]: row for row in rows}
    manual_order = routine_order_for_profile(db, nest_id)
    settings = GOAL_PRESETS[intent_id]
    priority_order = intent_priority_order(intent_id, manual_order)

    rules_row = db.execute(
        "SELECT execution_rules_json FROM nest_execution_rules WHERE nest_id=?", (nest_id,)
    ).fetchone()
    if not rules_row:
        rules_row = db.execute(
            "SELECT execution_rules_json FROM nest_execution_rules WHERE nest_id='__global__'"
        ).fetchone()
    if rules_row:
        try:
            execution_rules = safe_execution_rules(_decode_object(rules_row["execution_rules_json"]))
        except Exception:
            execution_rules = DEFAULT_EXECUTION_RULES
    else:
        execution_rules = DEFAULT_EXECUTION_RULES
    guardian = _decode_object(execution_rules.get("resource_guardian"))
    stamina_rule = _decode_object(execution_rules.get("stamina_ap_reserve"))

    ledger = db.execute(
        """SELECT food,leaf,water,fungus,raw_ocr,captured_at
           FROM nest_ledger WHERE instance_id=? ORDER BY captured_at DESC LIMIT 1""",
        (instance_id,),
    ).fetchone()
    ledger_data = dict(ledger) if ledger else {}
    raw_ocr = str(ledger_data.get("raw_ocr") or "")
    stamina = _parse_stamina(raw_ocr)
    captured_at = _parse_time(ledger_data.get("captured_at"))
    ledger_age = (current - captured_at).total_seconds() if captured_at is not None else None
    ledger_fresh = ledger_age is not None and 0 <= ledger_age <= 30 * 60

    event_rows = []
    try:
        event_rows = db.execute(
            """SELECT event_name,status,reset_at,enabled,reason FROM event_intelligence_state
               WHERE instance_id=? ORDER BY event_name""",
            (instance_id,),
        ).fetchall()
    except Exception:
        event_rows = []
    incomplete_events = [
        row for row in event_rows
        if row["enabled"] and row["status"] in {"In Progress", "Available / Incomplete"}
    ]
    urgent_event = event_reset_is_urgent(db, instance_id, current)
    if urgent_event:
        priority_order = ["event_center_sweep"] + [key for key in priority_order if key != "event_center_sweep"]

    routine_map = {}
    for key, entry in CATALOG.items():
        label, group, defaults = entry[:3]
        row = stored.get(key)
        options = dict(defaults)
        if row:
            options.update(_decode_object(row["sub_options_json"]))
        routine_map[key] = {
            "routine_key": key, "label": label, "group": group,
            "enabled": bool(row["enabled"]) if row else False,
            "cooldown_hours": int(row["cooldown_hours"]) if row else 24,
            "last_run_at": row["last_run_at"] if row else None,
            "options": options,
        }

    runnable: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    reserve_floor = (
        100 if intent_id == "stamina_reserve"
        else int(stamina_rule.get("min_stamina", 0)) if stamina_rule.get("enabled", True) is not False
        else 0
    )
    caravan = routine_map.get("supply_caravan", {}).get("options", {})
    guardian_enabled = guardian.get("enabled", True) is not False
    resource_guard_active = guardian_enabled or intent_id == "resource_reserve"
    resource_floors = {
        key: max(
            int(guardian.get("min_" + key, 0) or 0),
            int(caravan.get("keep_" + key, 0) or 0) if intent_id == "resource_reserve" else 0,
            0,
        )
        for key in ("food", "leaf", "water", "fungus")
    }
    for key in priority_order:
        item = routine_map[key]
        if not item["enabled"]:
            skipped.append({"routine_key": key, "label": item["label"], "reason": "Disabled in the Matrix."})
            continue
        last_run = _parse_time(item["last_run_at"])
        if last_run:
            due_at = last_run + timedelta(hours=item["cooldown_hours"])
            if current < due_at:
                seconds = int((due_at - current).total_seconds())
                skipped.append({
                    "routine_key": key, "label": item["label"], "reason": "Cooldown",
                    "remaining_seconds": seconds,
                })
                continue

        options = item["options"]
        if key == "in_game_quiz":
            skipped.append({"routine_key": key, "label": item["label"],
                            "reason": "Verified answer lookup remains a manual-confirmation workflow."})
            continue
        if key == "train_ants" and not any(
            options.get(prefix + "_barracks_enabled") is True
            for prefix in ("melee", "ranged", "haste", "mover")
        ):
            skipped.append({"routine_key": key, "label": item["label"],
                            "reason": "No barracks are enabled; training prerequisites are not met."})
            continue
        if key == "hatch_special_ants" and not (
            options.get("free_hatchery_only") is True and options.get("block_diamond_spend") is True
        ):
            skipped.append({"routine_key": key, "label": item["label"],
                            "reason": "Free-only hatchery and Diamond guard prerequisites are not satisfied."})
            continue
        if key in STAMINA_ROUTINES:
            if stamina is None or not ledger_fresh:
                skipped.append({"routine_key": key, "label": item["label"],
                                "reason": "Stamina cannot be verified from a fresh OCR ledger; reserve gate is fail-closed."})
                continue
            allowance = _decode_object(guardian.get("routine_allowances")).get(key, {})
            estimated = max(0, int(_decode_object(allowance).get("stamina", 0) or 0))
            if stamina < reserve_floor or stamina - estimated < reserve_floor:
                skipped.append({"routine_key": key, "label": item["label"],
                                "reason": f"Resource Guardian reserve: estimated stamina after this routine would fall below {reserve_floor}."})
                continue
        guardian_resource_check_passed = False
        if resource_guard_active and key in RESOURCE_SPENDING_ROUTINES:
            unknown = [
                resource.title() for resource in resource_floors
                if ledger_data.get(resource) is None or not ledger_fresh
            ]
            breached = [
                resource.title() for resource, floor in resource_floors.items()
                if floor > 0 and ledger_data.get(resource) is not None
                and ledger_fresh and int(ledger_data[resource]) < floor
            ]
            problems = list(dict.fromkeys(unknown + breached))
            if problems:
                detail = "unverified balance" if unknown else "below configured reserve floor"
                skipped.append({
                    "routine_key": key, "label": item["label"],
                    "reason": "Resource Guardian " + detail + ": " + ", ".join(problems) + ".",
                })
                continue
            guardian_resource_check_passed = True
        if key == "event_center_sweep" and event_rows:
            # Only an observed, enabled, incomplete objective that is not
            # Resource-Guardian-blocked is a feasible event for scheduling.
            if not incomplete_events and len(event_rows) >= 4:
                skipped.append({"routine_key": key, "label": item["label"],
                                "reason": "Observed event objectives are completed or locked; no incomplete enabled objective remains."})
                continue

        reason = "Saved Matrix priority"
        if intent_id != "manual" and key in settings["priority"]:
            reason = settings["label"] + " priority"
        if key == "event_center_sweep" and urgent_event:
            reason = "Event reset under four hours; feasible incomplete objectives boosted."
        if guardian_resource_check_passed:
            reason += "; fresh resource balances meet Guardian floors; exact action cost is rechecked before input"
        if key in ROUTINE_SCREEN_GROUPS:
            reason += f"; exclusive {ROUTINE_SCREEN_GROUPS[key]} screen access"
        runnable.append({
            "routine_key": key, "label": item["label"], "reason": reason,
            "screen_lock": "exclusive", "screen_group": ROUTINE_SCREEN_GROUPS.get(key, "emulator"),
        })

    # One physical emulator has one active input lease. The preview therefore
    # represents a serial plan, never a simultaneous set of screen actions.
    for index, item in enumerate(runnable, start=1):
        item["step"] = index

    disabled_count = sum(1 for item in skipped if item.get("reason") == "Disabled in the Matrix.")
    cooldown_count = sum(1 for item in skipped if item.get("reason") == "Cooldown")
    reserve_count = sum(1 for item in skipped if any(
        signal in item.get("reason", "").lower()
        for signal in ("reserve", "stamina", "guardian", "unverified")
    ))
    prerequisite_count = max(0, len(skipped) - disabled_count - cooldown_count - reserve_count)
    label = settings["label"]
    summary_text = (
        f"Running {len(runnable)} routines • Skipping {len(skipped)} "
        f"({disabled_count} disabled / {cooldown_count} cooldown / "
        f"{reserve_count} reserve or unverified / {prerequisite_count} other blockers)"
    )
    return {
        "instance_id": instance_id,
        "nest_id": nest_id,
        "intent_id": intent_id,
        "intent_label": label,
        "event_reset_urgent": urgent_event,
        "stamina": stamina,
        "ledger_fresh": ledger_fresh,
        "resource_guardian_enabled": guardian_enabled,
        "resources": {key: ledger_data.get(key) for key in ("food", "leaf", "water", "fungus")},
        "resource_reserve_floors": resource_floors,
        "runnable": runnable,
        "skipped": skipped,
        "summary": {
            "runnable_count": len(runnable),
            "skipped_count": len(skipped),
            "disabled_count": disabled_count,
            "cooldown_count": cooldown_count,
            "reserve_count": reserve_count,
            "prerequisite_count": prerequisite_count,
            "incomplete_event_count": len(incomplete_events),
        },
        "preview_text": summary_text,
        "screen_lock_policy": "One exclusive input lock per emulator; steps execute sequentially.",
    }


class CommanderIntentInput(BaseModel):
    instance_id: str = Field(min_length=1, max_length=120)
    intent_id: str = Field(min_length=1, max_length=40)


def _profile_key(db, instance_id: str) -> str:
    row = db.execute("SELECT id FROM android_instances WHERE id=?", (instance_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Android emulator instance not found.")
    active = db.execute(
        """SELECT id FROM instance_characters WHERE instance_id=? AND is_active=1
           AND include_in_rotation=1 ORDER BY sort_order LIMIT 1""",
        (instance_id,),
    ).fetchone()
    if active:
        return "character:" + active["id"]
    assigned = db.execute(
        """SELECT COALESCE(NULLIF(a.account_reference,''),a.id) AS nest_id
           FROM assignments x JOIN accounts a ON a.id=x.account_id
           WHERE x.instance_id=? AND x.released_at IS NULL LIMIT 1""",
        (instance_id,),
    ).fetchone()
    return str(assigned["nest_id"]) if assigned else "instance:" + instance_id


@router.get("/api/commander-intent/goals")
def get_commander_intent_goals():
    return {
        "goals": [{"intent_id": key, "label": value["label"], "description": value["description"]}
                  for key, value in GOAL_PRESETS.items()]
    }


@router.get("/api/commander-intent/preview")
def preview_commander_intent(instance_id: str):
    from .database import connect
    with connect() as db:
        nest_id = _profile_key(db, instance_id)
        row = db.execute(
            "SELECT intent_id FROM commander_intent_settings WHERE scope_id=?", (instance_id,)
        ).fetchone()
        intent_id = row["intent_id"] if row else "manual"
        plan = build_execution_plan(db, instance_id, nest_id, intent_id)
    return plan


@router.post("/api/commander-intent/apply")
def apply_commander_intent(payload: CommanderIntentInput):
    from .database import connect
    if payload.intent_id not in GOAL_PRESETS:
        raise HTTPException(422, "Unknown Commander Intent preset.")
    timestamp = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        nest_id = _profile_key(db, payload.instance_id)
        db.execute(
            """INSERT INTO commander_intent_settings(scope_id,intent_id,updated_at)
               VALUES(?,?,?) ON CONFLICT(scope_id) DO UPDATE SET
               intent_id=excluded.intent_id,updated_at=excluded.updated_at""",
            (payload.instance_id, payload.intent_id, timestamp),
        )
        plan = build_execution_plan(db, payload.instance_id, nest_id, payload.intent_id)
    return plan
