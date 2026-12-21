"""Safe MonkeyBot update check: GitHub releases first, then origin/main.

Design rules (see docs/INSTALL.md):

- Checking never mutates the checkout except ``git fetch`` (objects/refs
  only). Applying an update is a separate, explicitly confirmed step.
- Applying is fast-forward only. A dirty tracked tree or a diverged
  history blocks the update; this module never stashes, resets, or
  force-checks-out user work.
- Offline is a normal state, not an error: the installed checkout keeps
  running and the status says so.
- No credentials are read or sent. The releases lookup is the public,
  unauthenticated GitHub API; the git remote is whatever ``origin``
  already points at, and its URL must name the expected repository
  before any fetch/pull is attempted.

CLI::

    python -m app.update_check            # check only, prints status
    python -m app.update_check --json     # machine-readable status
    python -m app.update_check --apply    # prompts, then fast-forwards
    python -m app.update_check --apply --yes

Exit codes: 0 = up to date (or update applied), 10 = update available,
2 = blocked/offline/not a checkout.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Literal, TypedDict

from .version import APP_VERSION, UPDATE_REPO

RELEASES_API_URL = f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{UPDATE_REPO}/releases"
REMOTE = "origin"
BRANCH = "main"

UpdateState = Literal[
    "up_to_date",
    "update_available",
    "blocked_dirty",
    "blocked_diverged",
    "offline",
    "not_a_checkout",
    "applied",
    "declined",
]

GitRunner = Callable[..., "subprocess.CompletedProcess[str]"]
Opener = Callable[..., Any]


@dataclass(frozen=True)
class UpdateStatus:
    state: UpdateState
    current_version: str = APP_VERSION
    latest_version: str | None = None
    current_commit: str = "unknown"
    remote_commit: str | None = None
    behind: int = 0
    ahead: int = 0
    dirty: bool = False
    source: Literal["release", "main", "none"] = "none"
    release_url: str | None = None
    message: str = ""

    @property
    def update_available(self) -> bool:
        return self.state in ("update_available", "blocked_dirty", "blocked_diverged") and (
            self.behind > 0 or self.source == "release"
        )

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["update_available"] = self.update_available
        return data


class _StatusFields(TypedDict):
    current_commit: str
    remote_commit: str | None
    behind: int
    ahead: int
    dirty: bool
    latest_version: str | None
    release_url: str | None


_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?(?:[-+].*)?$")


def parse_version(value: str | None) -> tuple[int, int, int] | None:
    """Parse ``v1.2.3`` / ``1.2`` style tags; ``None`` when unparseable."""
    if not value:
        return None
    match = _VERSION_RE.match(value.strip())
    if not match:
        return None
    major, minor, patch = match.groups()
    return (int(major), int(minor), int(patch or 0))


def is_newer(candidate: str | None, current: str = APP_VERSION) -> bool:
    parsed_candidate = parse_version(candidate)
    parsed_current = parse_version(current)
    if parsed_candidate is None or parsed_current is None:
        return False
    return parsed_candidate > parsed_current


def _default_git(root: Path, *args: str, timeout: float) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    )
    return subprocess.run(
        ["git", *args], cwd=str(root), env=env, capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=timeout,
        check=False, creationflags=creationflags,
    )


def _git(root: Path, runner: GitRunner | None, *args: str, timeout: float = 10.0):
    if runner is not None:
        return runner(root, *args, timeout=timeout)
    return _default_git(root, *args, timeout=timeout)


def _origin_matches_expected(url: str) -> bool:
    """Accept https/ssh forms of the expected repo; reject anything else."""
    normalized = url.strip().rstrip("/")
    if normalized.endswith(".git"):
        normalized = normalized[: -len(".git")]
    normalized = normalized.replace("git@github.com:", "github.com/")
    normalized = re.sub(r"^(?:https?|ssh|git)://(?:git@)?", "", normalized)
    return normalized.lower() == f"github.com/{UPDATE_REPO}".lower()


def fetch_latest_release(opener: Opener | None = None, timeout: float = 5.0) -> dict | None:
    """Return the latest GitHub release payload, or None (none/offline)."""
    request = urllib.request.Request(
        RELEASES_API_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"MonkeyBot/{APP_VERSION} update-check",
        },
    )
    open_url = opener or urllib.request.urlopen
    try:
        with open_url(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, ValueError):
        # 404 (no releases yet), rate limit, DNS, timeout: all mean
        # "no release signal"; the origin/main check still applies.
        return None
    return payload if isinstance(payload, dict) else None


def check_for_update(
    root: Path,
    *,
    fetch: bool = True,
    git_runner: GitRunner | None = None,
    opener: Opener | None = None,
    timeout: float = 12.0,
) -> UpdateStatus:
    """Check releases + origin/main without changing the working tree."""
    root = Path(root)
    if not (root / ".git").exists():
        # Installed (non-git) payloads update by reinstalling; still tell
        # the user whether a newer release exists.
        release = fetch_latest_release(opener) or {}
        latest: str | None = str(release.get("tag_name") or "")
        if latest and is_newer(latest):
            return UpdateStatus(
                state="update_available", latest_version=latest.lstrip("v"),
                source="release",
                release_url=str(release.get("html_url") or RELEASES_PAGE_URL),
                message=f"MonkeyBot {latest} is available; download the new installer to update.",
            )
        return UpdateStatus(
            state="not_a_checkout",
            message="This install is not a git checkout; update by running the latest installer.",
        )

    try:
        head = _git(root, git_runner, "rev-parse", "--short", "HEAD", timeout=2.0)
        if head.returncode != 0:
            return UpdateStatus(state="not_a_checkout", message="Could not read the current commit.")
        current_commit = head.stdout.strip()[:12] or "unknown"

        origin = _git(root, git_runner, "remote", "get-url", REMOTE, timeout=2.0)
        if origin.returncode != 0 or not _origin_matches_expected(origin.stdout):
            return UpdateStatus(
                state="not_a_checkout", current_commit=current_commit,
                message=f"Remote '{REMOTE}' does not point at {UPDATE_REPO}; refusing to update from it.",
            )

        status = _git(
            root, git_runner, "status", "--porcelain", "--untracked-files=no", timeout=5.0,
        )
        dirty = bool(status.stdout.strip()) if status.returncode == 0 else False

        if fetch:
            fetched = _git(root, git_runner, "fetch", REMOTE, BRANCH, timeout=timeout)
            if fetched.returncode != 0:
                return UpdateStatus(
                    state="offline", current_commit=current_commit, dirty=dirty,
                    message="Could not reach GitHub; running the installed checkout.",
                )

        remote_head = _git(root, git_runner, "rev-parse", "--short", f"{REMOTE}/{BRANCH}", timeout=2.0)
        remote_commit = remote_head.stdout.strip()[:12] if remote_head.returncode == 0 else None

        counts = _git(
            root, git_runner, "rev-list", "--left-right", "--count",
            f"HEAD...{REMOTE}/{BRANCH}", timeout=5.0,
        )
        ahead = behind = 0
        if counts.returncode == 0:
            parts = counts.stdout.split()
            if len(parts) == 2:
                ahead, behind = int(parts[0]), int(parts[1])
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return UpdateStatus(
            state="offline", message="Update check could not run git; running the installed checkout.",
        )

    release_payload = fetch_latest_release(opener) or {}
    latest = str(release_payload.get("tag_name") or "") or None
    release_newer = bool(latest and is_newer(latest))
    release_url = (
        str(release_payload.get("html_url") or RELEASES_PAGE_URL) if release_newer else None
    )

    base: _StatusFields = {
        "current_commit": current_commit, "remote_commit": remote_commit,
        "behind": behind, "ahead": ahead, "dirty": dirty,
        "latest_version": latest.lstrip("v") if latest else None,
        "release_url": release_url,
    }
    if behind == 0 and not release_newer:
        return UpdateStatus(
            state="up_to_date", source="none",
            message=f"MonkeyBot v{APP_VERSION} ({current_commit}) is up to date.", **base,
        )
    source: Literal["release", "main"] = "release" if release_newer else "main"
    if ahead > 0 and behind > 0:
        return UpdateStatus(
            state="blocked_diverged", source=source,
            message=(
                f"Local history has diverged from {REMOTE}/{BRANCH} "
                f"({ahead} ahead, {behind} behind); update manually, nothing was changed."
            ), **base,
        )
    if dirty:
        return UpdateStatus(
            state="blocked_dirty", source=source,
            message=(
                "An update is available but tracked files have local changes; "
                "commit or stash them, then update. Nothing was changed."
            ), **base,
        )
    if release_newer:
        message = f"MonkeyBot {latest} is available (installed v{APP_VERSION})."
    else:
        message = f"{behind} new commit(s) on {REMOTE}/{BRANCH} ({remote_commit})."
    return UpdateStatus(state="update_available", source=source, message=message, **base)


def apply_update(
    root: Path,
    *,
    confirmed: bool,
    git_runner: GitRunner | None = None,
    opener: Opener | None = None,
    timeout: float = 60.0,
) -> UpdateStatus:
    """Fast-forward to origin/main, but only after explicit confirmation.

    Re-checks immediately before pulling so a tree that became dirty (or
    diverged) after the prompt is still protected.
    """
    if not confirmed:
        return UpdateStatus(state="declined", message="Update not confirmed; nothing was changed.")
    status = check_for_update(root, git_runner=git_runner, opener=opener)
    if status.state != "update_available":
        return status
    try:
        pull = _git(root, git_runner, "pull", "--ff-only", REMOTE, BRANCH, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return UpdateStatus(
            state="offline", current_commit=status.current_commit,
            message="Update pull timed out; the installed checkout is unchanged.",
        )
    if pull.returncode != 0:
        detail = (pull.stderr or pull.stdout or "").strip()[:300]
        return UpdateStatus(
            state="blocked_dirty", current_commit=status.current_commit, dirty=status.dirty,
            behind=status.behind, source=status.source,
            message=f"Fast-forward failed; nothing was force-changed. {detail}",
        )
    head = _git(root, git_runner, "rev-parse", "--short", "HEAD", timeout=2.0)
    new_commit = head.stdout.strip()[:12] if head.returncode == 0 else status.remote_commit
    return UpdateStatus(
        state="applied", current_commit=new_commit or "unknown",
        remote_commit=status.remote_commit, source=status.source,
        latest_version=status.latest_version,
        message=f"Updated to {new_commit}. Restart MonkeyBot to run the new code.",
    )


def _prompt_to_apply(
    status: UpdateStatus, input_fn: Callable[[str], str] | None = None
) -> bool:
    print(status.message)
    if status.release_url:
        print(f"Release notes: {status.release_url}")
    try:
        answer = (input_fn or input)("Download and install this update now? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().lower() in ("y", "yes")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="monkeybot-update", description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--apply", action="store_true", help="prompt, then fast-forward if confirmed")
    parser.add_argument("--yes", action="store_true", help="with --apply, skip the prompt")
    parser.add_argument("--no-fetch", action="store_true", help="compare against the last fetched origin/main")
    parser.add_argument("--json", action="store_true", help="print the status as JSON")
    args = parser.parse_args(argv)

    status = check_for_update(args.root, fetch=not args.no_fetch)
    if args.apply and status.state == "update_available":
        confirmed = args.yes or _prompt_to_apply(status)
        status = apply_update(args.root, confirmed=confirmed)
    if args.json:
        print(json.dumps(status.to_dict(), indent=2))
    else:
        print(status.message)
    if status.state in ("up_to_date", "applied", "declined"):
        return 0
    if status.state == "update_available":
        return 10
    return 2


if __name__ == "__main__":
    sys.exit(main())
