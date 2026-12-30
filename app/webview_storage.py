"""Persistent webview storage for the native desktop shells.

pywebview defaults to ``private_mode=True``: cookies and localStorage are
discarded when the window closes. That silently broke AccountMaster
"Remember me" in the Ant Legion Multiverse desktop app — the Supabase session
token lives in localStorage, so every launch started signed out no matter
what the checkbox said. Every native shell must therefore start pywebview
with ``private_mode=False`` and an explicit, stable ``storage_path`` (and
the Qt shells with a persistent profile), so a remembered session survives
closing the app. The password itself is never stored; only the Supabase
refresh-token session the web app already persists, and only when the user
leaves "Remember me" checked (unchecked stays sessionStorage-scoped in the
web app and still dies with the window).
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Mapping

_APP_DIR = "AntLegionUniverse"


def webview_storage_path(
    app_name: str,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Stable per-shell profile directory, created on first use.

    Each shell gets its own subdirectory: WebView2/Qt profiles take a file
    lock, so Universe, MonkeyBot and MultiPlayer must never share one
    profile while more than one window is open.
    """
    env = os.environ if environ is None else environ
    slug = re.sub(r"[^a-z0-9_-]+", "-", str(app_name).strip().lower()).strip("-") or "app"
    local_app_data = env.get("LOCALAPPDATA")
    if local_app_data:
        base = Path(local_app_data) / _APP_DIR
    else:
        xdg = env.get("XDG_DATA_HOME")
        base = (Path(xdg) if xdg else (home or Path.home()) / ".local" / "share") / _APP_DIR
    path = base / "webview" / slug
    path.mkdir(parents=True, exist_ok=True)
    return path


def start_webview(webview: Any, app_name: str, **kwargs: Any) -> Any:
    """Start pywebview with persistent storage (Remember me survives)."""
    kwargs["private_mode"] = False
    kwargs["storage_path"] = str(webview_storage_path(app_name))
    # Diagnosable in the shell log: if Remember me ever breaks again, the
    # log proves which profile/private-mode the running shell actually used
    # (stale shortcut vs. real persistence bug).
    logging.getLogger(__name__).info(
        "webview start app=%s private_mode=False storage_path=%s",
        app_name, kwargs["storage_path"])
    return webview.start(**kwargs)


def configure_qt_profile(profile: Any, app_name: str) -> Path:
    """Point a QWebEngineProfile at the same persistent per-shell storage."""
    path = webview_storage_path(app_name)
    profile.setPersistentStoragePath(str(path))
    profile.setCachePath(str(path / "cache"))
    policy = getattr(type(profile), "PersistentCookiesPolicy", None)
    force = getattr(policy, "ForcePersistentCookies", None) if policy else None
    if force is not None:
        profile.setPersistentCookiesPolicy(force)
    return path


def persistent_qt_view(view_class: Any, page_class: Any, profile_class: Any,
                       app_name: str, parent: Any = None) -> Any:
    """Build a QWebEngineView on a named persistent (not off-record) profile."""
    profile = profile_class(app_name, parent)
    configure_qt_profile(profile, app_name)
    page = page_class(profile, parent)
    view = view_class(parent)
    view.setPage(page)
    # Keep references alive for the window's lifetime.
    view._alu_profile = profile
    view._alu_page = page
    return view
