"""OCR-first state machines for the verified Ant Legion gameplay suite.

Every tap is delegated to DirectADBExecutor._tap_verified_region. This module
never synthesizes coordinates, buys premium currency, or treats a missing OCR
label as proof that a control is available.
"""
from __future__ import annotations

import re
from typing import Any

from .execution_logs import record_execution_log
from .auto_explorer import has_red_notification_badge, is_monetization_blocked

PEACE_SHIELD_DURATIONS = (
    "8-Hour Charged Peace Shield",
    "2-Hour Peace Shield",
    "8-Hour Peace Shield",
    "10-Hour Peace Shield",
    "24-Hour Peace Shield",
    "3-Day Peace Shield",
)
_SHIELD_PATTERNS = {
    "8-Hour Charged Peace Shield": (r"8\s*[- ]?hour\s+charged\s+peace\s+shield",),
    "2-Hour Peace Shield": (r"2\s*[- ]?hour\s+peace\s+shield",),
    "8-Hour Peace Shield": (r"(?<!charged\s)8\s*[- ]?hour\s+peace\s+shield",),
    "10-Hour Peace Shield": (r"10\s*[- ]?hour\s+peace\s+shield",),
    "24-Hour Peace Shield": (r"24\s*[- ]?hour\s+peace\s+shield",),
    "3-Day Peace Shield": (r"3\s*[- ]?day\s+peace\s+shield",),
}


def parse_march_queue(screen_text: str) -> dict[str, int] | None:
    """Read a march counter only when the nearby text explicitly names marches."""
    text = str(screen_text or "")
    patterns = (
        r"\b(?:march(?:es)?|march\s+queue|active\s+marches)\s*[:：-]?\s*(\d{1,2})\s*/\s*(\d{1,2})\b",
        r"\b(\d{1,2})\s*/\s*(\d{1,2})\s*(?:active\s+)?march(?:es)?\b",
    )
    match = next((re.search(pattern, text, re.IGNORECASE) for pattern in patterns
                  if re.search(pattern, text, re.IGNORECASE)), None)
    if not match:
        return None
    active, maximum = int(match.group(1)), int(match.group(2))
    if not 1 <= maximum <= 5 or active < 0 or active > maximum:
        return None
    return {"active_marches": active, "max_marches": maximum,
            "available_marches": maximum - active}


def parse_reserve_bars(screen_text: str) -> dict[str, dict[str, int] | None]:
    """Parse current/max Stamina and AP bars without inferring missing values."""
    text = str(screen_text or "")
    result: dict[str, dict[str, int] | None] = {}
    patterns = {
        "stamina": r"\b(?:stamina|stam|sta)\s*[:：-]?\s*(\d{1,4})(?:\s*/\s*(\d{1,4}))?",
        "ap": r"\b(?:action\s*points?|ap)\s*[:：-]?\s*(\d{1,4})(?:\s*/\s*(\d{1,4}))?",
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, text, re.IGNORECASE)
        result[key] = (
            {"current": int(match.group(1)),
             "maximum": int(match.group(2)) if match.group(2) else int(match.group(1))}
            if match else None
        )
    return result




def reserve_floor_violations(screen_text: str, reserve_rules: dict | None = None) -> list[str]:
    """Return fail-closed Stamina/AP reserve errors for a march-consuming action."""
    rules = dict(reserve_rules or {})
    if rules.get("enabled", True) is not True:
        return []
    bars = parse_reserve_bars(screen_text)
    violations = []
    for key, label, option in (
        ("stamina", "Stamina", "min_stamina"),
        ("ap", "AP", "min_ap"),
    ):
        minimum = max(0, int(rules.get(option, 30 if key == "stamina" else 20)))
        bar = bars.get(key)
        if bar is None:
            violations.append(f"{label} value was not OCR-confirmed (minimum {minimum}).")
        elif bar["current"] < minimum:
            violations.append(f"{label} {bar['current']} is below the configured reserve floor {minimum}.")
    return violations


def parse_shield_inventory(screen_text: str) -> dict[str, int]:
    """Return only explicitly counted owned Peace Shields; unknown means zero."""
    counts = {name: 0 for name in PEACE_SHIELD_DURATIONS}
    lines = [line.strip() for line in str(screen_text or "").splitlines() if line.strip()]
    for name, patterns in _SHIELD_PATTERNS.items():
        for line in lines:
            if not any(re.search(pattern, line, re.IGNORECASE) for pattern in patterns):
                continue
            quantity = re.search(r"(?:\bx\s*|\bqty\s*[:=]?\s*|\bowned\s*[:=]?\s*)(\d{1,3})\b", line, re.IGNORECASE)
            if not quantity:
                quantity = re.search(r"\b(\d{1,3})\s*$", line)
            if quantity:
                counts[name] = max(0, int(quantity.group(1)))
                break
    # Some OCR engines return one long line. Require an explicit xN/Qty marker.
    joined = " | ".join(lines)
    for name, patterns in _SHIELD_PATTERNS.items():
        if counts[name]:
            continue
        for pattern in patterns:
            match = re.search(pattern + r".{0,32}?(?:\bx\s*|\bqty\s*[:=]?\s*)(\d{1,3})\b", joined, re.IGNORECASE)
            if match:
                counts[name] = max(0, int(match.group(1)))
                break
    return counts


def select_owned_shield(priority: list[str] | tuple[str, ...], inventory: dict[str, int]) -> str | None:
    """Select first owned item in a validated Peace-Shield-only priority list."""
    if not priority or len(set(priority)) != len(priority) or any(
        item not in PEACE_SHIELD_DURATIONS for item in priority
    ):
        return None
    return next((item for item in priority if int(inventory.get(item, 0) or 0) > 0), None)


def has_outbound_combat_or_scout(screen_text: str) -> bool:
    text = str(screen_text or "").casefold()
    return bool(
        re.search(r"\b(?:outbound|marching|on the way)\b.{0,45}\b(?:scout|attack|combat|rally|predator)\b", text)
        or re.search(r"\b(?:scout|attack|combat|rally|predator)\b.{0,45}\b(?:outbound|marching|on the way)\b", text)
        or re.search(r"\bscouting\s+(?:march|party|team)\b", text)
    )


