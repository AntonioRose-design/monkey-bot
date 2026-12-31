"""Desktop scan-all delivery (Beard 2026-12-25).

Root cause of the broken scan: the desktop webview has no Supabase admin
session and silently ignores blob-anchor downloads, so the old client-side
delivery claimed "bundle downloaded" while nothing was saved and nothing
reached Discord.

Clean replacement: the browser posts the bundle to this local route. The
backend (1) saves the bundle into Downloads and verifies the file landed,
then (2) forwards it to the Multiverse scan endpoint, proving this PC
with the already-enrolled Remote Fleet host credential. The Multiverse host
verifies that credential against the relay worker server-side before it
posts to Discord, so no webhook or admin session ever reaches the desktop
page. Every outcome is reported honestly: saved, delivered, or the exact
failure. Beard only; secrets are never returned or logged.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request as URLRequest, urlopen

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(tags=["scan-delivery"])

MULTIVERSE_SCAN_URL = "https://ant-legion-multiverse.pages.dev/api/scan-report"
_MAX_BUNDLE_BYTES = 12_000_000
_HOST_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _remote_config() -> dict[str, Any]:
    path = Path(os.getenv(
        "MONKEY_BOT_REMOTE_CONFIG_PATH",
        str(Path.home() / ".monkeybot" / "remote_relay.json"),
    ))
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _scan_dir() -> Path:
    override = os.getenv("MONKEY_BOT_SCAN_DIR", "").strip()
    return Path(override) if override else Path.home() / "Downloads"


def save_bundle(bundle: dict[str, Any]) -> Path:
    """Write the bundle to Downloads and verify it actually landed."""
    directory = _scan_dir()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = directory / f"scan-monkeybot-multiplayer-{stamp}.json"
    # write_bytes, not write_text: Windows text mode translates LF to CRLF,
    # which made the landed size differ and falsely failed verification
    # live on Beard's PC (2026-12-25) even though the bundle had saved.
    payload = json.dumps(bundle, indent=2).encode("utf-8")
    path.write_bytes(payload)
    if not path.is_file() or path.stat().st_size != len(payload):
        raise OSError(f"scan bundle did not land at {path}")
    return path


def forward_bundle(bundle: dict[str, Any]) -> dict[str, Any]:
    """Forward to the Multiverse host with the enrolled relay host credential."""
    config = _remote_config()
    host_id = str(os.getenv("MONKEY_BOT_REMOTE_HOST_ID") or config.get("host_id") or "").strip()
    host_token = str(os.getenv("MONKEY_BOT_REMOTE_HOST_TOKEN") or config.get("host_token") or "").strip()
    if not _HOST_ID.match(host_id) or len(host_token) < 32:
        return {"delivered": [], "error": "relay host credential not enrolled on this PC"}
    request = URLRequest(
        MULTIVERSE_SCAN_URL,
        data=json.dumps(bundle).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Relay-Host-Id": host_id,
            "X-Relay-Host-Token": host_token,
            "User-Agent": "monkeybot-desktop-scan",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = ""
        try:
            detail = str(json.loads(exc.read().decode("utf-8")).get("error") or "")
        except Exception:
            pass
        return {"delivered": [], "error": f"Multiverse scan endpoint HTTP {exc.code} {detail}".strip()}
    except (URLError, TimeoutError, ValueError) as exc:
        return {"delivered": [], "error": f"Multiverse scan endpoint unreachable: {exc}"}
    if not result.get("ok") or not result.get("delivered"):
        return {"delivered": [], "error": f"Ant Legion Multiverse did not deliver: {result.get('error', 'unknown')}"}
    return result


@router.post("/api/scan-report")
async def desktop_scan_report(request: Request):
    raw = await request.body()
    if len(raw) > _MAX_BUNDLE_BYTES:
        return JSONResponse(status_code=413, content={"detail": "scan bundle too large"})
    try:
        bundle = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"detail": "scan bundle is not valid JSON"})
    if not isinstance(bundle, dict) or bundle.get("kind") != "ant-legion-all-pages-scan" \
            or not isinstance(bundle.get("pages"), list) or not bundle["pages"]:
        return JSONResponse(status_code=400, content={"detail": "not an all-pages scan bundle"})
    try:
        saved = save_bundle(bundle)
    except OSError as exc:
        return JSONResponse(status_code=500, content={"detail": f"could not save scan bundle: {exc}"})
    result = forward_bundle(bundle)
    return {
        "ok": bool(result.get("delivered")),
        "savedFile": saved.name,
        "savedPath": str(saved),
        "delivered": result.get("delivered", []),
        "scores": result.get("scores"),
        "verified": result.get("verified"),
        "bugCount": result.get("bugCount"),
        "screenshotsAttached": result.get("screenshotsAttached", 0),
        "error": result.get("error"),
    }
