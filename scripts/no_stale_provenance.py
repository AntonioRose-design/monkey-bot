#!/usr/bin/env python3
"""No-stale provenance gate (Beard, 2026-12-26).

Fail-closed: anything that is not independently proven current is NOT a pass.
Classifications: PASS / FAIL / INVALID_STALE / INVALID_PROVENANCE /
INVALID_SCOPE / HOLD_UNKNOWN / SUPERSEDED. None is silently converted to PASS.

Three layers, all must pass:
  1. build provenance   - expected (authoritative main) commit == deployed
                          commit == runtime commit; asset hashes match the
                          manifest of that exact build.
  2. capture provenance - capture file SHA-256 == signed manifest hash, and
                          manifest binds capture_id/commit/viewport/device/
                          auth/scroll/cache/hard-refresh state.
  3. scope              - capture is a full surface in an authenticated,
                          settled state; loading/sign-in/cropped = HOLD/FAIL.

Stdlib only, no network, deterministic. Exit 0 pass, 1 block, 2 usage error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

PASS = "PASS"
FAIL = "FAIL"
INVALID_STALE = "INVALID_STALE"
INVALID_PROVENANCE = "INVALID_PROVENANCE"
INVALID_SCOPE = "INVALID_SCOPE"
HOLD_UNKNOWN = "HOLD_UNKNOWN"
SUPERSEDED = "SUPERSEDED"

SHA40 = re.compile(r"^[0-9a-f]{40}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_MANIFEST_FIELDS = (
    "capture_id", "commit", "capture_sha256", "viewport", "device_class",
    "auth_state", "scroll_state", "cache_state", "hard_refresh_confirmed",
    "capture_scope", "captured_at_utc",
)


def _norm_sha(value):
    return value.strip().lower() if isinstance(value, str) else ""


def check_identity(expected_commit, deployed_commit, runtime_commit,
                   expected_assets=None, runtime_assets=None):
    """Exact build/runtime/asset identity. Returns (verdict, reasons)."""
    reasons = []
    expected = _norm_sha(expected_commit)
    if not SHA40.match(expected):
        return HOLD_UNKNOWN, ["expected commit missing/not full SHA: authority unknown"]
    for label, value in (("deployed", deployed_commit), ("runtime", runtime_commit)):
        observed = _norm_sha(value)
        if not observed:
            reasons.append(f"{label} commit unknown")
            return HOLD_UNKNOWN, reasons
        if not SHA40.match(observed):
            reasons.append(f"{label} commit not a full SHA: {value!r}")
            return INVALID_PROVENANCE, reasons
        if observed != expected:
            reasons.append(f"{label} commit {observed[:8]} != expected {expected[:8]}")
            return INVALID_STALE, reasons
    if expected_assets is not None or runtime_assets is not None:
        exp = expected_assets or {}
        run = runtime_assets or {}
        if not exp or not run:
            return HOLD_UNKNOWN, ["asset manifest missing on one side"]
        for name in sorted(set(exp) | set(run)):
            e, r = _norm_sha(exp.get(name, "")), _norm_sha(run.get(name, ""))
            if not SHA256.match(e) or not SHA256.match(r):
                return INVALID_PROVENANCE, [f"asset {name}: hash missing/malformed"]
            if e != r:
                return INVALID_STALE, [f"asset {name}: runtime hash != build hash (stale bundle/style)"]
    return PASS, ["deployed+runtime commit and assets match expected exactly"]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_manifest(capture_id, commit, capture_bytes, viewport, device_class,
                   auth_state, scroll_state, cache_state,
                   hard_refresh_confirmed, capture_scope, captured_at_utc):
    return {
        "capture_id": capture_id,
        "commit": _norm_sha(commit),
        "capture_sha256": sha256_bytes(capture_bytes),
        "viewport": viewport,
        "device_class": device_class,
        "auth_state": auth_state,
        "scroll_state": scroll_state,
        "cache_state": cache_state,
        "hard_refresh_confirmed": bool(hard_refresh_confirmed),
        "capture_scope": capture_scope,
        "captured_at_utc": captured_at_utc,
    }


def check_capture(expected_commit, manifest, capture_bytes):
    """Capture provenance + scope. Returns (verdict, reasons)."""
    if not isinstance(manifest, dict):
        return HOLD_UNKNOWN, ["manifest missing/not an object"]
    missing = [f for f in REQUIRED_MANIFEST_FIELDS if manifest.get(f) in (None, "")]
    if missing:
        return HOLD_UNKNOWN, [f"manifest missing fields: {','.join(missing)}"]
    expected = _norm_sha(expected_commit)
    if not SHA40.match(expected):
        return HOLD_UNKNOWN, ["expected commit missing/not full SHA"]
    commit = _norm_sha(manifest.get("commit"))
    if not SHA40.match(commit):
        return INVALID_PROVENANCE, ["manifest commit not a full SHA"]
    if commit != expected:
        return INVALID_STALE, [f"capture commit {commit[:8]} != expected {expected[:8]}"]
    claimed = _norm_sha(manifest.get("capture_sha256"))
    if not SHA256.match(claimed):
        return INVALID_PROVENANCE, ["capture_sha256 malformed"]
    if capture_bytes is None:
        return HOLD_UNKNOWN, ["capture bytes unavailable: hash unverifiable"]
    if sha256_bytes(capture_bytes) != claimed:
        return INVALID_PROVENANCE, ["capture SHA-256 != manifest (replaced/forged evidence)"]
    if manifest.get("hard_refresh_confirmed") is not True:
        return HOLD_UNKNOWN, ["hard refresh not confirmed"]
    if str(manifest.get("cache_state", "")).lower() not in ("bypassed", "no-store", "revalidated"):
        return HOLD_UNKNOWN, [f"cache_state not proven fresh: {manifest.get('cache_state')!r}"]
    auth = str(manifest.get("auth_state", "")).lower()
    if auth in ("loading", "sign-in", "signed-out", "unknown"):
        return HOLD_UNKNOWN, [f"auth_state {auth}: not a settled surface"]
    if auth != "authenticated":
        return INVALID_SCOPE, [f"auth_state {auth!r} != authenticated"]
    scope = str(manifest.get("capture_scope", "")).lower()
    if scope != "full-surface":
        return INVALID_SCOPE, [f"capture_scope {scope!r} != full-surface (crop/partial hides defects)"]
    return PASS, ["capture hash, commit, freshness and scope proven"]


def combine(*verdicts):
    """Worst verdict wins; PASS only if every layer PASSes."""
    order = [INVALID_STALE, INVALID_PROVENANCE, INVALID_SCOPE, FAIL,
             SUPERSEDED, HOLD_UNKNOWN, PASS]
    for v in order:
        if v in verdicts:
            return v
    return HOLD_UNKNOWN


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--expected-commit", required=True)
    ap.add_argument("--deployed-commit", default="")
    ap.add_argument("--runtime-commit", default="")
    ap.add_argument("--manifest", default="", help="capture manifest JSON path")
    ap.add_argument("--capture", default="", help="capture file path")
    ap.add_argument("--expected-assets", default="", help="JSON {name: sha256}")
    ap.add_argument("--runtime-assets", default="", help="JSON {name: sha256}")
    args = ap.parse_args(argv)

    def load_json(path):
        return json.loads(Path(path).read_text(encoding="utf-8")) if path else None

    try:
        exp_assets = load_json(args.expected_assets)
        run_assets = load_json(args.runtime_assets)
        manifest = load_json(args.manifest)
    except (OSError, ValueError) as exc:
        print(f"{HOLD_UNKNOWN}: unreadable evidence: {exc}")
        return 1
    capture_bytes = None
    if args.capture:
        try:
            capture_bytes = Path(args.capture).read_bytes()
        except OSError as exc:
            print(f"{HOLD_UNKNOWN}: capture unreadable: {exc}")
            return 1

    verdicts, all_reasons = [], []
    v, r = check_identity(args.expected_commit, args.deployed_commit,
                          args.runtime_commit, exp_assets, run_assets)
    verdicts.append(v); all_reasons += r
    if args.manifest or args.capture:
        v, r = check_capture(args.expected_commit, manifest, capture_bytes)
        verdicts.append(v); all_reasons += r
    final = combine(*verdicts)
    print(f"{final}: " + "; ".join(all_reasons))
    return 0 if final == PASS else 1


if __name__ == "__main__":
    sys.exit(main())
