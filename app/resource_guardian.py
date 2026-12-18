"""Centralized, fail-closed resource and spending policy for every verified tap."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from typing import Any

from .database import connect, database_path


RESOURCE_NAMES = {
    "food": ("food",),
    "leaf": ("leaf",),
    "water": ("water",),
    "fungus": ("fungus", "fungi"),
}
_AMOUNT = r"([0-9][0-9,]*(?:\.[0-9]+)?\s*[KMB]?)"
_PURCHASE_ACTION = re.compile(r"\b(?:buy|purchase|spend|pay|top\s*up|recharge|buy\s*&\s*use)\b", re.I)
_DIAMOND = re.compile(r"(?:\bdiamonds?\b|\bgems?\b|💎|\$)", re.I)
_SPEEDUP = re.compile(r"\b(?:speed\s*ups?|speedups?|accelerat(?:e|ion)|quick\s*complete)\b", re.I)
_RESOURCE_BOX = re.compile(r"\b(?:bag\s+)?resource\s+(?:box|boxes|chest|crates?)\b", re.I)
_HEAL_ACTION = re.compile(r"\b(?:heal|healing|medicine|wounded\s+ants)\b", re.I)
_DISPATCH_ACTION = re.compile(r"\b(?:attack|march|explore|hunt|join|rally|fight|dispatch|send)\b", re.I)
_RESOURCE_ACTION = re.compile(r"\b(?:upgrade|start\s+research|research|transport|transfer|send\s+resources|confirm)\b", re.I)


def _amount(value: str | None) -> int | None:
    if not value:
        return None
    match = re.fullmatch(r"\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*([KMB]?)\s*", value, re.I)
    if not match:
        return None
    try:
        number = float(match.group(1).replace(",", ""))
    except ValueError:
        return None
    multiplier = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[match.group(2).upper()]
    return int(number * multiplier)


def _bar_values(screen_text: str) -> dict[str, int | None]:
    text = str(screen_text or "")
    values: dict[str, int | None] = {}
    patterns = {
        "stamina": r"\b(?:stamina|stam|sta)\s*[:：-]?\s*(\d{1,4})(?:\s*/\s*\d{1,4})?",
        "ap": r"\b(?:action\s*points?|ap)\s*[:：-]?\s*(\d{1,4})(?:\s*/\s*\d{1,4})?",
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, text, re.I)
        values[key] = int(match.group(1)) if match else None
    return values


def _action_costs(screen_text: str) -> dict[str, int]:
    text = str(screen_text or "")
    costs: dict[str, int] = {}
    patterns = {
        "stamina": (
            re.compile(rf"\b(?:cost|consume|spend|requires?|uses?)\s*[:：]?\s*{_AMOUNT}\s*(?:stamina|stam|sta)\b", re.I),
            re.compile(rf"\b{_AMOUNT}\s*(?:stamina|stam|sta)\s*(?:cost|required|needed|to\s+use)\b", re.I),
        ),
        "ap": (
            re.compile(rf"\b(?:cost|consume|spend|requires?|uses?)\s*[:：]?\s*{_AMOUNT}\s*(?:ap|action\s*points?)\b", re.I),
            re.compile(rf"\b{_AMOUNT}\s*(?:ap|action\s*points?)\s*(?:cost|required|needed|to\s+use)\b", re.I),
        ),
    }
    for key, options in patterns.items():
        for pattern in options:
            match = pattern.search(text)
            if match:
                value = _amount(match.group(1))
                if value is not None:
                    costs[key] = value
                    break
    return costs


def _resource_pairs(screen_text: str) -> dict[str, dict[str, int]]:
    text = str(screen_text or "")
    pairs: dict[str, dict[str, int]] = {}
    for resource, aliases in RESOURCE_NAMES.items():
        for alias in aliases:
            match = re.search(
                rf"(?<![A-Za-z]){re.escape(alias)}\s*(?:balance)?\s*[:：]?\s*{_AMOUNT}\s*(?:/|of)\s*{_AMOUNT}",
                text, re.I,
            )
            if match:
                have = _amount(match.group(1))
                need = _amount(match.group(2))
                if have is not None and need is not None:
                    pairs[resource] = {"before": have, "cost": need, "after": have - need}
                break
    return pairs


class ResourceGuardian:
    """Audits and enforces global economy policy before each verified UI tap."""

    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path or database_path())
        self._lock = RLock()
        self._usage: dict[str, dict[str, int]] = {}
        with connect(self.db_path) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS resource_guardian_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    instance_id TEXT NOT NULL,
                    scope_id TEXT NOT NULL,
                    routine TEXT NOT NULL,
                    action TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    before_json TEXT NOT NULL,
                    after_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_resource_guardian_scope_created "
                "ON resource_guardian_audit(scope_id,created_at)"
            )

    def begin_run(self, instance_id: str) -> None:
        with self._lock:
            self._usage[str(instance_id)] = {"stamina": 0, "ap": 0, "resource_boxes": 0}

    def _usage_for(self, instance_id: str) -> dict[str, int]:
        with self._lock:
            return self._usage.setdefault(str(instance_id), {"stamina": 0, "ap": 0, "resource_boxes": 0})

    def _audit(
        self, instance_id: str, scope_id: str, routine: str, action: str,
        decision: str, reason: str, before: dict[str, Any], after: dict[str, Any],
    ) -> None:
        created_at = datetime.now(timezone.utc).isoformat()
        try:
            with connect(self.db_path) as db:
                db.execute(
                    """INSERT INTO resource_guardian_audit
                    (instance_id,scope_id,routine,action,decision,reason,before_json,after_json,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?)""",
                    (
                        str(instance_id), str(scope_id), str(routine)[:100], str(action)[:120],
                        str(decision).upper(), str(reason)[:500],
                        json.dumps(before, ensure_ascii=False, default=str),
                        json.dumps(after, ensure_ascii=False, default=str), created_at,
                    ),
                )
        except Exception:
            return

    def record_threat_alert(
        self, instance_id: str, reason: str, details: dict[str, Any] | None = None,
        *, scope_id: str | None = None,
    ) -> None:
        """Record a visual threat in the Guardian audit without spending or selecting an item."""
        payload = dict(details or {})
        payload.setdefault("protection_policy", "inventory_only_if_explicitly_enabled")
        payload.setdefault("paid_spend_allowed", False)
        self._audit(
            str(instance_id), str(scope_id or f"instance:{instance_id}"), "Vision Tactical Radar",
            "Incoming Attack Threat", "ALERT", str(reason or "Visual threat detected."),
            {}, payload,
        )

    def evaluate_action(
        self,
        *,
        instance_id: str,
        scope_id: str,
        routine_key: str,
        routine_label: str,
        action_label: str,
        screen_text: str,
        inspection: dict[str, Any] | None,
        rules: dict[str, Any] | None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        inspection = inspection or {}
        options = options or {}
        rules = rules or {}
        policy = dict(rules.get("resource_guardian") or {})
        reserve = dict(rules.get("stamina_ap_reserve") or {})
        action = str(action_label or "").strip()
        action_lower = action.casefold()
        scene = str((inspection.get("vision_intelligence_v4") or {}).get("scene") or "unknown")
        legacy_state = str((inspection.get("vision_intelligence") or {}).get("screen_state") or "")
        is_nest_overview = scene in {"nest_overview", "left_drawer_open"} or (
            scene == "unknown" and legacy_state == "nest_hud"
        )
        # The DirectADBExecutor applies a 25px target-local hazard check and a
        # centered purchase-modal check before issuing the tap. Remote Nest HUD
        # balance/event copy must not be concatenated into this action context.
        is_reward_modal = scene in {"modal_dialog", "monetization_overlay", "system_dialog"}
        context = action if is_nest_overview else f"{action} {screen_text}"
        # On a modal, purchase headers and reward descriptions are not button
        # labels. The executor's target-local guard owns the price/button check.
        spend_context = action if is_nest_overview or is_reward_modal else context
        context_lower = context.casefold()
        verified_shield = inspection.get("_verified_owned_shield_use")
        usage = self._usage_for(instance_id)
        before: dict[str, Any] = {}
        after: dict[str, Any] = {}
        allowed = True
        reason = "non-spending navigation/control action"
        category = "navigation"

        def deny(message: str) -> None:
            nonlocal allowed, reason
            allowed = False
            reason = message

        # Shield's verified owned-item Use is the only exception to visible
        # unowned Buy & Use offers elsewhere on the inventory screen.
        shield_use = (
            routine_key == "shield" and action_lower == "use"
            and isinstance(verified_shield, str) and bool(verified_shield.strip())
        )
        buy_use_action = bool(re.search(r"\bbuy\s*&\s*use\b", action, re.I))
        if buy_use_action:
            category = "diamonds"
            deny("Diamond policy: Buy & Use is permanently blocked.")
        elif bool(_DIAMOND.search(action)):
            category = "diamonds"
            deny("Diamond policy: direct Diamond/Gem controls are unconditionally blocked.")
        elif not shield_use and _PURCHASE_ACTION.search(spend_context) and _DIAMOND.search(spend_context):
            category = "diamonds"
            deny("Diamond policy: purchase/spend surface involving Diamonds or Gems is blocked.")
        elif not shield_use and re.search(r"\b(?:diamond|gem)\s+(?:speed\s*up|boost|purchase)\b", context, re.I):
            category = "diamonds"
            deny("Diamond policy: Diamond/Gem boost or purchase surface is blocked.")

        if allowed and routine_key == "shield" and action_lower == "use":
            category = "peace_shield"
            priorities = options.get("shield_priority") or []
            if not shield_use:
                deny("Peace Shield policy: Use is not backed by a verified owned inventory item.")
            elif priorities and verified_shield not in priorities:
                deny("Peace Shield policy: selected duration is not in the configured inventory priority.")
            else:
                reason = f"ALLOW verified inventory-only Use for {verified_shield}; Buy & Use remains blocked."

        if allowed and routine_key == "heal_wounded" and _HEAL_ACTION.search(context):
            category = "healing"
            healing_pool_only = options.get("healing_pool_only", True) is True
            free_healing = bool(re.search(r"\bfree\b", context, re.I))
            owned_item = action_lower == "use" and bool(re.search(r"\b(?:bag|inventory|owned|item)\b", screen_text, re.I))
            if healing_pool_only and re.search(r"\bhealing\s+pool\b", context, re.I):
                reason = "ALLOW Healing Pool action; no Diamond or premium healing action is authorized."
            elif free_healing:
                reason = "ALLOW OCR-confirmed free healing action."
            elif owned_item and not healing_pool_only and policy.get("allow_item_healing", True) is True:
                reason = "ALLOW verified owned/inventory healing item."
            else:
                deny("Healing policy: only Healing Pool, free healing, or an enabled verified owned healing item is allowed.")

        if allowed and _RESOURCE_BOX.search(context) and re.search(r"\b(?:use|open|claim)\b", action, re.I):
            category = "resource_box"
            cap = int(policy.get("max_resource_boxes_per_run", 3))
            enabled = policy.get("allow_resource_boxes", True) is True
            before["resource_boxes_used"] = usage["resource_boxes"]
            after["resource_boxes_used"] = usage["resource_boxes"]
            routine_enabled = options.get("auto_use_bag_resource_boxes", False) is True
            if not enabled or not routine_enabled:
                deny("Resource Box policy: global permission or this routine's Auto-Use Bag Resource Boxes option is disabled.")
            elif cap <= 0 or usage["resource_boxes"] >= cap:
                deny(f"Resource Box policy: per-run cap ({cap}) has been reached.")
            else:
                usage["resource_boxes"] += 1
                after["resource_boxes_used"] = usage["resource_boxes"]
                reason = f"ALLOW Bag Resource Box within per-run cap ({usage['resource_boxes']}/{cap})."

        if allowed and _SPEEDUP.search(context):
            category = "speedup"
            free_action = bool(re.search(r"\bfree\b", action, re.I) or re.search(r"\bfree\s+(?:speed\s*up|speedup)\b", screen_text, re.I))
            item_action = (
                action_lower == "use"
                and bool(re.search(r"\b(?:bag|inventory|owned|item)\b", screen_text, re.I))
            )
            if _DIAMOND.search(context):
                deny("Speedup policy: Diamond/Gem-funded speedups are blocked.")
            elif free_action and policy.get("allow_free_speedups", True) is True:
                reason = "ALLOW OCR-confirmed free speedup; no premium currency is authorized."
            elif item_action and policy.get("allow_item_speedups", True) is True:
                reason = "ALLOW OCR-confirmed owned/inventory speedup item."
            else:
                deny("Speedup policy: action is not a verified free or owned-item speedup.")

        if allowed and re.search(r"\b(?:resource\s+output\s+)?boost\b", context, re.I):
            category = "boost"
            free_boost = bool(re.search(r"\bfree\b", context, re.I))
            owned_boost = action_lower == "use" and bool(re.search(r"\b(?:bag|inventory|owned|item)\b", screen_text, re.I))
            if _DIAMOND.search(context):
                deny("Boost policy: Diamond/Gem-funded boosts are blocked.")
            elif free_boost and policy.get("allow_free_speedups", True) is True:
                reason = "ALLOW OCR-confirmed free output boost."
            elif owned_boost and policy.get("allow_item_speedups", True) is True:
                reason = "ALLOW owned inventory output-boost item."
            else:
                deny("Boost policy: output boost is not verified free or inventory-owned.")

        dispatch_routines = {
            "gather_resources", "hunt_predator", "host_rally", "join_rally",
            "dark_cavern", "pheromone",
        }
        if allowed and routine_key in dispatch_routines and _DISPATCH_ACTION.search(action):
            category = "stamina_ap_dispatch"
            costs = _action_costs(screen_text)
            bars = _bar_values(screen_text)
            before.update({"bars": bars, "costs": costs})
            if not costs:
                deny("Stamina/AP policy: explicit OCR cost estimate is missing; dispatch denied.")
            else:
                floors = {
                    "stamina": max(int(reserve.get("min_stamina", 30)), int(policy.get("min_stamina", 0))),
                    "ap": max(int(reserve.get("min_ap", 20)), int(policy.get("min_ap", 0))),
                }
                for reserve_key, reserve_floor in floors.items():
                    current_reserve = bars.get(reserve_key)
                    before[reserve_key + "_reserve"] = {"current": current_reserve, "minimum": reserve_floor}
                    if current_reserve is None:
                        deny(f"{reserve_key.upper()} policy: global reserve reading is not OCR-confirmed.")
                        break
                    if current_reserve < reserve_floor:
                        deny(f"{reserve_key.upper()} policy: current reserve {current_reserve} is below global floor {reserve_floor}.")
                        break
                for key, cost in costs.items():
                    if not allowed:
                        break
                    current = bars.get(key)
                    allowance_key = f"max_{key}_per_run"
                    routine_allowances = policy.get("routine_allowances") or {}
                    routine_limits = routine_allowances.get(routine_key, {}) if isinstance(routine_allowances, dict) else {}
                    global_allowance = int(policy.get(allowance_key, 40 if key == "stamina" else 20))
                    allowance = min(global_allowance, int(routine_limits.get(key, global_allowance)))
                    already_used = usage[key]
                    projected = None if current is None else current - cost
                    before[key] = {"current": current, "cost": cost, "used_this_run": already_used, "allowance": allowance, "reserve_floor": floors[key]}
                    after[key] = {"remaining": projected}
                    if current is None:
                        deny(f"{key.upper()} policy: current balance was not OCR-confirmed.")
                        break
                    if cost <= 0 or cost + already_used > allowance:
                        deny(f"{key.upper()} policy: per-run allowance ({allowance}) would be exceeded.")
                        break
                    if projected < floors[key]:
                        deny(f"{key.upper()} policy: projected reserve {projected} would fall below {floors[key]}.")
                        break
                if allowed:
                    for key, cost in costs.items():
                        usage[key] += cost
                        after[key]["used_this_run"] = usage[key]
                    reason = "ALLOW dispatch: OCR-confirmed cost, current balance, reserve floors and per-run allowance all pass."

        resource_routines = {"building_upgrading", "research", "supply_caravan", "merchant"}
        if allowed and routine_key in resource_routines and _RESOURCE_ACTION.search(action):
            category = "base_resource_spend"
            pairs = _resource_pairs(screen_text)
            floors = {
                "food": int(policy.get("min_food", 0)),
                "leaf": int(policy.get("min_leaf", 0)),
                "water": int(policy.get("min_water", 0)),
                "fungus": int(policy.get("min_fungus", 0)),
            }
            before["resource_pairs"] = pairs
            if not pairs:
                deny("Resource cost policy: no explicit OCR before/after cost estimate was found.")
            else:
                for key, estimate in pairs.items():
                    estimate = dict(estimate)
                    estimate["reserve_floor"] = floors[key]
                    estimate["passes_reserve"] = estimate["after"] >= floors[key]
                    before[key] = {"current": estimate["before"], "cost": estimate["cost"]}
                    after[key] = {"remaining": estimate["after"], "reserve_floor": floors[key]}
                    if estimate["cost"] <= 0:
                        deny(f"{key.title()} policy: OCR cost estimate is invalid.")
                        break
                    if estimate["after"] < floors[key]:
                        deny(f"{key.title()} policy: projected balance {estimate['after']} falls below reserve {floors[key]}.")
                        break
                # A configured non-zero floor is meaningless unless its balance is visible.
                if allowed:
                    missing_floors = [key for key, floor in floors.items() if floor > 0 and key not in pairs]
                    if missing_floors:
                        deny("Resource floor policy: missing OCR balance/cost estimate for " + ", ".join(missing_floors) + ".")
                if allowed:
                    reason = "ALLOW resource spend: OCR before/cost/after estimates satisfy configured reserve floors."

        if not allowed:
            after.setdefault("policy_result", "blocked")
        result = {
            "allowed": allowed,
            "decision": "ALLOW" if allowed else "DENY",
            "category": category,
            "reason": reason,
            "before": before,
            "after": after,
        }
        self._audit(instance_id, scope_id, routine_label, action, result["decision"], reason, before, after)
        return result

    def audit_summary(self, scope_id: str, hours: int = 24) -> dict[str, Any]:
        since = (datetime.now(timezone.utc) - timedelta(hours=max(1, int(hours)))).isoformat()
        with connect(self.db_path) as db:
            row = db.execute(
                """SELECT
                    SUM(CASE WHEN decision='ALLOW' THEN 1 ELSE 0 END) AS allowed,
                    SUM(CASE WHEN decision='DENY' THEN 1 ELSE 0 END) AS denied,
                    COUNT(*) AS total
                FROM resource_guardian_audit WHERE scope_id=? AND created_at>=?""",
                (str(scope_id), since),
            ).fetchone()
            last = db.execute(
                """SELECT routine,action,decision,reason,created_at,before_json,after_json
                FROM resource_guardian_audit WHERE scope_id=?
                ORDER BY id DESC LIMIT 1""",
                (str(scope_id),),
            ).fetchone()
        return {
            "scope_id": str(scope_id),
            "period_hours": max(1, int(hours)),
            "allowed": int(row["allowed"] or 0) if row else 0,
            "denied": int(row["denied"] or 0) if row else 0,
            "total": int(row["total"] or 0) if row else 0,
            "last_decision": str(last["decision"]) if last else None,
            "last_action": str(last["routine"]) + " • " + str(last["action"]) if last else None,
            "last_reason": str(last["reason"]) if last else None,
            "last_created_at": str(last["created_at"]) if last else None,
            "last_before": json.loads(last["before_json"]) if last else {},
            "last_after": json.loads(last["after_json"]) if last else {},
        }
