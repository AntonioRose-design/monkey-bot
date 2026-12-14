"""Host-level direct-PC / sticky-proxy network guard.

Direct mode is restricted to a local Windows host and can be disabled explicitly.
When a sticky proxy URL is configured, probes are sent through that proxy only;
a failed probe remains a hard task kill-switch and never falls back to direct.
"""
from __future__ import annotations

import ipaddress
import json
import os
import urllib.request
from datetime import datetime, timezone

PROBE_URL = os.getenv("MONKEY_BOT_IP_CHECK_URL", "https://api.ipify.org?format=json")


def direct_pc_allowed() -> bool:
    configured = os.getenv("MONKEY_BOT_DIRECT_PC_ALLOWED")
    if configured is None:
        return os.name == "nt" and os.getenv("CI", "").strip().lower() not in {"1", "true", "yes"}
    return configured.strip().lower() in {"1", "true", "yes", "on"}


def _probe_outbound_ip(proxy_url: str | None = None) -> str | None:
    handlers = []
    if proxy_url:
        handlers.append(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(PROBE_URL, headers={"User-Agent": "MonkeyBot-NetworkGuard/1.0"})
    with opener.open(request, timeout=5) as response:
        raw = response.read(2048).decode("utf-8", errors="replace").strip()
    try:
        value = json.loads(raw).get("ip", "")
    except (ValueError, AttributeError):
        value = raw
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def refresh_direct_pc_states(db) -> dict:
    """Probe the active host path and refresh only scanner-managed local slots."""
    allowed = direct_pc_allowed()
    proxy_url = os.getenv("MONKEY_BOT_STICKY_PROXY_URL", "").strip() or None
    local_rows = db.execute(
        "SELECT id FROM android_instances WHERE discovery_key IS NOT NULL"
    ).fetchall()
    if not local_rows:
        return {
            "enabled": bool(allowed or proxy_url),
            "mode": "sticky_proxy" if proxy_url else ("direct_pc" if allowed else "guarded"),
            "connected": False, "outbound_ip": None,
            "sticky_proxy_configured": bool(proxy_url),
            "details": "No scanner-managed local emulator slots are registered for host network probing.",
        }

    # A fresh per-instance heartbeat is already a direct-path verification.
    # Preserve it for up to the same 90-second lease used by start-bot; probing
    # again here can turn a valid local report into a false failure when the
    # test runner or host temporarily cannot reach the public IP endpoint.
    # A configured sticky proxy is deliberately excluded: it must always be
    # probed through that proxy and remains a hard kill-switch.
    if allowed and not proxy_url:
        current = datetime.now(timezone.utc)
        fresh_reports = []
        for local_row in local_rows:
            report = db.execute(
                "SELECT connected,checked_at FROM network_guard_states WHERE instance_id=?",
                (local_row["id"],),
            ).fetchone()
            if not report or not report["connected"] or not report["checked_at"]:
                fresh_reports = []
                break
            try:
                checked_at = datetime.fromisoformat(report["checked_at"].replace("Z", "+00:00"))
                age = (current - checked_at).total_seconds()
            except (TypeError, ValueError):
                fresh_reports = []
                break
            if age < 0 or age > 90:
                fresh_reports = []
                break
            fresh_reports.append(checked_at)
        if len(fresh_reports) == len(local_rows):
            checked_at = min(fresh_reports).isoformat()
            return {
                "enabled": True, "mode": "direct_pc", "connected": True,
                "outbound_ip": None, "sticky_proxy_configured": False,
                "details": "Direct PC verified by fresh per-instance network reports.",
                "checked_at": checked_at,
            }
    if not allowed and not proxy_url:
        return {
            "enabled": False, "mode": "guarded", "connected": False,
            "outbound_ip": None, "sticky_proxy_configured": False,
            "details": "Direct PC mode is disabled; a fresh per-instance network report is required.",
        }

    mode = "sticky_proxy" if proxy_url else "direct_pc"
    outbound_ip = None
    error = None
    try:
        outbound_ip = _probe_outbound_ip(proxy_url)
        if not outbound_ip:
            error = "The configured host network path returned no valid public IP."
    except Exception:
        error = "The configured host network path could not be verified."
    connected = bool(outbound_ip)
    checked_at = datetime.now(timezone.utc).isoformat()
    details = (
        ("Sticky proxy verified · " if proxy_url else "Direct PC verified · ") + outbound_ip
        if connected else error
    )
    for row in local_rows:
        db.execute(
            """INSERT INTO network_guard_states(instance_id,connected,details,checked_at,updated_at)
               VALUES(?,?,?,?,?) ON CONFLICT(instance_id) DO UPDATE SET
               connected=excluded.connected,details=excluded.details,
               checked_at=excluded.checked_at,updated_at=excluded.updated_at""",
            (row["id"], int(connected), details, checked_at, checked_at),
        )
        if not connected:
            db.execute(
                """UPDATE automation_tasks SET status='blocked',
                   last_error='Host network guard failed; task lease revoked.',
                   claimed_by=NULL,claimed_at=NULL,lease_expires_at=NULL,updated_at=?
                   WHERE instance_id=? AND status IN ('claimed','running')""",
                (checked_at, row["id"]),
            )
    return {
        "enabled": True, "mode": mode, "connected": connected,
        "outbound_ip": outbound_ip, "sticky_proxy_configured": bool(proxy_url),
        "details": details, "checked_at": checked_at,
    }
