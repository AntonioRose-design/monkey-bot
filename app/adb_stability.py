"""ADB serial stability: one canonical serial per emulator instance (Beard).

Live failure this closes (2026-12-25): Beard of Oz (leidian2) appeared as
both ``emulator-5558`` and ``127.0.0.1:5559``. Routines resolved/stored the
TCP alias, the ADB server restarted on a client/server version mismatch
(server 36 vs client 41), the TCP connect state vanished with the old
server, and every later command died with ``device '127.0.0.1:5559' not
found`` / ``device offline`` -- rotation character switches and Daily
Quest included.

Rules enforced here:

* One canonical serial per instance: the TCP form ``127.0.0.1:<port>``
  (the canonical form main already uses everywhere), reconnected with
  ``adb connect`` after an ADB server restart drops it. The
  ``emulator-<console>`` alias is accepted only when it is the sole
  attached form, and then it is the registered canonical until a
  re-resolve proves the TCP form.
* Resolve once, stick to it. A successful resolve registers the identity
  (adb binary, console, instance index, optional name, canonical serial,
  both aliases). Later commands addressed to either alias are rewritten to
  the canonical serial -- never flipped back and forth.
* Identity before input. A tap/swipe/keyevent addressed to an LDPlayer
  serial with no registered identity, or whose implied instance index does
  not match the registered/expected index (or exact registered name), is
  refused with a named failure code and zero input sent. A wrong emulator
  can never be driven by a stale alias.
* Named failure codes. ``adb_device_not_found``, ``adb_device_offline``,
  ``adb_server_version_mismatch``, ``adb_wrong_device_guard``,
  ``adb_identity_unproven`` and ``adb_unreachable`` travel in the error
  text as ``[<code>]`` so telemetry/routine failure labeling can key on
  them instead of free-form ADB prose.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass

ADB_DEVICE_NOT_FOUND = "adb_device_not_found"
ADB_DEVICE_OFFLINE = "adb_device_offline"
ADB_SERVER_VERSION_MISMATCH = "adb_server_version_mismatch"
ADB_WRONG_DEVICE_GUARD = "adb_wrong_device_guard"
ADB_IDENTITY_UNPROVEN = "adb_identity_unproven"
ADB_UNREACHABLE = "adb_unreachable"

# Errors where the command provably never reached the device, so a
# reconnect + retry of the same command (input included) is safe.
RETRYABLE_CODES = frozenset({
    ADB_DEVICE_NOT_FOUND,
    ADB_DEVICE_OFFLINE,
    ADB_SERVER_VERSION_MISMATCH,
})

# Bounded exponential backoff between reconnect attempts (seconds).
RECONNECT_BACKOFF_SECONDS = (0.25, 0.5, 1.0, 2.0)

_EMULATOR_RE = re.compile(r"emulator-(\d{1,5})", re.IGNORECASE)
_TCP_RE = re.compile(r"(?:127\.0\.0\.1|localhost):(\d{1,5})", re.IGNORECASE)

# LDPlayer slot k: console port 5554+2k (emulator-5554, emulator-5556, ...),
# ADB TCP port 5555+2k (127.0.0.1:5555, 127.0.0.1:5557, ...).
_LD_CONSOLE_BASE = 5554
_LD_TCP_BASE = 5555


class AdbStabilityError(RuntimeError):
    """ADB failure carrying a stable, named failure code."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"[{code}] {message}")


def classify_adb_error(text: object) -> str | None:
    """Map raw ADB output to a named failure code, or None if unclassified."""
    lowered = str(text or "").casefold()
    if not lowered.strip():
        return None
    if ("server version" in lowered and "doesn't match" in lowered) or (
        "server version" in lowered and "does not match" in lowered
    ) or "daemon not running" in lowered and "starting" in lowered and "version" in lowered:
        return ADB_SERVER_VERSION_MISMATCH
    if "device offline" in lowered or "device is offline" in lowered or lowered.strip() == "offline":
        return ADB_DEVICE_OFFLINE
    if "not found" in lowered and "device" in lowered:
        return ADB_DEVICE_NOT_FOUND
    if "no devices/emulators found" in lowered or "no device" in lowered:
        return ADB_DEVICE_NOT_FOUND
    if "unauthorized" in lowered:
        return ADB_UNREACHABLE
    return None


