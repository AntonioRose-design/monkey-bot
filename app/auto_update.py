"""Auto-update orchestration shared by every MonkeyBot launcher.

Standing rule (Beard, 2026-12-25): every commit/update/add-on/review/
audit auto-updates all four universes on desktop, Linux, iPhone,
Android and web by default — no platform left behind the browser.

Modes (MONKEYBOT_UPDATE_MODE):
- ``auto`` (default): check on launch and periodically; a clean
  fast-forward is pulled automatically, then the app relaunches (or
  prompts one restart click when a session is already live).
- ``prompt``: check, ask first, then pull.
- ``check``: check and report only.
- ``off``: no check (offline/cached build keeps running).

Safety is unchanged from app/update_check.py: fast-forward only, a
dirty tracked tree or diverged history blocks the update, nothing is
ever stashed/reset/force-checked-out, offline is a normal state, and
the origin must name the expected repository. Auto never overrides
those guards — it only removes the "nobody pressed update" lag.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from .build_info import builds_match, resolve_build_info
from .update_check import UpdateStatus, apply_update, check_for_update

logger = logging.getLogger(__name__)

MODES = ("auto", "prompt", "check", "off")
DEFAULT_MODE = "auto"
PERIODIC_INTERVAL_SECONDS = 15 * 60

LABELS = {
    "up_to_date": "Up to Date",
    "update_available": "Update Available",
    "blocked_dirty": "Update Blocked • Local Changes",
    "blocked_diverged": "Update Blocked • Diverged",
    "offline": "Offline • Cached",
    "not_a_checkout": "Installed • Cached",
    "applied": "Update Installed",
    "declined": "Update Available",
}


def resolve_mode(env: dict | None = None) -> str:
    environ = os.environ if env is None else env
    mode = str(environ.get("MONKEYBOT_UPDATE_MODE", DEFAULT_MODE)).strip().lower()
    return mode if mode in MODES else DEFAULT_MODE


def run_auto_update(
    root: Path,
    *,
    mode: str | None = None,
    confirm: Callable[[UpdateStatus], bool] | None = None,
    platform: str = "desktop",
    timeout: float = 12.0,
) -> UpdateStatus:
    """One check (+ apply per mode). Never raises; offline keeps running."""
    mode = mode or resolve_mode()
    if mode == "off":
        info = resolve_build_info(root)
        return UpdateStatus(
            state="up_to_date", current_commit=info["commitShort"],
            message="Auto-update is off (MONKEYBOT_UPDATE_MODE=off); running the installed build.",
        )
    try:
        status = check_for_update(root, timeout=timeout)
    except Exception:  # check_for_update already guards; belt and braces
        logger.exception("%s auto-update check failed; running installed build.", platform)
        info = resolve_build_info(root)
        return UpdateStatus(state="offline", current_commit=info["commitShort"],
                            message="Update check failed; running the installed build.")
    logger.info("%s auto-update check (%s): %s", platform, mode, status.message)
    if status.state != "update_available" or mode == "check":
        return status
    if mode == "prompt" and not (confirm and confirm(status)):
        logger.info("%s update available; waiting for user confirmation.", platform)
        return status
    # auto: clean fast-forward only — apply_update re-checks dirty/diverged.
    result = apply_update(root, confirmed=True)
    logger.info("%s auto-update apply: %s", platform, result.message)
    return result


def publish_build_env(root: Path, status: UpdateStatus, platform: str) -> dict:
    """Stamp build identity into the environment every surface reads."""
    info = resolve_build_info(root, platform=platform)
    if info["commit"] != "unknown":
        os.environ["MONKEY_BOT_DESKTOP_COMMIT"] = info["commitShort"]
        os.environ["MONKEY_BOT_DESKTOP_COMMIT_FULL"] = info["commit"]
    os.environ["MONKEY_BOT_DESKTOP_UPDATE_STATUS"] = LABELS.get(status.state, "Update Skipped • Cached")
    os.environ["MONKEY_BOT_BUILD_ID"] = info["buildId"]
    return info


def fetch_running_build(base_url: str, timeout: float = 1.5) -> dict | None:
    """Build-info of the engine already owning the port, or None."""
    try:
        request = urllib.request.Request(
            f"{base_url.rstrip('/')}/api/build-info",
            headers={"Accept": "application/json", "Cache-Control": "no-cache"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return payload if isinstance(payload, dict) else None
    except (OSError, urllib.error.URLError, ValueError):
        return None


def engine_parity(base_url: str, root: Path) -> tuple[bool | None, dict | None, dict]:
    """(matches, running_build, checkout_build) for the port-8000 engine.

    matches=None means one side could not name its commit — parity is
    unproven, never assumed. This is the check that stops a pre-pull
    engine from silently serving old code to every shell.
    """
    checkout = resolve_build_info(root)
    running = fetch_running_build(base_url)
    return builds_match(running, checkout["commit"]), running, checkout


def start_periodic_auto_update(
    root: Path,
    *,
    platform: str,
    on_applied: Callable[[UpdateStatus], None] | None = None,
    interval: float = PERIODIC_INTERVAL_SECONDS,
) -> threading.Thread | None:
    """Re-check while the app stays open (long sessions must not lag)."""
    if resolve_mode() == "off":
        return None

    def loop() -> None:
        while True:
            time.sleep(max(60.0, interval))
            try:
                status = run_auto_update(root, platform=platform)
                if status.state == "applied":
                    publish_build_env(root, status, platform)
                    if on_applied:
                        on_applied(status)
            except Exception:
                logger.exception("%s periodic auto-update failed.", platform)

    thread = threading.Thread(
        target=loop, name=f"monkeybot-{platform}-periodic-auto-update", daemon=True)
    thread.start()
    return thread