def loot_requirements_verified(screen_text: str) -> bool:
    """Return true only when the OCR text explicitly proves every loot requirement is met."""
    text = str(screen_text or "")
    if "Loot Requirements" not in text:
        return False
    section = text.split("Loot Requirements", 1)[1]
    # Some OCR transports preserve escaped line breaks from the capture payload.
    # Normalize them before evaluating each requirement independently; otherwise
    # a single checkmark on a combined line can accidentally approve unchecked rows.
    section = section.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\r", "\n")
    if re.search(r"✗|✘|☐|unchecked|not\s+met|insufficient|missing", section, re.IGNORECASE):
        return False
    if re.search(r"\ball\s+requirements\s+(?:met|complete)\b|\brequirements\s+complete\b|\ball\s+checked\b", section, re.IGNORECASE):
        return True
    ratio = re.search(r"\b(\d+)\s*/\s*(\d+)\s*(?:requirements|checks)?\b", section, re.IGNORECASE)
    if ratio:
        return int(ratio.group(1)) == int(ratio.group(2)) and int(ratio.group(2)) > 0
    lines = [
        line.strip() for line in section.splitlines()
        if line.strip() and line.strip().casefold() not in {"loot", "close x"}
    ]
    requirement_lines = [
        line for line in lines
        if re.search(r"[A-Za-z0-9]", line) and not re.fullmatch(r"(?:close|back|cancel)", line, re.IGNORECASE)
    ]
    return bool(requirement_lines) and all(
        re.search(r"✓|✔|☑|\bchecked\b", line, re.IGNORECASE)
        for line in requirement_lines
    )


def parse_shard_inventory(screen_text: str) -> dict[str, int]:
    text = str(screen_text or "")
    result = {}
    for index in range(1, 8):
        match = re.search(
            rf"\bM{index}\b(?:\s*(?:shard|map\s*shard))?\s*(?:x\s*)?(\d{{1,3}})\b",
            text, re.IGNORECASE,
        )
        if not match:
            match = re.search(
                rf"\b(?:shard\s*)?M{index}\b.{{0,24}}?\bqty\s*[:=]?\s*(\d{{1,3}})\b",
                text, re.IGNORECASE,
            )
        result[f"M{index}"] = int(match.group(1)) if match else 0
    return result


def explicit_owned_egg_count(screen_text: str, duration: str) -> int:
    if duration not in {"2h", "4h", "8h"}:
        return 0
    text = str(screen_text or "")
    match = re.search(
        rf"\b{re.escape(duration)}\s*(?:egg)?\s*(?:x\s*)?(\d{{1,3}})\b",
        text, re.IGNORECASE,
    )
    if not match:
        match = re.search(
            rf"\b{re.escape(duration)}\b.{{0,24}}?\b(?:owned|qty)\s*[:=]?\s*(\d{{1,3}})\b",
            text, re.IGNORECASE,
        )
    return int(match.group(1)) if match else 0


