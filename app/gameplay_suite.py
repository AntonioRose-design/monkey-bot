"""OCR-first state machines for the verified Ant Legion gameplay suite.

Every tap is delegated to DirectADBExecutor._tap_verified_region. This module
never synthesizes coordinates, buys premium currency, or treats a missing OCR
label as proof that a control is available.
"""
from __future__ import annotations

import re
from typing import Any

from .execution_logs import record_execution_log
from .auto_explorer import (
    has_centered_monetization_modal, has_red_notification_badge,
    is_hard_blocked_game_action, is_monetization_blocked, quiz_option_checkbox_region,
)

PEACE_SHIELD_DURATIONS = (
    "8-Hour Charged Peace Shield",
    "2-Hour Peace Shield",
    "8-Hour Peace Shield",
    "10-Hour Peace Shield",
    "24-Hour Peace Shield",
    "3-Day Peace Shield",
)
_SHIELD_PATTERNS = {
    "8-Hour Charged Peace Shield": (
        r"8\s*[- ]?hour\s+charged\s+(?:peace\s+)?shield",
        r"charged\s+8\s*[- ]?hour\s+(?:peace\s+)?shield",
    ),
    "2-Hour Peace Shield": (r"2\s*[- ]?hour\s+(?:peace\s+)?shield",),
    "8-Hour Peace Shield": (r"(?<!charged\s)8\s*[- ]?hour\s+(?:peace\s+)?shield",),
    "10-Hour Peace Shield": (r"10\s*[- ]?hour\s+(?:peace\s+)?shield",),
    "24-Hour Peace Shield": (r"24\s*[- ]?hour\s+(?:peace\s+)?shield",),
    "3-Day Peace Shield": (r"3\s*[- ]?day\s+(?:peace\s+)?shield",),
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
            quantity = re.search(
                r"(?:\bx\s*|\bqty\s*[:=]?\s*|\bowned\s*[:=]?\s*)(\d{1,3})\b",
                line, re.IGNORECASE,
            )
            if not quantity:
                quantity = re.search(r"\b(\d{1,3})\s*/\s*\d{1,3}\b", line)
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
        r"\bodyssey\b.{0,160}?\b(\d{1,2})\s*/\s*26\b",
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


def _filtered_region(routine: str, region: dict | None) -> dict | None:
    """destination_proof tap filter for gameplay taps.

    Badges, Train Now / diamond-instant buttons and (when normalized
    coordinates are known) the commander-avatar corner are never tap
    targets.  Shield targets always pass -- shielding is never gated.
    Commander Info routines may deliberately open the avatar corner.
    """
    if region is None:
        return None
    from .destination_proof import filter_tap_targets

    allow_commander = "commander" in str(routine or "").casefold()
    kept = filter_tap_targets([region], allow_commander=allow_commander)
    if not kept:
        raise RuntimeError(
            f"{routine}: destination_proof refused tap target "
            f"{region.get('label') or region.get('text')!r} "
            "(badge / Train Now / commander corner is never a tap target).")
    return region


def _teach_advisory_hint(executor: Any, labels: tuple[str, ...],
                         inspection: dict) -> str:
    """Advisory Teach query for a navigation miss; never tap authority.

    Returns a human hint for the failure message.  Candidates are not
    tapped: the caller still fails closed without an OCR-confirmed
    control on the current frame.
    """
    try:
        query = getattr(executor, "_teach_advisory_query", None)
        if query is None:
            from .ui_brain import brain

            query = lambda label, ocr: brain.teach_anchors(  # noqa: E731
                label, ocr_labels=ocr)
        ocr_labels = [str(r.get("label") or r.get("text") or "")
                      for r in inspection.get("regions") or []
                      if isinstance(r, dict)]
        for label in labels:
            advisory = query(label, ocr_labels) or {}
            candidates = advisory.get("candidates") or []
            if candidates and not advisory.get("tap_authority"):
                cand = candidates[0]
                return (f" Teach advisory (no tap authority): "
                        f"{cand.get('label')!r} was taught at "
                        f"x_pct={cand.get('x_pct')}, y_pct={cand.get('y_pct')}; "
                        "corroborate it on the current frame before any tap.")
    except Exception:
        pass
    return ""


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
    region = _filtered_region(routine, region)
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


def _observed_labels(inspection, limit=10):
    return ", ".join(str(r.get("label") or r.get("text") or "")
                     for r in (inspection.get("regions") or [])[:limit]
                     if isinstance(r, dict) and (r.get("label") or r.get("text")))


def _destination_proof(inspection, title_phrases, evidence_phrases):
    """Destination proven by title + >=1 destination-only evidence."""
    text = _text(inspection).casefold()
    title = [p for p in title_phrases if p.casefold() in text]
    evidence = [p for p in evidence_phrases if p.casefold() in text]
    return {"proven": bool(title and evidence), "title": title,
            "evidences": evidence, "observed": _observed_labels(inspection)}


def strict_shield_timer_seconds(screen_text):
    """Shield timer only when shield wording is on the same line.

    The legacy parser matched any h/m/clock anywhere (march timers,
    building queues), so Shield could read a foreign timer, or unknown
    scene conf 0 gave no named code (bundle 2026-12-24).
    """
    for line in str(screen_text or "").splitlines():
        if not re.search(r"shield|peace protection", line, re.I):
            continue
        clock = re.search(r"\b(\d{1,3}):(\d{2})(?::(\d{2}))?\b", line)
        if clock:
            if clock.group(3):
                return (int(clock.group(1)) * 3600 + int(clock.group(2)) * 60
                        + int(clock.group(3)))
            return int(clock.group(1)) * 60 + int(clock.group(2))  # mm:ss
        days = re.search(r"\b(\d+)\s*d(?:ays?)?\b", line, re.I)
        hours = re.search(r"\b(\d+)\s*h(?:ours?)?\b", line, re.I)
        minutes = re.search(r"\b(\d+)\s*m(?:in(?:ute)?s?)?\b", line, re.I)
        if days or hours or minutes:
            return (int(days.group(1)) * 86400 if days else 0) + \
                (int(hours.group(1)) * 3600 if hours else 0) + \
                (int(minutes.group(1)) * 60 if minutes else 0)
    return None


def _open_colony_drawer(executor, instance_id, routine, adb_path, adb_serial, stop_event, taps):
    inspection = _capture(executor, instance_id, adb_path, adb_serial)
    if any(executor._best_region(inspection, (name,))
           for name in ("Mantis Cave", "Insect Farm", "Building", "Construction")):
        return inspection
    opener = executor._best_region(
        inspection, ("More", "Building", "Buildings", "Construction"))
    if opener is None:
        # One fresh recapture (measured, bounded): a mid-animation frame
        # with scene unknown/conf 0 must not strand the routine.
        inspection = _capture(executor, instance_id, adb_path, adb_serial)
        opener = executor._best_region(
            inspection, ("More", "Building", "Buildings", "Construction"))
    if opener is None:
        raise RuntimeError(
            f"[drawer_opener_not_found] {routine}: no OCR-confirmed More / "
            f"Building / Construction drawer opener; observed "
            f"[{_observed_labels(inspection)}]. No blind tap issued."
            + _teach_advisory_hint(executor, ("More", "Building"), inspection))
    inspection = executor._tap_verified_region(
        instance_id, routine, adb_path, adb_serial, inspection, opener, taps, stop_event,
    )
    if re.search(r"commander\s+info", _text(inspection), re.I):
        raise RuntimeError(
            f"[drawer_wrong_destination_commander_info] {routine}: drawer "
            "opener landed on Commander Info; stopped without further taps.")
    return inspection


def _navigate_to_hud_menu(
    executor, instance_id: str, routine: str, target_labels: tuple[str, ...],
    adb_path: str, adb_serial: str, taps: list[dict], stop_event,
    on_page_pattern: str,
) -> dict:
    """Open a non-building HUD destination through exact OCR, More or Profile."""
    inspection = _capture(executor, instance_id, adb_path, adb_serial)
    if re.search(on_page_pattern, _text(inspection), re.IGNORECASE):
        return inspection
    target = executor._best_region(inspection, target_labels)
    if target is None:
        more = executor._best_region(inspection, ("More",))
        if more is not None:
            inspection = _safe_screen_tap(
                executor, instance_id, routine, adb_path, adb_serial, inspection, more, taps, stop_event,
            )
            target = executor._best_region(inspection, target_labels)
    if target is None:
        profile = executor._best_region(inspection, ("Profile", "Avatar", "Commander Profile"))
        if profile is not None:
            inspection = _safe_screen_tap(
                executor, instance_id, routine, adb_path, adb_serial, inspection, profile, taps, stop_event,
            )
            target = executor._best_region(inspection, target_labels)
    if target is None:
        raise RuntimeError(
            f"{routine}: no OCR-confirmed HUD / More / Profile route to {', '.join(target_labels)} was visible."
            + _teach_advisory_hint(executor, target_labels, inspection)
        )
    return _safe_screen_tap(
        executor, instance_id, routine, adb_path, adb_serial, inspection, target, taps, stop_event,
    )


def _navigate_to_colony_target(executor, instance_id, routine, target, adb_path, adb_serial, taps, stop_event):
    # Direct nameplate first (Snail/Peanut/Daisy sit on the nest).
    inspection = _capture(executor, instance_id, adb_path, adb_serial)
    direct = executor._best_region(inspection, (target,))
    if direct is not None:
        after = executor._tap_verified_region(
            instance_id, routine, adb_path, adb_serial, inspection,
            _filtered_region(routine, direct), taps, stop_event)
        if re.search(r"commander\s+info", _text(after), re.I):
            raise RuntimeError(
                f"[drawer_wrong_destination_commander_info] {routine}: "
                f"{target} nameplate tap landed on Commander Info.")
        return after
    inspection = _open_colony_drawer(
        executor, instance_id, routine, adb_path, adb_serial, stop_event, taps,
    )
    region = executor._best_region(inspection, (target,))
    if region is None:
        raise RuntimeError(
            f"[drawer_target_not_found] {routine}: the nest HUD drawer did "
            f"not expose an OCR-confirmed {target} entry; observed "
            f"[{_observed_labels(inspection)}]."
            + _teach_advisory_hint(executor, (target,), inspection))
    region = _filtered_region(routine, region)
    return executor._tap_verified_region(
        instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event,
    )


def execute_shield_inventory(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"])
    routine = "Shield"
    taps: list[dict] = []
    inspection = _capture(executor, instance_id, adb_path, adb_serial)
    text = _text(inspection)
    if not text.strip():
        inspection = _capture(executor, instance_id, adb_path, adb_serial)
        text = _text(inspection)
    _safe(executor, inspection, diamond_guard, routine)
    if options.get("auto_shield") is not True:
        return {"executor": "windows_adb_inventory_shield", "verified": True, "skipped": "auto shield disabled", "shield_activations": 0, "tap_count": 0, "taps": taps}
    # Shield starts only from the verified Nest HUD (Beard of Oz
    # 2026-12-25: it safely refused an unknown stranded Quest screen
    # with zero taps -- correct refusal, wrong start).  Routine
    # isolation recovers a proven stranded screen to the HUD before
    # this body runs; anything still unproven here parks named with
    # zero taps.  Shielding itself is never gated.
    from .routine_isolation import classify_recovery
    if classify_recovery(inspection)["screen"] != "nest_hud":
        raise RuntimeError(
            "[shield_hud_unverified] Shield: the Nest HUD was not "
            f"verified on the live frame; observed "
            f"[{_observed_labels(inspection)}]. Inventory was not used "
            "and no tap was issued; shielding remains ungated on retry "
            "from the verified HUD.")
    shield_timer_seconds = strict_shield_timer_seconds
    remaining = shield_timer_seconds(text)
    if remaining is None and not re.search(r"shield|peace protection", text, re.I):
        # A verified HUD with no shield wording/timer is an
        # unshielded nest, not an unknown scene: proceed to the
        # owned-inventory path with zero remaining.
        remaining = 0
    threshold = int(options.get("auto_shield_below_minutes", 30)) * 60
    if remaining is not None and remaining > threshold:
        return {"executor": "windows_adb_inventory_shield", "verified": True,
                "shield_seconds_remaining": remaining, "skipped": "shield above threshold", "shield_activations": 0, "tap_count": 0, "taps": taps}
    if options.get("skip_if_outbound_combat_or_scout") is True and has_outbound_combat_or_scout(text):
        record_execution_log(instance_id, routine, "WARN", "Outbound combat/scout march detected; Auto-Bubble skipped.")
        return {"executor": "windows_adb_inventory_shield", "verified": True, "skipped": "outbound combat/scout march", "shield_activations": 0, "tap_count": len(taps), "taps": taps}
    if remaining is None:
        raise RuntimeError(
            "[shield_timer_unreadable] Shield wording is visible but its "
            "timer could not be read from the same line; inventory was not used.")
    # Manual capture path: HUD Bag -> War tab -> owned 8h Shield Use
    # (count 17 -> 16, toast, no confirm, no spend).  Bag is the
    # proven entry; Buffs is only a fallback control.
    buff = executor._best_region(inspection, ("Bag", "Buffs", "Buff"))
    if buff is None:
        raise RuntimeError(
            "[shield_entry_not_found] No OCR-confirmed Bag / Buffs control "
            f"was visible on the verified HUD; observed "
            f"[{_observed_labels(inspection)}]. No tap was issued.")
    entry_label = str(buff.get("label") or "")
    inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, buff, taps, stop_event)
    if entry_label == "Bag" and not any(parse_shield_inventory(_text(inspection)).values()):
        war_tab = executor._best_region(inspection, ("War",))
        if war_tab is not None:
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, war_tab, taps, stop_event)
    if not any(parse_shield_inventory(_text(inspection)).values()):
        buffs_tab = executor._best_region(inspection, ("Buffs", "Buff"))
        if buffs_tab is not None:
            inspection = executor._tap_verified_region(instance_id, routine, adb_path, adb_serial, inspection, buffs_tab, taps, stop_event)
    text = _text(inspection)
    # The inventory itself may show Diamond Buy & Use offers for unowned cards.
    # Do not abort the whole page for those offers: selection below requires an owned
    # shield and its exact same-row green Use control, while overlapping spend regions
    # are rejected by the row matcher.
    inventory = parse_shield_inventory(text)
    selected = select_owned_shield(options.get("shield_priority", list(PEACE_SHIELD_DURATIONS)), inventory)
    if selected is None:
        message = "NO INVENTORY SHIELD AVAILABLE — DIAMOND PURCHASE BLOCKED"
        record_execution_log(instance_id, routine, "WARN", message)
        return {"executor": "windows_adb_inventory_shield", "verified": True, "skipped": message,
                "inventory": inventory, "diamond_spend": 0, "shield_activations": 0, "tap_count": len(taps), "taps": taps}
    row_labels = (selected, selected.replace("Peace Shield", "Shield"))
    use = executor._find_same_row_action(inspection, row_labels, ("Use",))
    if use is None:
        raise RuntimeError(f"[shield_use_unverified] {selected} is owned, but its same-row Use button was not OCR-confirmed. No action taken.")
    if not _green(use, inspection["image"]):
        raise RuntimeError(f"[shield_use_unverified] {selected} is owned, but its Use button was not visibly green; no shield action taken.")
    before = remaining
    safe_inspection = dict(inspection)
    safe_inspection["_verified_owned_shield_use"] = selected
    after = executor._tap_verified_region(
        instance_id, routine, adb_path, adb_serial, safe_inspection, use, taps, stop_event,
    )
    # Outcome proof, no spend: the manual Use landed on the Bag War
    # page with a toast and the owned count dropping 17 -> 16, not
    # on a HUD timer -- requiring only a HUD timer read a real
    # success as failure.  Accept any one of: renewed timer above
    # the pre-Use remaining, an activation toast, or the selected
    # owned count decreasing.  One recapture for a lagging toast;
    # the Use control is never tapped twice.
    def _outcome(frame):
        renewed_timer = shield_timer_seconds(_text(frame))
        evidences = []
        if renewed_timer is not None and renewed_timer > before:
            evidences.append("shield_timer_increased")
        if re.search(
                r"(?:peace shield|shield|protection).{0,40}"
                r"(?:activated|applied|in effect|successfully)"
                r"|(?:activated|applied).{0,40}(?:peace shield|shield)",
                _text(frame), re.IGNORECASE):
            evidences.append("shield_activation_toast")
        after_inventory = parse_shield_inventory(_text(frame))
        if 0 <= after_inventory.get(selected, 0) < inventory.get(selected, 0):
            evidences.append("owned_shield_count_decreased")
        return renewed_timer, evidences

    renewed, outcome_evidence = _outcome(after)
    if not outcome_evidence:
        after = _capture(executor, instance_id, adb_path, adb_serial)
        renewed, outcome_evidence = _outcome(after)
    if not outcome_evidence:
        raise RuntimeError(
            "[shield_outcome_unverified] Shield Use was tapped on the "
            f"owned {selected} row, but no outcome evidence appeared "
            "(expected increased shield timer, activation toast, or "
            f"owned count decrease; observed "
            f"[{_observed_labels(after)}]). Use was not tapped again "
            "and no diamond spend was issued.")
    # Return to the verified HUD so the next routine starts clean;
    # isolation recovery decides the one safe action per frame.
    returned_to_nest = (
        classify_recovery(after)["screen"] == "nest_hud")
    if not returned_to_nest:
        recover = getattr(executor, "_routine_isolation_recover", None)
        if recover is not None:
            try:
                verdict = recover(
                    instance_id, adb_path, adb_serial, "shield",
                    phase="shield_return", stop_event=stop_event)
                returned_to_nest = bool(verdict.get("recovered"))
            except Exception:
                returned_to_nest = False
    record_execution_log(instance_id, routine, "SUCCESS",
                         f"Used owned {selected}; outcome verified "
                         f"({', '.join(outcome_evidence)}). Diamond spend: 0.")
    return {"executor": "windows_adb_inventory_shield",
            "verified": bool(returned_to_nest),
            "success": bool(returned_to_nest),
            "reason": (None if returned_to_nest else
                       "shield_return_to_hud_unverified"),
            "shield_item_used": selected, "shield_activations": 1,
            "shield_applied": True, "tap_count": len(taps),
            "inventory": inventory,
            "outcome_evidence": outcome_evidence,
            "returned_to_nest": returned_to_nest,
            "shield_seconds_before": before,
            "shield_seconds_after": renewed,
            "owned_shield_count_before": inventory.get(selected, 0),
            "owned_shield_count_after": parse_shield_inventory(
                _text(after)).get(selected, 0),
            "shield_seconds_remaining": renewed, "diamond_spend": 0,
            "taps": taps}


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
    larvae_popup = re.search(
        r"Helped by .{1,80}?larvae have increased by",
        _text(inspection), re.IGNORECASE | re.DOTALL,
    )
    larvae_claim = executor._best_region(inspection, ("Collect Larvae",))
    if larvae_popup and larvae_claim is not None and _gold(larvae_claim, inspection["image"]):
        inspection = executor._tap_verified_region(
            instance_id, routine, adb_path, adb_serial,
            inspection, larvae_claim, taps, stop_event,
        )
        completed.append("Collect Larvae alliance bonus")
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
        # The red-dot gate brought us specifically into Resin Production;
        # Claim is scoped to this page and is never searched from unrelated screens.
        production_claim = _evolution_region(executor, inspection, ("Claim",))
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
    routine = "Odyssey"
    taps: list[dict] = []
    completed: list[str] = []
    inspection = executor._navigate_to_building(
        instance_id, routine, adb_path, adb_serial, "Odyssey", taps, stop_event,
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


def _region_center(region: dict) -> tuple[float, float]:
    return (
        float(region.get("left", 0)) + float(region.get("width", 0)) / 2,
        float(region.get("top", 0)) + float(region.get("height", 0)) / 2,
    )


def _bottom_right(region: dict, image, minimum_x: float = 0.55, minimum_y: float = 0.52) -> bool:
    x, y = _region_center(region)
    return x >= image.width * minimum_x and y >= image.height * minimum_y


def _gold(region: dict, image) -> bool:
    try:
        x, y = _region_center(region)
        red, green, blue = image.convert("RGB").getpixel((
            max(0, min(image.width - 1, int(x))),
            max(0, min(image.height - 1, int(y))),
        ))[:3]
        return red >= 145 and green >= 85 and red > green * 1.12 and green > blue * 1.25
    except Exception:
        return False


def _orange(region: dict, image) -> bool:
    try:
        x, y = _region_center(region)
        red, green, blue = image.convert("RGB").getpixel((
            max(0, min(image.width - 1, int(x))),
            max(0, min(image.height - 1, int(y))),
        ))[:3]
        return red >= 150 and green >= 65 and red > green * 1.20 and green > blue * 1.35
    except Exception:
        return False


def parse_owned_boost_item_count(screen_text: str) -> int | None:
    """Read an owned boost-item count only when the OCR ties it to the boost row."""
    for line in str(screen_text or "").splitlines():
        if not re.search(r"boost\s+output|resource\s+boost|output\s+boost", line, re.IGNORECASE):
            continue
        match = re.search(r"\b(\d{1,4})\s*/\s*1\b", line)
        if not match:
            match = re.search(r"\bowned\s*[:=]?\s*(\d{1,4})\b", line, re.IGNORECASE)
        if match:
            return max(0, int(match.group(1)))
    return None


def parse_merchant_resource_price(value: str) -> tuple[str, int] | None:
    """Parse only basic-resource prices; Diamond and unlabelled costs remain unsupported."""
    raw = str(value or "").strip()
    # A mixed resource + Diamond/Gem price is never an eligible resource-only offer.
    if re.search(r"\b(?:diamonds?|gems?)\b|💎", raw, re.IGNORECASE):
        return None
    match = re.search(
        r"(?:resource\s+price\s*[:：]?\s*)?([0-9][0-9,.]*(?:\s*[KMB])?)\s*(Food|Leaf|Water|Fungus|Fungi)\b",
        raw, re.IGNORECASE,
    )
    if not match:
        match = re.search(
            r"\b(Food|Leaf|Water|Fungus|Fungi)\s*[:：]?\s*([0-9][0-9,.]*(?:\s*[KMB])?)",
            raw, re.IGNORECASE,
        )
        if not match:
            return None
        resource, amount = match.group(1), match.group(2)
    else:
        amount, resource = match.group(1), match.group(2)
    try:
        from .farm_ledger import parse_compact_amount
        parsed = parse_compact_amount(amount)
    except Exception:
        parsed = None
    if parsed is None or parsed <= 0:
        return None
    canonical = "Fungus" if resource.casefold() in {"fungus", "fungi"} else resource.title()
    return canonical, parsed


def parse_honey_jar_diamonds(screen_text: str) -> int | None:
    """Read a current Diamond balance from HUD or Honey Jar OCR text."""
    text = str(screen_text or "")
    patterns = (
        r"\b(?:diamond|diamonds|gems?)\s*(?:balance|owned|available)?\s*[:：]?\s*([0-9][0-9,.]*(?:\s*[KMB])?)",
        r"\b([0-9][0-9,.]*(?:\s*[KMB])?)\s*(?:diamonds?|gems?)\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            try:
                from .farm_ledger import parse_compact_amount
                return parse_compact_amount(match.group(1))
            except Exception:
                return None
    return None


def parse_honey_jar_amount(screen_text: str) -> int | None:
    text = str(screen_text or "")
    patterns = (
        r"deposit\s+amount\s*[:：]?\s*([0-9][0-9,]*)",
        r"amount\s+selected\s*[:：]?\s*([0-9][0-9,]*)",
        r"selected\s+amount\s*[:：]?\s*([0-9][0-9,]*)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return int(match.group(1).replace(",", ""))
    return None


def _row_context(inspection: dict, region: dict, horizontal_pad: float = 0.95) -> str:
    image = inspection["image"]
    x, y = _region_center(region)
    row_tolerance = max(24.0, float(region.get("height", 1)) * 2.2)
    left = max(0.0, x - image.width * horizontal_pad)
    right = min(float(image.width), x + image.width * 0.08)
    labels = []
    for item in inspection.get("regions", []):
        cx, cy = _region_center(item)
        if abs(cy - y) <= row_tolerance and left <= cx <= right:
            labels.append(str(item.get("label") or ""))
    return " ".join(labels)


def _gold_border_present(image, button_region: dict) -> bool:
    """Find a glowing gold horizontal card edge around the button's row."""
    try:
        rgb = image.convert("RGB")
        width, height = rgb.size
        _cx, cy = _region_center(button_region)
        half_height = max(16, int(height * 0.105))
        y_top = max(0, int(cy) - half_height)
        y_bottom = min(height - 1, int(cy) + half_height)
        x_left = max(0, int(button_region.get("left", 0)) - int(width * 0.72))
        x_right = min(width - 1, int(button_region.get("left", 0)) + int(button_region.get("width", 0)) + int(width * 0.10))
        if x_right <= x_left:
            return False
        span = x_right - x_left + 1
        hits_top = hits_bottom = 0
        for x in range(x_left, x_right + 1, max(1, span // 360)):
            for y, which in ((y_top, 0), (y_bottom, 1)):
                red, green, blue = rgb.getpixel((x, y))
                if red >= 145 and green >= 85 and red > green * 1.12 and green > blue * 1.2 and blue <= 135:
                    if which == 0:
                        hits_top += 1
                    else:
                        hits_bottom += 1
        required = max(5, int(span / 360 * 3))
        return hits_top >= required or hits_bottom >= required
    except Exception:
        return False


def _skip_checkbox_checked(inspection: dict, region: dict | None = None) -> bool:
    text = _text(inspection)
    if re.search(r"(?:✓|✔|☑)\s*Skip|\bSkip\s*(?:✓|✔|☑)|\bSkip\s+(?:checked|on)\b", text, re.IGNORECASE):
        return True
    if region is None:
        region = quiz_option_checkbox_region(
            inspection["image"].width, inspection["image"].height,
            inspection.get("regions", []), "Skip",
        )
    if region is None:
        return False
    try:
        image = inspection["image"].convert("RGB")
        left = max(0, int(region.get("left", 0)) + int(region.get("width", 0)) // 4)
        top = max(0, int(region.get("top", 0)) + int(region.get("height", 0)) // 4)
        right = min(image.width, int(region.get("left", 0)) + int(region.get("width", 0)) * 3 // 4)
        bottom = min(image.height, int(region.get("top", 0)) + int(region.get("height", 0)) * 3 // 4)
        green_or_checked = 0
        pixels = 0
        for y in range(top, max(top + 1, bottom)):
            for x in range(left, max(left + 1, right)):
                red, green, blue = image.getpixel((x, y))
                pixels += 1
                if (green >= 90 and green > red * 1.12 and green > blue * 1.05) or max(red, green, blue) < 105:
                    green_or_checked += 1
        return pixels > 0 and green_or_checked / pixels >= 0.12
    except Exception:
        return False


def _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event=None):
    region = _filtered_region(routine, region)
    return executor._tap_verified_region(
        instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event,
    )


def execute_snail(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"])
    routine = "Snail"
    taps: list[dict] = []
    completed: list[str] = []
    inspection = executor._navigate_to_building(
        instance_id, routine, adb_path, adb_serial, "Snail", taps, stop_event,
    )
    _safe(executor, inspection, diamond_guard, routine)
    for option, labels in (
        ("feed_food", ("Feed Food",)),
        ("give_water", ("Give Water",)),
        ("sun_bask", ("Sun", "Bask", "Sun / Bask")),
    ):
        if options.get(option) is not True:
            continue
        region = executor._best_region(inspection, labels)
        if region is None or not _green(region, inspection["image"]):
            continue
        inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event)
        completed.append(option)

    if options.get("use_foster_organ") is True:
        foster = executor._best_region(inspection, ("Foster Organ",))
        if foster is not None:
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, foster, taps, stop_event)
            completed.append("open_foster_organ")
        _safe(executor, inspection, diamond_guard, routine)
        foster_button = executor._best_region(inspection, ("Foster 1x",))
        foster_row = _row_context(inspection, foster_button) if foster_button else ""
        free_available = bool(
            foster_button is not None
            and _green(foster_button, inspection["image"])
            and re.search(r"\bfree\b", foster_row, re.IGNORECASE)
        )
        fruit_count = None
        for line in _text(inspection).splitlines():
            if re.search(r"foster\s+fruit", line, re.IGNORECASE):
                match = re.search(r"(?:x|owned\s*[:：]?|qty\s*[:：]?)\s*(\d+)\b|\b(\d+)\s*$", line, re.IGNORECASE)
                if match:
                    fruit_count = int(match.group(1) or match.group(2))
                    break
        fruit_available = (
            options.get("use_foster_fruit") is True
            and fruit_count is not None and fruit_count >= 1
            and foster_button is not None and _green(foster_button, inspection["image"])
        )
        if foster_button is not None and (free_available or fruit_available):
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, foster_button, taps, stop_event)
            completed.append("foster_organ_free" if free_available else "foster_organ_fruit")
        elif foster_button is not None and not (free_available or fruit_available):
            record_execution_log(instance_id, routine, "INFO",
                "Foster 1x was not used: Free was not visible and no opt-in owned Foster Fruit was verified.")

        if options.get("claim_foster_milestones") is True:
            for milestone in (50, 100, 200, 300):
                row = (f"Milestone {milestone}", str(milestone))
                claim = executor._find_same_row_action(inspection, row, ("Claim", "Chest"))
                if claim is None:
                    continue
                inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, claim, taps, stop_event)
                completed.append(f"foster_milestone_{milestone}")

    # Existing Snail free daily reward remains available on the main care screen.
    claim = executor._best_region(inspection, ("Free Claim",))
    if claim is None:
        claim = executor._find_same_row_action(inspection, ("Free",), ("Claim",))
    if claim is not None and not diamond_guard(_text(inspection)):
        inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, claim, taps, stop_event)
        completed.append("claim_reward")
    if not completed:
        raise RuntimeError(
            "[snail_no_care_control] Snail menu exposed no configured care "
            f"control or free reward; observed [{_observed_labels(inspection)}]; "
            "nothing was tapped.")
    return {
        "executor": "windows_adb_snail_foster_organ",
        "verified": True,
        "completed_actions": completed,
        "tap_count": len(taps),
        "taps": taps,
        "diamond_spend": 0,
    }


def _equipment_materials_are_sufficient(inspection: dict) -> bool:
    """Require explicit fulfilled material rows; unknown, short or red rows fail closed."""
    text = _text(inspection)
    if re.search(r"not enough|insufficient|not reached|shortage|need more|locked", text, re.IGNORECASE):
        return False
    evidence = 0
    for line in text.splitlines():
        if not re.search(r"spore|fruit|gene|cell|gear|totem|organ|material|resource", line, re.IGNORECASE):
            continue
        for match in re.finditer(r"\b(\d[\d,]*)\s*/\s*(\d[\d,]*)\b", line):
            have, required = int(match.group(1).replace(",", "")), int(match.group(2).replace(",", ""))
            evidence += 1
            if have < required:
                return False
    for region in inspection.get("regions", []):
        label = str(region.get("label") or "").strip()
        if not re.fullmatch(r"\d[\d,]*\s*/\s*\d[\d,]*", label):
            continue
        x, y = _region_center(region)
        try:
            red, green, blue = inspection["image"].convert("RGB").getpixel((int(x), int(y)))
        except Exception:
            return False
        if red >= 145 and red > green * 1.2 and red > blue * 1.2:
            return False
    return evidence > 0


def _owned_action_screen(inspection: dict) -> dict:
    """Remove only named paid-offer text from the modal-level scan; keep OCR targets intact."""
    safe = dict(inspection)
    text = _text(inspection)
    for label in (
        "Growth Weekly Pass", "Ant Growth Supply", "Gardener", "Cell Weekly Pass",
        "Supply Monthly Card", "Golden Monthly Pass", "Silver Weekly Pass",
        "Exclusive VIP Pack", "Buy Now", "Buy & Use",
    ):
        text = re.sub(re.escape(label), " ", text, flags=re.IGNORECASE)
    safe["text"] = text
    return safe


def execute_commander_info(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"])
    routine = "Commander Info — Safe Red-Dot Upgrades"
    taps: list[dict] = []
    upgraded: list[str] = []
    skipped: list[dict] = []
    inspection = _navigate_to_hud_menu(executor, instance_id, routine, ("Commander Info", "Commander"), adb_path, adb_serial, taps, stop_event, r"\b(?:gear|gene|cell|totem|organ)\b")
    if options.get("safe_red_dot_upgrades_only") is not True or options.get("block_paid_equipment_actions") is not True:
        raise RuntimeError("Commander equipment upgrades require the locked red-dot / destructive-action safeguards.")
    blocked = {"Reset", "Replace", "Unequip", "Get Materials"}
    for tab in options.get("upgrade_tabs", ("Gear", "Gene", "Cell", "Totem", "Organ")):
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Commander Info upgrade sweep stopped by operator.")
        tab_region = executor._best_region(inspection, (tab,))
        if tab_region is None or not has_red_notification_badge(inspection["image"], tab_region):
            continue
        inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, tab_region, taps, stop_event)
        if any(str(item.get("label") or "").strip() in blocked for item in inspection.get("regions", [])):
            skipped.append({"tab": tab, "reason": "destructive controls visible; tab left untouched"})
            continue
        if not _equipment_materials_are_sufficient(inspection):
            skipped.append({"tab": tab, "reason": "owned requirements not fully verified or a shortage is visible"})
            continue
        action = executor._best_region(inspection, ("Upgrade", "Advance"))
        if action is None or not _green(action, inspection["image"]):
            skipped.append({"tab": tab, "reason": "no green Upgrade / Advance control"})
            continue
        if is_monetization_blocked(str(action.get("label") or "")):
            skipped.append({"tab": tab, "reason": "paid action blocked"})
            continue
        inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, action, taps, stop_event)
        upgraded.append(tab)
        if len(upgraded) >= int(options.get("max_red_dot_upgrades_per_run", 1)):
            break
        confirm = executor._best_region(inspection, ("Confirm",))
        if confirm is not None and _green(confirm, inspection["image"]):
            if _equipment_materials_are_sufficient(inspection) and not diamond_guard(_text(inspection)):
                inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, confirm, taps, stop_event)
    return {"executor":"windows_adb_commander_info_red_dot_only","verified":True,
            "upgraded_tabs":upgraded,"skipped_tabs":skipped,"tap_count":len(taps),"taps":taps,"diamond_spend":0}


def execute_specialized_ant(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"])
    routine = "Specialized Ant"
    taps: list[dict] = []
    opened: list[str] = []
    upgraded = 0
    inspection = _navigate_to_hud_menu(executor, instance_id, routine, ("Specialized Ant",), adb_path, adb_serial, taps, stop_event, r"\bspecialized\s+ant\b.{0,80}\b(?:bag|aid|upgrade)\b")
    if not all(options.get(key) is True for key in ("bag_red_dot_only", "aid_red_dot_only", "owned_materials_only", "block_diamond_spend")):
        raise RuntimeError("Specialized Ant requires all red-dot-only and owned-material-only locks.")
    for tab in ("Bag", "Aid"):
        tab_region = executor._best_region(inspection, (tab,))
        if tab_region is None or not has_red_notification_badge(inspection["image"], tab_region):
            continue
        inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, tab_region, taps, stop_event)
        opened.append(tab)
        claim = executor._best_region(inspection, ("Claim", "Collect"))
        if claim is not None and _green(claim, inspection["image"]):
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, _owned_action_screen(inspection), claim, taps, stop_event)
    for _ in range(int(options.get("max_owned_upgrades_per_run", 3))):
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Specialized Ant upgrades stopped by operator.")
        if diamond_guard(_owned_action_screen(inspection)["text"]):
            raise RuntimeError("Specialized Ant: purchase prompt detected; no paid action was tapped.")
        if not _equipment_materials_are_sufficient(inspection):
            break
        upgrade = executor._best_region(inspection, ("Upgrade Specialized Ant", "Upgrade"))
        if upgrade is None or not _green(upgrade, inspection["image"]) or is_monetization_blocked(str(upgrade.get("label") or "")):
            break
        inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, _owned_action_screen(inspection), upgrade, taps, stop_event)
        upgraded += 1
    return {"executor":"windows_adb_specialized_ant_owned_materials","verified":True,
            "opened_red_dot_tabs":opened,"upgrades_completed":upgraded,"tap_count":len(taps),"taps":taps,"diamond_spend":0}