def ldplayer_aliases(index: int) -> tuple[str, str]:
    """(emulator-form, TCP-form) serials for an LDPlayer slot index."""
    slot = int(index)
    if slot < 0:
        raise ValueError("LDPlayer index must be zero or greater.")
    return (
        f"emulator-{_LD_CONSOLE_BASE + slot * 2}",
        f"127.0.0.1:{_LD_TCP_BASE + slot * 2}",
    )


def ldplayer_index_for_serial(serial: object) -> int | None:
    """Instance index implied by an LDPlayer-pattern serial, else None.

    Character-for-character: only the exact alias shapes for a slot count.
    ``emulator-5558`` and ``127.0.0.1:5559`` both imply index 2;
    ``127.0.0.1:5578`` is an even TCP port, implies no LDPlayer slot, and
    must never be treated as one.
    """
    text = str(serial or "").strip()
    emulator = _EMULATOR_RE.fullmatch(text)
    if emulator:
        console = int(emulator.group(1))
        offset = console - _LD_CONSOLE_BASE
        return offset // 2 if offset >= 0 and offset % 2 == 0 else None
    tcp = _TCP_RE.fullmatch(text)
    if tcp:
        port = int(tcp.group(1))
        offset = port - _LD_TCP_BASE
        return offset // 2 if offset >= 0 and offset % 2 == 0 else None
    return None


def is_ldplayer_serial(serial: object) -> bool:
    return ldplayer_index_for_serial(serial) is not None


def choose_canonical_ldplayer_serial(
    states: dict[str, str], index: int, known_serial: str | None = None,
) -> str | None:
    """Pick the single canonical serial from {serial: adb_state}.

    Both aliases attached -> the TCP form, always (main's canonical
    serial; it is reconnectable after a server restart). Only one
    attached -> that one. Neither attached as ``device`` -> None.
    """
    emulator_form, tcp_form = ldplayer_aliases(index)
    if states.get(tcp_form) == "device":
        return tcp_form
    if states.get(emulator_form) == "device":
        return emulator_form
    # A localhost spelling of the same TCP alias is the same transport.
    localhost_form = f"localhost:{_LD_TCP_BASE + int(index) * 2}"
    if states.get(localhost_form) == "device":
        return tcp_form
    return None


@dataclass(frozen=True)
class AdbIdentity:
    adb_path: str
    canonical_serial: str
    index: int | None = None
    console_path: str | None = None
    name: str | None = None

    @property
    def aliases(self) -> tuple[str, ...]:
        if self.index is None:
            return (self.canonical_serial,)
        emulator_form, tcp_form = ldplayer_aliases(self.index)
        localhost_form = tcp_form.replace("127.0.0.1", "localhost", 1)
        return (emulator_form, tcp_form, localhost_form)


_REGISTRY: dict[tuple[str, str], AdbIdentity] = {}
_REGISTRY_LOCK = threading.RLock()


def _registry_key(adb_path: object, serial: object) -> tuple[str, str]:
    # Path spelling must not split one identity: case/separator variants of
    # the same adb binary resolve and tap through the same registry entry.
    path = str(adb_path or "").strip().replace("\\", "/").casefold()
    return (path, str(serial or "").strip().casefold())


def register_identity(
    adb_path: str,
    canonical_serial: str,
    *,
    index: int | None = None,
    console_path: str | None = None,
    name: str | None = None,
) -> AdbIdentity:
    """Record the resolved canonical serial for an instance; stick to it."""
    canonical = str(canonical_serial).strip()
    # No index inference: a generic TCP serial on an LDPlayer-shaped port
    # (BlueStacks/MonkeyEmu) is not proof of an LDPlayer slot. LDPlayer
    # resolves pass their verified index explicitly.
    identity = AdbIdentity(
        adb_path=str(adb_path),
        canonical_serial=canonical,
        index=int(index) if index is not None else None,
        console_path=str(console_path) if console_path else None,
        name=str(name) if name else None,
    )
    with _REGISTRY_LOCK:
        for alias in identity.aliases:
            _REGISTRY[_registry_key(adb_path, alias)] = identity
    return identity


def lookup_identity(adb_path: object, serial: object) -> AdbIdentity | None:
    with _REGISTRY_LOCK:
        return _REGISTRY.get(_registry_key(adb_path, serial))


def canonical_serial_for(adb_path: object, serial: object) -> str:
    """Rewrite either alias of a registered instance to its canonical serial."""
    identity = lookup_identity(adb_path, serial)
    return identity.canonical_serial if identity else str(serial or "").strip()


