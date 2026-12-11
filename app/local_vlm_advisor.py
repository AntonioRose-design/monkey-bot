"""Optional localhost-only Ollama vision advisor; never an action authority."""
from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request
from typing import Any

OLLAMA_URL = "http://127.0.0.1:11434"
ALLOWED_MODELS = ("llama3.2-vision", "qwen2.5-vl")
BLOCKED = re.compile(
    r"(?:\$|💎|diamond|gem|top.?up|recharge|purchase|buy|spend|paid|premium|bundle)",
    re.IGNORECASE,
)


def _local_json(url: str, payload: dict[str, Any] | None = None, timeout: float = 2.0):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"},
        method="GET" if body is None else "POST",
    )
    with urllib.request.urlopen(request, timeout=max(0.25, min(float(timeout), 5.0))) as response:
        return json.loads(response.read(2_000_000).decode("utf-8"))


def ollama_status(timeout: float = 1.0) -> dict[str, Any]:
    try:
        data = _local_json(f"{OLLAMA_URL}/api/tags", timeout=timeout)
        names = [str(item.get("name", "")).split(":")[0] for item in data.get("models", [])]
        model = next((name for name in ALLOWED_MODELS if name in names), None)
        return {"available": True, "model": model, "models": names}
    except (OSError, ValueError, urllib.error.URLError, TimeoutError):
        return {"available": False, "model": None, "models": []}


def advise_screen(image_bytes: bytes, timeout: float = 4.0) -> dict[str, Any]:
    """Ask a local VLM for descriptive hints; coordinates are untrusted suggestions."""
    if not isinstance(image_bytes, bytes) or not image_bytes or len(image_bytes) > 8 * 1024 * 1024:
        return {"available": False, "approved": False, "reason": "invalid_image"}
    status = ollama_status(timeout=min(timeout, 1.5))
    model = status.get("model")
    if not model:
        return {"available": False, "approved": False, "reason": "ollama_unavailable"}
    prompt = (
        "Describe this Ant Legion game screen as JSON only. Return keys node_name, "
        "visible_safe_labels, blocked_labels. You may mention a Close or Back control "
        "and approximate normalized center coordinates x,y from 0 to 1. Never recommend "
        "tapping a purchase, offer, pack, premium, top-up, dollar, gem, or diamond control. "
        "These are hints only and must not be treated as permission to tap."
    )
    try:
        response = _local_json(
            f"{OLLAMA_URL}/api/generate",
            {
                "model": model,
                "prompt": prompt,
                "images": [base64.b64encode(image_bytes).decode("ascii")],
                "stream": False,
                "format": "json",
                "options": {"temperature": 0},
            },
            timeout=timeout,
        )
        raw = response.get("response", "{}")
        parsed = json.loads(raw) if isinstance(raw, str) else {}
        safe_labels = []
        for item in parsed.get("visible_safe_labels", [])[:20]:
            if not isinstance(item, dict):
                continue
            label = str(item.get("label", "")).strip()
            try:
                x, y = float(item.get("x")), float(item.get("y"))
            except (TypeError, ValueError):
                continue
            if not label or BLOCKED.search(label) or not (0 <= x <= 1 and 0 <= y <= 1):
                continue
            safe_labels.append({"label": label, "x": x, "y": y, "unverified": True})
        node = str(parsed.get("node_name", "")).strip().lower()
        if node not in {
            "nest_hud", "daily_quest", "arena_hub", "arena_legion_war",
            "arena_specialized_duel", "alliance_hub", "alliance_shop",
            "katydid_quiz", "event_center", "hatchery", "world_map",
            "unknown_popup",
        }:
            node = "unknown"
        return {
            "available": True, "approved": False, "model": model,
            "node_name": node, "safe_label_hints": safe_labels,
            "blocked_labels": [str(item)[:100] for item in parsed.get("blocked_labels", [])[:20]],
            "reason": "advisory_only_ocr_validation_required",
        }
    except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError, TimeoutError):
        return {"available": False, "approved": False, "reason": "ollama_request_failed"}
