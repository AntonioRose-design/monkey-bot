"""Canonical fleet rules shared by MonkeyBot, MultiPlayer and Fleet Command.

Antonio's real fleet is his LDPlayer9 slots plus Monkey-managed (MonkeyEmu)
guests.  Manager-inventoried BlueStacks/MEmu slots are likewise named,
launchable slots.  External Nox VMs and generic ADB transports are *not*
fleet members by default: on his PC they are phantoms (``[Nox]nox``,
``[Nox]Nox_1``) or ADB aliases of LDPlayer slots (``SM G973N``, ``V2218A``),
and counting them inflated 13 real nests to 17-19 cards.  A Nox/ADB row only
joins the default fleet when it is explicitly linked (an active account
assignment, or an explicit ``explicitly_linked`` flag), or when a caller
explicitly opts in with ``include_external=True``.

This module is pure stdlib and imports nothing from the runtime/automation
stack, so every surface can share exactly one definition of the fleet.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

# Engines whose manager inventory names real, launchable slots.
CANONICAL_ENGINES = {"ldplayer", "monkeyemu", "bluestacks", "memu",
                     "waydroid", "genymotion", "avd"}
# Engines excluded from the default fleet unless explicitly linked.
EXTERNAL_ENGINES = {"nox", "adb"}

_TCP_RE = re.compile(r"(?:127\.0\.0\.1|localhost):(\d{1,5})$", re.IGNORECASE)
_EMULATOR_RE = re.compile(r"emulator-(\d{1,5})$", re.IGNORECASE)


def _get(row: Any, key: str) -> Any:
    if isinstance(row, dict):
        return row.get(key)
    try:
        return row[key]
    except Exception:
        return getattr(row, key, None)


def engine_of(row: Any) -> str:
    raw = str(_get(row, "emulator_engine") or _get(row, "provider") or "")
    raw = raw.strip().casefold()
    raw = re.sub(r"\s*\(retired\)\s*$", "", raw)
    return raw


def is_retired(row: Any) -> bool:
    provider = str(_get(row, "provider") or "").casefold()
    name = str(_get(row, "name") or "").casefold()
    return "(retired)" in provider or name.startswith("[retired]")


def is_explicitly_linked(row: Any, linked_ids: Iterable[Any] | None = None,
                         linked_keys: Iterable[Any] | None = None) -> bool:
    if _get(row, "explicitly_linked") or _get(row, "linked"):
        return True
    if linked_ids and str(_get(row, "id") or "") in {str(v) for v in linked_ids}:
        return True
    if linked_keys and str(_get(row, "discovery_key") or "") in {
            str(v) for v in linked_keys}:
        return True
    return False


def is_canonical(row: Any, *, include_external: bool = False,
                 linked_ids: Iterable[Any] | None = None,
                 linked_keys: Iterable[Any] | None = None) -> bool:
    """True when *row* belongs in default counts/cards."""
    if is_retired(row):
        return False
    engine = engine_of(row)
    if engine in CANONICAL_ENGINES:
        return True
    if engine in EXTERNAL_ENGINES:
        return bool(include_external or is_explicitly_linked(
            row, linked_ids, linked_keys))
    # No engine: a user-created/planned nest (no discovery key) was created
    # explicitly, so it stays.  A discovered row with an unknown engine and
    # a discovery key is not a known fleet member.
    if not _get(row, "discovery_key"):
        return True
    return bool(include_external)


def _transport_port(row: Any) -> int | None:
    """ADB transport port, normalising emulator-N (console) to N+1."""
    endpoint = str(_get(row, "endpoint") or _get(row, "adb_serial") or "").strip()
    match = _TCP_RE.search(endpoint)
    if match:
        return int(match.group(1))
    match = _EMULATOR_RE.search(endpoint)
    if match:
        return int(match.group(1)) + 1
    raw = _get(row, "adb_port")
    try:
        port = int(raw) if raw is not None else None
    except (TypeError, ValueError):
        port = None
    return port if port and 1 <= port <= 65535 else None


def _norm_name(row: Any) -> str:
    # Keep the [LD9]/[LD14] badge: same title+index in two installs is two
    # nests, while an exact badge+title+index repeat is the duplicate.
    return re.sub(r"\s+", " ", str(_get(row, "name") or "")).strip().casefold()


def _identity_keys(row: Any) -> set[tuple]:
    """Strong identity keys; rows sharing any key are the same nest."""
    keys: set[tuple] = set()
    engine = engine_of(row)
    discovery = str(_get(row, "discovery_key") or "").strip().casefold()
    if discovery:
        keys.add(("discovery", discovery))
    index = _get(row, "emulator_index")
    console = str(_get(row, "console_path") or _get(row, "ldconsole_path")
                  or _get(row, "launcher_path") or "").strip().casefold()
    if engine and index is not None and console:
        keys.add(("slot", engine, console, int(index)))
    if engine and index is not None and _norm_name(row):
        # Duplicate of a slot whose twin lost its console path.  Name+index
        # is safe: distinct installs use distinct names/badges in practice,
        # and same-name same-index rows are the reported duplicate-running.
        keys.add(("named-slot", engine, int(index), _norm_name(row)))
    endpoint = str(_get(row, "endpoint") or "").strip().casefold()
    port = _transport_port(row)
    if endpoint and port:
        # One ADB transport can only be one nest, whatever alias named it
        # (127.0.0.1:5561 and emulator-5560 are the same transport).
        keys.add(("transport", port))
    return keys


def _has_slot_identity(row: Any) -> bool:
    console = _get(row, "console_path") or _get(row, "ldconsole_path") \
        or _get(row, "launcher_path")
    return bool(_get(row, "discovery_key")
                or (console and _get(row, "emulator_index") is not None))


def _weak_port_duplicate(row: Any, kept_row: Any) -> bool:
    """Same engine+ADB port where at least one row has no slot identity.

    Two installs (LD9/LD14) can both record port 5555 for index 0 while
    stopped; those have distinct console+index identities and stay apart.
    An identity-less duplicate row claiming a running slot's port is the
    duplicate-running phantom and collapses into it.
    """
    if engine_of(row) != engine_of(kept_row) or not engine_of(row):
        return False
    port, kept_port = _transport_port(row), _transport_port(kept_row)
    if not port or port != kept_port:
        return False
    return not (_has_slot_identity(row) and _has_slot_identity(kept_row))


def _score(row: Any, linked_ids, linked_keys) -> tuple:
    running = str(_get(row, "emulator_state") or "").casefold() == "running" \
        or bool(_get(row, "running"))
    discovery = str(_get(row, "discovery_key") or "")
    return (
        1 if running else 0,
        1 if str(_get(row, "status") or "").casefold() == "online" else 0,
        1 if is_explicitly_linked(row, linked_ids, linked_keys) else 0,
        1 if _get(row, "bot_enabled") else 0,
        # Prefer the current ldplayer9-N key over legacy ldplayer:path:N.
        0 if discovery.casefold().startswith("ldplayer:") else 1,
        1 if (_get(row, "console_path") or _get(row, "ldconsole_path")) else 0,
        str(_get(row, "updated_at") or ""),
    )


def canonical_fleet(rows: Iterable[Any], *, include_external: bool = False,
                    linked_ids: Iterable[Any] | None = None,
                    linked_keys: Iterable[Any] | None = None) -> list:
    """Default fleet: canonical rows only, duplicates collapsed to one.

    Order of first appearance is preserved (the kept duplicate occupies the
    position of the first row of its group).
    """
    linked_id_set = {str(v) for v in linked_ids} if linked_ids else set()
    linked_key_set = {str(v) for v in linked_keys} if linked_keys else set()
    kept: list = []
    key_owner: dict[tuple, int] = {}  # identity key -> index into kept
    for row in rows:
        if not is_canonical(row, include_external=include_external,
                            linked_ids=linked_id_set, linked_keys=linked_key_set):
            continue
        keys = _identity_keys(row)
        owners = {key_owner[k] for k in keys if k in key_owner}
        owners |= {i for i, kept_row in enumerate(kept)
                   if _weak_port_duplicate(row, kept_row)}
        if not owners:
            key_owner.update({k: len(kept) for k in keys})
            kept.append(row)
            continue
        # Merge into the earliest group; drop any other groups this row
        # bridges (e.g. legacy key row + transport alias row).
        target = min(owners)
        candidates = [kept[i] for i in owners] + [row]
        best = max(candidates,
                   key=lambda r: _score(r, linked_id_set, linked_key_set))
        merged_keys = set(keys)
        for i in owners:
            merged_keys |= _identity_keys(kept[i])
        kept[target] = best
        for i in sorted(owners - {target}, reverse=True):
            del kept[i]
            key_owner = {k: (v - 1 if v > i else v)
                         for k, v in key_owner.items()}
        key_owner.update({k: target for k in merged_keys})
    return kept
