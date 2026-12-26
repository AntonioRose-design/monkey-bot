"""Canonical fleet rules shared by MonkeyBot, MultiPlayer and Fleet Command.

Antonio's real fleet is his named LDPlayer9 slots -- on his PC exactly the
13 ``vms/leidian<N>`` folders 1, 2, 3, 4, 5, 6, 12, 14, 15, 16, 17, 19, 20
-- plus Monkey-managed (MonkeyEmu) guests.  Manager-inventoried
BlueStacks/MEmu slots are likewise named, launchable slots.  External Nox
VMs and generic ADB transports are *not* fleet members by default: on his
PC they are phantoms (``[Nox]nox``, ``[Nox]Nox_1``) or ADB aliases of
LDPlayer slots (``SM G973N``, ``V2218A``), and counting them inflated 13
real nests to 17-19 cards.  A Nox/ADB row only joins the default fleet when
it is explicitly linked (an active account assignment, or an explicit
``explicitly_linked`` flag), or when a caller explicitly opts in with
``include_external=True``.

Disk truth: a discovered LDPlayer row is a named slot only while its
``vms/leidian<N>`` folder exists on this PC.  Rows left behind by deleted
slots/installs (e.g. the 3 deleted LDPlayer14 slots that took Named slots
from 13 to 16) are stale DB history, not nests.  Local DB surfaces pass
``disk_truth=True``; the scanner (whose records are folder-verified as it
builds them) and pure in-memory callers do not.

This module is pure stdlib and imports nothing from the runtime/automation
stack, so every surface can share exactly one definition of the fleet.
"""
from __future__ import annotations

import re
from pathlib import Path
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


_LD_DISCOVERY_RE = re.compile(r"^ldplayer(\d+)-(\d+)$", re.IGNORECASE)
_LD_PATH_RE = re.compile(r"ldplayer(\d+)", re.IGNORECASE)
_LD_BADGE_RE = re.compile(r"^\[LD(\d+)\]\s*", re.IGNORECASE)
_PLACEHOLDER_NAME_RE = re.compile(r"^ldplayer(?:[- ]?\d+)?$", re.IGNORECASE)


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _console_path(row: Any) -> str:
    return str(_get(row, "console_path") or _get(row, "ldconsole_path")
               or _get(row, "launcher_path") or "").strip()


def _bare_name(row: Any) -> str:
    """Display name without its [LD9]/[Nox]/... manager badge."""
    name = re.sub(r"\s+", " ", str(_get(row, "name") or "")).strip()
    return re.sub(r"^\[[^\]]+\]\s*", "", name).strip()


def ldplayer_version(row: Any) -> int | None:
    """LDPlayer major version (9, 14, ...) a row belongs to, if provable."""
    match = _LD_DISCOVERY_RE.match(str(_get(row, "discovery_key") or "").strip())
    if match:
        return int(match.group(1))
    match = _LD_PATH_RE.search(_console_path(row))
    if match:
        return int(match.group(1))
    match = _LD_BADGE_RE.match(str(_get(row, "name") or "").strip())
    if match:
        return int(match.group(1))
    badge = str(_get(row, "provider_badge") or "").strip()
    match = re.fullmatch(r"LD(\d+)", badge, re.IGNORECASE)
    return int(match.group(1)) if match else None


def ldplayer_slot(row: Any) -> tuple[int, int] | None:
    """(version, leidian index) identity of an LDPlayer slot, if provable.

    The discovery key is the scanner's own identity (``ldplayer9-12``), so
    it wins over a possibly stale emulator_index/console_path twin.
    """
    if engine_of(row) != "ldplayer" and not _LD_DISCOVERY_RE.match(
            str(_get(row, "discovery_key") or "").strip()):
        return None
    match = _LD_DISCOVERY_RE.match(str(_get(row, "discovery_key") or "").strip())
    if match:
        return int(match.group(1)), int(match.group(2))
    version = ldplayer_version(row)
    index = _int_or_none(_get(row, "emulator_index"))
    if version is None or index is None:
        return None
    return version, index


def is_named_ldplayer9(row: Any) -> bool:
    """True for a named LDPlayer9 nest (the Named slots count).

    The unnamed base slot (``[LD9] LDPlayer`` / ``ldplayer-0``) is not an
    account, and LDPlayer14/Nox/ADB/MonkeyEmu rows never join this count.
    """
    slot = ldplayer_slot(row)
    if slot is None or slot[0] != 9:
        return False
    name = _bare_name(row)
    if not name or _PLACEHOLDER_NAME_RE.match(name):
        return False
    return not (name.casefold() == "base" and slot[1] == 0)