def parse_resin_amount(screen_text: str) -> int | None:
    """Return an explicitly OCR-confirmed Resin balance; unknown remains None."""
    text = str(screen_text or "")
    patterns = (
        r"\bresin\s*[:：]?\s*(\d[\d,]*)\b",
        r"\b(\d[\d,]*)\s*(?:/\s*\d[\d,]*\s*)?resin\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            try:
                return int(match.group(1).replace(",", ""))
            except ValueError:
                return None
    return None


def parse_odyssey_stamina(screen_text: str) -> int | None:
    """Read the current side of an explicit X/26 Odyssey stamina counter."""
    text = str(screen_text or "")
    patterns = (
        r"\bstamina\s*[:：]?\s*(\d{1,2})\s*/\s*26\b",
        r"\b(\d{1,2})\s*/\s*26\s*(?:stamina|odyssey)\b",
        r"\b(\d{1,2})\s*/\s*26\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            value = int(match.group(1))
            return value if 0 <= value <= 26 else None
    return None


def _text(inspection: dict) -> str:
    return str(inspection.get("text") or "")


def _safe(executor: Any, inspection: dict, diamond_guard, routine: str) -> None:
    if diamond_guard(_text(inspection)):
        raise RuntimeError(f"{routine}: monetization / Diamond purchase surface detected; action stopped.")


def _capture(executor: Any, instance_id: str, adb_path: str, adb_serial: str) -> dict:
    return executor._capture_inspection(instance_id, adb_path, adb_serial)


def _tap(
    executor: Any, instance_id: str, routine: str, adb_path: str, adb_serial: str,
    inspection: dict, labels: tuple[str, ...], taps: list[dict], stop_event=None,
    row_labels: tuple[str, ...] = (),
    allow_missing: bool = False,
) -> dict | None:
    if stop_event is not None and stop_event.is_set():
        raise RuntimeError(f"{routine}: stopped by operator.")
    region = executor._best_region(inspection, labels) if labels else None
    if region is None and row_labels:
        region = executor._find_same_row_action(inspection, row_labels, labels)
    if region is None:
        if allow_missing:
            return None
        raise RuntimeError(f"{routine}: no OCR-confirmed control among {', '.join(labels)}.")
    return executor._tap_verified_region(
        instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event,
    )


def _tap_free_claim(executor, instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event=None):
    return _tap(
        executor, instance_id, routine, adb_path, adb_serial, inspection,
        ("Claim", "Free Claim"), taps, stop_event,
        row_labels=("Free", "Daily Free", "Free Reward"), allow_missing=True,
    )


def _green(region: dict, image) -> bool:
    """Reject numeric stage tiles unless their sampled center is visibly green."""
    try:
        x = max(0, min(image.width - 1, int(region["left"]) + int(region["width"]) // 2))
        y = max(0, min(image.height - 1, int(region["top"]) + int(region["height"]) // 2))
        pixel = image.convert("RGB").getpixel((x, y))
        red, green, blue = pixel[:3]
        return green >= 80 and green > red * 1.18 and green > blue * 1.08
    except Exception:
        return False


def _purple(region: dict, image) -> bool:
    """Require the Legacy Claim control to visibly use the purple ready state."""
    try:
        x = max(0, min(image.width - 1, int(region["left"]) + int(region["width"]) // 2))
        y = max(0, min(image.height - 1, int(region["top"]) + int(region["height"]) // 2))
        red, green, blue = image.convert("RGB").getpixel((x, y))[:3]
        return red >= 85 and blue >= 105 and red > green * 1.22 and blue > green * 1.25
    except Exception:
        return False


def _highest_green_stage(inspection: dict) -> dict | None:
    candidates = []
    for region in inspection.get("regions", []):
        label = str(region.get("label") or "").strip()
        if not re.fullmatch(r"\d{1,4}", label):
            continue
        if _green(region, inspection["image"]):
            candidates.append((int(label), region))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def _open_colony_drawer(executor, instance_id, routine, adb_path, adb_serial, stop_event, taps):
    inspection = _capture(executor, instance_id, adb_path, adb_serial)
    if not any(executor._best_region(inspection, (name,)) for name in ("Mantis Cave", "Insect Farm")):
        more = executor._best_region(inspection, ("More",))
        if more is not None:
            inspection = executor._tap_verified_region(
                instance_id, routine, adb_path, adb_serial, inspection, more, taps, stop_event,
            )
    return inspection


def _navigate_to_colony_target(executor, instance_id, routine, target, adb_path, adb_serial, taps, stop_event):
    inspection = _open_colony_drawer(
        executor, instance_id, routine, adb_path, adb_serial, stop_event, taps,
    )
    region = executor._best_region(inspection, (target,))
    if region is None:
        raise RuntimeError(f"{routine}: the nest HUD drawer did not expose an OCR-confirmed {target} entry.")
    return executor._tap_verified_region(
        instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event,
    )


def execute_shield_inventory(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"])
    routine = "Shield"
    taps: list[dict] = []
    inspection = _capture(executor, instance_id, adb_path, adb_serial)
    text = _text(inspection)
    _safe(executor, inspection, diamond_guard, routine)
    if options.get("auto_shield") is not True:
        return {"executor": "windows_adb_inventory_shield", "verified": True, "skipped": "auto shield disabled", "taps": taps}
    remaining = None
    from .runtime_worker import shield_timer_seconds
    remaining = shield_timer_seconds(text)
    threshold = int(options.get("auto_shield_below_minutes", 30)) * 60
    if remaining is not None and remaining > threshold:
        return {"executor": "windows_adb_inventory_shield", "verified": True,
                "shield_seconds_remaining": remaining, "skipped": "shield above threshold", "taps": taps}
    if options.get("skip_if_outbound_combat_or_scout") is True and has_outbound_combat_or_scout(text):
        record_execution_log(instance_id, routine, "WARN", "Outbound combat/scout march detected; Auto-Bubble skipped.")
        return {"executor": "windows_adb_inventory_shield", "verified": True, "skipped": "outbound combat/scout march", "taps": taps}
    if remaining is None:
        raise RuntimeError("Shield timer could not be read from the live HUD; inventory was not used.")
    buff = executor._best_region(inspection, ("Buffs", "Buff", "Bag"))
    if buff is None:
        raise RuntimeError("No OCR-confirmed Buffs / Bag control was visible; Auto-Bubble stopped.")
    entry_label = str(buff.get("label") or "")
    inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, buff, taps, stop_event)
    if entry_label == "Bag" and not any(parse_shield_inventory(_text(inspection)).values()):
        buffs_tab = executor._best_region(inspection, ("Buffs", "Buff"))
        if buffs_tab is not None:
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, buffs_tab, taps, stop_event)
    text = _text(inspection)
    _safe(executor, inspection, diamond_guard, routine)
    inventory = parse_shield_inventory(text)
    selected = select_owned_shield(options.get("shield_priority", list(PEACE_SHIELD_DURATIONS)), inventory)
    if selected is None:
        message = "NO INVENTORY SHIELD AVAILABLE — DIAMOND PURCHASE BLOCKED"
        record_execution_log(instance_id, routine, "WARN", message)
        return {"executor": "windows_adb_inventory_shield", "verified": True, "skipped": message,
                "inventory": inventory, "diamond_spend": 0, "taps": taps}
    row_labels = (selected, selected.replace("Peace Shield", "Shield"))
    use = executor._find_same_row_action(inspection, row_labels, ("Use",))
    if use is None:
        raise RuntimeError(f"{selected} is owned, but its same-row Use button was not OCR-confirmed. No action taken.")
    if re.search(r"\bBuy\s*&\s*Use\b|\bBuy and Use\b", text, re.IGNORECASE):
        raise RuntimeError("Buy & Use surface detected; inventory-only shield use blocked.")
    before = remaining
    after = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, use, taps, stop_event)
    renewed = shield_timer_seconds(_text(after))
    if renewed is None or renewed <= before:
        raise RuntimeError("Shield Use was tapped, but the live HUD did not confirm an increased shield timer.")
    record_execution_log(instance_id, routine, "SUCCESS",
                         f"Used owned {selected}; renewed shield timer verified. Diamond spend: 0.")
    return {"executor": "windows_adb_inventory_shield", "verified": True,
            "shield_item_used": selected, "inventory": inventory,
            "shield_seconds_remaining": renewed, "diamond_spend": 0, "taps": taps}


def _close_modal_if_present(executor, instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event=None):
    close = executor._best_region(inspection, ("Close X",))
    if close is None:
        return inspection
    return executor._tap_verified_region(
        instance_id, routine, adb_path, adb_serial, inspection, close, taps, stop_event,
    )


def _wheat_balance(screen_text: str) -> int | None:
    text = str(screen_text or "")
    match = re.search(r"\bWheat(?:\s+Balance)?\s*[:：]?\s*([0-9][0-9,]*)\b", text, re.IGNORECASE)
    if not match:
        return None
    try:
        return int(match.group(1).replace(",", ""))
    except ValueError:
        return None


def _wheat_price_verified(screen_text: str, item: str, price: int) -> bool:
    text = str(screen_text or "")
    amount = f"{price:,}"
    return bool(
        re.search(rf"{re.escape(item)}.{{0,45}}{re.escape(amount)}\s*Wheat", text, re.IGNORECASE)
        or re.search(rf"{re.escape(amount)}\s*Wheat.{{0,45}}{re.escape(item)}", text, re.IGNORECASE)
    )


def execute_adventure(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"]); routine = "Adventure"; taps = []
    inspection = executor._navigate_to_building(
        instance_id, routine, adb_path, adb_serial, "Adventure", taps, stop_event,
    )
    _safe(executor, inspection, diamond_guard, routine)
    completed = []
    if options.get("claim_daily_reward_chest") is True:
        chest = executor._best_region(inspection, ("Daily Reward Chest", "Daily Reward", "Reward Chest"))
        if chest is not None:
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, chest, taps, stop_event)
            claim = executor._best_region(inspection, ("Claim",))
            if claim is not None and not diamond_guard(_text(inspection)):
                inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, claim, taps, stop_event)
                inspection = _close_modal_if_present(executor, instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event)
                completed.append("Adventure Daily Reward")
    if options.get("claim_exchange_free_speedup") is True or options.get("buy_regal_egg_with_wheat") is True or options.get("buy_superior_egg_with_wheat") is True:
        shop = executor._best_region(inspection, ("Adventure Exchange Shop", "Exchange Shop"))
        if shop is not None:
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, shop, taps, stop_event)
            _safe(executor, inspection, diamond_guard, routine)
            if options.get("claim_exchange_free_speedup") is True:
                speed = executor._find_same_row_action(
                    inspection, ("10-min Speed ↑", "10 min Speed ↑", "10-minute Speed ↑", "Speed ↑"),
                    ("Free",),
                )
                if speed is not None and re.search(r"Remaining\s*:\s*1\b|1\s*remaining", _text(inspection), re.IGNORECASE):
                    inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, speed, taps, stop_event)
                    completed.append("Adventure free 10-minute Speed Up")
            # Optional egg purchases are wheat-only and require both a readable balance
            # and the exact item/price row. No premium-currency prompt is ever accepted.
            balance = _wheat_balance(_text(inspection))
            for enabled_key, item, price in (
                ("buy_regal_egg_with_wheat", "Regal Egg", 1000),
                ("buy_superior_egg_with_wheat", "Superior Egg", 2500),
            ):
                if options.get(enabled_key) is not True:
                    continue
                text = _text(inspection)
                _safe(executor, inspection, diamond_guard, routine)
                if balance is None or balance < price or not _wheat_price_verified(text, item, price):
                    record_execution_log(instance_id, routine, "INFO",
                        f"{item} skipped: exact {price:,} Wheat price and sufficient balance were not both verified.")
                    continue
                buy = executor._find_same_row_action(inspection, (item,), ("Buy", "Exchange"))
                if buy is not None:
                    inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, buy, taps, stop_event)
                    _safe(executor, inspection, diamond_guard, routine)
                    balance = _wheat_balance(_text(inspection))
                    completed.append(f"Purchased {item} with verified Wheat")
            inspection = _close_modal_if_present(executor, instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event)
    if options.get("challenge_highest_unlocked_stage") is True:
        stage = _highest_green_stage(inspection)
        if stage is not None:
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, stage, taps, stop_event)
            text = _text(inspection)
            if re.search(r"\b(?:challenge|sweep)\s*1x\b", text, re.IGNORECASE):
                challenge = executor._best_region(inspection, ("Challenge 1x", "Sweep 1x"))
                if challenge is not None:
                    inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, challenge, taps, stop_event)
                    completed.append("Adventure highest green stage challenge/sweep")
    if not completed:
        raise RuntimeError("Adventure exposed no verified daily reward claim, free speedup, Wheat exchange, or completed 1x stage challenge.")
    return {"executor": "windows_adb_adventure", "verified": True,
            "completed_actions": completed, "tap_count": len(taps), "taps": taps, "diamond_spend": 0}


def _ensure_skip_animation(executor, instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event=None):
    text = _text(inspection)
    checked = re.search(r"(?:☑|✓|✔)\s*Skip Animation|Skip Animation\s*(?:\[\s*[xX✓✔]\s*\]|☑|✓|✔|checked|on\b)", text, re.IGNORECASE)
    unchecked = re.search(r"(?:☐|□)\s*Skip Animation|Skip Animation\s*(?:\[\s*\]|☐|□|unchecked|off\b)", text, re.IGNORECASE)
    if checked:
        return inspection, True
    if unchecked:
        region = executor._best_region(inspection, ("Skip Animation",))
        if region is not None:
            after = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event)
            if re.search(r"(?:☑|✓|✔)\s*Skip Animation|Skip Animation\s*(?:\[\s*[xX✓✔]\s*\]|☑|✓|✔|checked|on\b)", _text(after), re.IGNORECASE):
                return after, True
    record_execution_log(instance_id, routine, "WARN",
        "Skip Animation is not visibly checked; it was not toggled because the checkbox state could not be verified.")
    return inspection, False


def execute_hatchery(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"]); routine = "Hatchery"; taps = []
    inspection = executor._navigate_to_building(
        instance_id, routine, adb_path, adb_serial, "Hatchery", taps, stop_event,
    )
    _safe(executor, inspection, diamond_guard, routine)
    skip_enabled = True
    if options.get("skip_animation") is True:
        inspection, skip_enabled = _ensure_skip_animation(
            executor, instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
        )
    completed = []
    for tab, count_key in (("Basic Hatch", "basic_free_hatches"),
                           ("Regal Hatch", "regal_free_hatches"),
                           ("Superior Hatch", "superior_free_hatches")):
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Hatchery routine stopped by operator.")
        region = executor._best_region(inspection, (tab,))
        if region is None:
            continue
        inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event)
        _safe(executor, inspection, diamond_guard, routine)
        remaining = max(0, min(5, int(options.get(count_key, 0) or 0)))
        free_attempts = 0
        if skip_enabled:
            for _ in range(remaining):
                free = executor._best_region(inspection, ("Free Hatch",))
                if free is None:
                    break
                inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, free, taps, stop_event)
                _safe(executor, inspection, diamond_guard, routine)
                inspection = _close_modal_if_present(executor, instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event)
                free_attempts += 1
        if free_attempts:
            completed.append(f"{tab} • {free_attempts} free attempt(s)")
        elif skip_enabled and options.get("hatch_owned_eggs") is True:
            owned = re.search(r"\bowned\s+eggs?\s*[:=]?\s*(\d+)\b", _text(inspection), re.IGNORECASE)
            hatch_ten = executor._best_region(inspection, ("Hatch 10x", "Hatch 10"))
            if owned and int(owned.group(1)) >= 10 and hatch_ten is not None:
                inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, hatch_ten, taps, stop_event)
                completed.append(tab + " • owned eggs")
    if not completed:
        raise RuntimeError("No Basic, Regal, or Superior free attempt was OCR-confirmed as available.")
    return {"executor": "windows_adb_hatchery", "verified": True,
            "free_hatches_completed": completed, "tap_count": len(taps), "taps": taps, "diamond_spend": 0}