def clear_registry() -> None:
    """Test/reset hook: forget every registered identity."""
    with _REGISTRY_LOCK:
        _REGISTRY.clear()


def verify_input_identity(
    adb_path: object,
    serial: object,
    *,
    expected_index: int | None = None,
    expected_name: str | None = None,
) -> str:
    """Verify identity before input; return the canonical serial to drive.

    Fail closed with a named code and zero input when:
    * the serial implies a different LDPlayer index than expected/registered
      (``adb_wrong_device_guard``), or
    * an LDPlayer-pattern serial has no registered identity and no expected
      index to prove it against (``adb_identity_unproven``), or
    * an expected exact name does not match the registered name.

    Non-LDPlayer serials (generic/MonkeyEmu TCP) require a registered
    identity only when an expected index/name is supplied; otherwise the
    caller-resolved serial stands, matching pre-existing generic paths.
    """
    text = str(serial or "").strip()
    if not text:
        raise AdbStabilityError(
            ADB_IDENTITY_UNPROVEN,
            "ADB input refused: no resolved serial; resolve the instance first.",
        )
    identity = lookup_identity(adb_path, text)
    implied_index = ldplayer_index_for_serial(text)

    # Manual-play protected slot (Frosty, leidian12): input is refused at
    # the transport layer even if an upstream bug selects it. A registered
    # or expected protected name always refuses; index 12 without a
    # registered non-protected exact name cannot prove it is not Frosty,
    # so it refuses too. Zero input either way.
    from .protected_slots import is_protected_name
    registered_name = identity.name if identity else None
    if (registered_name and is_protected_name(registered_name)) or (
            expected_name and is_protected_name(expected_name)):
        raise AdbStabilityError(
            ADB_WRONG_DEVICE_GUARD,
            f"ADB input refused: serial {text!r} is the manual-play "
            "protected slot [protected_manual_slot]; BOT stays OFF and "
            "no input was sent.",
        )
    if expected_index is not None:
        expected = int(expected_index)
        proven_index = (
            identity.index if identity is not None and identity.index is not None
            else implied_index
        )
        if proven_index is None:
            raise AdbStabilityError(
                ADB_IDENTITY_UNPROVEN,
                f"ADB input refused: serial {text!r} does not prove LDPlayer "
                f"index {expected}; no input was sent.",
            )
        if proven_index != expected:
            raise AdbStabilityError(
                ADB_WRONG_DEVICE_GUARD,
                f"ADB input refused: serial {text!r} is LDPlayer index "
                f"{proven_index}, not expected index {expected}; "
                "no input was sent to the wrong emulator.",
            )
    target_index = (
        identity.index if identity is not None and identity.index is not None
        else implied_index
    )
    if target_index == 12 and not registered_name:
        raise AdbStabilityError(
            ADB_IDENTITY_UNPROVEN,
            f"ADB input refused: serial {text!r} is LDPlayer index 12 "
            "with no registered exact name proving it is not the "
            "manual-play protected slot [protected_manual_slot]; "
            "no input was sent.",
        )

    if identity is not None and identity.index is not None and implied_index is not None:
        if implied_index != identity.index:
            raise AdbStabilityError(
                ADB_WRONG_DEVICE_GUARD,
                f"ADB input refused: serial {text!r} implies LDPlayer index "
                f"{implied_index} but the registered canonical "
                f"{identity.canonical_serial!r} is index {identity.index}; "
                "no input was sent.",
            )
    if expected_name is not None:
        registered_name = identity.name if identity else None
        if registered_name is None:
            raise AdbStabilityError(
                ADB_IDENTITY_UNPROVEN,
                f"ADB input refused: no registered name proves serial {text!r} "
                f"is {expected_name!r}; no input was sent.",
            )
        if registered_name != str(expected_name):
            raise AdbStabilityError(
                ADB_WRONG_DEVICE_GUARD,
                f"ADB input refused: serial {text!r} is registered to "
                f"{registered_name!r}, not {expected_name!r}; no input was sent.",
            )
    if identity is None and expected_index is None and implied_index is not None:
        raise AdbStabilityError(
            ADB_IDENTITY_UNPROVEN,
            f"ADB input refused: LDPlayer serial {text!r} (index "
            f"{implied_index}) has no registered resolved identity; "
            "resolve the instance before driving it. No input was sent.",
        )
    return identity.canonical_serial if identity else text