def execute_gift_center(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"])
    routine = "Gift Center — Login Box"
    taps: list[dict] = []
    claimed: list[str] = []
    fresh_claims: list[str] = []
    already_claimed: list[str] = []
    outcome_evidence: list[str] = []
    if options.get("block_paid_passes") is not True:
        raise RuntimeError("Gift Center paid-pass blocklist must remain enabled.")
    inspection = _navigate_to_hud_menu(executor, instance_id, routine, ("Gift Center",), adb_path, adb_serial, taps, stop_event, r"\bgift\s+center\b.{0,100}\b(?:login\s+box|login\s+gift)\b")
    targets = (("Login Box", "claim_login_box"), ("Login Gift", "claim_login_gift"))
    for _ in range(10):
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Gift Center sweep stopped by operator.")
        for target, option in targets:
            if options.get(option) is not True or target in claimed:
                continue
            region = executor._find_same_row_action(inspection, (target,), ("Claim",))
            if region is None:
                continue
            row = _row_context(inspection, region, 0.95)
            if re.search(r"claimed|received|collected", row, re.IGNORECASE):
                claimed.append(target + " (already claimed)")
                already_claimed.append(target)
                continue
            if is_hard_blocked_game_action(str(region.get("label") or ""), row):
                continue
            guarded = _owned_action_screen(inspection)
            if diamond_guard(guarded["text"]):
                raise RuntimeError("Gift Center: unrelated purchase confirmation visible; Login Box claim paused.")
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, guarded, region, taps, stop_event)
            # A tap alone is never proof: require post-tap outcome evidence
            # (row now claimed/received/collected, or the same-row Claim
            # control is gone) before counting a fresh claim.
            post_region = executor._find_same_row_action(
                inspection, (target,), ("Claim",))
            post_row = (_row_context(inspection, post_region, 0.95)
                        if post_region is not None else "")
            if post_region is None:
                outcome_evidence.append(target + ":claim_control_cleared")
            elif re.search(r"claimed|received|collected", post_row,
                           re.IGNORECASE):
                outcome_evidence.append(target + ":claimed_row_verified")
            else:
                raise RuntimeError(
                    "[gift_center_claim_unverified] Gift Center: tapped "
                    f"Claim for {target} but no post-tap claimed outcome "
                    "was verified; not reported as success.")
            claimed.append(target)
            fresh_claims.append(target)
        if all((not options.get(option, True)) or any(name.startswith(target) for name in claimed)
               for target, option in targets):
            break
        scrolled = executor._safe_swipe_page(instance_id, routine, adb_path, adb_serial, inspection, stop_event)
        if scrolled is None:
            break
        inspection = scrolled
    proof = _destination_proof(inspection, ("Gift Center",),
                               ("Login Box", "Login Gift", "Claimed", "Claim"))
    if not claimed:
        raise RuntimeError(
            "[gift_center_login_box_unproven] Gift Center: no Login Box / "
            "Login Gift claim or already-claimed evidence was proven "
            f"(destination_proof={proof}); not reported as success.")
    return {"executor":"windows_adb_gift_center_login_claims","verified":True,
            "claimed":claimed,"gift_claims":len(fresh_claims),
            "claims":len(fresh_claims),
            "outcome_evidence":outcome_evidence,
            "gift_claim_attempted":bool(fresh_claims),
            "already_claimed":bool(already_claimed and not fresh_claims),
            "verified_noop":bool(already_claimed and not fresh_claims),
            "destination_proof":proof,
            "tap_count":len(taps),"taps":taps,"diamond_spend":0}