def execute_mechanical_workshop(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"]); routine = "Mechanical Workshop"; taps = []; completed = []
    inspection = executor._navigate_to_building(
        instance_id, routine, adb_path, adb_serial, "Mechanical Scorpion", taps, stop_event,
    )
    _safe(executor, inspection, diamond_guard, routine)
    test_facility = executor._best_region(inspection, ("Test Facility",))
    if test_facility is not None:
        inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, test_facility, taps, stop_event)
        idle = executor._find_same_row_action(inspection, ("Idle Rewards", "Idle Reward"), ("Claim",))
        if options.get("claim_test_facility_idle_rewards") is True and idle is not None:
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, idle, taps, stop_event)
            completed.append("Test Facility idle rewards")
        if options.get("use_free_test_facility_speedups") is True:
            for _ in range(3):
                speed = executor._find_same_row_action(
                    inspection, ("2-hour Speed ↑", "2 hour Speed ↑", "2h Speed ↑"), ("Free",),
                )
                if speed is None:
                    break
                inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, speed, taps, stop_event)
                completed.append("Free Test Facility speedup")
                _safe(executor, inspection, diamond_guard, routine)
        if options.get("claim_permanent_privilege_card_reward") is True and re.search(
            r"You['’]ve permanently activated the Privilege Card", _text(inspection), re.IGNORECASE,
        ):
            claim = executor._find_same_row_action(inspection, ("Privilege Card", "Daily Reward"), ("Claim",))
            if claim is not None:
                inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, claim, taps, stop_event)
                completed.append("Permanent Privilege Card reward")
        inspection = _close_modal_if_present(executor, instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event)
    dispatch = executor._best_region(inspection, ("Dispatch Quest",))
    if dispatch is not None:
        inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, dispatch, taps, stop_event)
        my_quests = executor._best_region(inspection, ("My Quests",))
        if my_quests is not None:
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, my_quests, taps, stop_event)
        if options.get("execute_ready_my_quests") is True and re.search(r"\bReady\b|\b0\s*/\s*\d+\b", _text(inspection), re.IGNORECASE):
            for _ in range(8):
                action = executor._find_same_row_action(
                    inspection, ("Ready", "My Quest", "Quest Ready"),
                    ("Super Execute", "Execute") if options.get("allow_super_execute") is True else ("Execute",),
                )
                if action is None:
                    break
                inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, action, taps, stop_event)
                completed.append("My Quest Execute")
                _safe(executor, inspection, diamond_guard, routine)
                inspection = _close_modal_if_present(executor, instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event)
        if options.get("free_refresh_only") is True:
            refresh = executor._find_same_row_action(inspection, ("Refresh", "Refresh Quest"), ("Free",))
            if refresh is not None:
                inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, refresh, taps, stop_event)
                completed.append("Free quest refresh")
        ally = executor._best_region(inspection, ("Ally Quests",)) if options.get("assist_ally_quests") is True else None
        if ally is not None:
            try:
                inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, ally, taps, stop_event)
            except RuntimeError as error:
                if "Screen did not change after tapping" not in str(error):
                    raise
            progress = re.search(r"Ally Assists\s*:\s*(\d+)\s*/\s*5", _text(inspection), re.IGNORECASE)
            current = int(progress.group(1)) if progress else 5
            for _ in range(max(0, min(5, int(options.get("max_ally_assists", 5)) - current))):
                assist = executor._find_same_row_action(inspection, ("Ally Quest", "Ready", "Assist"), ("Assist",))
                if assist is None:
                    break
                inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, assist, taps, stop_event)
                completed.append("Ally Quest Assist")
        loot_tab = executor._best_region(inspection, ("Loot",))
        if loot_tab is not None and options.get("loot_unoccupied_nodes") is True:
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, loot_tab, taps, stop_event)
            attempts = re.search(r"Lootable Attempts Left\s*:\s*(\d+)\s*/\s*5", _text(inspection), re.IGNORECASE)
            if attempts and int(attempts.group(1)) > 0:
                node = None
                for level in range(1, int(options.get("max_loot_level", 4)) + 1):
                    node = executor._best_region(inspection, (f"Lv.{level}", f"Lv. {level}"))
                    if node is not None:
                        break
                if node is not None:
                    inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, node, taps, stop_event)
                    text = _text(inspection)
                    if loot_requirements_verified(text):
                        loot = executor._find_same_row_action(
                            inspection, ("Loot Requirements", "Requirements Met"), ("Loot",),
                        )
                        if loot is not None:
                            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, loot, taps, stop_event)
                            completed.append("Verified dispatch loot")
        treasure = executor._best_region(inspection, ("Treasure",))
        if treasure is not None and options.get("treasure_excavation") is True:
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, treasure, taps, stop_event)
            shards = parse_shard_inventory(_text(inspection))
            if all(shards[f"M{i}"] >= 1 for i in range(1, 8)):
                skip_enabled = False
                if options.get("skip_treasure_animation") is True:
                    inspection, skip_enabled = _ensure_skip_animation(
                        executor, instance_id, routine, adb_path, adb_serial, inspection, taps, stop_event,
                    )
                dig = executor._best_region(inspection, ("Treasure Excavation",)) if skip_enabled else None
                if dig is not None:
                    inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, dig, taps, stop_event)
                    completed.append("Treasure Excavation")
    if not completed:
        raise RuntimeError("Mechanical Workshop exposed no completed OCR-confirmed idle reward, ready quest, free refresh, assist, loot, or complete shard set.")
    return {"executor": "windows_adb_mechanical_workshop", "verified": True,
            "completed_actions": completed, "tap_count": len(taps), "taps": taps, "diamond_spend": 0}


