"""Verification gate passes on the shipped tree (Beard 2026-12-26).

The gate landed before the tree was clean, so every routine PR failed
on pre-existing defects: layered duplicate roster CSS, !important
specificity escalation, and a missing release-train.json / stamp
emitter. Clean replacement, no gate weakening: the duplicate block and
the dead MultiPlayer trigger rule are deleted, display rules respect
.hidden instead of being overridden by !important, and build_info
emits the release-train stamp. This test executes the gate itself on
the repo root so a regression blocks here, not on the next routine PR.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"


class GateCleanTreeTests(unittest.TestCase):
    def test_gate_passes_on_shipped_tree(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "verification_gate.py"),
             "--root", str(ROOT), "--config", "verification-gate.json"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120,
            check=False)
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertIn("VERIFICATION GATE: PASS", result.stdout)

    def test_no_important_or_duplicate_roster_css(self):
        for page in sorted(STATIC.glob("*.html")) + sorted(STATIC.glob("*.js")):
            self.assertNotIn("!important", page.read_text(encoding="utf-8"),
                             page.name)
        index = (STATIC / "index.html").read_text(encoding="utf-8")
        self.assertEqual(index.count(".character-roster-head{display:flex"), 1)
        self.assertEqual(index.count(".character-roster-content{position"), 1)
        # Hidden state wins by construction, not specificity escalation.
        self.assertIn(".hidden{display:none}", index)
        self.assertIn("#betaAccessForm:not(.hidden){display:grid", index)
        self.assertIn(".whats-new-overlay:not(.hidden){", index)
        # MultiPlayer's trigger is #quickActions.cyan; the class rule was
        # dead CSS and is deleted, its single What's New entry stays.
        multiplayer = (STATIC / "multiplayer.html").read_text(encoding="utf-8")
        self.assertNotIn(".quick-actions-trigger{", multiplayer)
        self.assertEqual(
            multiplayer.count('data-quick-action="open-whats-new"'), 1)
        self.assertNotIn("open-whats-new", index)

    def test_release_train_manifest_and_emitter(self):
        manifest = json.loads(
            (ROOT / "release-train.json").read_text(encoding="utf-8"))
        self.assertRegex(manifest["stamp"], r"^ALU-\d{4}\.\d{2}\.\d{2}\.\d+$")
        self.assertEqual(manifest["stamp"],
                         "ALU-" + manifest["releaseTrain"])
        for universe in ("monkeybot", "multiplayer", "accountmaster",
                         "ant-meta"):
            self.assertRegex(manifest["universes"][universe]["commit"],
                             r"^[0-9a-f]{40}$")

        from app.build_info import resolve_build_info
        info = resolve_build_info(ROOT, env={})
        self.assertEqual(info["stamp"], manifest["stamp"])
        self.assertEqual(info["releaseTrain"], manifest["releaseTrain"])
        mp = resolve_build_info(ROOT, universe="multiplayer", env={})
        self.assertEqual(mp["stamp"], manifest["stamp"])
        self.assertEqual(mp["releaseTrain"], manifest["releaseTrain"])

    def test_missing_manifest_stamp_is_unknown_never_invented(self):
        from app.build_info import resolve_build_info
        with tempfile.TemporaryDirectory() as tmp:
            info = resolve_build_info(Path(tmp), env={})
        self.assertEqual(info["stamp"], "unknown")
        self.assertEqual(info["releaseTrain"], "unknown")


if __name__ == "__main__":
    unittest.main()