def is_disk_backed(row: Any) -> bool:
    """True unless *row* is a discovered LDPlayer slot gone from disk.

    A discovered LDPlayer row (discovery key, console path, or slot index
    present) must still have its ``vms/leidian<N>`` folder.  Checking only
    "vms store exists but folder missing" was too weak: deleting a whole
    install (LDPlayer14) removed the store too and the stale rows kept
    counting.  Planned user nests (no discovery identity at all) and
    non-LDPlayer rows are not disk-checked here.
    """
    if engine_of(row) != "ldplayer":
        return True
    if not (_get(row, "discovery_key") or _console_path(row)
            or _get(row, "emulator_index") is not None):
        return True
    console = _console_path(row)
    slot = ldplayer_slot(row)
    index = slot[1] if slot else _int_or_none(_get(row, "emulator_index"))
    if not console or index is None:
        return False
    return (Path(console).parent / "vms" / f"leidian{index}").is_dir()


def disk_backed_rows(rows: Iterable[Any]) -> list:
    """Rows that survive disk truth (see is_disk_backed)."""
    return [row for row in rows if is_disk_backed(row)]


def is_canonical(row: Any, *, include_external: bool = False,
                 linked_ids: Iterable[Any] | None = None,
                 linked_keys: Iterable[Any] | None = None) -> bool:
    """True when *row* belongs in default counts/cards."""
    if is_retired(row):
        return False
    if not _bare_name(row):
        return False
    engine = engine_of(row)
    if engine == "ldplayer" and (
            _PLACEHOLDER_NAME_RE.match(_bare_name(row))
            or (_bare_name(row).casefold() == "base"
                and _int_or_none(_get(row, "emulator_index")) == 0)):
        # Unnamed base/placeholder slot ("[LD9] LDPlayer", "ldplayer-0"):
        # not a named nest, on any surface.
        return False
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
    index = _int_or_none(_get(row, "emulator_index"))
    console = _console_path(row).replace("\\", "/").casefold()
    if engine and index is not None and console:
        # Install directory + index, not the exe name: ldconsole.exe and
        # dnconsole.exe twins of one slot are the same nest.
        keys.add(("slot", engine, console.rsplit("/", 1)[0], index))
    if engine and index is not None and _norm_name(row):
        # Duplicate of a slot whose twin lost its console path.  Name+index
        # is safe: distinct installs use distinct names/badges in practice,
        # and same-name same-index rows are the reported duplicate-running.
        keys.add(("named-slot", engine, index, _norm_name(row)))
    slot = ldplayer_slot(row)
    if slot is not None:
        # One leidian<N> per LDPlayer version: a renamed/moved-console twin
        # (ldplayer9-12 under another drive or name) is the same slot.
        # LD9 vs LD14 at the same index stay separate nests.
        keys.add(("ld-slot", slot[0], slot[1]))
    endpoint = str(_get(row, "endpoint") or "").strip().casefold()
    port = _transport_port(row)
    if endpoint and port:
        # One ADB transport can only be one nest, whatever alias named it
        # (127.0.0.1:5561 and emulator-5560 are the same transport).
        keys.add(("transport", port))
    return keys


def _has_slot_identity(row: Any) -> bool:
    return bool(_get(row, "discovery_key")
                or (_console_path(row)
                    and _get(row, "emulator_index") is not None))


def fleet_identity_keys(row: Any) -> set[tuple]:
    """Public identity keys (rows sharing any key are the same nest)."""
    return _identity_keys(row)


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
                    linked_keys: Iterable[Any] | None = None,
                    disk_truth: bool = False) -> list:
    """Default fleet: canonical rows only, duplicates collapsed to one.

    Order of first appearance is preserved (the kept duplicate occupies the
    position of the first row of its group).  ``disk_truth=True`` (local DB
    surfaces: /api/instances, /api/state, Fleet Command) additionally drops
    discovered LDPlayer rows whose leidian<N> folder is gone from this PC.
    """
    linked_id_set = {str(v) for v in linked_ids} if linked_ids else set()
    linked_key_set = {str(v) for v in linked_keys} if linked_keys else set()
    kept: list = []
    key_owner: dict[tuple, int] = {}  # identity key -> index into kept
    for row in rows:
        if disk_truth and not is_disk_backed(row):
            continue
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