def execute_insect_farm(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"]); routine = "Insect Farm"; taps = []; completed = []
    inspection = _navigate_to_colony_target(
        executor, instance_id, routine, "Insect Farm", adb_path, adb_serial, taps, stop_event,
    )
    _safe(executor, inspection, diamond_guard, routine)
    collect = executor._best_region(inspection, ("Collect All",))
    if options.get("collect_all_finished_eggs") is True and collect is not None:
        inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, collect, taps, stop_event)
        completed.append("Collect All")
    if options.get("claim_permanent_hatch_card_reward") is True and re.search(
        r"You['’]ve permanently activated the Hatch Card", _text(inspection), re.IGNORECASE,
    ):
        claim = executor._find_same_row_action(inspection, ("Hatch Card", "Daily Reward"), ("Claim",))
        if claim is not None:
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, claim, taps, stop_event)
            completed.append("Permanent Hatch Card reward")
    hatch_eggs = executor._best_region(inspection, ("Hatch Eggs",))
    if options.get("hatch_eggs") is True and hatch_eggs is not None:
        inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, hatch_eggs, taps, stop_event)
        empty_plot = executor._find_same_row_action(inspection, ("Empty Plot", "Empty Nest", "Choose an Egg to Hatch"), ("+", "Add"))
        opened_empty_plot = empty_plot is not None
        if opened_empty_plot:
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, empty_plot, taps, stop_event)
        quality = str(options.get("insect_quality", "All"))
        unit = str(options.get("insect_unit", "All"))
        if quality != "All" and opened_empty_plot:
            choice = executor._best_region(inspection, (quality,))
            if choice is None:
                raise RuntimeError(f"Insect Farm: configured egg quality {quality} was not OCR-confirmed; no egg was selected.")
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, choice, taps, stop_event)
        if unit != "All" and opened_empty_plot:
            choice = executor._best_region(inspection, (unit,))
            if choice is None:
                raise RuntimeError(f"Insect Farm: configured egg unit {unit} was not OCR-confirmed; no egg was selected.")
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, choice, taps, stop_event)
        _safe(executor, inspection, diamond_guard, routine)
        duration = str(options.get("preferred_egg_duration", "2h"))
        if opened_empty_plot and explicit_owned_egg_count(_text(inspection), duration) > 0:
            egg = executor._best_region(inspection, (duration, duration + " Egg"))
            if egg is not None:
                inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, egg, taps, stop_event)
                hatch = executor._best_region(inspection, ("Hatch",))
                if hatch is not None:
                    inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, hatch, taps, stop_event)
                    completed.append("Hatched owned " + duration + " egg")
    if options.get("visit_helps") is True:
        visit = executor._best_region(inspection, ("Visit",))
        if visit is not None:
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, visit, taps, stop_event)
            for tab in ("Alliance", "Recent"):
                region = executor._best_region(inspection, (tab,))
                if region is not None:
                    try:
                        inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event)
                    except RuntimeError as error:
                        # An already-selected tab can be OCR-visible but produce no
                        # screen transition. Keep the last valid view and continue.
                        if "Screen did not change after tapping" not in str(error):
                            raise
                limit = max(0, min(50, int(options.get("max_visit_helps", 50))))
                for _ in range(limit):
                    progress = re.search(r"Visit\s*(?:Help|Helps)?\s*[:=]?\s*(\d+)\s*/\s*50", _text(inspection), re.IGNORECASE)
                    current = int(progress.group(1)) if progress else 50
                    if current >= limit:
                        break
                    operate = executor._best_region(inspection, ("Operate",))
                    if operate is None:
                        break
                    inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, operate, taps, stop_event)
                    help_icon = executor._best_region(inspection, ("Help", "+10 Hatch EXP", "Egg Help"))
                    if help_icon is None:
                        break
                    inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, help_icon, taps, stop_event)
                    completed.append("Visit egg help")
                    back = executor._best_region(inspection, ("Return",))
                    if back is not None:
                        inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, back, taps, stop_event)
                    else:
                        break
                progress = re.search(r"Visit\s*(?:Help|Helps)?\s*[:=]?\s*(\d+)\s*/\s*50", _text(inspection), re.IGNORECASE)
                if progress and int(progress.group(1)) >= limit:
                    break
    if not completed:
        raise RuntimeError("Insect Farm exposed no completed OCR-confirmed Collect All, owned egg hatch, Hatch Card, or Visit help action.")
    return {"executor": "windows_adb_insect_farm", "verified": True,
            "completed_actions": completed, "tap_count": len(taps), "taps": taps, "diamond_spend": 0}