def parse_owned_vip_points(screen_text: str) -> int | None:
    text = str(screen_text or "")
    patterns = (
        r"(?:VIP\s*)?Points\s*(?:Owned|Available|Balance|Qty)?\s*[:：x]?\s*(\d[\d,]*)",
        r"Owned\s+VIP\s+Points\s*[:：]?\s*(\d[\d,]*)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return int(match.group(1).replace(",", ""))
    return None


def execute_vip_points(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"])
    routine = "VIP Points — Owned Items Only"
    taps: list[dict] = []
    if options.get("claim_owned_vip_points") is not True or options.get("block_diamond_spend") is not True:
        raise RuntimeError("VIP Points must remain owned-inventory-only.")
    inspection = _navigate_to_hud_menu(executor, instance_id, routine, ("VIP",), adb_path, adb_serial, taps, stop_event, r"\bVIP\b.{0,100}\bObtain\s+Points\b")
    obtain = executor._best_region(inspection, ("Obtain Points",))
    if obtain is not None:
        inspection = _safe_screen_tap(
            executor, instance_id, routine, adb_path, adb_serial,
            _owned_action_screen(inspection), obtain, taps, stop_event,
        )
    count = parse_owned_vip_points(_text(inspection))
    if count is None or count < 1:
        return {"executor":"windows_adb_vip_owned_points","verified":True,
                "skipped":"owned VIP point count not verified or zero","tap_count":len(taps),"taps":taps,"diamond_spend":0}
    use = executor._best_region(inspection, ("Use",))
    if use is None or not _green(use, inspection["image"]):
        return {"executor":"windows_adb_vip_owned_points","verified":True,
                "skipped":"no green Use button with owned points","owned_points":count,"tap_count":len(taps),"taps":taps,"diamond_spend":0}
    safe = _owned_action_screen(inspection)
    if diamond_guard(safe["text"]):
        raise RuntimeError("VIP Points: unrelated purchase confirmation detected; Use was not tapped.")
    inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, safe, use, taps, stop_event)
    return {"executor":"windows_adb_vip_owned_points","verified":True,"owned_points_before":count,"uses":1,
            "tap_count":len(taps),"taps":taps,"diamond_spend":0}


def execute_heal_wounded(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"])
    routine = "Heal Wounded"
    taps: list[dict] = []
    inspection = executor._navigate_to_building(
        instance_id, routine, adb_path, adb_serial, "Healing Pool", taps, stop_event,
    )
    text = _text(inspection)
    # Only the explicitly documented paid Heal Now line is excluded from the
    # screen-level guard; the actual target remains a separate green Heal control.
    safe = dict(inspection)
    safe["text"] = re.sub(
        r"(?im)^.*heal\s+now.*$",
        " ",
        text,
    )
    if diamond_guard(safe["text"]):
        raise RuntimeError("Healing Pool: another monetization prompt is visible; Heal was not tapped.")
    heal_regions = [
        item for item in inspection.get("regions", [])
        if str(item.get("label") or "") == "Heal"
        and _green(item, inspection["image"])
        and _bottom_right(item, inspection["image"], 0.57, 0.54)
    ]
    if not heal_regions:
        raise RuntimeError("Healing Pool: no green bottom-right Heal button was verified; paid Heal Now remains blocked.")
    heal = max(heal_regions, key=lambda item: float(item.get("confidence") or 0))
    safe_heal = dict(inspection)
    safe_heal["text"] = safe["text"]
    inspection = executor._tap_verified_region(
        instance_id, routine, adb_path, adb_serial, safe_heal, heal, taps, stop_event,
    )
    # Heal can open an Auto Use modal before the healing queue starts.
    if re.search(r"auto\s*use|resource\s+boxes\s+are\s+automatically\s+used", _text(inspection), re.IGNORECASE):
        if options.get("auto_use_bag_resource_boxes") is True:
            checked = bool(re.search(
                r"(?:✓|✔|☑)\s*resource\s+boxes|resource\s+boxes[^\n]{0,24}(?:checked|on)",
                _text(inspection), re.IGNORECASE,
            ))
            checkbox = executor._best_region(
                inspection,
                ("Resource Boxes are automatically used during Auto Use", "Resource Boxes", "Checkbox"),
            )
            if checkbox is None:
                raise RuntimeError("Healing Pool Auto Use: Bag Resource Boxes checkbox was not OCR-confirmed.")
            if not checked:
                inspection = _safe_screen_tap(
                    executor, instance_id, routine, adb_path, adb_serial, inspection, checkbox, taps, stop_event,
                )
                if not re.search(
                    r"(?:✓|✔|☑)\s*resource\s+boxes|resource\s+boxes[^\n]{0,24}(?:checked|on)",
                    _text(inspection), re.IGNORECASE,
                ):
                    raise RuntimeError("Healing Pool Auto Use: Resource Boxes checked state could not be verified.")
        ok = executor._best_region(inspection, ("OK",))
        if ok is None or not _green(ok, inspection["image"]):
            raise RuntimeError("Healing Pool Auto Use: green OK was not confirmed; modal was not accepted.")
        inspection = _safe_screen_tap(
            executor, instance_id, routine, adb_path, adb_serial, inspection, ok, taps, stop_event,
        )
    if not re.search(r"healing\s*\.\.\.|\bhealing\b", _text(inspection), re.IGNORECASE):
        raise RuntimeError("Healing Pool: Heal did not produce an OCR-confirmed Healing... state.")
    completed = ["start_healing"]
    if options.get("help_alliance_after_heal") is True:
        help_regions = [
            item for item in inspection.get("regions", [])
            if str(item.get("label") or "") in {"Help", "Help All"}
            and _bottom_right(item, inspection["image"], 0.57, 0.54)
            and _gold(item, inspection["image"])
        ]
        if not help_regions:
            record_execution_log(instance_id, routine, "WARN",
                "Healing started, but a gold bottom-right alliance Help button was not verified.")
        else:
            help_button = max(help_regions, key=lambda item: float(item.get("confidence") or 0))
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, help_button, taps, stop_event)
            completed.append("alliance_help")
    # Queen's Cavern is a separate overflow pool; only enter when it has a red dot
    # or its own screen explicitly reports wounded troops remaining.
    if options.get("queen_cavern_enabled") is True:
        cavern = executor._best_region(inspection, ("Queen's Cavern", "Queens Cavern"))
        cavern_wounded = bool(re.search(
            r"queen.?s\s+cavern[^\n]{0,90}(?:wounded\s*[:：]?\s*[1-9]|\b[1-9]\d*\s+wounded)",
            _text(inspection), re.IGNORECASE,
        ))
        if cavern is not None and (has_red_notification_badge(inspection["image"], cavern) or cavern_wounded):
            inspection = _safe_screen_tap(
                executor, instance_id, routine, adb_path, adb_serial, inspection, cavern, taps, stop_event,
            )
            wounded = re.search(r"(?:wounded|troops)\s*[:：]?\s*([1-9][\d,]*)", _text(inspection), re.IGNORECASE)
            if wounded:
                select_all = executor._best_region(inspection, ("Select All",))
                if select_all is not None:
                    inspection = _safe_screen_tap(
                        executor, instance_id, routine, adb_path, adb_serial, inspection, select_all, taps, stop_event,
                    )
                    heal_pool = [
                        item for item in inspection.get("regions", [])
                        if str(item.get("label") or "").strip() == "Heal"
                        and _green(item, inspection["image"])
                        and _bottom_right(item, inspection["image"], 0.55, 0.52)
                    ]
                    if heal_pool:
                        inspection = _safe_screen_tap(
                            executor, instance_id, routine, adb_path, adb_serial, inspection, heal_pool[0], taps, stop_event,
                        )
                        completed.append("queen_cavern_overflow_heal")
    return {
        "executor": "windows_adb_healing_pool_alliance_help",
        "verified": True,
        "completed_actions": completed,
        "tap_count": len(taps),
        "taps": taps,
        "diamond_spend": 0,
    }


def _resource_boost_guard_inspection(inspection: dict) -> dict:
    """Allow the item-only button beside the known orange Diamond boost offer.

    The paid offer remains in OCR regions and is still rejected as a tap target.
    Only its known 80/120/160 Diamond Boost Output caption is omitted from the
    screen-wide prompt text, so it cannot suppress a separate green item button.
    """
    safe = dict(inspection)
    text = _text(inspection)
    paid_offer_patterns = (
        r"(?:💎|diamonds?)\s*(?:80|120|160)\s*boost\s+output",
        r"\b(?:80|120|160)\s*(?:(?:diamonds?)\s*)?(?:💎\s*)?boost\s+output",
        r"\bboost\s+output\b[^\n]{0,24}(?:💎|diamonds?)\s*(?:80|120|160)\b",
    )
    for pattern in paid_offer_patterns:
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)
    safe["text"] = text
    return safe


