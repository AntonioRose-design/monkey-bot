"""Optional Discord webhook delivery for a small allowlist of critical events."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from urllib.request import Request, urlopen
from urllib.parse import urlparse

EVENTS = {
    "shield_auto_bubble_failed": ("Shield (Auto-Bubble) Failed", 0xF59E0B),
    "emulator_slot_crash": ("Emulator Slot Crash", 0xDC2626),
    "network_guard_paused": ("Network Guard Paused Slot", 0xDC2626),
    "test_alert": ("Monkey Bot Test Alert", 0xFACC15),
}


def send_discord_alert(event_type: str, *, host_name: str | None = None,
                       instance_name: str | None = None, details: str = "") -> dict:
    event = EVENTS.get(event_type)
    if not event:
        return {"sent": False, "reason": "unsupported_event"}
    webhook = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook:
        return {"sent": False, "reason": "not_configured"}
    parsed = urlparse(webhook)
    if parsed.scheme != "https" or parsed.hostname not in {"discord.com", "discordapp.com"} or not parsed.path.startswith("/api/webhooks/"):
        return {"sent": False, "reason": "invalid_configuration"}
    title, color = event
    fields = []
    if host_name:
        fields.append({"name": "Host", "value": str(host_name)[:100], "inline": True})
    if instance_name:
        fields.append({"name": "Emulator slot", "value": str(instance_name)[:100], "inline": True})
    if details:
        fields.append({"name": "Details", "value": str(details)[:900], "inline": False})
    payload = {
        "embeds": [{
            "title": title,
            "description": "Critical Monkey Bot operations signal.",
            "color": color,
            "fields": fields,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "footer": {"text": "Swarm Command · Monkey Bot"},
        }]
    }
    try:
        request = Request(
            webhook,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "MonkeyBot/0.6"},
            method="POST",
        )
        with urlopen(request, timeout=8) as response:
            status = getattr(response, "status", 204)
            return {"sent": 200 <= status < 300, "status_code": status}
    except Exception as exc:
        return {"sent": False, "reason": "delivery_failed", "message": str(exc)[:180]}