def execute_mantis_gathering(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard, rules=None):
    instance_id = str(instance["id"]); routine = "Mantis Gathering"; taps = []
    hud = _capture(executor, instance_id, adb_path, adb_serial)
    hud_text = _text(hud)
    queue = parse_march_queue(hud_text)
    if queue is None or queue["available_marches"] < 1:
        raise RuntimeError("Mantis Cave: live March Queue could not verify an available slot; deployment blocked.")
    record_execution_log(instance_id, routine, "INFO",
        f"Live March Queue verified {queue['active_marches']}/{queue['max_marches']} before Mantis deployment.")
    reserve = (rules or {}).get("stamina_ap_reserve", {})
    violations = reserve_floor_violations(hud_text, reserve)
    if violations:
        detail = " ".join(violations)
        record_execution_log(instance_id, routine, "WARN", "Mantis Cave deployment blocked by reserve floor: " + detail)
        raise RuntimeError("Mantis Cave deployment blocked by Stamina/AP reserve floor: " + detail)
    inspection = _navigate_to_colony_target(
        executor, instance_id, routine, "Mantis Cave", adb_path, adb_serial, taps, stop_event,
    )
    floor = int(options.get("mantis_cave_floor", 1))
    if not 1 <= floor <= 10:
        raise RuntimeError("Mantis Cave floor must be between Lv. 1 (Safe) and Lv. 10.")
    floor_region = None
    for _ in range(6):
        floor_region = executor._best_region(inspection, (f"Lv. {floor} (Safe)" if floor == 1 else f"Lv. {floor}", f"Lv.{floor}", f"Floor {floor}"))
        if floor_region is not None:
            break
        scrolled = executor._safe_swipe_page(instance_id, routine, adb_path, adb_serial, inspection, stop_event)
        if scrolled is None:
            break
        inspection = scrolled
    if floor_region is None:
        raise RuntimeError(f"Mantis Cave Lv. {floor}: configured floor was not visible after OCR-grounded scrolling; Enter was not tapped.")
    inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, floor_region, taps, stop_event)
    enter = executor._best_region(inspection, ("Enter",))
    if enter is None:
        raise RuntimeError(f"Mantis Cave Lv. {floor}: Enter was not OCR-confirmed.")
    inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, enter, taps, stop_event)
    _safe(executor, inspection, diamond_guard, routine)
    # Never treat the absence of an occupancy label as proof of an empty limb.
    for section in range(10):
        text = _text(inspection)
        if re.search(r"\bCollecting\b|\boccupied\b|\b35\s*%|\b33\s*%", text, re.IGNORECASE):
            search = executor._best_region(inspection, ("Search", "Magnifying Glass"))
            if search is not None:
                inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, search, taps, stop_event)
                continue
        vacant = re.search(r"\b(?:unoccupied|empty limb|vacant limb)\b", text, re.IGNORECASE)
        deploy = executor._find_same_row_action(
            inspection, ("Unoccupied", "Empty Limb", "Vacant Limb"), ("Deploy", "Gather"),
        ) if vacant else None
        if vacant and deploy is not None:
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, deploy, taps, stop_event)
            return {"executor": "windows_adb_mantis_gathering", "verified": True,
                    "floor": floor, "deployed": True, "tap_count": len(taps), "taps": taps}
        switch = executor._find_same_row_action(
            inspection, ("Section", "Section < >"), (">", "Next Section"),
        )
        if switch is None:
            switch = executor._best_region(inspection, ("Section >", "Next Section"))
        if switch is None:
            switch = executor._best_region(inspection, ("Search", "Magnifying Glass"))
        if switch is None:
            break
        inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, switch, taps, stop_event)
        _safe(executor, inspection, diamond_guard, routine)
    raise RuntimeError("Mantis Cave: no limb was explicitly OCR-marked Unoccupied / Empty; occupied and red-shield limbs were skipped.")


