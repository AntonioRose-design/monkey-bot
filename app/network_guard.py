"""Fail-closed network guard with an explicit local-PC mode.

Direct-PC mode is enabled by default only on a Windows host and is disabled
whenever a sticky proxy is configured. It reports the local interface address
selected for outbound traffic; this is not a public exit-IP or proxy-integrity
test. Sticky proxy deployments require a fresh per-instance proxy_connected
report from their host agent.
"""
from __future__ import annotations

import os
import socket
from datetime import datetime, timezone
from typing import Any

STICKY_PROXY_KEYS = (
    "MONKEY_BOT_STICKY_PROXY_URL",
    "MONKEY_BOT_STICKY_PROXY",
)


def _enabled(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "off", "no", "disabled", ""}


def sticky_proxy_configured() -> bool:
    if _enabled(os.getenv("MONKEY_BOT_STICKY_PROXY_REQUIRED")):
        return True
    return any(os.getenv(key, "").strip() for key in STICKY_PROXY_KEYS)


def detect_outbound_interface_ip() -> str | None:
    """Return the local source IP selected by the OS route table (not public IP)."""
    probes = (("1.1.1.1", 53), ("8.8.8.8", 53))
    for destination in probes:
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.connect(destination)
            address = sock.getsockname()[0]
            if address and not address.startswith("0."):
                return address
        except OSError:
            continue
        finally:
            if sock is not None:
                sock.close()
    return None


def direct_pc_policy(outbound_ip: str | None = None) -> dict[str, Any]:
    allowed = os.name == "nt" and _enabled(os.getenv("MONKEY_BOT_DIRECT_PC_ALLOWED"), True)
    sticky = sticky_proxy_configured()
    # When a sticky proxy is configured, do not present the local direct route
    # as though it were the proxy exit address.
    interface_ip = (
        outbound_ip if outbound_ip is not None else detect_outbound_interface_ip()
    ) if allowed and not sticky else None
    active = bool(allowed and not sticky and interface_ip)
    if sticky:
        mode = "sticky_proxy"
    elif active:
        mode = "direct_pc"
    elif allowed:
        mode = "direct_pc_unavailable"
    else:
        mode = "agent_report"
    return {
        "direct_pc_allowed": allowed,
        "direct_pc_active": active,
        "sticky_proxy_configured": sticky,
        "host_outbound_interface_ip": interface_ip,
        "network_mode": mode,
    }


def _parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def evaluate_network_guard(
    instance: dict[str, Any],
    report: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    policy: dict[str, Any] | None = None,
    max_age_seconds: int = 90,
) -> dict[str, Any]:
    """Resolve a slot's effective network readiness without bypassing sticky proxies."""
    policy = policy or direct_pc_policy()
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    checked = _parse_timestamp((report or {}).get("checked_at"))
    age = (current - checked).total_seconds() if checked else None
    fresh = age is not None and 0 <= age <= max_age_seconds
    connected = (report or {}).get("connected")
    proxy_connected = (report or {}).get("proxy_connected")
    # SQLite returns INTEGER 0/1; normalize these to real booleans before
    # identity comparisons so a stored 1 is accepted as a positive report.
    if connected is not None:
        connected = bool(connected) if connected in (0, 1, False, True) else None
    if proxy_connected is not None:
        proxy_connected = bool(proxy_connected) if proxy_connected in (0, 1, False, True) else None

    if policy["sticky_proxy_configured"]:
        if fresh and connected is True and proxy_connected is True:
            state, mode, details = "healthy", "sticky_proxy", "Sticky proxy health freshly confirmed by the host agent."
        elif fresh and (connected is False or proxy_connected is False):
            state, mode, details = "paused", "sticky_proxy", "Sticky proxy or network connection dropped; task execution is paused."
        else:
            state, mode, details = "unknown", "sticky_proxy", "A fresh network and sticky-proxy health report is required."
    elif policy["direct_pc_active"]:
        local_ready = (
            str(instance.get("status") or "") == "online"
            and str(instance.get("emulator_state") or "") == "running"
        )
        if fresh and connected is False:
            state, mode, details = "paused", "direct_pc", "The instance agent reported a network disconnect; direct-PC mode is paused by the kill-switch."
        elif local_ready:
            state, mode = "healthy", "direct_pc"
            details = "NETWORK READY (DIRECT PC) · local host interface " + str(policy["host_outbound_interface_ip"])
        elif instance.get("emulator_state") in {"stopped", "starting"}:
            state, mode, details = "unknown", "direct_pc", "Emulator is not fully ready on the local PC."
        else:
            state, mode, details = "unknown", "direct_pc", "The local emulator slot is not reported online."
    elif fresh and connected is True:
        state, mode, details = "healthy", "agent_report", "Network health freshly confirmed by the instance agent."
    elif fresh and connected is False:
        state, mode, details = "paused", "agent_report", "The instance agent reported a network disconnect."
    else:
        state, mode, details = "unknown", "agent_report", "A fresh healthy network report is required."

    return {
        "guard_status": state,
        "network_mode": mode,
        "connected": connected if fresh else None,
        "proxy_connected": proxy_connected if fresh else None,
        "report_age_seconds": int(age) if age is not None and age >= 0 else None,
        "report_stale": not fresh,
        "task_execution_paused": state != "healthy",
        "details": (report or {}).get("details") if state == "healthy" and mode != "direct_pc" else details,
        "network_message": details,
    }


def network_kill_switch_triggered(payload: dict[str, Any]) -> bool:
    """True for a physical/link disconnect or a configured sticky-proxy drop."""
    return payload.get("connected") is False or (
        sticky_proxy_configured() and payload.get("proxy_connected") is not True
    )