def execute_resource_output_boost(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"])
    routine = "Resource Output Boost"
    taps: list[dict] = []
    boosted: list[str] = []
    skipped: dict[str, str] = {}
    buildings = (
        ("food_depot_enabled", "Food Depot"),
        ("leaf_pile_enabled", "Leaf Pile"),
        ("juicy_root_enabled", "Juicy Root"),
        ("fungus_farm_enabled", "Fungus Farm"),
    )
    for enabled_key, building in buildings:
        if options.get(enabled_key) is not True:
            continue
        inspection = executor._navigate_to_building(
            instance_id, routine, adb_path, adb_serial, building, taps, stop_event,
        )
        guarded_inspection = _resource_boost_guard_inspection(inspection)
        _safe(executor, guarded_inspection, diamond_guard, routine)
        owned = parse_owned_boost_item_count(_text(inspection))
        if owned is None or owned < int(options.get("min_owned_boost_items", 1)):
            skipped[building] = "owned boost-item count was missing or below one"
        else:
            candidates = [
                item for item in inspection.get("regions", [])
                if re.search(r"boost\s+output.*(?:1\s*[- ]?day|1\s*day)|(?:1\s*[- ]?day|1\s*day).*boost\s+output",
                             str(item.get("label") or ""), re.IGNORECASE)
            ]
            if not candidates:
                candidates = [
                    item for item in inspection.get("regions", [])
                    if str(item.get("label") or "") in {"Boost output (1-day)", "1 Boost output (1-day)"}
                ]
            safe_candidates = [
                item for item in candidates
                if not is_monetization_blocked(str(item.get("label") or ""))
                and _green(item, inspection["image"])
                and _bottom_right(item, inspection["image"], 0.55, 0.52)
                and not _orange(item, inspection["image"])
            ]
            if not safe_candidates:
                skipped[building] = "green bottom-right item boost control was not verified"
            else:
                button = max(safe_candidates, key=lambda item: float(item.get("confidence") or 0))
                inspection = _safe_screen_tap(
                    executor, instance_id, routine, adb_path, adb_serial,
                    guarded_inspection, button, taps, stop_event,
                )
                if not re.search(r"boost\s+output|resource\s+output", _text(inspection), re.IGNORECASE):
                    record_execution_log(instance_id, routine, "WARN",
                        f"{building}: boost tap changed the screen but no output-boost confirmation was visible.")
                else:
                    boosted.append(building)
        # Return to the nest before navigating to the next resource building.
        back_inspection = _resource_boost_guard_inspection(inspection)
        back = executor._best_region(back_inspection, ("Back", "Close X"))
        if back is not None:
            _safe(executor, back_inspection, diamond_guard, routine)
            inspection = _safe_screen_tap(
                executor, instance_id, routine, adb_path, adb_serial,
                back_inspection, back, taps, stop_event,
            )
        elif building != buildings[-1][1]:
            raise RuntimeError(f"{building}: no OCR-confirmed Back / Close X; stopped before navigating to another building.")
    return {
        "executor": "windows_adb_resource_output_item_only",
        "verified": True,
        "boosted_buildings": boosted,
        "skipped_buildings": skipped,
        "tap_count": len(taps),
        "taps": taps,
        "diamond_spend": 0,
    }


def _merchant_offer_guard_inspection(inspection: dict) -> dict:
    """Ignore only visible Diamond-priced speed-up listings during resource exchange."""
    safe = dict(inspection)
    image = inspection.get("image")
    if image is not None and has_centered_monetization_modal(
        image.width, image.height, inspection.get("regions", []),
    ):
        return safe
    text = _text(inspection)
    paid_speedup_patterns = (
        r"(?:💎|diamonds?|gems?)[^\n]{0,55}(?:speed\s*[- ]?up|speedup|acceleration)",
        r"(?:speed\s*[- ]?up|speedup|acceleration)[^\n]{0,55}(?:💎|diamonds?|gems?)",
    )
    for pattern in paid_speedup_patterns:
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)
    safe["text"] = text
    return safe


