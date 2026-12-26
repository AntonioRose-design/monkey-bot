"""Redacted diagnostics export and first-run health checks.

MonkeyBot also writes rotating structured log files
(app/log_files.py); the support story is still this bundle: a
bounded, secret-redacted JSON snapshot (recent execution events, failure
artifacts, per-routine telemetry, first-run health) that a user can copy
or download and hand to whoever is helping them.  Redaction is applied
here, at export time, to *every* string in the payload -- the previous
bundle only redacted bearer tokens at log-write time and shipped failure
tracebacks / last-log lines verbatim.

Health checks are probe-injected pure builders so tests can drive every
ok/warn/fail branch without a real emulator, OCR engine, or host.  The
default probes are read-only and fast: no emulator scan, no subprocess
beyond the existing OCR version probe, no config writes.
"""
from __future__ import annotations

import json
import platform
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

REDACTED = "[REDACTED]"

_SECRET_KEY = re.compile(
    r"(?i)(password|passwd|secret|token|authorization|api[_-]?key|"
    r"license[_-]?key|beta[_-]?key|session|cookie|credential|private[_-]?key)"
)
# Ordered text patterns: labelled assignments first so the label survives
# ("token=[REDACTED]"), then well-known credential shapes anywhere.
_TEXT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/-]+=*"), r"\1" + REDACTED),
    # Labelled assignments, including env-style names whose secret word is
    # a suffix (MONKEY_BOT_API_TOKEN=..., DISCORD_CLIENT_SECRET=...).
    (re.compile(
        r"(?i)\b([A-Za-z0-9_-]*?(?:authorization|api[_-]?key|access[_-]?token|"
        r"auth[_-]?token|session[_-]?secret|client[_-]?secret|password|"
        r"passwd|secret|token|license[_-]?key|beta[_-]?key|cookie))"
        r"(\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;\"']+)"
    ), r"\1\2" + REDACTED),
    # MonkeyBot license keys: MB1.<TIER>.<payload>
    (re.compile(r"\bMB1\.[A-Z_]+\.[A-Za-z0-9._~+/-]+=*"), REDACTED),
    # GitHub tokens (classic + fine-grained) and generic sk- API keys.
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), REDACTED),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), REDACTED),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), REDACTED),
    # JWTs (three base64url segments, header starts eyJ).
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
     REDACTED),
    # Home-directory usernames are personal data in a shared bundle.
    (re.compile(r"(?i)([A-Za-z]:\\Users\\)[^\\\s\"']+"), r"\1[user]"),
    (re.compile(r"(/home/)[^/\s\"']+"), r"\1[user]"),
    (re.compile(r"(/Users/)[^/\s\"']+"), r"\1[user]"),
)


def redact_text(value: Any, *, limit: int = 6000) -> str:
    """One string with every known credential shape scrubbed."""
    text = str(value or "").replace("\x00", "")
    for pattern, replacement in _TEXT_PATTERNS:
        text = pattern.sub(replacement, text)
    return text[:limit]


def redact_value(value: Any, *, _depth: int = 0) -> Any:
    """JSON-safe, bounded, recursively redacted copy of ``value``."""
    if _depth > 6:
        return "[truncated]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact_text(value, limit=2000)
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for key, item in list(value.items())[:80]:
            key_text = str(key)[:80]
            if _SECRET_KEY.search(key_text):
                clean[key_text] = REDACTED
            elif isinstance(item, (bytes, bytearray)):
                clean[key_text] = f"[binary {len(item)} bytes]"
            else:
                clean[key_text] = redact_value(item, _depth=_depth + 1)
        return clean
    if isinstance(value, (list, tuple, set)):
        return [redact_value(item, _depth=_depth + 1)
                for item in list(value)[:200]]
    return redact_text(value, limit=2000)


