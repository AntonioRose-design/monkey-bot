"""Failing proof for the stale_base verification-gate check.

Rule (Beard, 2026-12-27): no stale base, ever. A PR head must
contain the current main tip -- merge-base(head, main) == main --
or the gate FAILS named stale_base until the branch is recut or
rebased onto current main. Unresolvable refs fail closed.

Mutation-tested both ways, because a gate that cannot fail is
prose: a branch cut from an older main fails, the same change
recut onto current main passes, and the data-only What's New
carve-out (screenshot-evidence only, #308) is preserved on a
current base while never exempting a stale one.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "verification_gate", ROOT / "scripts" / "verification_gate.py")
gate_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate_mod)

CFG = dict(gate_mod.DEFAULTS)
CFG.update({
    "surface_globs": ["app/static/*.html", "app/static/*.js"],
    "css_globs": ["app/static/*.css"],
    "python_globs": [],
    "ui_globs": ["app/static/*.html", "app/static/*.js",
                 "app/static/*.css"],
    "screenshot_evidence_data_only": {
        "app/static/whats-new.json": "json",
        "app/static/logos-whatsnew.js": "whats-new-literal",
    },
})

LOGOS_JS = (
    '(function (global) {\n'
    '  var LOGOS = {"monkeybot": "data:image/webp;base64,AAAA"};\n'
    '  var WHATS_NEW = {"monkeybot": [{"title": "One", '
    '"date": "2026-12-27"}]};\n'
    '  var CSS = ".wn-card{color:var(--ink)}";\n'
    '  global.WN = {logos: LOGOS, data: WHATS_NEW, css: CSS};\n'
    '})(window);\n'
)


class StaleBaseMutationTests(unittest.TestCase):
    """Real git fixture: old main A, current main B on top of A."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        static = self.root / "app" / "static"
        static.mkdir(parents=True)
        (static / "site.css").write_text(
            ":root{--ink:#fff}.a{color:var(--ink)}", encoding="utf-8")
        (static / "index.html").write_text(
            '<link rel="stylesheet" href="/static/site.css">'
            "<style>.b{color:var(--ink)}</style><p>hi</p>",
            encoding="utf-8")
        (static / "logos-whatsnew.js").write_text(LOGOS_JS,
                                                  encoding="utf-8")
        (static / "whats-new.json").write_text(
            json.dumps({"monkeybot": [{"title": "One",
                                        "date": "2026-12-27"}]}),
            encoding="utf-8")
        self.git("init", "-q", "-b", "main")
        self.commit_all("old main A")
        self.old_main = self.sha("HEAD")
        (self.root / "main-advance.txt").write_text("B\n",
                                                    encoding="utf-8")
        self.commit_all("current main B")
        self.main = self.sha("HEAD")

    def git(self, *args):
        result = subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.email=beard@test",
             "-c", "user.name=Beard", "-c", "core.hooksPath=/dev/null",
             *args], capture_output=True, text=True, timeout=30,
            check=False)
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        return result.stdout

    def sha(self, ref):
        return self.git("rev-parse", ref).strip()

    def commit_all(self, msg):
        self.git("add", "-A")
        self.git("commit", "-qm", msg)

    def branch_with(self, name, start, filename="change.txt"):
        self.git("checkout", "-q", "-b", name, start)
        (self.root / filename).write_text(name + "\n", encoding="utf-8")
        self.commit_all(name)
        return self.sha("HEAD")

    def stale_fails(self, base, head=None):
        gate = gate_mod.Gate(self.root, CFG)
        gate.check_stale_base(base, head)
        return gate

    def test_stale_base_fails_named(self):
        # #309/#304 shape: branch cut from A while main is already B.
        head = self.branch_with("stale", self.old_main)
        gate = self.stale_fails(self.main, head)
        self.assertEqual(len(gate.fails), 1, gate.fails)
        self.assertIn("[stale_base]", gate.fails[0])
        self.assertIn(self.old_main[:12], gate.fails[0])
        self.assertIn(self.main[:12], gate.fails[0])
        self.assertIn("recut/rebase onto current main", gate.fails[0])

    def test_current_base_passes(self):
        head = self.branch_with("current", self.main)
        gate = self.stale_fails(self.main, head)
        self.assertEqual(gate.fails, [])
        self.assertTrue(any("stale_base" in n and "current" in n
                            for n in gate.notes), gate.notes)

    def test_head_containing_main_via_merge_passes(self):
        # A stale branch updated by merging current main in contains
        # the main tip, so merge-base == main: not stale any more.
        self.branch_with("merged-up", self.old_main)
        self.git("merge", "-q", "--no-edit", self.main)
        gate = self.stale_fails(self.main, self.sha("HEAD"))
        self.assertEqual(gate.fails, [])

    def test_local_default_head_stale_and_current(self):
        self.branch_with("stale-local", self.old_main)
        self.assertTrue(self.stale_fails(self.main).fails)
        self.branch_with("current-local", self.main)
        self.assertEqual(self.stale_fails(self.main).fails, [])

    def test_ci_merge_commit_checkout_cannot_hide_stale(self):
        # Existing CI wiring passes only --base (current main) and
        # checks out GitHub's merge commit as HEAD. That merge
        # already contains main, so the gate must derive the PR
        # head as the non-base parent or staleness is invisible.
        stale = self.branch_with("stale-ci", self.old_main)
        self.git("checkout", "-q", "-b", "merge-stale", self.main)
        self.git("merge", "-q", "--no-edit", stale)
        gate = self.stale_fails(self.main)  # head defaults to HEAD
        self.assertTrue(any("[stale_base]" in f for f in gate.fails),
                        gate.fails)
        self.assertTrue(any("derived as non-base parent" in n
                            for n in gate.notes), gate.notes)
        current = self.branch_with("current-ci2", self.main)
        self.git("checkout", "-q", "-b", "merge-current", self.main)
        self.git("merge", "-q", "--no-edit", current)
        self.assertEqual(self.stale_fails(self.main).fails, [])

    def test_unresolvable_refs_fail_closed(self):
        head = self.branch_with("current2", self.main)
        for base, hd in (("0" * 40, head), (self.main, "0" * 40),
                         ("no-such-ref", head)):
            gate = self.stale_fails(base, hd)
            self.assertTrue(any("[stale_base]" in f
                                and "unprovable" in f
                                for f in gate.fails), gate.fails)

    def test_no_base_is_noted_not_silently_passed(self):
        # Local shipped-tree runs pass no --base; CI always does.
        gate = self.stale_fails(None)
        self.assertEqual(gate.fails, [])
        self.assertTrue(any("stale_base: no --base" in n
                            for n in gate.notes), gate.notes)

    def data_only_branch(self, name, start):
        self.git("checkout", "-q", "-b", name, start)
        logos = self.root / "app" / "static" / "logos-whatsnew.js"
        logos.write_text(logos.read_text(encoding="utf-8").replace(
            '"title": "One"', '"title": "Two"'), encoding="utf-8")
        wn = self.root / "app" / "static" / "whats-new.json"
        wn.write_text(wn.read_text(encoding="utf-8").replace(
            '"One"', '"Two"'), encoding="utf-8")
        self.commit_all(name)
        return self.sha("HEAD")

    def test_data_only_carve_out_preserved_on_current_base(self):
        head = self.data_only_branch("data-current", self.main)
        gate = gate_mod.Gate(self.root, CFG)
        gate.check_broken_styles(self.main)
        gate.check_stale_base(self.main, head)
        self.assertEqual(gate.fails, [], gate.fails)
        self.assertTrue(any("data-only" in n for n in gate.notes),
                        gate.notes)

    def test_data_only_never_exempts_stale_base(self):
        # Carve-out is screenshot-evidence only: the same data-only
        # diff on a stale base needs no screenshot, but still fails.
        head = self.data_only_branch("data-stale", self.old_main)
        gate = gate_mod.Gate(self.root, CFG)
        gate.check_broken_styles(self.main)
        self.assertEqual(gate.fails, [], gate.fails)
        gate.check_stale_base(self.main, head)
        self.assertTrue(any("[stale_base]" in f for f in gate.fails),
                        gate.fails)

    def run_cli(self, base, head):
        (self.root / "gate.json").write_text("{}", encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "verification_gate.py"),
             "--root", str(self.root), "--config", "gate.json",
             "--base", base, "--head", head],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120, check=False)

    def test_cli_head_wiring_blocks_stale(self):
        # Other checks fail on this minimal tree by design; the
        # assertion is that stale_base itself fires via --head and
        # the process exits nonzero (merge blocked).
        head = self.branch_with("stale-cli", self.old_main)
        result = self.run_cli(self.main, head)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("[stale_base]", result.stdout)

    def test_cli_current_head_has_no_stale_base_fail(self):
        head = self.branch_with("current-cli", self.main)
        result = self.run_cli(self.main, head)
        self.assertNotIn("[stale_base]", result.stdout)
        self.assertIn("stale_base: merge-base == current main",
                      result.stdout)


class ShippedWiringTests(unittest.TestCase):
    def test_workflow_passes_current_main_and_full_history(self):
        # stale_base relies on CI passing the current main tip as
        # --base with full history; the PR head is derived from the
        # merge-commit checkout (see mutation test above), so no
        # workflow edit is required for enforcement.
        wf = (ROOT / ".github" / "workflows"
              / "verification-gate.yml").read_text(encoding="utf-8")
        self.assertIn("--base \"${{ github.event.pull_request.base.sha",
                      wf)
        self.assertIn("fetch-depth: 0", wf)


if __name__ == "__main__":
    unittest.main()