_EVOLUTION_CONTEXT_PAID_CONTROLS = (
    re.compile(r"\b\d[\d,]*\s*💎\s*speed\s*up\s*now\b", re.IGNORECASE),
    re.compile(r"\bquick\s*complete\b", re.IGNORECASE),
)


def _evolution_safe_text(inspection: dict, diamond_guard, routine: str) -> str:
    """Ignore only the two documented paid buttons as background context."""
    text = _text(inspection)
    cleaned = text
    for pattern in _EVOLUTION_CONTEXT_PAID_CONTROLS:
        cleaned = pattern.sub(" ", cleaned)
    if diamond_guard(cleaned):
        raise RuntimeError(f"{routine}: unexpected monetization surface detected; action stopped.")
    for region in inspection.get("regions", []):
        label = str(region.get("label") or "")
        if not is_monetization_blocked(label):
            continue
        if any(pattern.fullmatch(label.strip()) for pattern in _EVOLUTION_CONTEXT_PAID_CONTROLS):
            continue
        # OCR can split number, gem icon, and button text into adjacent regions.
        if re.fullmatch(r"(?:500|200)\s*💎", label.strip(), re.IGNORECASE):
            continue
        if re.fullmatch(r"(?:Speed\s*Up\s*Now|Quick\s*Complete)", label.strip(), re.IGNORECASE):
            continue
        raise RuntimeError(f"{routine}: unexpected paid control '{label}' detected; action stopped.")
    return cleaned


def _evolution_tap(executor, instance_id: str, routine: str, adb_path: str, adb_serial: str,
                   inspection: dict, region: dict, taps: list[dict], stop_event,
                   diamond_guard) -> dict:
    _evolution_safe_text(inspection, diamond_guard, routine)
    label = str(region.get("label") or "").strip()
    if is_monetization_blocked(label):
        raise RuntimeError(f"{routine}: blocked paid control '{label}' was not tapped.")
    safe_inspection = dict(inspection)
    safe_inspection["text"] = _evolution_safe_text(inspection, diamond_guard, routine)
    return executor._tap_verified_region(
        instance_id, routine, adb_path, adb_serial,
        safe_inspection, region, taps, stop_event,
    )


def _evolution_region(executor, inspection: dict, labels: tuple[str, ...]) -> dict | None:
    return executor._best_region(inspection, labels)


def _evolution_button_is_enabled(region: dict | None, inspection: dict) -> bool:
    return bool(region is not None and _green(region, inspection["image"]))


