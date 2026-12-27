"""Negative tests: stale/forged/unknown evidence must BLOCK (Beard).

Each case is a bypass from the adversarial review. A warning is not a gate:
every non-PASS verdict must make the CLI exit 1.
"""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "no_stale_provenance", ROOT / "scripts" / "no_stale_provenance.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

EXPECTED = "41c2cddf702bcf5ae5886b23a837bf92e0d23b05"
STALE = "d43604b600000000000000000000000000000000"
CAPTURE = b"fake-png-bytes-current-surface"


def manifest(**over):
    m = gate.build_manifest(
        capture_id="cap-1", commit=EXPECTED, capture_bytes=CAPTURE,
        viewport="1920x1080", device_class="desktop",
        auth_state="authenticated", scroll_state="top",
        cache_state="bypassed", hard_refresh_confirmed=True,
        capture_scope="full-surface", captured_at_utc="2026-12-26T23:54:00Z")
    m.update(over)
    return m


class IdentityTests(unittest.TestCase):
    def test_exact_match_passes(self):
        v, _ = gate.check_identity(EXPECTED, EXPECTED, EXPECTED)
        self.assertEqual(v, gate.PASS)

    def test_stale_runtime_chip_blocks(self):  # Home current, MultiPlayer stale
        v, _ = gate.check_identity(EXPECTED, EXPECTED, STALE)
        self.assertEqual(v, gate.INVALID_STALE)

    def test_stale_deployed_blocks(self):
        v, _ = gate.check_identity(EXPECTED, STALE, EXPECTED)
        self.assertEqual(v, gate.INVALID_STALE)

    def test_unknown_runtime_holds(self):
        v, _ = gate.check_identity(EXPECTED, EXPECTED, "")
        self.assertEqual(v, gate.HOLD_UNKNOWN)

    def test_short_sha_is_not_identity(self):  # spoofed/abbreviated build hash
        v, _ = gate.check_identity(EXPECTED, EXPECTED, EXPECTED[:8])
        self.assertEqual(v, gate.INVALID_PROVENANCE)

    def test_unknown_authority_holds(self):
        v, _ = gate.check_identity("", EXPECTED, EXPECTED)
        self.assertEqual(v, gate.HOLD_UNKNOWN)

    def test_stale_asset_bundle_blocks(self):  # current chip, old JS/CSS
        good = {"app.js": "a" * 64}
        stale = {"app.js": "b" * 64}
        v, _ = gate.check_identity(EXPECTED, EXPECTED, EXPECTED, good, stale)
        self.assertEqual(v, gate.INVALID_STALE)

    def test_missing_asset_manifest_holds(self):
        v, _ = gate.check_identity(EXPECTED, EXPECTED, EXPECTED, {"a": "a" * 64}, {})
        self.assertEqual(v, gate.HOLD_UNKNOWN)


class CaptureTests(unittest.TestCase):
    def test_valid_capture_passes(self):
        v, _ = gate.check_capture(EXPECTED, manifest(), CAPTURE)
        self.assertEqual(v, gate.PASS)

    def test_renamed_stale_capture_blocks(self):
        v, _ = gate.check_capture(EXPECTED, manifest(commit=STALE), CAPTURE)
        self.assertEqual(v, gate.INVALID_STALE)

    def test_replaced_evidence_blocks(self):  # post-validation replacement
        v, _ = gate.check_capture(EXPECTED, manifest(), b"different-bytes")
        self.assertEqual(v, gate.INVALID_PROVENANCE)

    def test_missing_manifest_field_holds(self):
        m = manifest(); del m["viewport"]
        v, _ = gate.check_capture(EXPECTED, m, CAPTURE)
        self.assertEqual(v, gate.HOLD_UNKNOWN)

    def test_no_hard_refresh_holds(self):
        v, _ = gate.check_capture(EXPECTED, manifest(hard_refresh_confirmed=False), CAPTURE)
        self.assertEqual(v, gate.HOLD_UNKNOWN)

    def test_service_worker_cache_unproven_holds(self):
        v, _ = gate.check_capture(EXPECTED, manifest(cache_state="service-worker"), CAPTURE)
        self.assertEqual(v, gate.HOLD_UNKNOWN)

    def test_loading_or_signin_never_passes(self):
        for auth in ("loading", "sign-in", "signed-out"):
            v, _ = gate.check_capture(EXPECTED, manifest(auth_state=auth), CAPTURE)
            self.assertEqual(v, gate.HOLD_UNKNOWN, auth)

    def test_cropped_capture_invalid_scope(self):
        v, _ = gate.check_capture(EXPECTED, manifest(capture_scope="cropped"), CAPTURE)
        self.assertEqual(v, gate.INVALID_SCOPE)

    def test_unverifiable_capture_holds(self):
        v, _ = gate.check_capture(EXPECTED, manifest(), None)
        self.assertEqual(v, gate.HOLD_UNKNOWN)


class CliBlockingTests(unittest.TestCase):
    def run_cli(self, *extra):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "no_stale_provenance.py"),
             "--expected-commit", EXPECTED,
             "--deployed-commit", EXPECTED, "--runtime-commit", EXPECTED, *extra],
            capture_output=True, text=True)

    def test_cli_pass_exit_0(self):
        self.assertEqual(self.run_cli().returncode, 0)

    def test_cli_stale_exit_1_blocks_merge(self):
        r = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "no_stale_provenance.py"),
             "--expected-commit", EXPECTED,
             "--deployed-commit", EXPECTED, "--runtime-commit", STALE],
            capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("INVALID_STALE", r.stdout)

    def test_cli_forged_manifest_exit_1(self):
        with tempfile.TemporaryDirectory() as td:
            cap = Path(td) / "cap.png"; cap.write_bytes(b"swapped")
            man = Path(td) / "manifest.json"
            man.write_text(json.dumps(manifest()), encoding="utf-8")
            r = self.run_cli("--manifest", str(man), "--capture", str(cap))
            self.assertEqual(r.returncode, 1)
            self.assertIn("INVALID_PROVENANCE", r.stdout)


if __name__ == "__main__":
    unittest.main()
