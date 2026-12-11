"""Host-level network guard for local emulator fleets.

Direct PC mode is enabled by default on Windows hosts only. A configured sticky
proxy always takes precedence: failure never falls back to the host's public IP.
The public IP probe is cached briefly to avoid external requests on every API call.
"""
from __future__ import annotations

import ipaddress
import os
import threading
import time
from typing import Any
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from .database import connect

_PROBE_URL = "https://api.ipify.org"
_PROBE_TIMEOUT_SECONDS = 4
_CACHE_SECONDS = 12
_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"expires": 0.0, "value": None}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def direct_pc_allowed() -> bool:
    """Direct mode defaults on for local Windows hosts, off elsewhere."""
    return _env_bool("MONKEY_BOT_DIRECT_PC_ALLOWED", os.name == "nt")


def sticky_proxy_url() -> str:
    return os.getenv("MONKEY_BOT_STICKY_PROXY_URL", "").strip()


def _probe_public_ip(proxy_url: str | None = None) -> str | None:
    # An empty ProxyHandler explicitly bypasses ambient proxy environment
    # variables for Direct PC mode. Sticky proxy mode uses only its configured URL.
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else {}
    request = Request(_PROBE_URL, headers={"User-Agent": "MonkeyBot-NetworkGuard/1.0"})
    try:
        opener = build_opener(ProxyHandler(proxies))
        with opener.open(request, timeout=_PROBE_TIMEOUT_SECONDS) as response:
            raw = response.read(80).decode("ascii", errors="ignore").strip()
        return str(ipaddress.ip_address(raw))
    except (OSError, URLError, ValueError, TimeoutError):
        return None


def inspect_host_network(force: bool = False) -> dict[str, Any]:
    proxy = sticky_proxy_url()
    direct_allowed = direct_pc_allowed()
    expected_ip = os.getenv("MONKEY_BOT_STICKY_PROXY_EXPECTED_IP", "").strip() or None
    cache_key = "|".join((proxy, str(direct_allowed), expected_ip or ""))
    now_mono = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE.get("value")
        if not force and cached and _CACHE.get("key") == cache_key and _CACHE.get("expires", 0) > now_mono:
            return dict(cached)
        if proxy:
            outbound_ip = _probe_public_ip(proxy)
            expected_match = outbound_ip == expected_ip if expected_ip else None
            connected = bool(outbound_ip) and (expected_match is not False)
            mode = "sticky_proxy"
            if not outbound_ip:
                details = "Configured sticky proxy is unreachable; tasks are paused."
            elif expected_match is False:
                details = "Sticky proxy exit IP changed from the configured expected IP; tasks are paused."
            else:
                details = "Sticky proxy verified; no direct-PC fallback is permitted."
        elif direct_allowed:
            outbound_ip = _probe_public_ip(None)
            expected_match = None
            connected = bool(outbound_ip)
            mode = "direct_pc"
            details = (
                "Direct PC mode verified against the host outbound IP."
                if connected else
                "Host outbound IP could not be verified; tasks remain paused."
            )
        else:
            outbound_ip = None
            expected_match = None
            connected = None
            mode = "disabled"
            details = "Direct PC mode is disabled and no sticky proxy is configured."
        result = {
            "mode": mode,
            "connected": connected,
            "outbound_ip": outbound_ip,
            "direct_pc_allowed": direct_allowed,
            "direct_pc_active": mode == "direct_pc" and bool(connected),
            "sticky_proxy_configured": bool(proxy),
            "sticky_proxy_healthy": connected if proxy else None,
            "expected_ip_configured": bool(expected_ip),
            "expected_ip_match": expected_match,
            "details": details,
            "checked_at": None,
        }
        _CACHE.update({"key": cache_key, "expires": now_mono + _CACHE_SECONDS, "value": dict(result)})
        return result


def persist_host_network_state(force: bool = False) -> dict[str, Any]:
    """Refresh scanner/local slots from the host network check and apply the kill switch."""
    state = inspect_host_network(force=force)
    if state["mode"] == "disabled":
        return state
    from datetime import datetime, timezone

    checked_at = datetime.now(timezone.utc).isoformat()
    state["checked_at"] = checked_at
    with connect() as db:
        rows = db.execute(
            "SELECT id,name FROM android_instances WHERE host_id IS NULL"
        ).fetchall()
        for row in rows:
            db.execute(
                """INSERT INTO network_guard_states
                    (instance_id,connected,details,checked_at,updated_at,mode,outbound_ip)
                   VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(instance_id) DO UPDATE SET
                    connected=excluded.connected,details=excluded.details,
                    checked_at=excluded.checked_at,updated_at=excluded.updated_at,
                    mode=excluded.mode,outbound_ip=excluded.outbound_ip""",
                (
                    row["id"],
                    int(bool(state["connected"])),
                    state["details"],
                    checked_at,
                    checked_at,
                    state["mode"],
                    state["outbound_ip"],
                ),
            )
        if state["connected"] is False:
            db.execute(
                """UPDATE automation_tasks
                   SET status='blocked',
                       last_error='Host network guard disconnected; task lease revoked.',
                       claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,updated_at=?
                   WHERE instance_id IN (
                       SELECT id FROM android_instances WHERE host_id IS NULL
                   ) AND status IN ('claimed','running')""",
                (checked_at,),
            )
    return state