def collect_failure_artifacts(failure_dir: Path, *, limit: int = 10) -> list[dict]:
    """Newest failure sidecars, redacted, screenshot confined to the dir.

    Only the screenshot *name* and size ship -- never image bytes and
    never the local directory path.
    """
    failures: list[dict] = []
    if not failure_dir.is_dir():
        return failures
    sidecars = sorted(failure_dir.glob("*.json"),
                      key=lambda item: item.stat().st_mtime, reverse=True)
    for sidecar in sidecars[:max(0, limit)]:
        try:
            payload = json.loads(sidecar.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                continue
            screenshot = Path(str(payload.get("screenshot") or "")).name
            image_path = (failure_dir / screenshot) if screenshot else None
            if image_path is not None and (
                    failure_dir.resolve() not in image_path.resolve().parents
                    or not image_path.is_file()):
                image_path = None
            last_logs = payload.get("last_logs")
            failures.append({
                "file": sidecar.name,
                "routine": redact_text(payload.get("routine"), limit=160),
                "timestamp": redact_text(payload.get("timestamp"), limit=64),
                "error": redact_text(payload.get("error"), limit=1200),
                "traceback": redact_text(payload.get("traceback"), limit=6000),
                "last_logs": [redact_text(line, limit=500)
                              for line in (last_logs or [])][-15:]
                if isinstance(last_logs, list) else [],
                "screenshot": screenshot if image_path else None,
                "screenshot_bytes": image_path.stat().st_size if image_path else 0,
            })
        except (OSError, ValueError, TypeError):
            continue
    return failures


def build_diagnostics_bundle(
    *,
    version: str,
    instance_id: str | None,
    events: list[dict],
    failure_artifacts: list[dict],
    telemetry: Any = None,
    health: Any = None,
    log_files: Any = None,
    now: datetime | None = None,
) -> dict:
    """Assemble the export payload; every field passes redaction."""
    generated = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    bundle: dict[str, Any] = {
        "bundle": "MONKEYBOT_AI_DIAGNOSTIC",
        "generated_at": generated.isoformat(),
        "app_version": str(version),
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "python": sys.version.split()[0],
        },
        "instance_id": instance_id,
        "event_count": len(events),
        "events": redact_value(events),
        "failure_artifacts": redact_value(failure_artifacts),
        "redaction": (
            "Tokens, keys, passwords, license keys and home-directory "
            "usernames are scrubbed at export. Screenshot images are "
            "never included, only names and sizes."
        ),
    }
    if telemetry is not None:
        bundle["telemetry_routines"] = redact_value(telemetry)
    if health is not None:
        bundle["first_run_health"] = redact_value(health)
    if log_files is not None:
        # Status (names/sizes only) + newest structured records, both
        # re-redacted here even though log files redact before writing.
        bundle["log_files"] = redact_value(log_files)
    return bundle


# ---------------------------------------------------------------------------
# First-run health
# ---------------------------------------------------------------------------

def _check(check_id: str, label: str, status: str, detail: str,
           action: str = "") -> dict:
    return {"id": check_id, "label": label, "status": status,
            "detail": detail, "action": action}


def _default_db_probe() -> dict:
    from .database import connect, database_path
    path = database_path()
    with connect() as db:
        db.execute("SELECT 1").fetchone()
        tables = db.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
        ).fetchone()[0]
    return {"name": path.name, "tables": int(tables),
            "bytes": path.stat().st_size if path.is_file() else 0}


def _default_adb_probe() -> str | None:
    return shutil.which("adb.exe") or shutil.which("adb")


def _default_emulator_probe() -> dict:
    from .database import connect, rows_to_dicts
    from .fleet_canonical import canonical_fleet
    with connect() as db:
        rows = rows_to_dicts(db.execute("SELECT * FROM android_instances").fetchall())
        try:
            linked = {str(r[0]) for r in db.execute(
                "SELECT DISTINCT instance_id FROM instance_characters").fetchall()}
        except Exception:
            linked = set()
    instances = canonical_fleet(rows, linked_ids=linked, disk_truth=True)
    by_status: dict[str, int] = {}
    for inst in instances:
        key = str(inst.get("emulator_state") or inst.get("status") or "unknown")
        by_status[key] = by_status.get(key, 0) + 1
    return {"registered": len(instances), "by_status": by_status,
            "running": sum(1 for i in instances if str(i.get("emulator_state") or "").lower() in ("running","online","ready"))}


def _default_ocr_probe() -> str:
    from .auto_harvester import AutoHarvester
    return AutoHarvester.ocr_engine_status()


def _default_ram_probe() -> dict:
    from .resource_capacity import host_resources
    return host_resources()


