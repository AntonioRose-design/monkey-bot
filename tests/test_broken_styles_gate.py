"""Failing proof for the broken-styles + screenshot/overlap gate.

Every sub-check is mutation-tested: broken CSS syntax, a stylesheet
link that resolves nowhere, var(--x) with no definition and no
fallback, and a UI diff with missing / stale / hash-mismatched
screenshot evidence must each FAIL the gate, while the clean tree
and a UI diff with fresh valid evidence pass. A gate that cannot
fail is prose, not a gate (Beard, 2026-12-27).
"""
from __future__ import annotations

import base64
import hashlib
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

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")

CFG = dict(gate_mod.DEFAULTS)
CFG.update({
    "surface_globs": ["app/static/*.html", "app/static/*.js"],
    "css_globs": ["app/static/*.css"],
    "python_globs": [],
    "ui_globs": ["app/static/*.html", "app/static/*.js", "app/static/*.css"],
})


def make_tree(root: Path, *, css=":root{--ink:#fff}.a{color:var(--ink)}",
              inline=".b{color:var(--ink)}", href="/static/site.css",
              extra_page=None):
    static = root / "app" / "static"
    static.mkdir(parents=True, exist_ok=True)
    (static / "site.css").write_text(css, encoding="utf-8")
    (static / "index.html").write_text(
        f'<link rel="stylesheet" href="{href}">'
        f"<style>{inline}</style><p>hi</p>", encoding="utf-8")
    if extra_page is not None:
        (static / "other.html").write_text(extra_page, encoding="utf-8")
    return root


def run_broken(root: Path, base=None, cfg=None):
    gate = gate_mod.Gate(root, cfg or CFG)
    gate.check_broken_styles(base)
    return gate.fails


class BrokenStylesMutationTests(unittest.TestCase):
    def tree(self, **kw):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return make_tree(Path(tmp.name), **kw)

    def test_clean_tree_passes(self):
        self.assertEqual(run_broken(self.tree()), [])

    def test_unbalanced_brace_fails(self):
        fails = run_broken(self.tree(css=":root{--ink:#fff}.a{color:var(--ink)"))
        self.assertTrue(any("unclosed opening brace" in f for f in fails), fails)

    def test_stray_closing_brace_fails(self):
        fails = run_broken(self.tree(inline=".b{color:red}}"))
        self.assertTrue(any("no opening brace" in f for f in fails), fails)

    def test_unclosed_comment_fails(self):
        fails = run_broken(self.tree(css=":root{--ink:#fff}/* tail"))
        self.assertTrue(any("unclosed CSS comment" in f for f in fails), fails)

    def test_unclosed_string_fails(self):
        fails = run_broken(self.tree(inline='.b{content:"oops}'))
        self.assertTrue(any("unclosed CSS string" in f for f in fails), fails)

    def test_braces_in_strings_and_data_uris_pass(self):
        css = (':root{--ink:#fff}.a{content:"{";'
               'background:url(data:image/svg+xml;utf8,<svg>{x}</svg>)}')
        self.assertEqual(run_broken(self.tree(css=css)), [])

    def test_missing_stylesheet_link_fails(self):
        fails = run_broken(self.tree(href="/static/gone.css"))
        self.assertTrue(any("gone.css" in f and "does not resolve" in f
                            for f in fails), fails)

    def test_undefined_var_without_fallback_fails(self):
        fails = run_broken(self.tree(inline=".b{color:var(--nope)}"))
        self.assertTrue(any("var(--nope)" in f for f in fails), fails)

    def test_undefined_var_with_fallback_passes(self):
        self.assertEqual(
            run_broken(self.tree(inline=".b{color:var(--nope, red)}")), [])

    def test_js_set_var_allowlist_passes(self):
        cfg = dict(CFG, css_var_allowlist=["--js-set"])
        self.assertEqual(
            run_broken(self.tree(inline=".b{width:var(--js-set)}"), cfg=cfg), [])

    def test_var_defined_only_on_other_page_fails(self):
        # --only-here is defined in other.html's inline style; index.html
        # using it is broken on index even though it exists in the repo.
        fails = run_broken(self.tree(
            inline=".b{color:var(--only-here)}",
            extra_page="<style>:root{--only-here:red}</style>"))
        self.assertTrue(any("var(--only-here)" in f and "index.html" in f
                            for f in fails), fails)


