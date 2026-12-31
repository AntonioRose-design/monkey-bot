"""Failing proof for the stale_base verification-gate check.

Rule (Beard, 2026-12-27): no stale base, ever. A PR head must
contain the current main tip -- merge-base(head, main) == main --
or be the one exact sync exemption: workflow flag/context present
and verified head AntonioRose-design/monkey-bot:main into base
monkey1923/monkey-bot:main, merge-base (last-synced ancestor) in
both chains, head strictly past it, merge clean landing exactly
on head's tree. Otherwise the gate FAILS named stale_base until
the branch is recut or rebased onto current main. Unresolvable
refs fail closed.

Mutation-tested both ways, because a gate that cannot fail is
prose: a branch cut from an older main fails, the same change
recut onto current main passes, a legitimate sync passes without
deadlock while fake sync label, fork head, wrong repo/branch,
old head, target-only content and conflicting sync all fail,
and the data-only What's New carve-out (screenshot-evidence
only, #308) is preserved on a current base while never
exempting a stale one. stale_base is a pre-merge pull_request
check: on a push to main (merge already landed, base fallback
HEAD~1, no pull_request repo facts) only stale_base is skipped
and every other check still runs, while a stale feature PR and
a fake sync claim still fail on pull_request.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

SYNC_OK = {"flag": True,
           "head_repo": "AntonioRose-design/monkey-bot",
           "head_ref": "main",
           "base_repo": "monkey1923/monkey-bot",
           "base_ref": "main"}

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

    def stale_fails(self, base, head=None, sync=None,
                    event_name=None):
        # sync=None in tests means NO workflow context ({}), so a
        # real Actions event payload in CI cannot leak into a
        # mutation; env-context tests opt in explicitly.
        gate = gate_mod.Gate(self.root, CFG)
        gate.check_stale_base(base, head, {} if sync is None else sync,
                              event_name=event_name)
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

    def sync_shape(self, monkey_file=None):
        """Fork-sync shape: head = source main advanced past the
        last sync, base = target main whose tip is its own prior
        sync merge commit. merge-base(head, base) is the last
        synced source tip, never the base tip."""
        self.git("checkout", "-q", "-b", "sync-target", self.old_main)
        if monkey_file:
            (self.root / monkey_file).write_text("target only\n",
                                                 encoding="utf-8")
            self.commit_all("target unique content")
        self.git("merge", "-q", "--no-ff", "--no-edit", self.main)
        base = self.sha("HEAD")
        head = self.branch_with("sync-source", self.main,
                                filename="source-advance.txt")
        return base, head

    def test_legitimate_sync_advance_passes_no_deadlock(self):
        # Target main diverged only by its prior sync merge commit;
        # requiring head to contain the base tip deadlocks this
        # forever. Merging head into base lands exactly on head.
        base, head = self.sync_shape()
        merge_base = self.git("merge-base", head, base).strip()
        self.assertEqual(merge_base, self.main)
        self.assertNotEqual(merge_base, base)
        gate = self.stale_fails(base, head, dict(SYNC_OK))
        self.assertEqual(gate.fails, [], gate.fails)
        self.assertTrue(any("sync exemption verified" in n
                            for n in gate.notes), gate.notes)

    def test_sync_with_target_unique_content_still_fails(self):
        # Rollback guard: base content head lacks must survive --
        # a head that would drop target-only content is stale,
        # however sync-shaped its graph looks.
        base, head = self.sync_shape(monkey_file="target-only.txt")
        gate = self.stale_fails(base, head, dict(SYNC_OK))
        self.assertTrue(any("[stale_base]" in f for f in gate.fails),
                        gate.fails)

    def test_sync_conflicting_with_base_still_fails(self):
        self.git("checkout", "-q", "-b", "sync-target", self.old_main)
        self.git("merge", "-q", "--no-ff", "--no-edit", self.main)
        (self.root / "main-advance.txt").write_text("target edit\n",
                                                    encoding="utf-8")
        self.commit_all("target edits synced file")
        base = self.sha("HEAD")
        self.git("checkout", "-q", "-b", "sync-source", self.main)
        (self.root / "main-advance.txt").write_text("source edit\n",
                                                    encoding="utf-8")
        self.commit_all("source edits same file")
        gate = self.stale_fails(base, self.sha("HEAD"), dict(SYNC_OK))
        self.assertTrue(any("[stale_base]" in f
                            and "conflicts" in f
                            for f in gate.fails), gate.fails)

    def test_old_head_against_advanced_base_still_fails(self):
        # Head is simply the old main: merging it into current main
        # lands on main's tree, not head's -- a rollback, not a sync.
        gate = self.stale_fails(self.main, self.old_main,
                                dict(SYNC_OK))
        self.assertTrue(any("[stale_base]" in f for f in gate.fails),
                        gate.fails)

    def test_sync_shape_without_workflow_flag_fails(self):
        # Same graph as the legitimate sync, no flag/context:
        # content shape alone is not an exemption any more.
        base, head = self.sync_shape()
        gate = self.stale_fails(base, head)
        self.assertTrue(any("[stale_base]" in f
                            and "no workflow sync flag" in f
                            for f in gate.fails), gate.fails)
        no_flag = dict(SYNC_OK, flag=False)
        gate = self.stale_fails(base, head, no_flag)
        self.assertTrue(any("[stale_base]" in f for f in gate.fails),
                        gate.fails)

    def test_fake_sync_label_and_wrong_facts_fail(self):
        base, head = self.sync_shape()
        mutations = [
            # Fake label, feature-branch head, flag claimed.
            dict(SYNC_OK, head_ref="fix/sync-please",
                 labels=["sync"]),
            # Fork head claiming the exemption.
            dict(SYNC_OK, head_repo="someone/monkey-bot"),
            # Same-repo PR claiming the exemption.
            dict(SYNC_OK,
                 base_repo="AntonioRose-design/monkey-bot"),
            # Right repos, wrong base branch.
            dict(SYNC_OK, base_ref="develop"),
            # Flag alone, no facts at all.
            {"flag": True, "labels": ["sync"]},
        ]
        for sync in mutations:
            gate = self.stale_fails(base, head, sync)
            self.assertTrue(
                any("[stale_base]" in f
                    and "sync exemption not verified" in f
                    for f in gate.fails), (sync, gate.fails))

    def test_old_head_not_past_last_synced_fails(self):
        # Head is exactly the last-synced ancestor: judged against
        # last-synced it advances nothing, however exact the facts.
        base, _head = self.sync_shape()
        gate = self.stale_fails(base, self.main, dict(SYNC_OK))
        self.assertTrue(any("[stale_base]" in f
                            and "does not advance past" in f
                            for f in gate.fails), gate.fails)

    def test_genuine_stale_pr_with_flag_claim_fails(self):
        head = self.branch_with("stale-claiming-sync", self.old_main)
        gate = self.stale_fails(self.main, head, dict(SYNC_OK))
        self.assertTrue(any("[stale_base]" in f for f in gate.fails),
                        gate.fails)

    def event_payload(self, head_repo, head_ref, base_repo,
                      base_ref, labels=()):
        path = self.root / "event.json"
        path.write_text(json.dumps({"pull_request": {
            "head": {"ref": head_ref,
                     "repo": {"full_name": head_repo}},
            "base": {"ref": base_ref,
                     "repo": {"full_name": base_repo}},
            "labels": [{"name": n} for n in labels]}}),
            encoding="utf-8")
        return {"GITHUB_EVENT_PATH": str(path),
                "GITHUB_REPOSITORY": base_repo}

    def test_actions_event_context_exact_sync_passes(self):
        # Workflow predating GATE_* flag: runner event payload is
        # the workflow context, facts still verified exactly.
        base, head = self.sync_shape()
        env = self.event_payload(
            "AntonioRose-design/monkey-bot", "main",
            "monkey1923/monkey-bot", "main")
        with mock.patch.dict(os.environ, env, clear=False):
            for key in list(os.environ):
                if key.startswith("GATE_"):
                    del os.environ[key]
            gate = gate_mod.Gate(self.root, CFG)
            gate.check_stale_base(base, head)  # sync from env
        self.assertEqual(gate.fails, [], gate.fails)

    def test_actions_event_fake_label_wrong_branch_fails(self):
        base, head = self.sync_shape()
        env = self.event_payload(
            "AntonioRose-design/monkey-bot", "fix/not-main",
            "monkey1923/monkey-bot", "main", labels=["sync"])
        with mock.patch.dict(os.environ, env, clear=False):
            for key in list(os.environ):
                if key.startswith("GATE_"):
                    del os.environ[key]
            gate = gate_mod.Gate(self.root, CFG)
            gate.check_stale_base(base, head)
        self.assertTrue(any("[stale_base]" in f for f in gate.fails),
                        gate.fails)

    def test_gate_env_flag_verified_not_trusted(self):
        base, head = self.sync_shape()
        env = {"GATE_SYNC_EXEMPTION": "true",
               "GATE_HEAD_REPO": "someone/monkey-bot",
               "GATE_HEAD_REF": "main",
               "GATE_BASE_REPO": "monkey1923/monkey-bot",
               "GATE_BASE_REF": "main"}
        sync = gate_mod.sync_context_from_env(env)
        gate = self.stale_fails(base, head, sync)
        self.assertTrue(any("[stale_base]" in f for f in gate.fails),
                        gate.fails)
        env["GATE_HEAD_REPO"] = "AntonioRose-design/monkey-bot"
        sync = gate_mod.sync_context_from_env(env)
        gate = self.stale_fails(base, head, sync)
        self.assertEqual(gate.fails, [], gate.fails)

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
        gate.check_stale_base(self.main, head, {})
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
        gate.check_stale_base(self.main, head, {})
        self.assertTrue(any("[stale_base]" in f for f in gate.fails),
                        gate.fails)

    def run_cli(self, base, head, *extra, env_extra=None):
        (self.root / "gate.json").write_text("{}", encoding="utf-8")
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("GATE_", "GITHUB_"))}
        env.update(env_extra or {})
        head_args = [] if head is None else ["--head", head]
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "verification_gate.py"),
             "--root", str(self.root), "--config", "gate.json",
             "--base", base, *head_args, *extra],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120, check=False, env=env)

    def test_cli_head_wiring_blocks_stale(self):
        # Other checks fail on this minimal tree by design; the
        # assertion is that stale_base itself fires via --head and
        # the process exits nonzero (merge blocked).
        head = self.branch_with("stale-cli", self.old_main)
        result = self.run_cli(self.main, head)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("[stale_base]", result.stdout)

    def test_cli_sync_exemption_exact_facts_pass(self):
        base, head = self.sync_shape()
        result = self.run_cli(
            base, head, "--sync-exemption=true",
            "--head-repo", "AntonioRose-design/monkey-bot",
            "--head-ref", "main",
            "--base-repo", "monkey1923/monkey-bot",
            "--base-ref", "main")
        self.assertNotIn("[stale_base]", result.stdout)
        self.assertIn("stale_base: sync exemption verified",
                      result.stdout)

    def test_cli_sync_flag_fork_head_still_blocks(self):
        base, head = self.sync_shape()
        result = self.run_cli(
            base, head, "--sync-exemption=true",
            "--head-repo", "someone/monkey-bot",
            "--head-ref", "main",
            "--base-repo", "monkey1923/monkey-bot",
            "--base-ref", "main")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("[stale_base]", result.stdout)

    def test_cli_sync_shape_without_flag_still_blocks(self):
        base, head = self.sync_shape()
        result = self.run_cli(base, head)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("[stale_base]", result.stdout)

    def test_cli_current_head_has_no_stale_base_fail(self):
        head = self.branch_with("current-cli", self.main)
        result = self.run_cli(self.main, head)
        self.assertNotIn("[stale_base]", result.stdout)
        self.assertIn("stale_base: merge-base == current main",
                      result.stdout)

    def push_sync_merge_shape(self):
        """Merged sync on the target main, as the push run sees it.

        Target main already carries a prior sync merge; the new
        sync merge commit is HEAD, so the workflow fallback base
        HEAD~1 is the previous target tip and the derived non-base
        parent is the source main tip. merge-base(source tip,
        previous target tip) is the last-synced ancestor, never
        the previous target tip, and a push event carries no
        pull_request head/base repo facts (head repo None). That
        shape failed stale_base on the target main push run even
        though the merge had already landed and passed as a PR.
        Returns (previous_target_tip, sync_merge_head).
        """
        base, head = self.sync_shape()
        self.git("checkout", "-q", "-b", "sync-merged", base)
        self.git("merge", "-q", "--no-ff", "--no-edit", head)
        return base, self.sha("HEAD")

    def test_push_sync_merge_skips_only_stale_base(self):
        # Regression: push to main after a sync merge must not
        # rerun the pre-merge stale_base PR check against HEAD~1.
        base, merged = self.push_sync_merge_shape()
        self.assertEqual(self.sha("HEAD"), merged)
        # CI passes no --head: HEAD is the landed sync merge and
        # base is its first parent (HEAD~1), so the derived
        # non-base parent is the source tip. Judged as a
        # pull_request that shape still fails closed: no PR facts
        # on a push payload can verify a sync (head repo None).
        gate = self.stale_fails(base, event_name="pull_request")
        self.assertTrue(any("[stale_base]" in f
                            and "head repo None" in f
                            for f in gate.fails), gate.fails)
        # On push, stale_base alone is skipped, named in a note.
        gate = self.stale_fails(base, event_name="push")
        self.assertEqual(gate.fails, [], gate.fails)
        self.assertTrue(any("stale_base: skipped on push" in n
                            for n in gate.notes), gate.notes)
        # Every other check still runs on push: the full gate on
        # this minimal tree fails other checks, never stale_base.
        full = gate_mod.Gate(self.root, CFG)
        full.run(base, None, {}, event_name="push")
        self.assertFalse(any("[stale_base]" in f
                             for f in full.fails), full.fails)
        self.assertTrue(full.fails, "other checks must still run")
        self.assertTrue(any("broken-styles:" in n
                            for n in full.notes), full.notes)
        # CLI wiring: explicit event, and the runner env fallback
        # for a workflow that predates the flag.
        for extra, env_extra in (
                (("--event-name", "push"), None),
                ((), {"GITHUB_EVENT_NAME": "push"})):
            result = self.run_cli(base, None, *extra,
                                  env_extra=env_extra)
            self.assertNotIn("[stale_base]", result.stdout)
            self.assertIn("stale_base: skipped on push",
                          result.stdout)

    def test_stale_feature_pr_still_fails_on_pull_request(self):
        # The push skip must not weaken the pre-merge check: a
        # feature branch cut from old main still blocks its PR.
        head = self.branch_with("stale-pr-event", self.old_main)
        gate = self.stale_fails(self.main, head,
                                event_name="pull_request")
        self.assertTrue(any("[stale_base]" in f
                            for f in gate.fails), gate.fails)
        result = self.run_cli(self.main, head,
                              "--event-name", "pull_request")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("[stale_base]", result.stdout)
        # Only the exact push event skips; anything else is judged.
        for event in ("workflow_dispatch", "Push", ""):
            gate = self.stale_fails(self.main, head,
                                    event_name=event)
            self.assertTrue(any("[stale_base]" in f
                                for f in gate.fails),
                            (event, gate.fails))

    def test_fake_sync_still_fails_on_pull_request(self):
        # A sync claim with wrong facts on a pull_request fails,
        # push skip or not: the skip is keyed to the runner event,
        # never to a label, flag, or claimed sync shape.
        base, head = self.sync_shape()
        fake = dict(SYNC_OK, head_ref="fix/sync-please",
                    labels=["sync"])
        gate = self.stale_fails(base, head, fake,
                                event_name="pull_request")
        self.assertTrue(any("[stale_base]" in f
                            and "sync exemption not verified" in f
                            for f in gate.fails), gate.fails)
        result = self.run_cli(
            base, head, "--event-name", "pull_request",
            "--sync-exemption=true",
            "--head-repo", "someone/monkey-bot",
            "--head-ref", "main",
            "--base-repo", "monkey1923/monkey-bot",
            "--base-ref", "main")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("[stale_base]", result.stdout)
        # The exact verified sync still passes on pull_request.
        gate = self.stale_fails(base, head, dict(SYNC_OK),
                                event_name="pull_request")
        self.assertEqual(gate.fails, [], gate.fails)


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
        # Both triggers run the gate, and the runner sets
        # GITHUB_EVENT_NAME on each, which the gate reads when no
        # --event-name flag is passed: a push to main skips only
        # the pre-merge stale_base check, pull_request runs keep
        # it, sync exemption included. (The shipped workflow
        # passes no flag; the CLI env fallback is covered by
        # test_push_sync_merge_skips_only_stale_base.)
        self.assertIn("pull_request:", wf)
        self.assertIn("push:", wf)
        self.assertIn("branches: [main]", wf)


if __name__ == "__main__":
    unittest.main()