def execute_merchant(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"])
    routine = "Merchant"
    taps: list[dict] = []
    from .farm_ledger import parse_farm_ocr
    nest_screen = _capture(executor, instance_id, adb_path, adb_serial)
    balances = {
        name: parse_farm_ocr(_text(nest_screen)).get(key)
        for name, key in (("Food", "food"), ("Leaf", "leaf"), ("Water", "water"), ("Fungus", "fungus"))
    }
    inspection = executor._navigate_to_building(
        instance_id, routine, adb_path, adb_serial, "Merchant", taps, stop_event,
    )
    if re.search(r"\b(?:info|information|merchant notice)\b", _text(inspection), re.IGNORECASE):
        dismiss = executor._best_region(inspection, ("OK", "Close X"))
        if dismiss is not None:
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, dismiss, taps, stop_event)
    exchanges = 0
    offers_seen = 0
    proof = _destination_proof(inspection, ("Merchant",),
                               ("Exchange", "Trade", "Speed", "Food", "Leaf"))
    spent: dict[str, int] = {name: 0 for name in balances}
    seen: set[str] = set()
    floor = int(options.get("min_resource_reserve_floor", 100000))
    max_exchanges = int(options.get("max_exchanges_per_run", 20))
    for page in range(12):
        page_exchanged = False
        for price_region in inspection.get("regions", []):
            parsed = parse_merchant_resource_price(str(price_region.get("label") or ""))
            if parsed is None:
                continue
            offers_seen += 1
            resource, price = parsed
            exchange = executor._find_same_row_action(
                inspection, (str(price_region.get("label") or ""),), ("Exchange",),
            )
            if exchange is None or not _green(exchange, inspection["image"]):
                continue
            row_text = _row_context(inspection, exchange, 0.98)
            key = re.sub(r"\s+", " ", row_text.casefold()).strip()
            if not key or key in seen:
                continue
            if re.search(r"\b(?:diamonds?|gems?)\b|💎", row_text, re.IGNORECASE):
                seen.add(key)
                continue
            is_speedup = bool(re.search(r"speed\s*[- ]?up|speedup|acceleration", row_text, re.IGNORECASE))
            other_resource = any(
                re.search(rf"\b{re.escape(name)}\b", row_text, re.IGNORECASE)
                for name in ("Food", "Leaf", "Water", "Fungus", "Fungi")
                if name.casefold() != resource.casefold()
            )
            is_trade = other_resource or bool(re.search(r"resource\s+trade|trade\s+offer", row_text, re.IGNORECASE))
            if is_speedup and options.get("buy_all_resource_priced_speedups") is not True:
                continue
            if not is_speedup and (not is_trade or options.get("buy_resource_for_resource_trades") is not True):
                continue
            balance = balances.get(resource)
            if balance is None:
                skipped_reason = "current resource balance could not be OCR-verified"
                record_execution_log(instance_id, routine, "WARN", f"{resource} offer skipped: {skipped_reason}.")
                seen.add(key)
                continue
            if balance - price < floor:
                record_execution_log(instance_id, routine, "INFO",
                    f"{resource} offer skipped: {balance:,} - {price:,} would cross reserve floor {floor:,}.")
                seen.add(key)
                continue
            if is_monetization_blocked(str(exchange.get("label") or "")):
                continue
            exchange_inspection = _merchant_offer_guard_inspection(inspection)
            inspection = _safe_screen_tap(
                executor, instance_id, routine, adb_path, adb_serial,
                exchange_inspection, exchange, taps, stop_event,
            )
            balances[resource] = balance - price
            spent[resource] += price
            exchanges += 1
            seen.add(key)
            page_exchanged = True
            if exchanges >= max_exchanges:
                break
            refreshed = parse_farm_ocr(_text(inspection))
            for name, key_name in (("Food", "food"), ("Leaf", "leaf"), ("Water", "water"), ("Fungus", "fungus")):
                refreshed_value = refreshed.get(key_name)
                if refreshed_value is not None:
                    balances[name] = min(int(balances[name] if balances[name] is not None else refreshed_value), int(refreshed_value))
            break
        if exchanges >= max_exchanges:
            break
        if page_exchanged:
            continue
        scrolled = executor._safe_swipe_page(instance_id, routine, adb_path, adb_serial, inspection, stop_event)
        if scrolled is None:
            break
        inspection = scrolled
    if not proof["proven"] and exchanges == 0:
        raise RuntimeError(
            "[merchant_destination_unverified] Merchant screen was not "
            f"proven and no exchange completed (proof={proof}).")
    if exchanges == 0 and offers_seen == 0:
        raise RuntimeError(
            "[merchant_no_offers_proven] Merchant destination reached but "
            "no resource-priced offer was OCR-proven; not a success.")
    return {
        "executor": "windows_adb_merchant_resource_exchange",
        "verified": True,
        "destination_proof": proof,
        "offers_seen": offers_seen,
        "already_done": exchanges == 0,
        "exchanges_completed": exchanges,
        "resource_spend": spent,
        "remaining_resource_balances": balances,
        "reserve_floor": floor,
        "tap_count": len(taps),
        "taps": taps,
        "diamond_spend": 0,
    }