class ScreenshotEvidenceMutationTests(unittest.TestCase):
    """Real git fixture: evidence must be fresh vs the diff base."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = make_tree(Path(tmp.name))
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        result = subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.email=beard@test",
             "-c", "user.name=Beard", "-c", "core.hooksPath=/dev/null",
             *args], capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def commit_ui_change(self):
        page = self.root / "app" / "static" / "index.html"
        page.write_text(page.read_text(encoding="utf-8") + "<p>v2</p>",
                        encoding="utf-8")

    def write_evidence(self, *, sha_ok=True, overlap="pass",
                       viewports=("desktop", "mobile"), base_ref=None):
        shots = []
        for viewport in viewports:
            img = self.root / "qa" / "screenshots" / f"index-{viewport}.png"
            img.parent.mkdir(parents=True, exist_ok=True)
            img.write_bytes(PNG_1PX)
            digest = hashlib.sha256(PNG_1PX).hexdigest()
            shots.append({"viewport": viewport,
                          "path": f"qa/screenshots/index-{viewport}.png",
                          "sha256": digest if sha_ok else "0" * 64})
        manifest = self.root / "qa" / "screenshot-evidence.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps({"version": 1, "entries": [{
            "page": "index.html",
            "files": ["app/static/index.html"],
            "base_ref": base_ref if base_ref is not None else self.base,
            "overlap": overlap,
            "screenshots": shots,
        }]}), encoding="utf-8")

    def commit_all(self, msg="change"):
        self.git("add", "-A")
        self.git("commit", "-qm", msg)

    def test_ui_change_without_evidence_fails(self):
        self.commit_ui_change()
        self.commit_all()
        fails = run_broken(self.root, base=self.base)
        self.assertTrue(any("screenshot-evidence" in f and "index.html" in f
                            for f in fails), fails)

    def test_ui_change_with_fresh_valid_evidence_passes(self):
        self.commit_ui_change()
        self.write_evidence()
        self.commit_all()
        self.assertEqual(run_broken(self.root, base=self.base), [])

    def test_hash_mismatch_fails(self):
        self.commit_ui_change()
        self.write_evidence(sha_ok=False)
        self.commit_all()
        fails = run_broken(self.root, base=self.base)
        self.assertTrue(any("sha256 mismatch" in f for f in fails), fails)

    def test_stale_evidence_from_base_fails(self):
        # Evidence committed BEFORE the UI change is stale for this diff.
        self.write_evidence()
        self.commit_all("evidence first")
        stale_base = self.git("rev-parse", "HEAD").strip()
        self.commit_ui_change()
        self.commit_all("ui change reusing old evidence")
        fails = run_broken(self.root, base=stale_base)
        self.assertTrue(any("no fresh valid" in f for f in fails), fails)

    def test_overlap_fail_and_missing_mobile_fail(self):
        self.commit_ui_change()
        self.write_evidence(overlap="fail", viewports=("desktop",))
        self.commit_all()
        fails = run_broken(self.root, base=self.base)
        self.assertTrue(any("overlap verdict" in f for f in fails), fails)
        self.assertTrue(any("no mobile screenshot" in f for f in fails), fails)

    def test_non_ui_change_needs_no_evidence(self):
        (self.root / "notes.txt").write_text("hi", encoding="utf-8")
        self.commit_all()
        self.assertEqual(run_broken(self.root, base=self.base), [])


class ShippedTreeGateTests(unittest.TestCase):
    def test_gate_passes_on_shipped_tree_with_broken_styles(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "verification_gate.py"),
             "--root", str(ROOT), "--config", "verification-gate.json"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("broken-styles, screenshot-evidence", result.stdout)
        self.assertIn("stylesheet links", result.stdout)


if __name__ == "__main__":
    unittest.main()
