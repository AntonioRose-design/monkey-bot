"""Shared build identity for every Ant Legion Universe surface.

One schema, every platform (Beard standing rule, 2026-12-25): desktop
Windows, Linux, iPhone/Android PWA and web all report the same fields so
"which build is this screen running?" is never a guess and no platform
can silently lag the browser.

    {
      "universe": "monkeybot",          # monkeybot|multiplayer|accountmaster|ant-meta
      "app": "monkeybot",               # legacy alias kept for old readers
      "version": "0.6.0",
      "commit": "<full 40-char SHA or 'unknown'>",
      "commitShort": "32fe16eb",
      "buildId": "0.6.0+32fe16eb",      # version+commit, the compare key
      "platform": "windows-desktop",    # windows-desktop|linux-desktop|pwa|web|...
      "updateChannel": "auto",
      "builtAt": "<ISO-8601 UTC>",
      "stamp": "ALU-2026.12.25.2",      # release-train.json stamp or 'unknown'
      "releaseTrain": "2026.12.25.2"    # train id, or 'unknown' 
    }

AccountMaster emits the same shape from scripts/build-info.mjs and the
Ant META embed marker carries universe/commit/buildId. Readers must
compare buildId/commit character-for-character; 'unknown' is never
"current", it is unknown.
"""
from __future__ import annotations

import json
import os
import platform as _platform
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .version import APP_VERSION

UNKNOWN = "unknown"


def _git_head(root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(root), capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=2.0,
            check=False, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0)
                           if os.name == "nt" else 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    sha = result.stdout.strip().lower() if result.returncode == 0 else ""
    return sha if len(sha) == 40 and all(c in "0123456789abcdef" for c in sha) else ""


def resolve_commit(root: Path | None = None, env: dict | None = None) -> str:
    """Full commit SHA for this checkout, or 'unknown' — never invented."""
    # The checkout on disk is the truth for a desktop/engine build: a
    # stale CI/hosting env SHA (GITHUB_SHA, CF_PAGES_COMMIT_SHA) must
    # never relabel the running build. Env is only the fallback for a
    # packaged/hosted copy with no git checkout to read.
    if root is not None:
        sha = _git_head(Path(root))
        if sha:
            return sha
    environ = os.environ if env is None else env
    for name in ("MONKEY_BOT_DESKTOP_COMMIT_FULL", "CF_PAGES_COMMIT_SHA", "GITHUB_SHA"):
        value = str(environ.get(name, "")).strip().lower()
        if len(value) == 40 and all(c in "0123456789abcdef" for c in value):
            return value
    return UNKNOWN


def default_platform() -> str:
    if os.environ.get("MONKEY_BOT_DESKTOP", "").strip() == "1":
        return "windows-desktop" if os.name == "nt" else "linux-desktop"
    system = _platform.system().lower()
    return {"windows": "windows-desktop", "linux": "linux-desktop",
            "darwin": "macos-desktop"}.get(system, system or "web")


_STAMP_RE = re.compile(r"ALU-\d{4}\.\d{2}\.\d{2}\.\d+")
_SHA_RE = re.compile(r"[0-9a-f]{40}")


def resolve_release_train(root: Path | None, universe: str) -> dict:
    """Release-train id + stamp from release-train.json in the tree.

    The manifest is the parity stamp every universe surface reports
    (verification gate, Beard 2026-12-25): stamp must be exactly
    ``ALU-`` + releaseTrain and this universe must carry a full pinned
    SHA, or both report 'unknown' — never an invented stamp.
    """
    unknown = {"stamp": UNKNOWN, "releaseTrain": UNKNOWN}
    if root is None:
        return unknown
    try:
        manifest = json.loads(
            (Path(root) / "release-train.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return unknown
    if not isinstance(manifest, dict):
        return unknown
    stamp = str(manifest.get("stamp") or "")
    train = str(manifest.get("releaseTrain") or "")
    universes = manifest.get("universes")
    entry = universes.get(universe) if isinstance(universes, dict) else None
    commit = str(entry.get("commit") or "").strip().lower() \
        if isinstance(entry, dict) else ""
    if (_STAMP_RE.fullmatch(stamp) and stamp == f"ALU-{train}"
            and _SHA_RE.fullmatch(commit)):
        return {"stamp": stamp, "releaseTrain": train}
    return unknown


def build_id(version: str, commit: str) -> str:
    short = commit[:8] if commit and commit != UNKNOWN else UNKNOWN
    return f"{version}+{short}"


def resolve_build_info(
    root: Path | None = None,
    *,
    universe: str = "monkeybot",
    version: str = APP_VERSION,
    platform: str | None = None,
    env: dict | None = None,
    now: datetime | None = None,
) -> dict:
    environ = os.environ if env is None else env
    commit = resolve_commit(root, environ)
    release_train = resolve_release_train(root, universe)
    return {
        "universe": universe,
        "app": universe,
        "version": version,
        "commit": commit,
        "commitShort": commit[:8] if commit != UNKNOWN else UNKNOWN,
        "buildId": build_id(version, commit),
        "platform": platform or default_platform(),
        "updateChannel": str(environ.get("MONKEYBOT_UPDATE_MODE", "auto")).strip().lower() or "auto",
        "builtAt": (now or datetime.now(timezone.utc)).isoformat().replace("+00:00", "Z"),
        "stamp": release_train["stamp"],
        "releaseTrain": release_train["releaseTrain"],
    }


def builds_match(running: dict | None, expected_commit: str | None) -> bool | None:
    """True/False when both sides name a real commit, None when unknown.

    Unknown is not a match and not a mismatch: callers must say so
    instead of claiming parity (or lag) they cannot prove.
    """
    if not running or not expected_commit:
        return None
    commit = str(running.get("commit") or "").strip().lower()
    expected = str(expected_commit).strip().lower()
    if commit in ("", UNKNOWN) or expected in ("", UNKNOWN):
        return None
    # Short SHAs compare by prefix, full SHAs character-for-character.
    shorter, longer = sorted((commit, expected), key=len)
    return longer.startswith(shorter)