def execute_evolution_cave_legacy(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"])
    routine = "Evolution Cave — Legacy"
    taps: list[dict] = []
    completed: list[str] = []
    inspection = executor._navigate_to_building(
        instance_id, routine, adb_path, adb_serial, "Evolution Cave", taps, stop_event,
    )
    _evolution_safe_text(inspection, diamond_guard, routine)
    legacy_tab = _evolution_region(executor, inspection, ("Legacy",))
    if legacy_tab is not None:
        inspection = _evolution_tap(
            executor, instance_id, routine, adb_path, adb_serial,
            inspection, legacy_tab, taps, stop_event, diamond_guard,
        )

    # Claim only a completed Legacy whose Claim button is visibly purple.
    claim = _evolution_region(executor, inspection, ("Claim",))
    legacy_make_view = bool(re.search(r"\b(?:Common|Exclusively)\b", _text(inspection), re.IGNORECASE))
    if options.get("claim_completed_legacy") is True and legacy_make_view and claim is not None:
        if _purple(claim, inspection["image"]):
            inspection = _evolution_tap(
                executor, instance_id, routine, adb_path, adb_serial,
                inspection, claim, taps, stop_event, diamond_guard,
            )
            completed.append("Claim completed Legacy")

    make_view = bool(re.search(r"\b(?:Common|Exclusively)\b", _text(inspection), re.IGNORECASE))
    resin = parse_resin_amount(_text(inspection))
    make = _evolution_region(executor, inspection, ("Make",))
    minimum = max(100, int(options.get("make_minimum_resin", 100)))
    if (
        make_view and resin is not None and resin >= minimum
        and _evolution_button_is_enabled(make, inspection)
    ):
        inspection = _evolution_tap(
            executor, instance_id, routine, adb_path, adb_serial,
            inspection, make, taps, stop_event, diamond_guard,
        )
        completed.append(f"Make Legacy ({resin} Resin available)")

    # Resin Production is touched only when the tab itself has a red notification dot.
    production_tab = _evolution_region(executor, inspection, ("Resin Production",))
    production_ready = bool(
        production_tab is not None
        and has_red_notification_badge(inspection["image"], production_tab)
    )
    if options.get("resin_production_red_dot_only") is True and production_ready:
        inspection = _evolution_tap(
            executor, instance_id, routine, adb_path, adb_serial,
            inspection, production_tab, taps, stop_event, diamond_guard,
        )
        production_claim = executor._find_same_row_action(
            inspection, ("Resin Production", "Finished Resin", "Resin"), ("Claim",),
        )
        if production_claim is None:
            claim = _evolution_region(executor, inspection, ("Claim",))
            production_claim = claim if re.search(r"\b(?:ready|finished|complete)\b", _text(inspection), re.IGNORECASE) else None
        if production_claim is not None:
            inspection = _evolution_tap(
                executor, instance_id, routine, adb_path, adb_serial,
                inspection, production_claim, taps, stop_event, diamond_guard,
            )
            completed.append("Claim finished Resin")
        start_cycle = _evolution_region(executor, inspection, ("Produce", "Start Production", "Start"))
        if start_cycle is not None and _green(start_cycle, inspection["image"]):
            inspection = _evolution_tap(
                executor, instance_id, routine, adb_path, adb_serial,
                inspection, start_cycle, taps, stop_event, diamond_guard,
            )
            completed.append("Start next Resin production cycle")

    # Legacy Storage is opened only for its own red notification dot.
    storage_tab = _evolution_region(executor, inspection, ("Legacy Storage",))
    if (
        options.get("legacy_storage_red_dot_only") is True
        and storage_tab is not None
        and has_red_notification_badge(inspection["image"], storage_tab)
    ):
        inspection = _evolution_tap(
            executor, instance_id, routine, adb_path, adb_serial,
            inspection, storage_tab, taps, stop_event, diamond_guard,
        )
        completed.append("Open Legacy Storage notification")

    return {
        "executor": "windows_adb_evolution_cave_legacy",
        "verified": True,
        "completed_actions": completed,
        "tap_count": len(taps),
        "taps": taps,
        "diamond_spend": 0,
    }


def execute_evolution_cave_odyssey(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"])
    routine = "Evolution Cave — Odyssey"
    taps: list[dict] = []
    completed: list[str] = []
    inspection = executor._navigate_to_building(
        instance_id, routine, adb_path, adb_serial, "Evolution Cave", taps, stop_event,
    )
    _evolution_safe_text(inspection, diamond_guard, routine)
    odyssey_tab = _evolution_region(executor, inspection, ("Odyssey",))
    if odyssey_tab is not None:
        inspection = _evolution_tap(
            executor, instance_id, routine, adb_path, adb_serial,
            inspection, odyssey_tab, taps, stop_event, diamond_guard,
        )
    start = _evolution_region(executor, inspection, ("Start",))
    if start is not None:
        inspection = _evolution_tap(
            executor, instance_id, routine, adb_path, adb_serial,
            inspection, start, taps, stop_event, diamond_guard,
        )
        completed.append("Start Odyssey")

    # Avoid toggling Auto off: an enabled state or a green Auto control means it is already on.
    auto_enabled = bool(re.search(r"\bauto\s+mode\s+enabled\b", _text(inspection), re.IGNORECASE))
    auto_button = _evolution_region(executor, inspection, ("Auto",))
    if not auto_enabled and auto_button is not None and _green(auto_button, inspection["image"]):
        auto_enabled = True
    if options.get("auto_mode") is True and not auto_enabled and auto_button is not None:
        inspection = _evolution_tap(
            executor, instance_id, routine, adb_path, adb_serial,
            inspection, auto_button, taps, stop_event, diamond_guard,
        )
        auto_enabled = bool(re.search(r"\bauto\s+mode\s+enabled\b", _text(inspection), re.IGNORECASE))
        auto_button = _evolution_region(executor, inspection, ("Auto",))
        auto_enabled = auto_enabled or bool(auto_button is not None and _green(auto_button, inspection["image"]))
        if not auto_enabled:
            raise RuntimeError("Odyssey Auto mode could not be verified as enabled; no Odyssey attempts were made.")
        completed.append("Enable Odyssey Auto mode")

    # Each attempt is gated by a freshly read stamina counter and must consume stamina.
    for _ in range(26):
        stamina = parse_odyssey_stamina(_text(inspection))
        if stamina is None or stamina <= 0:
            break
        if not auto_enabled:
            break
        action = _evolution_region(executor, inspection, ("Odyssey",))
        if action is None:
            break
        before = stamina
        inspection = _evolution_tap(
            executor, instance_id, routine, adb_path, adb_serial,
            inspection, action, taps, stop_event, diamond_guard,
        )
        after = parse_odyssey_stamina(_text(inspection))
        if after is None or after >= before:
            break
        completed.append(f"Odyssey attempt ({before}→{after}/26 stamina)")
        if re.search(r"\b20\s*/\s*20\b", _text(inspection)):
            break

    # The center chest is opened only with a fully unlocked 20/20 counter.
    if options.get("claim_odyssey_reward_chest") is True and re.search(r"\b20\s*/\s*20\b", _text(inspection)):
        chest = _evolution_region(executor, inspection, ("Odyssey Reward",))
        if chest is not None:
            center_x = int(chest.get("left", 0)) + int(chest.get("width", 0)) / 2
            center_y = int(chest.get("top", 0)) + int(chest.get("height", 0)) / 2
            if (
                abs(center_x - inspection["image"].width / 2) <= inspection["image"].width * 0.24
                and abs(center_y - inspection["image"].height / 2) <= inspection["image"].height * 0.32
            ):
                inspection = _evolution_tap(
                    executor, instance_id, routine, adb_path, adb_serial,
                    inspection, chest, taps, stop_event, diamond_guard,
                )
                completed.append("Open Odyssey Reward chest")
                reward_claim = _evolution_region(executor, inspection, ("Claim",))
                if reward_claim is not None:
                    inspection = _evolution_tap(
                        executor, instance_id, routine, adb_path, adb_serial,
                        inspection, reward_claim, taps, stop_event, diamond_guard,
                    )
                    completed.append("Claim Odyssey Reward")

    return {
        "executor": "windows_adb_evolution_cave_odyssey",
        "verified": True,
        "completed_actions": completed,
        "tap_count": len(taps),
        "taps": taps,
        "diamond_spend": 0,
        "quick_complete_used": False,
    }


def execute_gameplay_routine(
    executor, routine_key: str, instance: dict, options: dict,
    adb_path: str, adb_serial: str, stop_event=None, diamond_guard=None, rules=None,
):
    """Dispatch the new OCR-first gameplay routines from the live ADB executor."""
    if diamond_guard is None:
        diamond_guard = lambda text: bool(re.search(r"\b(?:Buy\s*&\s*Use|Buy and Use|Diamond purchase|Gem purchase|Top Up)\b", text, re.IGNORECASE))
    if routine_key == "shield":
        return execute_shield_inventory(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "adventure":
        return execute_adventure(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "hatch_special_ants":
        return execute_hatchery(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "mechanical_workshop":
        return execute_mechanical_workshop(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "insect_farm":
        return execute_insect_farm(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "evolution_cave_legacy":
        return execute_evolution_cave_legacy(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "evolution_cave_odyssey":
        return execute_evolution_cave_odyssey(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "mantis_gathering":
        return execute_mantis_gathering(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard, rules=rules)
    raise ValueError(f"Unsupported gameplay routine: {routine_key}")
