"""OCR-derived resource, shield, and Daily Quest telemetry for each nest."""
from __future__ import annotations

import re
import csv
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

from .database import connect
from .screen_inspector import parse_top_nest_hud_resources

_RESOURCE_LABELS = {
    "food": r"food",
    "leaf": r"leaf",
    "water": r"water",
    "fungus": r"(?:fungus|fungi)",
    "diamonds": r"(?:diamonds?|gems?)",
}
_NUMBER = r"([0-9][0-9,]*(?:\.[0-9]+)?\s*[KMB]?)"


def parse_compact_amount(value: str) -> int | None:
    text = re.sub(r"\s+", "", str(value or "")).replace(",", "").upper()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([KMB]?)", text)
    if not match:
        return None
    amount = float(match.group(1))
    multiplier = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}[match.group(2)]
    return max(0, int(amount * multiplier))


def _resource_value(text: str, label_pattern: str) -> int | None:
    patterns = (
        rf"(?:^|\b)(?:{label_pattern})\s*[:：]?\s*{_NUMBER}",
        rf"{_NUMBER}\s*(?:{label_pattern})(?:\b|$)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        if match:
            return parse_compact_amount(match.group(1))
    return None


def parse_shield_seconds(text: str) -> int | None:
    source = str(text or "").casefold()
    anchor = re.search(r"(?:peace\s+)?shield(?:\s+(?:remaining|expires|time))?[^\n]{0,45}", source)
    sample = anchor.group(0) if anchor else source
    day = re.search(r"(\d+)\s*d(?:ay)?s?\b", sample)
    hour = re.search(r"(\d+)\s*h(?:our)?s?\b", sample)
    minute = re.search(r"(\d+)\s*m(?:in(?:ute)?)?s?\b", sample)
    if not any((day, hour, minute)):
        clock = re.search(r"\b(\d{1,3}):(\d{2})\b", sample)
        return int(clock.group(1)) * 60 + int(clock.group(2)) if clock else None
    return (
        (int(day.group(1)) if day else 0) * 86400
        + (int(hour.group(1)) if hour else 0) * 3600
        + (int(minute.group(1)) if minute else 0) * 60
    )


def parse_daily_quest_points(text: str) -> tuple[int | None, int]:
    source = str(text or "")
    daily = re.search(r"daily\s+quest[^\n]{0,90}", source, re.IGNORECASE)
    sample = daily.group(0) if daily else source
    match = re.search(r"\b(\d{1,3})\s*/\s*(150)\b", sample)
    if not match:
        return None, 150
    points = int(match.group(1))
    return (points if 0 <= points <= 150 else None), 150


def parse_vip_level(text: str) -> int | None:
    """Read current VIP level only from an explicit VIP Level label (1–16)."""
    source = str(text or "")
    match = re.search(r"\bVIP\s*(?:Level|Lv\.?)\s*[:：#-]?\s*(1[0-6]|[1-9])\b", source, re.IGNORECASE)
    if not match:
        return None
    value = int(match.group(1))
    return value if 1 <= value <= 16 else None


def parse_farm_ocr(text: str) -> dict[str, Any]:
    source = str(text or "")[:8000]
    resources = {
        key: _resource_value(source, label)
        for key, label in _RESOURCE_LABELS.items()
    }
    # Prefer explicit top-HUD comma-grouped / K-M-B readings; retain the
    # broader parser for OCR variants such as "Fungi".
    hud_resources = parse_top_nest_hud_resources(source)
    for key, value in hud_resources.items():
        if value is not None:
            resources[key] = value
    shield = parse_shield_seconds(source)
    quest_points, quest_total = parse_daily_quest_points(source)
    vip_level = parse_vip_level(source)
    return {
        **resources,
        "vip_level": vip_level,
        "shield_seconds": shield,
        "daily_quest_points": quest_points,
        "daily_quest_total": quest_total,
        "raw_ocr": source,
    }


def nest_key_for_instance(db, instance_id: str, instance_name: str) -> str:
    assignment = db.execute(
        """SELECT COALESCE(NULLIF(a.account_reference,''),a.id) AS nest_id
           FROM assignments x JOIN accounts a ON a.id=x.account_id
           WHERE x.instance_id=? AND x.released_at IS NULL LIMIT 1""",
        (instance_id,),
    ).fetchone()
    return str(assignment["nest_id"]) if assignment else "instance:" + instance_id


def record_nest_ledger(instance_id: str, ocr_text: str, captured_at: str | None = None) -> dict:
    captured = captured_at or datetime.now(timezone.utc).isoformat()
    readings = parse_farm_ocr(ocr_text)
    with connect() as db:
        instance = db.execute(
            "SELECT id,name FROM android_instances WHERE id=?", (instance_id,)
        ).fetchone()
        if not instance:
            return {"recorded": False, "reason": "instance_not_found"}
        nest_id = nest_key_for_instance(db, instance_id, instance["name"])
        last_run_row=db.execute(
            "SELECT MAX(last_run_at) AS last_run_at FROM nest_routine_profiles WHERE nest_id=?",
            (nest_id,),
        ).fetchone()
        last_run_at=last_run_row["last_run_at"] if last_run_row else None
        db.execute(
            """INSERT INTO nest_ledger
               (instance_id,nest_id,food,leaf,water,fungus,diamonds,vip_level,shield_seconds,
                daily_quest_points,daily_quest_total,last_run_at,captured_at,raw_ocr)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(instance_id) DO UPDATE SET
                nest_id=excluded.nest_id,
                food=COALESCE(excluded.food,nest_ledger.food),
                leaf=COALESCE(excluded.leaf,nest_ledger.leaf),
                water=COALESCE(excluded.water,nest_ledger.water),
                fungus=COALESCE(excluded.fungus,nest_ledger.fungus),
                diamonds=COALESCE(excluded.diamonds,nest_ledger.diamonds),
                 vip_level=COALESCE(excluded.vip_level,nest_ledger.vip_level),
                shield_seconds=COALESCE(excluded.shield_seconds,nest_ledger.shield_seconds),
                daily_quest_points=COALESCE(excluded.daily_quest_points,nest_ledger.daily_quest_points),
                daily_quest_total=excluded.daily_quest_total,
                last_run_at=COALESCE(excluded.last_run_at,nest_ledger.last_run_at),
                captured_at=excluded.captured_at,
                raw_ocr=excluded.raw_ocr""",
            (
                instance_id, nest_id, readings["food"], readings["leaf"],
                readings["water"], readings["fungus"], readings["diamonds"], readings["vip_level"],
                readings["shield_seconds"], readings["daily_quest_points"],
                readings["daily_quest_total"], last_run_at, captured, readings["raw_ocr"],
            ),
        )
        row = db.execute(
            "SELECT * FROM nest_ledger WHERE instance_id=?", (instance_id,)
        ).fetchone()
    return dict(row) if row else {"recorded": False}



def export_farm_ledger_csv() -> str:
    """Write a stable CSV snapshot of Farm Ledger & Shield Watch."""
    target = Path(__file__).resolve().parents[1] / "data" / "exports" / "farm_ledger.csv"
    target.parent.mkdir(parents=True, exist_ok=True)
    with connect() as db:
        rows = db.execute("SELECT * FROM nest_ledger ORDER BY instance_id").fetchall()
    if not rows:
        return str(target)
    columns = list(rows[0].keys())
    temporary = target.with_suffix(".csv.tmp")
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(dict(row))
    temporary.replace(target)
    return str(target)


def record_deep_tally(instance_id: str, tally: dict, captured_at: str | None = None) -> dict:
    """Persist the latest verified deep resource/box and speed-up scan."""
    import json
    captured = captured_at or datetime.now(timezone.utc).isoformat()
    resources = tally.get("resources") if isinstance(tally.get("resources"), dict) else {}
    speeds = tally.get("speed_seconds") if isinstance(tally.get("speed_seconds"), dict) else {}
    with connect() as db:
        db.execute(
            """UPDATE nest_ledger SET deep_resources_json=?,speed_seconds_json=?,captured_at=?
               WHERE instance_id=?""",
            (json.dumps(resources, sort_keys=True), json.dumps(speeds, sort_keys=True), captured, instance_id),
        )
        row = db.execute("SELECT * FROM nest_ledger WHERE instance_id=?", (instance_id,)).fetchone()
    if not row:
        raise RuntimeError("Deep tally scan completed but no Farm Ledger row exists for this instance.")
    export_farm_ledger_csv()
    return dict(row)