def first_run_health(
    *,
    db_probe: Callable[[], dict] | None = None,
    adb_probe: Callable[[], str | None] | None = None,
    emulator_probe: Callable[[], dict] | None = None,
    ocr_probe: Callable[[], str] | None = None,
    ram_probe: Callable[[], dict] | None = None,
    now: datetime | None = None,
) -> dict:
    """ADB / emulator / OCR / database / RAM readiness in plain language.

    ``fail`` is reserved for the database (nothing works without it);
    everything else degrades to ``warn`` with the exact next step,
    because e.g. LDPlayer ships its own ADB that is not on PATH.
    """
    checks: list[dict] = []

    try:
        db = (db_probe or _default_db_probe)()
        checks.append(_check(
            "database", "Local database", "ok",
            f"{db.get('name', 'database')} reachable "
            f"({db.get('tables', 0)} tables)."))
    except Exception as exc:  # noqa: BLE001 - health must report, not raise
        checks.append(_check(
            "database", "Local database", "fail",
            f"Database check failed: {redact_text(exc, limit=200)}",
            "Restart MonkeyBot; if this persists, export diagnostics "
            "and share the bundle."))

    try:
        adb = (adb_probe or _default_adb_probe)()
    except Exception:  # noqa: BLE001
        adb = None
    if adb:
        checks.append(_check("adb", "ADB", "ok",
                             f"Found on PATH ({Path(adb).name})."))
    else:
        checks.append(_check(
            "adb", "ADB", "warn",
            "adb is not on PATH. Emulator-bundled ADB (LDPlayer etc.) "
            "can still work.",
            "Use Scan Host to verify your emulator's bundled ADB."))

    try:
        emu = (emulator_probe or _default_emulator_probe)()
        registered = int(emu.get("registered") or 0)
        by_status = emu.get("by_status") or {}
        running = int(emu.get("running") or sum(int(by_status.get(s) or 0) for s in ("running", "online", "ready")))
    except Exception as exc:  # noqa: BLE001
        registered, running = 0, 0
        checks.append(_check(
            "emulator", "Emulator", "warn",
            f"Could not read registered emulators: "
            f"{redact_text(exc, limit=200)}",
            "Use Scan Host, then check again."))
    else:
        if running:
            checks.append(_check(
                "emulator", "Emulator", "ok",
                f"{running} of {registered} registered emulator(s) running."))
        elif registered:
            checks.append(_check(
                "emulator", "Emulator", "warn",
                f"{registered} emulator(s) registered, none running yet.",
                "Launch a nest, then run Scan Characters."))
        else:
            checks.append(_check(
                "emulator", "Emulator", "warn",
                "No emulators registered yet.",
                "Launch LDPlayer (or your emulator), then use Scan Host."))

    try:
        ocr = str((ocr_probe or _default_ocr_probe)())
    except Exception:  # noqa: BLE001
        ocr = "unknown"
    if ocr == "ready":
        checks.append(_check("ocr", "OCR (screen reading)", "ok",
                             "Tesseract OCR is ready."))
    elif ocr == "pytesseract_not_installed":
        checks.append(_check(
            "ocr", "OCR (screen reading)", "warn",
            "The Python OCR wrapper is not installed.",
            "Re-run the MonkeyBot installer so desktop requirements "
            "are installed."))
    else:
        checks.append(_check(
            "ocr", "OCR (screen reading)", "warn",
            "Tesseract executable not found; routines that read labels "
            "will miss.",
            "Install Tesseract OCR, or set TESSERACT_CMD to its path."))

    try:
        ram = (ram_probe or _default_ram_probe)()
        available = ram.get("available_memory_mb")
        available = int(available) if available is not None else None
    except Exception:  # noqa: BLE001
        available = None
    # Same budget the rotation queue admits against: 2 GiB host reserve
    # + 1.5 GiB per guest (app/resource_capacity.py defaults).
    one_slot_mb = 2048 + 1536
    if available is None:
        checks.append(_check(
            "ram", "Memory headroom", "warn",
            "Available RAM could not be measured; queue admission may "
            "pause.",
            "Close heavy apps, then check again."))
    elif available >= one_slot_mb:
        checks.append(_check(
            "ram", "Memory headroom", "ok",
            f"{available} MB available — enough for at least one guest "
            f"plus the host reserve."))
    else:
        checks.append(_check(
            "ram", "Memory headroom", "warn",
            f"Only {available} MB available; the queue needs about "
            f"{one_slot_mb} MB free to admit one guest, so slots will "
            f"wait instead of starting.",
            "Close heavy apps or stop other emulators, then check again."))

    overall = ("fail" if any(c["status"] == "fail" for c in checks)
               else "warn" if any(c["status"] == "warn" for c in checks)
               else "ok")
    generated = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return {"generated_at": generated.isoformat(), "status": overall,
            "checks": checks}