def execute_honey_jar(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"])
    routine = "Honey Jar"
    taps: list[dict] = []
    from .farm_ledger import parse_farm_ocr
    nest_screen = _capture(executor, instance_id, adb_path, adb_serial)
    nest_diamonds = parse_honey_jar_diamonds(_text(nest_screen))
    inspection = executor._navigate_to_building(
        instance_id, routine, adb_path, adb_serial, "Honey Jar", taps, stop_event,
    )
    completed: list[str] = []
    text = _text(inspection)
    proof = _destination_proof(inspection, ("Honey Jar",),
                               ("Deposit", "Interest", "Matured", "Diamond"))
    if not proof["proven"]:
        raise RuntimeError(
            "[honey_jar_destination_unverified] Honey Jar screen was not "
            f"proven (proof={proof}); no deposit/claim was attempted.")
    if options.get("claim_matured_deposit") is True and re.search(
        r"matured|ready\s+to\s+claim|deposit\s+complete|principal\s+\+\s*interest",
        text, re.IGNORECASE,
    ):
        claim = executor._best_region(inspection, ("Claim",))
        if claim is not None:
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, claim, taps, stop_event)
            if re.search(r"matured|ready\s+to\s+claim", _text(inspection), re.I) \
                    and not re.search(r"claimed|collected|deposit", _text(inspection), re.I):
                raise RuntimeError(
                    "[honey_jar_claim_unverified] Claim was tapped but the "
                    "matured-deposit outcome was not proven.")
            completed.append("claim_matured_deposit")
            text = _text(inspection)
    if options.get("deposit_enabled") is not True:
        return {
            "executor": "windows_adb_honey_jar",
            "verified": True,
            "completed_actions": completed,
            "skipped": "Honey Jar deposit is disabled",
            "tap_count": len(taps),
            "taps": taps,
            "diamond_spend": 0,
        }
    if re.search(r"active\s+deposit|time\s+remaining|matures\s+in|days?\s+remaining", text, re.IGNORECASE):
        return {"executor": "windows_adb_honey_jar", "verified": True,
                "completed_actions": completed, "skipped": "an active deposit is still running",
                "tap_count": len(taps), "taps": taps, "diamond_spend": 0}
    balance = parse_honey_jar_diamonds(text)
    if balance is None:
        balance = nest_diamonds
    amount = int(options.get("deposit_amount", 1000))
    reserve = int(options.get("min_diamond_safety_reserve", 2000))
    if balance is None:
        return {"executor": "windows_adb_honey_jar", "verified": True,
                "completed_actions": completed, "skipped": "Diamond balance could not be OCR-verified",
                "tap_count": len(taps), "taps": taps, "diamond_spend": 0}
    if balance - amount < reserve:
        return {"executor": "windows_adb_honey_jar", "verified": True,
                "completed_actions": completed,
                "skipped": f"deposit would reduce Diamonds below the {reserve:,} safety reserve",
                "diamond_balance": balance, "deposit_amount": amount,
                "tap_count": len(taps), "taps": taps, "diamond_spend": 0}

    term = str(options.get("deposit_term", "1-day (7%)"))
    term_aliases = {
        "1-day (7%)": ("1-day (7%)", "1 Day 7%", "1 Day"),
        "7-day (7%)": ("7-day (7%)", "7 Day 7%", "7 Days"),
        "14-day (20%)": ("14-day (20%)", "14 Day 20%", "14 Days"),
        "30-day (50%)": ("30-day (50%)", "30 Day 50%", "30 Days"),
    }
    term_region = executor._best_region(inspection, term_aliases[term])
    if term_region is None:
        raise RuntimeError(f"Honey Jar: selected deposit term '{term}' was not OCR-confirmed.")
    if not _green(term_region, inspection["image"]):
        inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, term_region, taps, stop_event)
    amount_now = parse_honey_jar_amount(_text(inspection))
    if amount_now != amount:
        endpoints = [
            item for item in inspection.get("regions", [])
            if str(item.get("label") or "").replace(",", "").strip() in {"1000", "1500"}
        ]
        low = next((item for item in endpoints if str(item.get("label") or "").replace(",", "").strip() == "1000"), None)
        high = next((item for item in endpoints if str(item.get("label") or "").replace(",", "").strip() == "1500"), None)
        if low is None or high is None:
            raise RuntimeError("Honey Jar: slider endpoints 1,000 and 1,500 were not both OCR-confirmed; deposit skipped.")
        low_x, low_y = _region_center(low)
        high_x, high_y = _region_center(high)
        if abs(low_y - high_y) > max(30, inspection["image"].height * 0.05) or high_x <= low_x:
            raise RuntimeError("Honey Jar: slider endpoint geometry was not a single horizontal track.")
        fraction = (amount - 1000) / 500
        slider_x = round(low_x + (high_x - low_x) * fraction)
        slider_y = round((low_y + high_y) / 2)
        slider_region = {
            "label": "Deposit Amount Slider",
            "left": max(0, slider_x - 8),
            "top": max(0, slider_y - 8),
            "width": 16,
            "height": 16,
            "confidence": 100.0,
        }
        inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, slider_region, taps, stop_event)
        amount_now = parse_honey_jar_amount(_text(inspection))
    if amount_now != amount:
        raise RuntimeError(f"Honey Jar: selected amount could not be verified as {amount:,}; deposit skipped.")
    if diamond_guard(_text(inspection)):
        raise RuntimeError("Honey Jar: a separate Diamond purchase prompt was detected; deposit was blocked.")
    deposit = executor._best_region(inspection, ("Deposit",))
    if deposit is None or not _green(deposit, inspection["image"]) or not _bottom_right(deposit, inspection["image"], 0.55, 0.52):
        raise RuntimeError("Honey Jar: no green bottom-right Deposit button was verified.")
    inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, deposit, taps, stop_event)
    after_balance = parse_farm_ocr(_text(inspection)).get("diamonds")
    if not re.search(r"active\s+deposit|deposit\s+successful|deposit\s+complete|interest", _text(inspection), re.IGNORECASE):
        raise RuntimeError("Honey Jar: Deposit was tapped but an active deposit confirmation was not OCR-verified.")
    if after_balance is not None and after_balance > balance - amount:
        raise RuntimeError("Honey Jar: Diamond balance did not confirm the configured deposit amount.")
    completed.append(f"deposit_{term}_{amount}")
    return {
        "executor": "windows_adb_honey_jar",
        "verified": True,
        "completed_actions": completed,
        "deposit_term": term,
        "deposit_amount": amount,
        "diamond_balance_before": balance,
        "diamond_balance_after": after_balance,
        "minimum_reserve": reserve,
        "diamond_spend": amount,
        "tap_count": len(taps),
        "taps": taps,
    }


def execute_dark_cavern(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    instance_id = str(instance["id"])
    routine = "Dark Cavern"
    taps: list[dict] = []
    completed: list[str] = []
    inspection = executor._navigate_to_building(
        instance_id, routine, adb_path, adb_serial, "Dark Cavern", taps, stop_event,
    )
    _safe(executor, inspection, diamond_guard, routine)
    max_floors = int(options.get("max_floors_per_trial", 25))
    for _trial in range(7):
        active_clear = [
            item for item in inspection.get("regions", [])
            if str(item.get("label") or "") == "Clear Cave"
            and _gold_border_present(inspection["image"], item)
            and re.search(r"\b100\s*/\s*100\b", _row_context(inspection, item, 0.85), re.IGNORECASE)
        ] if options.get("clear_completed_trials") is True else []
        if active_clear:
            clear = max(active_clear, key=lambda item: float(item.get("confidence") or 0))
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, clear, taps, stop_event)
            completed.append("clear_completed_trial")
            continue

        active_cavern = [
            item for item in inspection.get("regions", [])
            if str(item.get("label") or "") == "Dark Cavern"
            and _region_center(item)[0] >= inspection["image"].width * 0.55
            and _gold_border_present(inspection["image"], item)
        ]
        if not active_cavern:
            break
        cavern = max(active_cavern, key=lambda item: float(item.get("confidence") or 0))
        inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, cavern, taps, stop_event)
        completed.append("open_active_dark_cavern_trial")
        lost = False
        floor_count = 0
        while floor_count < max_floors:
            _safe(executor, inspection, diamond_guard, routine)
            skip_checkbox = quiz_option_checkbox_region(
                inspection["image"].width, inspection["image"].height,
                inspection.get("regions", []), "Skip",
            )
            skip_checked = _skip_checkbox_checked(inspection, skip_checkbox)
            if not skip_checked and options.get("skip_checkbox_required") is True:
                if skip_checkbox is None:
                    raise RuntimeError("Dark Cavern: Skip checkbox was not OCR-confirmed; Attack is blocked.")
                inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, skip_checkbox, taps, stop_event)
                checked_region = quiz_option_checkbox_region(
                    inspection["image"].width, inspection["image"].height,
                    inspection.get("regions", []), "Skip",
                )
                if not _skip_checkbox_checked(inspection, checked_region):
                    raise RuntimeError("Dark Cavern: Skip checked state could not be verified after toggling; Attack is blocked.")
            attack = executor._best_region(inspection, ("Attack",))
            if attack is None:
                raise RuntimeError("Dark Cavern: no OCR-confirmed Attack control was visible.")
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, attack, taps, stop_event)
            dispatch = executor._find_same_row_action(
                inspection, ("NPC Army", "NPC"), ("Dispatch",),
            )
            if dispatch is None or options.get("npc_army_only") is not True:
                raise RuntimeError("Dark Cavern: NPC Army same-row Dispatch was not verified; no other troop type is dispatched.")
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, dispatch, taps, stop_event)
            floor_count += 1
            result_text = _text(inspection)
            if re.search(r"\bVICTORY\b", result_text, re.IGNORECASE):
                completed.append(f"victory_floor_{floor_count}")
                if options.get("repeat_victory_floors") is not True:
                    break
                continue_button = executor._best_region(inspection, ("Tap to continue...", "Tap to continue", "Continue"))
                if continue_button is None:
                    raise RuntimeError("Dark Cavern: Victory was seen but Tap to continue was not OCR-confirmed.")
                inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, continue_button, taps, stop_event)
                continue
            if re.search(r"\bLOSE\b", result_text, re.IGNORECASE):
                continue_button = executor._best_region(inspection, ("Tap to continue...", "Tap to continue", "Continue"))
                if continue_button is None:
                    raise RuntimeError("Dark Cavern: LOSE was seen but Tap to continue was not OCR-confirmed.")
                inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, continue_button, taps, stop_event)
                completed.append(f"lose_after_{floor_count}_floor(s)")
                lost = True
                break
            raise RuntimeError("Dark Cavern: result screen was neither VICTORY nor LOSE; no repeat action was attempted.")
        if not lost:
            # A capped trial is left on its current verified screen, never looped indefinitely.
            break
    return {
        "executor": "windows_adb_dark_cavern_dynamic_trials",
        "verified": True,
        "completed_actions": completed,
        "tap_count": len(taps),
        "taps": taps,
        "diamond_spend": 0,
    }


