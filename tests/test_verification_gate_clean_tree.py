"""Verification gate passes on the shipped tree (Beard 2026-12-26).

The gate landed before the tree was clean, so routine PRs failed on
pre-existing defects (layered duplicate roster CSS, !important
specificity escalation, missing release-train.json / stamp emitter)
until #270 cleaned the tree. This test executes the gate itself on
the repo root so a regression blocks here, not on the next routine
PR, and pins the gate's Windows behaviour: POSIX relative paths so
allow_files match, ASCII verdict line for cp1252 stdout.
"""
from __future__ import annotations

import json
import subprocess
import sys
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
        # Hidden ID panels win by specificity, not !important.
        self.assertIn(".hidden{display:none}", index)
        self.assertIn("#betaAccessForm.hidden", index)
        self.assertIn("#whatsNewModal.hidden", index)
        multiplayer = (STATIC / "multiplayer.html").read_text(encoding="utf-8")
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

    def test_gate_verdict_line_is_ascii(self):
        gate = (ROOT / "scripts" / "verification_gate.py").read_text(
            encoding="utf-8")
        self.assertIn("VERIFICATION GATE: PASS - ", gate)
        self.assertIn(".as_posix()", gate)


if __name__ == "__main__":
    unittest.main()
