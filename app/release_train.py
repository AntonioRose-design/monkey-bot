"""Release train mirror for MonkeyBot / MultiPlayer (Beard, 2026-12-25).

One train, one stamp, every platform at the same time. The canonical
manifest is AccountMaster ``public/release-train.json``; this module
mirrors it as constants so the desktop/Linux engine (which may be
offline) stamps the identical value as browser and mobile PWA.

Cutting a new train = bump ``RELEASE_TRAIN``/``STAMP`` and the frozen
commits below in the same sequence that updates the AccountMaster
manifest and the Ant-META markers. Never bump one surface alone: a
stamp that differs between surfaces is a failed train, and
'unknown'/missing is BLOCKED, never "current".
"""
from __future__ import annotations

RELEASE_TRAIN = "2026.12.25.1"
STAMP = "ALU-2026.12.25.1"

# Frozen manifest commits for this train (full 40-char SHAs).
# MultiPlayer shares the monkey-bot repo/engine: same commit, own chip.
MANIFEST_COMMITS = {
    "monkeybot": "e106ef9ec732d2808be03f33f4ba323799c4767d",
    "multiplayer": "e106ef9ec732d2808be03f33f4ba323799c4767d",
    "accountmaster": "4d88c9a72d639dfa87992efc80bce20701e001e9",
    "ant-meta": "79c8ac55bc3195ec69d80f8ccd3d1c6434d99682",
}

UNKNOWN = "unknown"


def compare_key(stamp: str | None, build_id: str | None) -> str:
    """Auto-update compare key: ``stamp + '+' + buildId``.

    A new train reloads/relaunches a surface even when that
    universe's own commit did not move. Empty when buildId is
    missing/unknown, so watchers never reload on an unproven build.
    """
    build = str(build_id or "").strip()
    if not build or build.endswith("+unknown"):
        return ""
    return f"{str(stamp or '').strip() or UNKNOWN}+{build}"


def chip_text(universe: str, build_id: str | None, stamp: str | None = STAMP) -> str:
    """Visible chip, identical prefix on desktop/browser/mobile.

    ``ALU-2026.12.25.1 · monkeybot 0.6.0+e106ef9e`` — stamp first
    (the one comparable value), universe buildId as its proof.
    Falls back honestly when the stamp is unknown.
    """
    build = str(build_id or "").strip()
    clean_stamp = str(stamp or "").strip()
    if clean_stamp and clean_stamp != UNKNOWN and build:
        return f"{clean_stamp} · {universe} {build}"
    return f"Build {build}" if build else "Build …"


def train_target_commit(universe: str = "monkeybot") -> str:
    """Manifest commit this universe must run for the current train.

    Desktop/Linux auto-update targets this commit, not the
    origin/main tip, so a desktop cannot drift ahead of the browser
    mid-train. Unknown universe raises instead of guessing a target.
    """
    try:
        return MANIFEST_COMMITS[universe]
    except KeyError:
        raise ValueError(f"universe {universe!r} not in release train {STAMP}") from None


def needs_relaunch(running_commit: str | None, universe: str = "monkeybot") -> bool | None:
    """True when the running engine is not on the manifest commit.

    False only on an exact full-SHA match (short SHAs match by
    prefix, as in build_info.builds_match). None when the running
    commit is unknown: parity is unproven, never assumed, and the
    chip keeps showing the old stamp honestly.
    """
    running = str(running_commit or "").strip().lower()
    if running in ("", UNKNOWN):
        return None
    target = train_target_commit(universe)
    shorter, longer = sorted((running, target), key=len)
    return not longer.startswith(shorter)