def parse_pet_food_counter(screen_text: str) -> dict[str, int] | None:
    """Read one unambiguous Pet Food available/required pair; unknowns fail closed."""
    text = str(screen_text or "")
    if not re.search(r"\bpet\s+food\b", text, re.IGNORECASE):
        return None
    ratio_pattern = r"\b([0-9][0-9,]*)\s*/\s*([0-9][0-9,]*)\b"
    lines = text.splitlines() or [text]
    food_line_matches = [
        match for line in lines
        if re.search(r"\bpet\s+food\b", line, re.IGNORECASE)
        for match in [re.search(ratio_pattern, line)]
        if match is not None
    ]
    if len(food_line_matches) == 1:
        match = food_line_matches[0]
    elif not food_line_matches:
        all_matches = list(re.finditer(ratio_pattern, text))
        if len(all_matches) != 1:
            return None
        match = all_matches[0]
    else:
        return None
    available = int(match.group(1).replace(",", ""))
    required = int(match.group(2).replace(",", ""))
    if required <= 0:
        return None
    return {"available": available, "required": required, "enough": int(available >= required)}


def parse_society_simulation_energy(screen_text: str) -> int | None:
    """Read the explicitly labelled top-right lightning counter, never its plus control."""
    text = str(screen_text or "")
    patterns = (
        r"\benergy\b\s*[:：]?\s*(\d{1,4})(?:\s*/\s*\d{1,4})?",
        r"⚡\s*(\d{1,4})(?:\s*/\s*\d{1,4})?",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            value = int(match.group(1))
            return value if 0 <= value <= 1000 else None
    return None


def plan_adjacent_society_merges(cells: list[dict[str, Any]]) -> list[tuple[dict, dict]]:
    """Pair identical occupied Society tiles that share an edge, without reusing cells."""
    by_position = {
        (int(cell.get("row", -1)), int(cell.get("column", -1))): cell
        for cell in cells
        if cell.get("occupied") is True and cell.get("signature")
    }
    used: set[tuple[int, int]] = set()
    pairs: list[tuple[dict, dict]] = []
    for row in range(7):
        for column in range(9):
            source_key = (row, column)
            source = by_position.get(source_key)
            if source is None or source_key in used:
                continue
            for target_key in ((row, column + 1), (row + 1, column)):
                target = by_position.get(target_key)
                if (
                    target is None
                    or target_key in used
                    or target.get("signature") != source.get("signature")
                ):
                    continue
                pairs.append((source, target))
                used.add(source_key)
                used.add(target_key)
                break
    return pairs


def _exact_beast_den_regions(inspection: dict, labels: set[str]) -> list[dict]:
    """Return high-confidence exact OCR matches; partial text must not authorize taps."""
    exact = []
    for region in inspection.get("regions", []):
        label = str(region.get("label") or "").strip()
        confidence = float(region.get("confidence") or 0)
        template_score = region.get("template_score")
        if label in labels and (
            confidence >= 78
            or (template_score is not None and float(template_score) >= 0.88)
        ):
            exact.append(region)
    return exact


def _pet_badge_has_locked_marker(inspection: dict, badge: dict) -> bool:
    """Reject a blue badge if its slot is also OCR-marked as a locked/paid pet."""
    center_x = float(badge.get("center_x") or (badge.get("left", 0) + badge.get("width", 0) / 2))
    center_y = float(badge.get("center_y") or (badge.get("top", 0) + badge.get("height", 0) / 2))
    for region in inspection.get("regions", []):
        label = str(region.get("label") or "").strip().casefold()
        if not (
            label in {"?", "2000", "2,000", "diamond", "💎", "2000 diamond", "2,000 diamond"}
            or re.search(r"\?\s*💎|💎\s*2,?000|2,?000\s*💎", label)
        ):
            continue
        marker_x = float(region.get("left", 0)) + float(region.get("width", 0)) / 2
        marker_y = float(region.get("top", 0)) + float(region.get("height", 0)) / 2
        if abs(marker_x - center_x) <= max(82, float(badge.get("width", 0)) * 2.5) and abs(marker_y - center_y) <= 90:
            return True
    return False


def _pet_food_counter_region(inspection: dict) -> dict | None:
    if parse_pet_food_counter(_text(inspection)) is None:
        return None
    for region in inspection.get("regions", []):
        label = str(region.get("label") or "")
        if not re.fullmatch(r"\s*[0-9][0-9,]*\s*/\s*[0-9][0-9,]*\s*", label):
            continue
        row = _row_context(inspection, region, 0.60)
        if re.search(r"\bpet\s+food\b", row, re.IGNORECASE):
            return region
    return None


def execute_society_simulation(
    executor, instance_id: str, routine: str, adb_path: str, adb_serial: str,
    inspection: dict, options: dict, taps: list[dict], stop_event, diamond_guard,
) -> tuple[dict, dict]:
    """Run only verified Generator spawns, adjacent identical merges and ready EXP orders."""
    if options.get("never_tap_energy_plus") is not True or options.get("block_diamond_spend") is not True:
        raise RuntimeError("Society Simulation requires the locked no-Energy-plus and zero-Diamond safeguards.")
    from .vision_detectors import detect_society_simulation_cells

    text = _text(inspection)
    energy = parse_society_simulation_energy(text)
    if energy is None or energy <= 20:
        record_execution_log(instance_id, routine, "INFO",
            "Society Simulation skipped: the top-right Energy counter was not verified above 20.")
        return inspection, {"enabled": True, "skipped": "Energy must be verified above 20.", "generator_spawns": 0, "merges": 0, "orders_claimed": []}

    if not re.search(r"\bsociety\s+simulation\b", text, re.IGNORECASE):
        region = executor._best_region(inspection, ("Society Simulation",))
        if region is None:
            raise RuntimeError("Society Simulation: no OCR-confirmed entry was visible.")
        inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event)
        text = _text(inspection)
    if not re.search(r"\bsociety\s+simulation\b", text, re.IGNORECASE):
        raise RuntimeError("Society Simulation: destination screen was not OCR-confirmed.")

    def tap_ready_orders(current: dict) -> tuple[dict, list[str]]:
        claimed: list[str] = []
        for order in ("EXP 2", "EXP 3"):
            region = next(
                (item for item in _exact_beast_den_regions(current, {order})
                 if _green(item, current["image"])),
                None,
            )
            if region is None:
                continue
            if diamond_guard(_text(current)):
                raise RuntimeError("Society Simulation: monetization prompt detected before an Order tap.")
            current = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, current, region, taps, stop_event)
            claimed.append(order)
        return current, claimed

    inspection, orders_claimed = tap_ready_orders(inspection)
    energy = parse_society_simulation_energy(_text(inspection))
    if energy is None or energy <= 20:
        return inspection, {
            "enabled": True, "skipped": "Energy fell to 20 or below before Generator actions.",
            "generator_spawns": 0, "merges": 0, "orders_claimed": orders_claimed,
        }

    # The simulation board occupies the central play field below its top-bar Orders.
    # The board detector must still return exactly 63 cells before any merge gesture.
    image = inspection["image"]
    board_bounds = {
        "left": round(image.width * 0.025),
        "top": round(image.height * 0.18),
        "width": round(image.width * 0.95),
        "height": round(image.height * 0.70),
    }
    cells = detect_society_simulation_cells(image, board_bounds, rows=7, columns=9)
    if len(cells) != 63:
        record_execution_log(instance_id, routine, "WARN",
            "Society Simulation stopped: the expected 7×9 board geometry was not verified.")
        return inspection, {
            "enabled": True, "skipped": "7×9 board geometry not verified.",
            "generator_spawns": 0, "merges": 0, "orders_claimed": orders_claimed,
        }

    generator_spawns = 0
    max_spawns = int(options.get("max_society_generator_spawns", 10))
    for _ in range(max_spawns):
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Society Simulation stopped by operator.")
        energy = parse_society_simulation_energy(_text(inspection))
        if energy is None or energy <= 20:
            break
        # Exact whitelist: '+' / 'Plus' / Energy controls are never candidates.
        generator = next(
            (item for item in _exact_beast_den_regions(inspection, {"Generator", "Generator Tile"})
             if not re.search(r"\b(?:diamond|buy|plus|energy)\b", str(item.get("label") or ""), re.IGNORECASE)),
            None,
        )
        if generator is None:
            break
        if diamond_guard(_text(inspection)):
            raise RuntimeError("Society Simulation: monetization prompt detected; Generator tap blocked.")
        before_energy = energy
        inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, generator, taps, stop_event)
        after_energy = parse_society_simulation_energy(_text(inspection))
        if after_energy is None or after_energy > before_energy:
            record_execution_log(instance_id, routine, "WARN",
                "Generator spawn stopped because the Energy counter could not be re-verified safely.")
            break
        generator_spawns += 1
        if after_energy <= 20:
            break

    merges = 0
    max_merges = int(options.get("max_society_merges_per_run", 12))
    for _ in range(max_merges):
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Society Simulation merge board stopped by operator.")
        if diamond_guard(_text(inspection)):
            raise RuntimeError("Society Simulation: monetization prompt detected before a merge.")
        image = inspection["image"]
        cells = detect_society_simulation_cells(image, board_bounds, rows=7, columns=9)
        if len(cells) != 63:
            break
        pairs = plan_adjacent_society_merges(cells)
        if not pairs:
            break
        source, target = pairs[0]
        inspection = executor._drag_verified_cells(
            instance_id, routine, adb_path, adb_serial, inspection,
            source, target, taps, stop_event,
        )
        merges += 1

    inspection, later_orders = tap_ready_orders(inspection)
    orders_claimed.extend(order for order in later_orders if order not in orders_claimed)
    return inspection, {
        "enabled": True,
        "generator_spawns": generator_spawns,
        "merges": merges,
        "orders_claimed": orders_claimed,
        "energy_remaining": parse_society_simulation_energy(_text(inspection)),
        "diamond_spend": 0,
    }


