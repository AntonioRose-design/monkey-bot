"""Host egress verification for direct-PC and configured sticky-proxy modes."""
from __future__ import annotations
import ipaddress
import json
import os
import time
from datetime import datetime, timezone
from urllib.request import ProxyHandler, Request, build_opener, urlopen

_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_TTL_SECONDS = 30

def _truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}

def host_network_mode() -> str:
    if os.getenv("MONKEY_BOT_STICKY_PROXY_URL", "").strip():
        return "sticky_proxy"
    configured = os.getenv("MONKEY_BOT_DIRECT_PC_ALLOWED")
    direct_allowed = _truthy(configured) if configured is not None else os.name == "nt"
    return "direct_pc" if direct_allowed else "manual"

def _proxy_opener(proxy_url: str):
    if not proxy_url.startswith(("http://", "https://")):
        raise ValueError("MONKEY_BOT_STICKY_PROXY_URL must be an HTTP(S) proxy URL.")
    return build_opener(ProxyHandler({"http": proxy_url, "https": proxy_url}))

def probe_host_exit_ip(mode: str | None = None) -> dict:
    selected = mode or host_network_mode()
    if selected == "manual":
        return {"status":"unverified","exit_ip":None,"checked_at":None,
                "details":"Host direct mode is disabled; waiting for a per-slot network report."}
    endpoint = os.getenv("MONKEY_BOT_HOST_IP_CHECK_URL", "https://api.ipify.org?format=json").strip()
    proxy_key = os.getenv("MONKEY_BOT_STICKY_PROXY_URL", "").strip() if selected == "sticky_proxy" else ""
    cache_key = selected + "|" + endpoint + "|" + proxy_key
    cached = _CACHE.get(cache_key)
    if cached and time.monotonic() - cached[0] < _CACHE_TTL_SECONDS:
        return dict(cached[1])
    checked_at = datetime.now(timezone.utc).isoformat()
    if not endpoint.startswith(("https://", "http://")):
        return {"status":"paused","exit_ip":None,"checked_at":checked_at,
                "details":"The configured host IP-check endpoint is not an HTTP(S) URL."}
    try:
        request = Request(endpoint, headers={"Accept":"application/json,text/plain","User-Agent":"MonkeyBot-NetworkGuard/1.0"})
        if selected == "sticky_proxy":
            proxy_url = os.getenv("MONKEY_BOT_STICKY_PROXY_URL", "").strip()
            response = _proxy_opener(proxy_url).open(request, timeout=6)
        else:
            response = urlopen(request, timeout=6)
        with response:
            raw = response.read(4096).decode("utf-8", errors="replace").strip()
        try:
            parsed = json.loads(raw)
            candidate = parsed.get("ip") if isinstance(parsed, dict) else None
        except (ValueError, TypeError):
            candidate = raw
        exit_ip = str(ipaddress.ip_address(str(candidate).strip()))
        label = "Sticky proxy" if selected == "sticky_proxy" else "Direct PC"
        result = {"status":"healthy","exit_ip":exit_ip,"checked_at":checked_at,
                  "details":f"{label} host egress verified · {exit_ip}"}
        _CACHE[cache_key] = (time.monotonic(), result)
        return dict(result)
    except Exception as exc:
        label = "Sticky proxy" if selected == "sticky_proxy" else "Direct PC"
        result = {"status":"paused","exit_ip":None,"checked_at":checked_at,
                  "details":f"{label} host egress probe failed · task kill-switch active ({type(exc).__name__})."}
        _CACHE[cache_key] = (time.monotonic(), result)
        return dict(result)
