#!/usr/bin/env python3
"""Auto-generate What's New from merged PRs on main.

Source of truth for *what merged* is the git history of main: squash-merge
subjects carry the PR number as a trailing ``(#NNN)``. This script derives
entries from those subjects, categorizes them honestly (New / Fixed /
Improved), and merges them with hand-curated human copy instead of
overwriting it.

Honesty rules (Antonio, 2026-12-24):

* Merged is not live, and live is not live-proven. Every generated entry is
  ``status: merged-not-live-proven``. The generator NEVER upgrades an entry
  to live-proven; only a curated entry that already carries
  ``status: live-proven`` plus a ``proof`` note keeps that status.
* A curated ``Coming`` entry whose PR has merged is converted to its real
  category badge -- stale "Coming" for shipped work is the bug this kills.
  Curated entries link to their PR with a ``pr`` field.
* Curated title/body always win over generated copy for the same PR.
  Mark a hand-edited entry ``"curated": true`` to preserve it across runs;
  unmarked generated entries are regenerated from history each run.
* Visible copy carries no PR numbers or SHAs (docs/LOGOS-WHATSNEW.md);
  ``pr``/``sha``/``status`` are metadata, and the UI renders the status as
  a plain "Merged - not live-proven yet" note.

Outputs (all three kept in parity, test-pinned):

* ``app/static/whats-new.json`` -- per-universe entries (MonkeyBot,
  Monkey Emulator), newest first, capped per universe.
* ``app/static/logos-whatsnew.js`` -- only the ``WHATS_NEW`` data literal
  is rewritten; logos and rendering are untouched.
* ``data/release_notes.json`` -- curated ``cards`` preserved verbatim;
  generated entries land in ``auto_entries`` with an ``auto_generated``
  provenance block.

Usage:
    python scripts/generate_whats_new.py [--limit 60] [--check]
    python scripts/generate_whats_new.py --commits-json fixture.json

``--check`` exits 1 if regeneration would change any file (CI gate).
Output is deterministic (sorted keys, no timestamps), so re-running with
the same history is a no-op: generation is idempotent.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WHATS_NEW_JSON = ROOT / "app" / "static" / "whats-new.json"
LOGOS_JS = ROOT / "app" / "static" / "logos-whatsnew.js"
RELEASE_NOTES = ROOT / "data" / "release_notes.json"

UNIVERSES = ("monkeybot", "monkey-emulator")
MAX_PER_UNIVERSE = 14
MERGED_STATUS = "merged-not-live-proven"
LIVE_PROVEN_STATUS = "live-proven"

_PR_RE = re.compile(r"\(#(\d+)\)\s*$")
_SKIP_PREFIXES = (
    "merge branch", "merge pull request", "docs:", "docs(", "ci:", "ci(",
    "chore:", "chore(", "test:", "test(", "fix(test", "revert ",
)
_EMULATOR_WORDS = (
    "multiplayer", "emulator", "ldplayer", "android-x86", "qemu",
    "ghost runtime", "monkey emulator",
)
_FIXED_WORDS = (
    "fix", "repair", "resolve", "stuck", "crash", "stranded", "recovery",
    "no-op", "already-done",
)
_NEW_WORDS = (
    "add", "new ", "introduce", "launch", "installer", "one-button",
    "automatic", "auto-", "panel", "relay", "what's new", "logos",
    "mobile/pwa", "membership pricing",
)


def clean_title(subject: str) -> str:
    """User-facing title from a squash subject: no PR number, no snake_case."""
    title = _PR_RE.sub("", subject).strip()
    title = re.sub(r"\((?:rebase|rebased)[^)]*\)", "", title).strip()
    title = title.replace("_", " ")
    title = re.sub(r"\s+", " ", title).strip(" -:")
    return title[:1].upper() + title[1:] if title else title


def categorize(subject: str) -> str:
    """Honest badge from the subject's own verbs; default is Improved.

    "New" is only claimed when the subject says something was added;
    anything ambiguous is an improvement to what already existed.
    """
    low = subject.lower()
    head = low.split(":", 1)[0]
    if any(word in head for word in ("fail closed", "fail-closed", "harden", "speed", "restyle", "redesign", "shadow")):
        return "Improved"
    if low.startswith(("fix", "repair", "resolve")) or " fix" in head:
        return "Fixed"
    if any(word in low for word in _NEW_WORDS):
        return "New"
    if any(word in low for word in _FIXED_WORDS):
        return "Fixed"
    return "Improved"


def universe_for(subject: str) -> str:
    low = subject.lower()
    if any(word in low for word in _EMULATOR_WORDS):
        return "monkey-emulator"
    return "monkeybot"


def parse_commit(sha: str, date: str, subject: str) -> dict | None:
    """One merged commit -> one generated entry, or None if not user-facing."""
    subject = subject.strip()
    low = subject.lower()
    if not subject or low.startswith(_SKIP_PREFIXES):
        return None
    if "[skip whats-new]" in low or re.search(r"\bR36\b", subject):
        return None
    match = _PR_RE.search(subject)
    if not match:
        # Direct-to-main commits without a PR number are not announced:
        # no PR means no reviewed merge to point at.
        return None
    pr = int(match.group(1))
    return {
        "badge": categorize(subject),
        "body": (
            f"Merged {date}. Merged code is not live proof yet - it counts "
            "as live only after a real run on a real setup confirms it."
        ),
        "date": date,
        "pr": pr,
        "sha": sha[:7],
        "status": MERGED_STATUS,
        "title": clean_title(subject),
        "universe": universe_for(subject),
    }


def generated_entries(commits: list[dict]) -> list[dict]:
    """Dedupe by (PR, universe), newest first.

    A subject naming both universes (e.g. an identity restyle covering
    MonkeyBot and the Emulator) is announced in both, never mixed into
    the wrong one.
    """
    seen: dict[tuple[int, str], dict] = {}
    for commit in commits:
        entry = parse_commit(commit["sha"], commit["date"], commit["subject"])
        if entry is None:
            continue
        low = commit["subject"].lower()
        universes = [entry["universe"]]
        if "monkeybot" in low and "monkeybot" not in universes:
            universes.append("monkeybot")
        for universe in universes:
            key = (entry["pr"], universe)
            if key not in seen:
                seen[key] = {**entry, "universe": universe}
    return sorted(seen.values(), key=lambda e: (e["date"], e["pr"]), reverse=True)


def _is_curated(entry: dict) -> bool:
    return bool(entry.get("curated")) or entry.get("status") == LIVE_PROVEN_STATUS


def merge_universe(curated: list[dict], generated: list[dict], merged_prs: set[int]) -> list[dict]:
    """Merge curated human copy with generated entries for one universe.

    Curated copy wins for its PR; a curated Coming whose PR merged (in any
    universe) loses the Coming badge. Generated entries fill the rest.
    """
    by_pr = {e["pr"]: e for e in generated}
    out: list[dict] = []
    claimed: set[int] = set()
    for entry in curated:
        if not _is_curated(entry) and entry.get("pr") in by_pr:
            continue  # stale generated copy; regenerated below
        merged = dict(entry)
        pr = merged.get("pr")
        if pr in merged_prs:
            claimed.add(pr)
            if merged.get("badge") == "Coming":
                gen = by_pr.get(pr)
                merged["badge"] = gen["badge"] if gen else "Improved"
            if merged.get("status") != LIVE_PROVEN_STATUS:
                merged["status"] = MERGED_STATUS
            gen = by_pr.get(pr)
            if gen:
                merged["date"] = gen["date"]
                merged.setdefault("sha", gen["sha"])
        out.append(merged)
    for entry in generated:
        if entry["pr"] in claimed:
            continue
        out.append({k: v for k, v in entry.items() if k != "universe"})
    out.sort(key=lambda e: (e.get("date", ""), e.get("pr", 0)), reverse=True)
    # Curated entries are never dropped by the cap; generated fill to it.
    curated_total = sum(1 for e in out if _is_curated(e))
    generated_cap = max(0, MAX_PER_UNIVERSE - curated_total)
    kept, generated_kept = [], 0
    for entry in out:
        if _is_curated(entry):
            kept.append(entry)
        elif generated_kept < generated_cap:
            kept.append(entry)
            generated_kept += 1
    return kept


def build_whats_new(existing: dict, generated: list[dict]) -> dict:
    merged_prs = {e["pr"] for e in generated}
    return {
        universe: merge_universe(
            existing.get(universe, []),
            [e for e in generated if e["universe"] == universe],
            merged_prs,
        )
        for universe in UNIVERSES
    }


def build_release_notes(existing: dict, generated: list[dict]) -> dict:
    out = dict(existing)  # curated cards preserved verbatim
    out["auto_entries"] = generated
    out["auto_generated"] = {
        "source": "merged PR squash subjects on main (scripts/generate_whats_new.py)",
        "status_rule": (
            "merged-not-live-proven unless a curated entry carries "
            "live-proven status with proof; merged never auto-upgrades"
        ),
        "latest_pr": max((e["pr"] for e in generated), default=None),
    }
    return out


def render_js(existing_js: str, whats_new: dict) -> str:
    payload = json.dumps(whats_new, sort_keys=True, ensure_ascii=False)
    new_js, count = re.subn(
        r"var WHATS_NEW = \{.*?\};",
        lambda _m: f"var WHATS_NEW = {payload};",
        existing_js,
        count=1,
        flags=re.DOTALL,
    )
    if count != 1:
        raise SystemExit("logos-whatsnew.js: WHATS_NEW literal not found; refusing to guess")
    return new_js


def dump_json(data: dict) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def git_commits(limit: int) -> list[dict]:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "log", f"-{limit}", "--date=short",
         "--format=%H%x1f%ad%x1f%s", "main"],
        capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"git log failed: {result.stderr.strip()}")
    commits = []
    for line in result.stdout.splitlines():
        sha, date, subject = line.split("\x1f", 2)
        commits.append({"sha": sha, "date": date, "subject": subject})
    return commits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--limit", type=int, default=60, help="commits of main to scan")
    parser.add_argument("--commits-json", help="fixture file: [{sha, date, subject}] instead of git log")
    parser.add_argument("--check", action="store_true", help="exit 1 if files are stale, write nothing")
    args = parser.parse_args(argv)

    if args.commits_json:
        commits = json.loads(Path(args.commits_json).read_text(encoding="utf-8"))
    else:
        commits = git_commits(args.limit)
    generated = generated_entries(commits)

    whats_new = build_whats_new(
        json.loads(WHATS_NEW_JSON.read_text(encoding="utf-8")), generated)
    release_notes = build_release_notes(
        json.loads(RELEASE_NOTES.read_text(encoding="utf-8")), generated)
    outputs = {
        WHATS_NEW_JSON: dump_json(whats_new),
        RELEASE_NOTES: dump_json(release_notes),
        LOGOS_JS: render_js(LOGOS_JS.read_text(encoding="utf-8"), whats_new),
    }
    stale = [p for p, text in outputs.items() if p.read_text(encoding="utf-8") != text]
    if args.check:
        if stale:
            print("What's New is stale; run scripts/generate_whats_new.py:")
            for path in stale:
                print(f"  {path.relative_to(ROOT)}")
            return 1
        print("What's New is up to date with merged PRs on main.")
        return 0
    for path in stale:
        path.write_text(outputs[path], encoding="utf-8")
        print(f"updated {path.relative_to(ROOT)}")
    if not stale:
        print("What's New already up to date; nothing changed.")
    counts = {u: len(whats_new[u]) for u in UNIVERSES}
    print(f"entries: {counts}; generated from {len(generated)} merged PRs; "
          f"all generated entries are {MERGED_STATUS}, none claimed live.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
