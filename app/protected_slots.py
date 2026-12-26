"""Manual-play protected slots: never bot-selected, bot-on, or rotated.

Beard'sFrostyNutSack (leidian12) is the slot Beard plays by hand.  Live
2026-12-25 it kept ending up selected in the Matrix and showing BOT ON
while Beard of Oz -- the routine-proof slot -- sat BOT OFF, and the
"Bots on" KPI showed only a count, so there was no way to tell *which*
slot the bot claimed.  This module is the single identity definition
every guard shares:

* the Frosty slot (and the Frosty character in a roster) is excluded
  from bot-on, rotation, and auto-selection unless a caller passes an
  explicit override flag -- no UI control sends that flag;
* Beard of Oz is the preferred selector target;
* the Bots-on label names the slot(s), not just a count.

Identity is exact-name based (badge, spacing, and the apostrophe
variant Beard's/Beards are the same known name; an extra letter is a
different account and is not protected).  Slot index 12 (leidian12)
corroborates a Frosty name but never protects a different account
that later occupies the slot.  Pure stdlib, like fleet_canonical.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

PROTECTED_CODE = "protected_manual_slot"
PROTECTED_MESSAGE = (
    f"[{PROTECTED_CODE}] Beard'sFrostyNutSack (leidian12) is manual-play "
    "protected: BOT stays OFF and it is never selected or run by the bot. "
    "Select Beard of Oz instead. An explicit protected-slot override is "
    "required to change this."
)

_FROSTY_NAMES = {"beardsfrostynutsack"}
_OZ_NAMES = {"beardofoz"}
_BADGE_RE = re.compile(r"^\[[^\]]+\]\s*")


def _get(row: Any, key: str) -> Any:
    if isinstance(row, dict):
        return row.get(key)
    try:
        return row[key]
    except Exception:
        return getattr(row, key, None)


def display_name(row: Any) -> str:
    """Slot/character name without the [LD9]/[LD14] badge."""
    raw = row if isinstance(row, str) else (
        _get(row, "name") or _get(row, "character_name") or "")
    return _BADGE_RE.sub("", str(raw or "")).strip()


def _normalized_name(row: Any) -> str:
    name = display_name(row).replace("\u2019", "'").casefold()
    return re.sub(r"[^a-z0-9]", "", name)


def is_protected_name(value: Any) -> bool:
    return _normalized_name(value) in _FROSTY_NAMES


def is_protected_instance(row: Any) -> bool:
    """True for the Frosty manual-play slot, however it is labelled."""
    if is_protected_name(row):
        return True
    # leidian12 corroboration: a Frosty-named slot at index 12 stays
    # protected even if its label gained a suffix; index 12 alone, or
    # a Frosty-like name elsewhere, does not protect another account.
    try:
        index = int(_get(row, "emulator_index"))
    except (TypeError, ValueError):
        return False
    return index == 12 and "frosty" in _normalized_name(row)


def is_protected_character(row: Any) -> bool:
    return is_protected_name(row)


def is_oz_instance(row: Any) -> bool:
    return _normalized_name(row) in _OZ_NAMES


def preferred_selector_instance(rows: Iterable[Any]) -> Any | None:
    """Auto-selection target: Beard of Oz first, never Frosty."""
    rows = list(rows)
    for row in rows:
        if is_oz_instance(row):
            return row
    for row in rows:
        if not is_protected_instance(row) and re.match(
                r"^\[(?:LD9|LD14)\]", str(_get(row, "name") or ""), re.I):
            return row
    for row in rows:
        if not is_protected_instance(row):
            return row
    return None


def bots_on_label(rows: Iterable[Any]) -> str:
    """'1 — Beard of Oz', never a bare count and never Frosty."""
    on = [display_name(row) or str(_get(row, "id") or "unknown slot")
          for row in rows
          if _get(row, "bot_enabled") and not is_protected_instance(row)]
    if not on:
        return "0 — none"
    return f"{len(on)} — {', '.join(on)}"