def execute_beast_den(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard):
    """OCR-first Beast Den sweep with owned/free-only pet, quest and reward actions."""
    instance_id = str(instance["id"])
    routine = "Beast Den"
    required_guards = (
        "pets_blue_badge_only", "pets_food_balance_required", "skip_locked_pet_slot",
        "contain_red_dot_only", "skip_executing_quests", "skip_insufficient_attempts",
        "never_cancel_quest", "block_diamond_spend", "never_tap_energy_plus",
    )
    if not all(options.get(key) is True for key in required_guards):
        raise RuntimeError("Beast Den safety guards must remain locked and enabled.")
    taps: list[dict] = []
    pets_fed: list[dict] = []
    quests_dispatched: list[str] = []
    skipped_quests: list[dict] = []
    assist_claimed = False
    contain_claimed = False
    society_result: dict[str, Any] = {"enabled": False, "skipped": "optional toggle is off"}

    inspection = executor._navigate_to_building(
        instance_id, routine, adb_path, adb_serial, "Beast Den", taps, stop_event,
    )
    _safe(executor, inspection, diamond_guard, routine)

    if options.get("pets_feed_hungry_pets") is True:
        pets_tab = executor._best_region(inspection, ("Pets",))
        if pets_tab is not None:
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, pets_tab, taps, stop_event)
        from .vision_detectors import detect_pet_food_bag_badges
        processed_badges: set[tuple[int, int]] = set()
        for _ in range(int(options.get("max_pet_feeds_per_run", 8))):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Beast Den pet feeding stopped by operator.")
            _safe(executor, inspection, diamond_guard, routine)
            badges = detect_pet_food_bag_badges(inspection["image"])
            badge = next((
                candidate for candidate in badges
                if (round(candidate["center_x"] / 8), round(candidate["center_y"] / 8)) not in processed_badges
                and not _pet_badge_has_locked_marker(inspection, candidate)
            ), None)
            if badge is None:
                break
            badge_key = (round(badge["center_x"] / 8), round(badge["center_y"] / 8))
            processed_badges.add(badge_key)
            # This visual badge itself is the only authorized pet-slot selector.
            inspection = _safe_screen_tap(
                executor, instance_id, routine, adb_path, adb_serial, inspection, badge, taps, stop_event,
            )
            _safe(executor, inspection, diamond_guard, routine)
            counter = parse_pet_food_counter(_text(inspection))
            counter_region = _pet_food_counter_region(inspection)
            if (
                counter is None
                or counter["enough"] != 1
                or options.get("pets_food_balance_required") is not True
                or counter_region is None
            ):
                record_execution_log(instance_id, routine, "INFO",
                    "Pet skipped: Pet Food available/required was missing or available food was below the exact cost.")
                continue
            # A selected pet must expose an affection state before the floating Pet Food thought bubble is used.
            affection_visible = bool(re.search(r"\bFriendly\b|\bLv\.?\s*2\s*\+?", _text(inspection), re.IGNORECASE))
            if not affection_visible:
                record_execution_log(instance_id, routine, "INFO",
                    "Pet skipped: Friendly / Lv.2+ affection state was not OCR-confirmed.")
                continue
            inspection = _safe_screen_tap(
                executor, instance_id, routine, adb_path, adb_serial, inspection,
                counter_region, taps, stop_event,
            )
            _safe(executor, inspection, diamond_guard, routine)
            pets_fed.append({
                "badge_x": round(float(badge["center_x"])),
                "food_available": counter["available"],
                "food_required": counter["required"],
            })
            record_execution_log(instance_id, routine, "SUCCESS",
                f"Fed one owned pet after verifying Pet Food {counter['available']}/{counter['required']} and Friendly / Lv.2+ affection.")
        if not pets_fed:
            record_execution_log(instance_id, routine, "INFO",
                "No owned pet was fed; only blue-badge slots with a verified affordable Pet Food bubble are eligible.")

    if options.get("beasts_execute_quest") is True:
        inspection = executor._navigate_to_building(
            instance_id, routine, adb_path, adb_serial, "Beast Den", taps, stop_event,
        )
        beasts_tab = executor._best_region(inspection, ("Beasts",))
        if beasts_tab is not None:
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, beasts_tab, taps, stop_event)
        execute_tab = executor._best_region(inspection, ("Execute Quest",))
        if execute_tab is not None:
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, execute_tab, taps, stop_event)
        allowed_card_actions = {"Select", "Execute", "Execute Quest", "Dispatch", "Start Quest"}
        for _ in range(int(options.get("max_beast_quests_per_run", 5))):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Beasts Execute Quest stopped by operator.")
            _safe(executor, inspection, diamond_guard, routine)
            candidate = None
            candidate_status = ""
            for region in _exact_beast_den_regions(inspection, allowed_card_actions):
                label = str(region.get("label") or "").strip()
                row = _row_context(inspection, region, 0.95)
                if re.search(r"\b(?:executing\s+quest|insufficient\s+attempts|cancel\s+quest|diamond|buy|purchase)\b", row, re.IGNORECASE):
                    skipped_quests.append({"action": label, "reason": "blocked card state or paid/destructive text in same row"})
                    continue
                status = re.search(r"\b(idle|available|ready|no\s+quest)\b", row, re.IGNORECASE)
                if status is None:
                    continue
                candidate = region
                candidate_status = status.group(1)
                break
            if candidate is None:
                break
            action_label = str(candidate.get("label") or "").strip()
            if action_label == "Select":
                inspection = _safe_screen_tap(
                    executor, instance_id, routine, adb_path, adb_serial, inspection, candidate, taps, stop_event,
                )
                _safe(executor, inspection, diamond_guard, routine)
                dispatch = next(
                    (item for item in _exact_beast_den_regions(inspection, {"Dispatch", "Execute Quest", "Start Quest"})
                     if _green(item, inspection["image"])
                     and "cancel quest" not in _row_context(inspection, item, 0.95).casefold()),
                    None,
                )
                if dispatch is None:
                    skipped_quests.append({"action": action_label, "reason": "no green Dispatch / Execute Quest control"})
                    continue
                inspection = _safe_screen_tap(
                    executor, instance_id, routine, adb_path, adb_serial, inspection, dispatch, taps, stop_event,
                )
            elif action_label in {"Dispatch", "Execute", "Execute Quest", "Start Quest"}:
                if not _green(candidate, inspection["image"]):
                    skipped_quests.append({"action": action_label, "reason": "idle action was not green/ready"})
                    continue
                if "cancel quest" in _row_context(inspection, candidate, 0.95).casefold():
                    skipped_quests.append({"action": action_label, "reason": "Cancel Quest control is prohibited"})
                    continue
                inspection = _safe_screen_tap(
                    executor, instance_id, routine, adb_path, adb_serial, inspection, candidate, taps, stop_event,
                )
                _safe(executor, inspection, diamond_guard, routine)
            else:
                continue
            if re.search(r"\b(?:executing\s+quest|quest\s+dispatched|dispatch\s+successful)\b", _text(inspection), re.IGNORECASE):
                quests_dispatched.append(candidate_status)
            else:
                record_execution_log(instance_id, routine, "INFO",
                    "Beast quest selection was made from an OCR-idle card; dispatch success was not independently confirmed.")

    if options.get("assist_exploration_record") is True:
        inspection = _navigate_to_hud_menu(
            executor, instance_id, routine, ("Assist Exploration",),
            adb_path, adb_serial, taps, stop_event,
            r"\bassist\s+exploration\b",
        )
        _safe(executor, inspection, diamond_guard, routine)
        record = executor._best_region(inspection, ("Record",))
        if record is not None:
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, record, taps, stop_event)
            _safe(executor, inspection, diamond_guard, routine)
        rewards_text = _text(inspection)
        has_alliance_points = bool(
            re.search(r"\balliance\s+points\b", rewards_text, re.IGNORECASE)
            and re.search(r"(?:\+\s*)?(?:15,000|20,000|15000|20000)\b", rewards_text)
        )
        claim_all = executor._best_region(inspection, ("Claim All",))
        if has_alliance_points and claim_all is not None and _green(claim_all, inspection["image"]):
            if diamond_guard(rewards_text):
                raise RuntimeError("Assist Exploration Record: monetization prompt detected before Claim All.")
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, claim_all, taps, stop_event)
            assist_claimed = True
        elif claim_all is not None:
            record_execution_log(instance_id, routine, "INFO",
                "Assist Exploration Claim All skipped: +15,000 / +20,000 Alliance Points reward evidence was not visible.")

    if options.get("contain_free_daily") is True:
        inspection = executor._navigate_to_building(
            instance_id, routine, adb_path, adb_serial, "Beast Den", taps, stop_event,
        )
        _safe(executor, inspection, diamond_guard, routine)
        contain_tab = executor._best_region(inspection, ("Contain",))
        if (
            contain_tab is not None
            and options.get("contain_red_dot_only") is True
            and has_red_notification_badge(inspection["image"], contain_tab)
        ):
            inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, contain_tab, taps, stop_event)
            _safe(executor, inspection, diamond_guard, routine)
            free_pull = None
            for action in _exact_beast_den_regions(inspection, {"Pull", "Claim", "Draw", "Free Pull"}):
                row = _row_context(inspection, action, 0.95)
                if (
                    re.search(r"\b(?:daily\s+free|free\s+daily|free\s+pull|free)\b", row, re.IGNORECASE)
                    and not re.search(r"\b(?:diamond|gem|buy|purchase|cost|2000|2,000)\b|💎", row, re.IGNORECASE)
                ):
                    free_pull = action
                    break
            if free_pull is not None:
                if diamond_guard(_text(inspection)):
                    raise RuntimeError("Contain: Diamond or purchase prompt detected; free pull was blocked.")
                inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, free_pull, taps, stop_event)
                contain_claimed = True
        elif contain_tab is not None:
            record_execution_log(instance_id, routine, "INFO",
                "Contain skipped because its red notification dot was not visible.")

    if options.get("society_simulation_enabled") is True:
        inspection = _capture(executor, instance_id, adb_path, adb_serial)
        if not re.search(r"\bsociety\s+simulation\b", _text(inspection), re.IGNORECASE):
            region = executor._best_region(inspection, ("Society Simulation",))
            if region is None:
                more = executor._best_region(inspection, ("More",))
                if more is not None:
                    inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, more, taps, stop_event)
                    region = executor._best_region(inspection, ("Society Simulation",))
            if region is not None:
                inspection = _safe_screen_tap(executor, instance_id, routine, adb_path, adb_serial, inspection, region, taps, stop_event)
        inspection, society_result = execute_society_simulation(
            executor, instance_id, routine, adb_path, adb_serial,
            inspection, options, taps, stop_event, diamond_guard,
        )

    return {
        "executor": "windows_adb_beast_den_guarded_suite",
        "verified": True,
        "pets_fed": pets_fed,
        "beast_quests_dispatched": len(quests_dispatched),
        "beast_quests_skipped": skipped_quests,
        "assist_exploration_claimed": assist_claimed,
        "contain_free_daily_claimed": contain_claimed,
        "society_simulation": society_result,
        "tap_count": len(taps),
        "taps": taps,
        "diamond_spend": 0,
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
    if routine_key == "snail":
        return execute_snail(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "heal_wounded":
        return execute_heal_wounded(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "dark_cavern":
        return execute_dark_cavern(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "honey_jar":
        return execute_honey_jar(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "merchant":
        return execute_merchant(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "resource_output_boost":
        return execute_resource_output_boost(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "adventure":
        return execute_adventure(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "hatch_special_ants":
        return execute_hatchery(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "mechanical_workshop":
        return execute_mechanical_workshop(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "insect_farm":
        return execute_insect_farm(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "commander_info":
        return execute_commander_info(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "specialized_ant":
        return execute_specialized_ant(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "gift_center":
        return execute_gift_center(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "vip_points":
        return execute_vip_points(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "beast_den":
        return execute_beast_den(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "evolution_cave_legacy":
        return execute_evolution_cave_legacy(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "evolution_cave_odyssey":
        return execute_evolution_cave_odyssey(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard)
    if routine_key == "mantis_gathering":
        return execute_mantis_gathering(executor, instance, options, adb_path, adb_serial, stop_event, diamond_guard, rules=rules)
    raise ValueError(f"Unsupported gameplay routine: {routine_key}")
