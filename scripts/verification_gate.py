#!/usr/bin/env python3
"""Enforceable verification gate (Beard, 2026-12-25).

One gate, eight checks, exit 1 blocks merge when wired as a REQUIRED
status check. Stdlib only, no network, deterministic.

  1. duplicate-nav    singleton nav labels + alias groups (Build ==
                      What's New) appear at most once per surface file;
                      no duplicate id / data-route / data-quick-action.
  2. old-styles       banned legacy tokens; no CSS selector defined
                      twice in one file (layered override = old+new
                      mash); no tail-override markers.
  3. clean-replace    old+new marker pairs never coexist in one file;
                      a PR that adds a stylesheet/component must delete
                      or modify its superseded counterpart (diff mode);
                      no duplicate top-level def/class in one module.
  4. parity-stamp     release-train.json present, stamp ALU-YYYY.MM.DD.N,
                      build-info emitters reference stamp+releaseTrain,
                      manifest commit for this universe is a full SHA.
  5. routine-isolation forbidden taps (Train Now, exit OK, Back on
                      unknown/HUD), required guards present (return-to-
                      HUD, destination proof, single-slot lock, Cancel-
                      only exit), alliance routines declare recovery.
  6. whats-new-fresh  What's New auto-updates by default on every
                      universe/platform: NO What's New toggle/opt-in/
                      prompt-only option anywhere; a dated entry must
                      exist per universe and its newest date must be
                      within 1 day of the release-train stamp date
                      (stale What's New blocks merge).
  7. broken-styles    CSS syntax validity (unbalanced braces,
                      unclosed comment/string) in css_globs + inline
                      <style>; every local stylesheet <link> resolves
                      to a shipped file; var(--x) without fallback is
                      defined for the page that uses it (allowlist
                      only for JS-set vars). Screenshot/overlap: a
                      diff vs --base touching UI files must add a
                      fresh qa/screenshot-evidence.json entry covering
                      each touched UI file (desktop+mobile shots,
                      sha256 matching the committed images, overlap
                      verdict pass, base_ref an ancestor of HEAD);
                      missing/stale/hash-mismatch blocks merge. The
                      evidence is author-committed, not CI-rendered.
                      Data-only What's New updates are carved out of
                      the screenshot requirement only (see
                      screenshot_evidence_data_only): whats-new.json,
                      and logos-whatsnew.js when the diff vs the
                      merge-base touches nothing but its WHATS_NEW
                      data literal. Any rendering/CSS/logo change in
                      that file is a real UI change and still needs
                      evidence; broken-styles and every other check
                      still scan both files as before.
  8. stale_base       no stale base, ever: merge-base(PR head,
                      current main) must equal current main, i.e. the
                      PR head must contain the current main tip --
                      or the merge must advance the base to the head
                      exactly (sync shape, below). A branch cut from
                      an older main FAILS named stale_base until
                      recut/rebased onto current main; unresolvable
                      base/head or no merge-base fails closed.
                      Sync exemption, exact shape only: the one
                      cross-repo main-to-main sync (head repo
                      AntonioRose-design/monkey-bot branch main,
                      base repo monkey1923/monkey-bot branch main)
                      diverges from its base by the target's own
                      prior sync merge commits, so merge-base !=
                      base tip forever and a tip-containment-only
                      rule deadlocks every sync after the first.
                      It passes only when ALL hold: the workflow
                      passes the sync flag/context (GATE_* env from
                      the workflow, or the Actions event payload
                      when the workflow predates the flag; a PR
                      label never counts), the gate verifies the
                      flag against the exact head/base repo+branch
                      facts instead of trusting it, the merge-base
                      (last-synced ancestor) is in both the head
                      and base chains, the head advances strictly
                      past that last-synced ancestor (staleness is
                      judged against last-synced, not the base
                      tip), and merging head into base is clean and
                      yields exactly head's tree. Fake sync label,
                      fork head, wrong branch/repo, old head, a
                      stale feature PR, target-only content, or a
                      conflicting merge all FAIL stale_base.
                      The data-only What's New
                      carve-out is screenshot-evidence only and
                      never exempts a stale base. The pull_request
                      checkout HEAD is GitHub's merge commit, which
                      already contains main and would hide staleness,
                      so with no explicit --head the gate derives
                      the PR head as the merge commit's non-base
                      parent; CI may also pass --head explicitly.
                      Main moving after the gate runs is caught only
                      by a rerun / strict up-to-date branch rule.
                      Push events skip stale_base only: it is a
                      pre-merge pull_request check, and after a
                      merge lands on main the push run has no
                      pull_request head/base repo facts (head repo
                      None) and falls back to base HEAD~1, so a
                      landed sync merge reads as merge-base !=
                      previous main tip and fails a merge that
                      already passed as a PR. On push every other
                      check still runs against that base; on
                      pull_request stale_base blocks exactly as
                      above, sync exemption included. The event
                      name is runner-supplied (GITHUB_EVENT_NAME,
                      or --event-name when a workflow passes
                      github.event_name explicitly); a PR
                      label or sync flag never manufactures a skip,
                      and any event other than exact "push" is
                      judged, never skipped.

Usage:
  verification_gate.py --root . --config verification-gate.json
  verification_gate.py --root . --config cfg.json --base origin/main
  verification_gate.py --root . --config cfg.json --base <main-sha> --head <pr-head-sha> --event-name pull_request
Exit: 0 pass, 1 fail (block merge), 2 config/usage error (also block).
"""
from __future__ import annotations
import argparse, ast, hashlib, json, os, re, subprocess, sys
from collections import Counter
from pathlib import Path, PurePosixPath

SURFACE_EXT = {".html", ".jsx", ".tsx", ".js", ".mjs"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "dist", "build"}

# The single exempt sync shape. Repo identifiers, not display names:
# staleness for this PR is judged against the last-synced ancestor
# (merge-base), never the base tip, which carries prior sync merges.
SYNC_HEAD_REPO = "AntonioRose-design/monkey-bot"
SYNC_BASE_REPO = "monkey1923/monkey-bot"
SYNC_BRANCH = "main"


def sync_context_from_env(env=None):
    """Workflow-passed sync flag + repo/branch facts, or None.

    Preferred: GATE_* env set by the verification-gate workflow from
    the Actions context. Fallback: the Actions event payload itself
    (GITHUB_EVENT_PATH + GITHUB_REPOSITORY), so a sync PR whose
    workflow predates the flag still carries runner-supplied facts.
    Either way the caller verifies every fact; PR labels are never
    read, so a fake "sync" label cannot manufacture an exemption.
    """
    env = os.environ if env is None else env
    if any(k in env for k in ("GATE_SYNC_EXEMPTION", "GATE_HEAD_REPO",
                              "GATE_HEAD_REF", "GATE_BASE_REPO",
                              "GATE_BASE_REF")):
        return {
            "flag": str(env.get("GATE_SYNC_EXEMPTION", "")).lower()
                    in ("true", "1", "yes"),
            "head_repo": env.get("GATE_HEAD_REPO") or None,
            "head_ref": env.get("GATE_HEAD_REF") or None,
            "base_repo": env.get("GATE_BASE_REPO") or None,
            "base_ref": env.get("GATE_BASE_REF") or None,
        }
    event_path = env.get("GITHUB_EVENT_PATH")
    if event_path:
        try:
            with open(event_path, encoding="utf-8") as fh:
                pr = json.load(fh).get("pull_request") or {}
            head, base = pr.get("head") or {}, pr.get("base") or {}
            return {
                # Runner context present; facts verified by caller.
                "flag": True,
                "head_repo": (head.get("repo") or {}).get("full_name"),
                "head_ref": head.get("ref"),
                "base_repo": (base.get("repo") or {}).get("full_name")
                             or env.get("GITHUB_REPOSITORY"),
                "base_ref": base.get("ref"),
            }
        except Exception:
            return {"flag": False, "head_repo": None, "head_ref": None,
                    "base_repo": None, "base_ref": None}
    return None

DEFAULTS = {
    "universe": "monkeybot",
    "surface_globs": ["app/static/*.html", "src/**/*.{jsx,tsx,js}", "public/**/*.html", "*.html"],
    "css_globs": ["app/static/*.css", "src/**/*.css", "public/**/*.css", "*.css"],
    "python_globs": ["app/**/*.py"],
    "singleton_labels": ["What's New", "Guide", "Pets", "Domination", "Social", "Messages"],
    "alias_groups": {"whats-new": ["What's New", "Whats New", "Open What's New", "Build", "Build Notes", "Release Notes"]},
    "banned_tokens": ["Field Journal", "Daily Command Checklist", "Star-up & Evolution Material Calculator", "LIVE SIM"],
    "old_new_pairs": [["Lounge", "Live Chat"], ["Build", "What's New"], ["FIELD GUIDE", "Guide"]],
    "css_duplicate_selector_max": 1,
    "manifest": "release-train.json",
    "build_info_emitters": ["app/build_info.py", "scripts/build-info.mjs", "write-build-info.mjs", "public/build-info.json"],
    "routine_required_symbols": ["prove_exit", "filter_tap_targets", "instance_screen_lock", "unknown_screen_no_back", "_dismiss_exit_prompt", "Cancel"],
    "occurrence_caps": [
        {"pattern": r'id="whatsNewButton"', "max_per_file": 1, "why": "exactly one What's New entry"},
        {"pattern": r"open-whats-new", "glob": "app/static/index.html", "max_per_file": 0, "why": "Quick Actions duplicate of top-bar What's New"},
        {"pattern": r"createElement\(['\"]button['\"]\)", "glob": "app/static/pwa.js", "max_per_file": 0, "why": "Build chip must be passive span, not a second What's New button"},
        {"pattern": r"keyevent 4|KEYCODE_BACK", "max_per_file": 0, "why": "no blind Android Back outside named allowlist", "allow_files": []},
    ],
    "important_max_per_file": 0,
    "routine_forbidden": [
        {"pattern": r"tap[^\n]{0,60}Train Now", "why": "Train Now is a diamond spend"},
        {"pattern": r"(tap|click)[^\n]{0,60}exit[^\n]{0,30}\bOK\b", "why": "exit prompt is Cancel-only"},
        {"pattern": r"press_back\s*\([^\n)]{0,60}(unknown|nest_overview)", "why": "no Back on unknown/HUD (opens exit prompt)"},
    ],
    "alliance_recovery_symbols": ["recover", "return_to_hud", "destination_proof"],
    "whats_new_max_stale_days": 1,
    "whats_new_universes": [],
    # broken-styles: vars set from JS at runtime (setProperty) have no
    # CSS definition; name them here explicitly, never blanket-allow.
    "css_var_allowlist": [],
    # Absolute stylesheet href prefix -> repo-relative directory.
    "stylesheet_link_roots": {"/static/": "app/static/"},
    "screenshot_evidence_manifest": "qa/screenshot-evidence.json",
    # UI files whose change requires screenshot/overlap evidence.
    # Empty = surface_globs + css_globs.
    "ui_globs": [],
    # Data-only files carved out of screenshot-evidence ONLY, as
    # {repo-relative path: kind}. Kinds: "json" (pure JSON data) and
    # "whats-new-literal" (only the WHATS_NEW data literal may differ
    # from the merge-base; rendering/CSS/logo bytes must be identical).
    # Unknown kinds fail closed (no carve-out). This never removes a
    # file from surface_globs/css_globs, so broken-styles, duplicate-
    # nav and old-styles still cover it.
    "screenshot_evidence_data_only": {},
    # Scoped to What's New itself: the Ant Legion game auto-update
    # setting and the launcher update mode are different features and
    # must not false-positive here; a What's New opt-out or a
    # prompt/manual update channel still blocks merge.
    "whats_new_toggle_patterns": [
        r"whats[-_ ]?new[^\n]{0,80}(toggle|opt[-_ ]?in|checkbox|switch)",
        r"(toggle|opt[-_ ]?in|checkbox|switch)[^\n]{0,80}whats[-_ ]?new",
        r"whatsNew(AutoUpdate|Enabled|OptIn)\s*[:=]\s*false",
        r"whats[-_ ]?new[^\n]{0,40}auto[-_ ]?update[^\n]{0,40}(prompt[-_ ]?only|opt[-_ ]?in|disabled|off\b)",
        r"updateChannel\s*[:=]\s*['\"](prompt|manual|opt-in|off)['\"]",
    ],
}

def expand_globs(root: Path, globs):
    out = set()
    for g in globs:
        # brace expansion for {jsx,tsx,js}
        m = re.search(r"\{([^}]+)\}", g)
        pats = [g[:m.start()] + o + g[m.end():] for o in m.group(1).split(",")] if m else [g]
        for p in pats:
            out.update(f for f in root.glob(p) if f.is_file()
                       and not (set(f.relative_to(root).parts) & SKIP_DIRS))
    return sorted(out)

def read(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace")

# Same literal the What's New generator rewrites (generate_whats_new.py:
# "only the WHATS_NEW data literal is rewritten; logos and rendering
# are untouched"). The carve-out proves that contract on the diff
# instead of trusting the filename.
_WHATS_NEW_LITERAL = re.compile(r"var WHATS_NEW = (\{.*?\});", re.DOTALL)

def data_only_change(kind, base_text, head_text):
    """True only when base->head is provably a data-only change.

    Fail closed: unknown kind, missing/unparseable payload, or any
    byte outside the data literal differing means NOT data-only, so
    screenshot evidence is still required.
    """
    if kind == "json":
        try:
            json.loads(base_text); json.loads(head_text)
        except Exception:
            return False
        return True
    if kind == "whats-new-literal":
        base_hits = _WHATS_NEW_LITERAL.findall(base_text)
        head_hits = _WHATS_NEW_LITERAL.findall(head_text)
        if len(base_hits) != 1 or len(head_hits) != 1:
            return False
        try:
            if not isinstance(json.loads(head_hits[0]), dict):
                return False
        except Exception:
            return False
        skeleton = lambda t: _WHATS_NEW_LITERAL.sub(
            "var WHATS_NEW = <data>;", t, count=1)
        return skeleton(base_text) == skeleton(head_text)
    return False

def css_syntax_errors(text):
    """Unbalanced braces / unclosed comment or string, line-labelled.

    Strings, comments and unquoted url(...) bodies are opaque: braces
    or quotes inside them (data URIs, content:"{") are not syntax.
    """
    errors, depth, i, n, line = [], 0, 0, len(text), 1
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1; i += 1; continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                errors.append(f"line {line}: unclosed CSS comment")
                break
            line += text.count("\n", i, end); i = end + 2; continue
        if c in "\"'":
            start, i, closed = line, i + 1, False
            while i < n:
                if text[i] == "\\":
                    i += 2; continue
                if text[i] == "\n":
                    break
                if text[i] == c:
                    closed = True; i += 1; break
                i += 1
            if not closed:
                errors.append(f"line {start}: unclosed CSS string")
            continue
        if text[i:i + 4].lower() == "url(":
            j = i + 4
            while j < n and text[j] in " \t":
                j += 1
            if j < n and text[j] not in "\"'":
                end = text.find(")", j)
                if end < 0:
                    errors.append(f"line {line}: unclosed url(...)")
                    break
                line += text.count("\n", i, end); i = end + 1; continue
            i += 4; continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth < 0:
                errors.append(f"line {line}: closing brace with no opening brace")
                depth = 0
        i += 1
    if depth > 0:
        errors.append(f"end of file: {depth} unclosed opening brace(s)")
    return errors

def _strip_css_comments(text):
    out, i, n = [], 0, len(text)
    while i < n:
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                break
            out.append(" "); i = end + 2; continue
        if text[i] in "\"'":
            j = i + 1
            while j < n and text[j] not in (text[i], "\n"):
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1]); i = j + 1; continue
        out.append(text[i]); i += 1
    return "".join(out)

def css_var_defs(text):
    clean = _strip_css_comments(text)
    return set(re.findall(r"(?:^|[;{])\s*(--[\w-]+)\s*:", clean, re.M)) | \
        set(re.findall(r"@property\s+(--[\w-]+)", clean))

def css_var_uses(text):
    """[(var, has_fallback)] for every var() in the CSS text."""
    clean = _strip_css_comments(text)
    return [(m.group(1), m.group(2) == ",")
            for m in re.finditer(r"var\(\s*(--[\w-]+)\s*(,|\))", clean)]

class Gate:
    def __init__(self, root, cfg):
        self.root, self.cfg, self.fails, self.notes = root, cfg, [], []
    def fail(self, check, msg): self.fails.append(f"[{check}] {msg}")
    def rel(self, p): return p.relative_to(self.root).as_posix()

    # 1 duplicate nav -------------------------------------------------
    def check_duplicate_nav(self):
        btn = re.compile(r"<(?:button|a|li)\b[^>]*>(.*?)</(?:button|a|li)>", re.I | re.S)
        attr = re.compile(r'\b(id|data-route|data-quick-action|data-nav)="([^"]+)"')
        for f in expand_globs(self.root, self.cfg["surface_globs"]):
            text = read(f)
            visible = [re.sub(r"<[^>]+>", " ", b).strip() for b in btn.findall(text)]
            visible = [re.sub(r"\s+", " ", v) for v in visible]
            for lab in self.cfg["singleton_labels"]:
                n = sum(1 for v in visible if v.lower() == lab.lower()
                        or v.lower().startswith(lab.lower() + " "))
                if n > 1:
                    self.fail("duplicate-nav", f"{self.rel(f)}: nav label {lab!r} x{n} (max 1)")
            for group, aliases in self.cfg["alias_groups"].items():
                hits = [v for v in visible if any(v.lower() == a.lower() or
                        v.lower().startswith(a.lower() + " ") for a in aliases)]
                # 'Build' alone only counts as alias when a whats-new alias also present
                if len(hits) > 1:
                    self.fail("duplicate-nav",
                              f"{self.rel(f)}: alias group {group!r} has {len(hits)} nav entries {hits} (max 1, old+new duplicate)")
            seen = Counter(f"{k}={v}" for k, v in attr.findall(text)
                           if not any(c in v for c in "+'`${}"))  # JS template, not a literal id
            for k, n in seen.items():
                if n > 1:
                    self.fail("duplicate-nav", f"{self.rel(f)}: duplicate {k} x{n}")

        for cap in self.cfg.get("occurrence_caps", []):
            globs = [cap["glob"]] if cap.get("glob") else self.cfg["surface_globs"] + self.cfg["python_globs"]
            for f in expand_globs(self.root, globs):
                if self.rel(f) in cap.get("allow_files", []):
                    continue
                n = len(re.findall(cap["pattern"], read(f)))
                if n > cap["max_per_file"]:
                    self.fail("duplicate-nav" if "Back" not in cap["why"] else "routine-isolation",
                              f"{self.rel(f)}: {cap['pattern']!r} x{n} (max {cap['max_per_file']}: {cap['why']})")

    # 2 old styles ----------------------------------------------------
    def check_old_styles(self):
        files = expand_globs(self.root, self.cfg["surface_globs"] + self.cfg["css_globs"])
        for f in files:
            text = read(f)
            for tok in self.cfg["banned_tokens"]:
                if tok.lower() in text.lower():
                    self.fail("old-styles", f"{self.rel(f)}: banned legacy token {tok!r} still shipped")
            if re.search(r"/\*\s*(tail override|override layer|patch layer)", text, re.I):
                self.fail("old-styles", f"{self.rel(f)}: tail-override layer marker (clean-replace, do not layer)")
        for f in expand_globs(self.root, self.cfg["surface_globs"]):
            text = read(f)
            n_imp = text.count("!important")
            if n_imp > self.cfg.get("important_max_per_file", 0):
                self.fail("old-styles", f"{self.rel(f)}: !important x{n_imp} (specificity escalation over layered sheets)")
            for block in re.findall(r"<style\b[^>]*>(.*?)</style>", text, re.I | re.S):
                sels = Counter(x.strip() for x in re.findall(r"(?m)^\s*([.#][\w-]+(?:[^{,\n]*?)?)\s*\{", block))
                for sel, n in sels.items():
                    if n > self.cfg["css_duplicate_selector_max"]:
                        self.fail("old-styles", f"{self.rel(f)} inline <style>: selector {sel!r} x{n} (layered old+new)")
        sel_re = re.compile(r"(?m)^\s*([.#][\w-]+(?:[^{,\n]*?)?)\s*\{")
        for f in expand_globs(self.root, self.cfg["css_globs"]):
            # strip @media blocks' inner selectors counted with context is
            # over-engineering; exact same selector text twice = layering
            sels = Counter(s.strip() for s in sel_re.findall(read(f))
                           if not s.strip().startswith("@"))
            for sel, n in sels.items():
                if n > self.cfg["css_duplicate_selector_max"]:
                    self.fail("old-styles",
                              f"{self.rel(f)}: selector {sel!r} defined x{n} (layered old+new; replace in place)")

    # 3 clean replace -------------------------------------------------
    def check_clean_replace(self, base=None):
        for f in expand_globs(self.root, self.cfg["surface_globs"] + self.cfg["css_globs"]):
            text = read(f)
            for old, new in self.cfg["old_new_pairs"]:
                # word-boundary, case-sensitive for short tokens like Build
                if re.search(rf"\b{re.escape(old)}\b", text) and new.lower() in text.lower():
                    # Build+What's New only in nav context handled in check 1;
                    # here flag coexistence anywhere except comments/docs
                    if old == "Build":
                        continue
                    self.fail("clean-replace",
                              f"{self.rel(f)}: old {old!r} and new {new!r} coexist (delete superseded)")
        for f in expand_globs(self.root, self.cfg["python_globs"]):
            try: tree = ast.parse(read(f))
            except SyntaxError as e:
                self.fail("clean-replace", f"{self.rel(f)}: syntax error {e}"); continue
            names = Counter(n.name for n in tree.body
                            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
            for name, n in names.items():
                if n > 1:
                    self.fail("clean-replace", f"{self.rel(f)}: top-level {name!r} defined x{n}")
        if base:
            try:
                diff = subprocess.run(["git", "-C", str(self.root), "diff", "--name-status",
                                       f"{base}...HEAD"], capture_output=True, text=True, timeout=30)
                if diff.returncode == 0:
                    added = [l.split("\t")[-1] for l in diff.stdout.splitlines() if l.startswith("A\t")]
                    removed = [l.split("\t")[-1] for l in diff.stdout.splitlines() if l.startswith("D\t")]
                    for a in added:
                        if a.endswith((".css", ".jsx", ".tsx")) and not removed:
                            self.fail("clean-replace",
                                      f"PR adds {a} but deletes nothing (superseded file must be removed, not layered)")
                else:
                    self.notes.append(f"diff vs {base} unavailable: {diff.stderr.strip()[:120]}")
            except Exception as e:
                self.notes.append(f"diff check skipped: {e}")

    # 4 parity stamp --------------------------------------------------
    def check_parity_stamp(self):
        mp = self.root / self.cfg["manifest"]
        if not mp.is_file():
            self.fail("parity-stamp", f"{self.cfg['manifest']} missing (no train, no merge)")
            return
        try: man = json.loads(read(mp))
        except Exception as e:
            self.fail("parity-stamp", f"manifest unreadable: {e}"); return
        stamp = man.get("stamp", "")
        if not re.fullmatch(r"ALU-\d{4}\.\d{2}\.\d{2}\.\d+", stamp or ""):
            self.fail("parity-stamp", f"stamp {stamp!r} != ALU-YYYY.MM.DD.N")
        uni = man.get("universes", {}).get(self.cfg["universe"], {})
        if not re.fullmatch(r"[0-9a-f]{40}", uni.get("commit", "")):
            self.fail("parity-stamp", f"manifest commit for {self.cfg['universe']} is not a full SHA")
        emitters = [self.root / e for e in self.cfg["build_info_emitters"] if (self.root / e).is_file()]
        if not emitters:
            self.fail("parity-stamp", "no build-info emitter found (stamp cannot reach any surface)")
        for e in emitters:
            t = read(e)
            for field in ("stamp", "releaseTrain"):
                if field not in t:
                    self.fail("parity-stamp", f"{self.rel(e)}: emitter does not emit {field!r}")

    # 5 routine isolation ---------------------------------------------
    def check_routine_isolation(self):
        files = expand_globs(self.root, self.cfg["python_globs"])
        if not files:
            self.notes.append("routine-isolation: no python routines in this repo (web-only surface)")
            return
        blob = {f: read(f) for f in files}
        joined = "\n".join(blob.values())
        for sym in self.cfg["routine_required_symbols"]:
            if sym not in joined:
                self.fail("routine-isolation", f"required guard symbol {sym!r} not found in routines")
        for rule in self.cfg["routine_forbidden"]:
            for f, t in blob.items():
                for m in re.finditer(rule["pattern"], t, re.I):
                    line = t[:m.start()].count("\n") + 1
                    # allow guard/test code that names the forbidden thing to refuse it
                    ctx = t[max(0, m.start()-200):m.start()+200].lower()
                    if any(w in ctx for w in ("forbid", "refus", "never", "blocked", "guard")):
                        continue
                    self.fail("routine-isolation", f"{self.rel(f)}:{line}: {rule['why']}")
        for f, t in blob.items():
            if "alliance" in f.name.lower() and "def " in t:
                if not any(s in t for s in self.cfg["alliance_recovery_symbols"]):
                    self.fail("routine-isolation",
                              f"{self.rel(f)}: alliance routine has no recovery/return-to-HUD (one bad screen must not poison the rest)")


    # 6 what's new freshness / auto-update default ------------------
    def check_whats_new_fresh(self):
        import datetime
        files = expand_globs(self.root, self.cfg["surface_globs"] + self.cfg["python_globs"])
        extra = [f for f in self.root.rglob("*") if f.is_file()
                 and re.search(r"whats[-_]?new|changelog|release[-_]?notes", f.name, re.I)
                 and not (set(f.relative_to(self.root).parts) & SKIP_DIRS)]
        files = sorted(set(files) | set(extra))
        dates = []
        for f in files:
            text = read(f)
            for pat in self.cfg.get("whats_new_toggle_patterns", []):
                if re.search(pat, text, re.I):
                    self.fail("whats-new-fresh",
                              f"{self.rel(f)}: What's New opt-out found "
                              f"({pat!r}) - auto-update is default, no option")
            is_wn = bool(re.search(r"whats[-_]?new|changelog|release[-_]?notes", f.name, re.I)) \
                or "what's new" in text.lower() or "whatsnew" in text.lower()
            if is_wn:
                for y, m, d in re.findall(r"\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b", text):
                    try: dates.append(datetime.date(int(y), int(m), int(d)))
                    except ValueError: pass
        stamp_date = None
        mp = self.root / self.cfg["manifest"]
        if mp.is_file():
            try:
                s = json.loads(read(mp)).get("stamp", "")
                m = re.fullmatch(r"ALU-(\d{4})\.(\d{2})\.(\d{2})\.\d+", s or "")
                if m: stamp_date = datetime.date(*map(int, m.groups()))
            except Exception: pass
        max_stale = self.cfg.get("whats_new_max_stale_days", 1)
        if not dates:
            self.fail("whats-new-fresh",
                      "no dated What's New entry found (freshness unprovable = stale = blocked)")
        elif stamp_date and (stamp_date - max(dates)).days > max_stale:
            self.fail("whats-new-fresh",
                      f"newest What's New entry {max(dates)} is "
                      f"{(stamp_date - max(dates)).days}d behind release-train "
                      f"stamp {stamp_date} (stale What's New blocks merge; auto-update it)")
        # Per-universe: one fresh universe must not mask a stale sibling.
        universes = self.cfg.get("whats_new_universes", [])
        if universes:
            wn_path = self.root / "app" / "static" / "whats-new.json"
            try:
                wn = json.loads(read(wn_path)) if wn_path.is_file() else {}
            except Exception:
                wn = {}
            for universe in universes:
                entries = wn.get(universe, [])
                udates = []
                for entry in entries:
                    m = re.fullmatch(r"(20\d{2})-(\d{2})-(\d{2})",
                                     str(entry.get("date", "")))
                    if m:
                        try: udates.append(datetime.date(*map(int, m.groups())))
                        except ValueError: pass
                if not udates:
                    self.fail("whats-new-fresh",
                              f"{universe}: no dated What's New entry "
                              f"(freshness unprovable = stale = blocked)")
                elif stamp_date and (stamp_date - max(udates)).days > max_stale:
                    self.fail("whats-new-fresh",
                              f"{universe}: newest What's New entry {max(udates)} is "
                              f"{(stamp_date - max(udates)).days}d behind release-train "
                              f"stamp {stamp_date} (stale What's New blocks merge)")

    # 7 broken styles + screenshot/overlap evidence ------------------
    def _resolve_stylesheet(self, html_file, href):
        """Repo path for a local stylesheet href, or None if missing."""
        path = href.split("?")[0].split("#")[0]
        candidates = []
        if path.startswith("/"):
            candidates.append(self.root / path.lstrip("/"))
            for prefix, mapped in self.cfg.get("stylesheet_link_roots", {}).items():
                if path.startswith(prefix):
                    candidates.append(self.root / mapped / path[len(prefix):])
        else:
            candidates.append(html_file.parent / path)
        for cand in candidates:
            cand = cand.resolve()
            try:
                cand.relative_to(self.root.resolve())
            except ValueError:
                continue
            if cand.is_file():
                return cand
        return None

    def check_broken_styles(self, base=None):
        css_files = expand_globs(self.root, self.cfg["css_globs"])
        surface = expand_globs(self.root, self.cfg["surface_globs"])
        html_files = [f for f in surface if f.suffix == ".html"]
        allow = set(self.cfg.get("css_var_allowlist", []))
        css_text = {f: read(f) for f in css_files}
        inline, attrs = {}, {}
        for f in html_files:
            text = read(f)
            inline[f] = re.findall(r"<style\b[^>]*>(.*?)</style>", text, re.I | re.S)
            attrs[f] = [a or b for a, b in
                        re.findall(r'style\s*=\s*"([^"]*)"|style\s*=\s*\'([^\']*)\'', text)]
        # (1) CSS syntax validity
        n_blocks = 0
        for f, text in css_text.items():
            for err in css_syntax_errors(text):
                self.fail("broken-styles", f"{self.rel(f)}: {err}")
        for f, blocks in inline.items():
            for idx, block in enumerate(blocks, 1):
                n_blocks += 1
                for err in css_syntax_errors(block):
                    self.fail("broken-styles",
                              f"{self.rel(f)} inline <style> #{idx}: {err}")
        # (2) stylesheet links resolve; remember each page's sheets
        linked, n_links = {}, 0
        for f in html_files:
            linked[f] = []
            for tag in re.findall(r"<link\b[^>]*>", read(f), re.I):
                rel_m = re.search(r'rel\s*=\s*"([^"]*)"', tag, re.I)
                href_m = re.search(r'href\s*=\s*"([^"]*)"', tag, re.I)
                if not rel_m or "stylesheet" not in rel_m.group(1).lower() or not href_m:
                    continue
                href = href_m.group(1).strip()
                if re.match(r"(https?:)?//|^data:", href) or any(c in href for c in "{}${}"):
                    continue
                n_links += 1
                target = self._resolve_stylesheet(f, href)
                if target is None:
                    self.fail("broken-styles",
                              f"{self.rel(f)}: stylesheet {href!r} does not "
                              f"resolve to a shipped file (broken styles)")
                elif target not in linked[f]:
                    linked[f].append(target)
        # (3) var(--x) without fallback must be defined for its page
        global_defs = set(allow)
        for text in css_text.values():
            global_defs |= css_var_defs(text)
        for f in html_files:
            for block in inline[f] + attrs[f]:
                global_defs |= css_var_defs(block)
        n_uses = 0
        def check_uses(label, texts, defs):
            nonlocal n_uses
            seen = set()
            for text in texts:
                for var, has_fallback in css_var_uses(text):
                    n_uses += 1
                    if not has_fallback and var not in defs and var not in seen:
                        seen.add(var)
                        self.fail("broken-styles",
                                  f"{label}: var({var}) has no fallback and "
                                  f"{var} is not defined in shipped CSS for "
                                  f"this page (allowlist it only if JS sets it)")
        linked_anywhere = set()
        for f in html_files:
            page_defs = set(allow)
            for block in inline[f] + attrs[f]:
                page_defs |= css_var_defs(block)
            sheet_texts = []
            for sheet in linked[f]:
                linked_anywhere.add(sheet)
                text = css_text.get(sheet) or read(sheet)
                sheet_texts.append(text)
                page_defs |= css_var_defs(text)
            check_uses(self.rel(f), inline[f] + attrs[f] + sheet_texts, page_defs)
        for f, text in css_text.items():
            if f.resolve() not in {p.resolve() for p in linked_anywhere}:
                check_uses(self.rel(f), [text], global_defs)
        for f in surface:
            if f.suffix in (".js", ".mjs", ".jsx", ".tsx"):
                check_uses(self.rel(f), [read(f)], global_defs)
        self.notes.append(
            f"broken-styles: {len(css_files)} css files, {n_blocks} inline "
            f"<style> blocks, {n_links} stylesheet links, {n_uses} var() "
            f"uses checked, {len(allow)} JS-set vars allowlisted")
        self._check_screenshot_evidence(base)

    def _check_screenshot_evidence(self, base):
        if not base:
            self.notes.append("screenshot-evidence: no --base, diff check "
                              "not run (CI passes the PR base)")
            return
        diff = subprocess.run(
            ["git", "-C", str(self.root), "diff", "--name-status",
             f"{base}...HEAD"], capture_output=True, text=True, timeout=30)
        if diff.returncode != 0:
            self.fail("screenshot-evidence",
                      f"diff vs {base} unavailable ({diff.stderr.strip()[:120]}); "
                      f"UI-change evidence unprovable = blocked")
            return
        ui_globs = self.cfg.get("ui_globs") or \
            self.cfg["surface_globs"] + self.cfg["css_globs"]
        def is_ui(path):
            return any(PurePosixPath(path).match(g) for g in ui_globs)
        changed, deleted = [], []
        for line in diff.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            if parts[0].startswith("D"):
                deleted.append(parts[-1])
            else:
                changed.append((parts[0], parts[-1]))
        ui_changed = [p for _s, p in changed if is_ui(p)]
        # Data-only What's New carve-out (screenshot-evidence only):
        # prove against the merge-base -- the same point the
        # three-dot diff measures from -- that nothing but data
        # changed. Anything unprovable stays a UI change.
        data_only = self.cfg.get("screenshot_evidence_data_only") or {}
        exempted = []
        candidates = [(s, p) for s, p in changed if p in data_only]
        if candidates:
            mb = subprocess.run(
                ["git", "-C", str(self.root), "merge-base", base, "HEAD"],
                capture_output=True, text=True, timeout=30)
            merge_base = mb.stdout.strip() if mb.returncode == 0 else ""
            for status, path in candidates:
                if status != "M" or not merge_base:
                    continue
                show_base = subprocess.run(
                    ["git", "-C", str(self.root), "show",
                     f"{merge_base}:{path}"],
                    capture_output=True, text=True, timeout=30)
                head_file = self.root / path
                if show_base.returncode != 0 or not head_file.is_file():
                    continue
                if data_only_change(data_only[path], show_base.stdout,
                                    read(head_file)):
                    exempted.append(path)
        if exempted:
            ui_changed = [p for p in ui_changed if p not in exempted]
        if not ui_changed:
            if exempted:
                self.notes.append(
                    "screenshot-evidence: diff touches only data-only "
                    f"What's New files {sorted(exempted)}, no evidence "
                    "required (broken-styles still checked them)")
            else:
                self.notes.append("screenshot-evidence: diff touches no UI "
                                  "files, no evidence required")
            return
        manifest_rel = self.cfg.get("screenshot_evidence_manifest",
                                    "qa/screenshot-evidence.json")
        manifest = self.root / manifest_rel
        entries = []
        if manifest.is_file():
            try:
                entries = json.loads(read(manifest)).get("entries", [])
            except Exception as e:
                self.fail("screenshot-evidence",
                          f"{manifest_rel} unreadable: {e}")
        # Fresh entries only: an entry already in the base manifest is
        # stale evidence for this diff, however valid it once was.
        base_entries = set()
        show = subprocess.run(
            ["git", "-C", str(self.root), "show", f"{base}:{manifest_rel}"],
            capture_output=True, text=True, timeout=30)
        if show.returncode == 0:
            try:
                base_entries = {json.dumps(e, sort_keys=True) for e in
                                json.loads(show.stdout).get("entries", [])}
            except Exception:
                pass
        fresh = [e for e in entries if isinstance(e, dict)
                 and json.dumps(e, sort_keys=True) not in base_entries]
        def entry_errors(entry):
            errs = []
            if entry.get("overlap") != "pass":
                errs.append(f"overlap verdict {entry.get('overlap')!r} != 'pass'")
            if not entry.get("page"):
                errs.append("no page named")
            base_ref = str(entry.get("base_ref", ""))
            if not re.fullmatch(r"[0-9a-f]{40}", base_ref):
                errs.append("base_ref is not a full commit SHA "
                            "(stale evidence unprovable)")
            else:
                anc = subprocess.run(
                    ["git", "-C", str(self.root), "merge-base",
                     "--is-ancestor", base_ref, "HEAD"],
                    capture_output=True, timeout=30)
                if anc.returncode != 0:
                    errs.append(f"base_ref {base_ref[:12]} is not an "
                                f"ancestor of HEAD (stale evidence)")
            shots = entry.get("screenshots", [])
            for viewport in ("desktop", "mobile"):
                shot = next((s for s in shots
                             if s.get("viewport") == viewport), None)
                if shot is None:
                    errs.append(f"no {viewport} screenshot")
                    continue
                img = (self.root / str(shot.get("path", ""))).resolve()
                try:
                    img.relative_to(self.root.resolve())
                    inside = True
                except ValueError:
                    inside = False
                if not inside or img.suffix.lower() not in \
                        (".png", ".jpg", ".jpeg", ".webp") \
                        or not img.is_file() or img.stat().st_size == 0:
                    errs.append(f"{viewport} screenshot {shot.get('path')!r} "
                                f"missing or empty")
                    continue
                digest = hashlib.sha256(img.read_bytes()).hexdigest()
                if digest != str(shot.get("sha256", "")).lower():
                    errs.append(f"{viewport} screenshot {shot.get('path')} "
                                f"sha256 mismatch (image changed after "
                                f"the overlap verdict)")
            return errs
        valid = []
        for entry in fresh:
            errs = entry_errors(entry)
            if errs:
                self.fail("screenshot-evidence",
                          f"{manifest_rel} entry for "
                          f"{entry.get('page')!r}: " + "; ".join(errs))
            else:
                valid.append(entry)
        for path in ui_changed:
            if not any(path in [str(f).replace("\\", "/")
                                for f in e.get("files", [])] for e in valid):
                self.fail("screenshot-evidence",
                          f"UI file {path} changed with no fresh valid "
                          f"screenshot/overlap evidence in {manifest_rel} "
                          f"(add an entry: page, files, base_ref, overlap "
                          f"'pass', desktop+mobile screenshots with sha256)")
        self.notes.append(
            f"screenshot-evidence: {len(ui_changed)} UI files changed, "
            f"{len(valid)} fresh valid entries"
            + (f", data-only exempted {sorted(exempted)}" if exempted
               else ""))


    # 8 stale base ----------------------------------------------------
    def check_stale_base(self, base=None, head=None, sync=None,
                         event_name=None):
        """No stale base: PR head must contain the current main tip.

        base is the current main head (CI: pull_request.base.sha);
        head is the PR head (CI: pull_request.head.sha, NOT the
        merge-commit checkout HEAD). Pass iff
        merge-base(head, base) == base, or the exact sync exemption:
        workflow flag/context present AND verified head
        AntonioRose-design/monkey-bot:main into base
        monkey1923/monkey-bot:main, merge-base (last-synced
        ancestor) in both chains, head strictly past it, and the
        merge clean landing exactly on head's tree. The flag alone
        is never trusted and labels never count. Anything
        unprovable fails closed. No carve-out: data-only What's New
        changes are exempt from screenshot evidence only, never
        from this. sync=None reads the workflow context from env;
        pass sync={} for no context (tests, manual runs).
        event_name is the runner event: exact "push" skips this
        pre-merge check only (the merge already landed on main;
        the push payload carries no pull_request repo facts and
        the base fallback HEAD~1 makes a landed sync merge read
        stale). Every other check still runs on push, and every
        other event, pull_request included, is judged as above.
        """
        if event_name == "push":
            self.notes.append(
                "stale_base: skipped on push event (pre-merge "
                "pull_request check; merge already landed on main, "
                "other checks still run)")
            return
        if not base:
            self.notes.append("stale_base: no --base, check not run "
                              "(CI passes the current main SHA)")
            return
        head_explicit = head is not None
        head = head or "HEAD"
        def git(*args):
            return subprocess.run(["git", "-C", str(self.root), *args],
                                  capture_output=True, text=True,
                                  timeout=30)
        resolved = {}
        for label, ref in (("base/main", base), ("head", head)):
            r = git("rev-parse", "--verify", f"{ref}^{{commit}}")
            sha = r.stdout.strip()
            if r.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", sha):
                self.fail("stale_base",
                          f"{label} {ref!r} unresolvable "
                          f"({r.stderr.strip()[:120]}); freshness "
                          f"unprovable = blocked, recut onto current main")
                return
            resolved[label] = sha
        base_sha, head_sha = resolved["base/main"], resolved["head"]
        if not head_explicit:
            # pull_request checkout: HEAD is GitHub's merge commit
            # (parents: base tip, PR head) and already contains main,
            # so checking HEAD itself would hide a stale branch.
            # Derive the real PR head as the non-base parent.
            r = git("rev-list", "--parents", "-n", "1", head_sha)
            parents = r.stdout.split()[1:] if r.returncode == 0 else []
            if len(parents) >= 2 and base_sha in parents:
                head_sha = next(x for x in parents if x != base_sha)
                self.notes.append(
                    f"stale_base: merge-commit checkout, PR head "
                    f"derived as non-base parent {head_sha[:12]}")
        r = git("merge-base", head_sha, base_sha)
        merge_base = r.stdout.strip()
        if r.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}",
                                                 merge_base):
            self.fail("stale_base",
                      f"no merge-base between head {head_sha[:12]} and "
                      f"current main {base_sha[:12]}; freshness "
                      f"unprovable = blocked, recut onto current main")
            return
        if merge_base == base_sha:
            self.notes.append(f"stale_base: merge-base == current main "
                              f"{base_sha[:12]}, head is current")
            return
        # Exact sync exemption. Base diverged from head only by its
        # prior sync merge commits, so merge-base (last-synced
        # ancestor) != base tip and tip-containment would deadlock
        # every sync after the first. Pass only the one verified
        # shape; every deviation is a named stale_base failure.
        if sync is None:
            sync = sync_context_from_env()
        sync = sync or {}
        reasons = []
        if not sync.get("flag"):
            reasons.append("no workflow sync flag/context")
        if sync.get("head_repo") != SYNC_HEAD_REPO:
            reasons.append(f"head repo {sync.get('head_repo')!r} != "
                           f"{SYNC_HEAD_REPO!r}")
        if sync.get("head_ref") != SYNC_BRANCH:
            reasons.append(f"head branch {sync.get('head_ref')!r} "
                           f"!= 'main'")
        if sync.get("base_repo") != SYNC_BASE_REPO:
            reasons.append(f"base repo {sync.get('base_repo')!r} != "
                           f"{SYNC_BASE_REPO!r}")
        if sync.get("base_ref") != SYNC_BRANCH:
            reasons.append(f"base branch {sync.get('base_ref')!r} "
                           f"!= 'main'")
        for label, sha in (("head", head_sha), ("base", base_sha)):
            r = git("merge-base", "--is-ancestor", merge_base, sha)
            if r.returncode != 0:
                reasons.append(f"last-synced {merge_base[:12]} not "
                               f"in {label} chain")
        if merge_base == head_sha:
            reasons.append("head does not advance past last-synced "
                           f"{merge_base[:12]} (old head)")
        r = git("rev-parse", "--verify", f"{head_sha}^{{tree}}")
        head_tree = r.stdout.strip()
        if r.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}",
                                                 head_tree):
            reasons.append(f"head {head_sha[:12]} tree unresolvable")
            merge_tree = ""
        else:
            r = git("merge-tree", "--write-tree", "--no-messages",
                    f"--merge-base={merge_base}", head_sha, base_sha)
            merge_tree = (r.stdout.splitlines() or [""])[0].strip()
            if r.returncode == 1:
                reasons.append("merge conflicts with base")
            elif r.returncode != 0:
                reasons.append("merge-tree unprovable "
                               f"(exit {r.returncode}: "
                               f"{r.stderr.strip()[:120]})")
            elif merge_tree != head_tree:
                reasons.append("merge tree != head tree: base "
                               "content is not in head")
        if not reasons:
            self.notes.append(
                f"stale_base: sync exemption verified "
                f"{SYNC_HEAD_REPO}:main -> {SYNC_BASE_REPO}:main, "
                f"last-synced {merge_base[:12]} in both chains, "
                f"head {head_sha[:12]} advances past it, merge "
                f"lands exactly on head tree; base {base_sha[:12]} "
                f"advances to head")
            return
        self.fail("stale_base",
                  f"merge-base {merge_base[:12]} != current main "
                  f"{base_sha[:12]} and sync exemption not verified "
                  f"({'; '.join(reasons)}): PR head "
                  f"{head_sha[:12]} was cut from a stale base; "
                  f"recut/rebase onto current main {base_sha[:12]} "
                  f"before merge (no stale base, no exceptions)")

    def run(self, base=None, head=None, sync=None, event_name=None):
        self.check_duplicate_nav(); self.check_old_styles()
        self.check_clean_replace(base); self.check_parity_stamp()
        self.check_routine_isolation(); self.check_whats_new_fresh()
        self.check_broken_styles(base)
        self.check_stale_base(base, head, sync,
                              event_name=event_name)
        return self.fails

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=".")
    ap.add_argument("--config", default="verification-gate.json")
    ap.add_argument("--base", default=None, help="current main SHA/ref: diff base and stale_base target")
    ap.add_argument("--head", default=None, help="PR head SHA (default HEAD; CI must pass pull_request.head.sha, not the merge commit)")
    ap.add_argument("--sync-exemption", nargs="?", const="true",
                    default=None,
                    help="workflow sync flag (true/false); verified "
                         "against --head-repo/--head-ref/--base-repo/"
                         "--base-ref, never trusted alone")
    ap.add_argument("--head-repo", default=None)
    ap.add_argument("--head-ref", default=None)
    ap.add_argument("--base-repo", default=None)
    ap.add_argument("--base-ref", default=None)
    ap.add_argument("--event-name", default=None,
                    help="runner event name (workflow passes "
                         "github.event_name); exact 'push' skips "
                         "only the pre-merge stale_base check, "
                         "every other check still runs. Defaults "
                         "to GITHUB_EVENT_NAME so a workflow that "
                         "predates the flag still reports its event")
    a = ap.parse_args(argv)
    event_name = a.event_name or os.environ.get("GITHUB_EVENT_NAME")
    sync = None
    if any(v is not None for v in (a.sync_exemption, a.head_repo,
                                   a.head_ref, a.base_repo,
                                   a.base_ref)):
        sync = {"flag": str(a.sync_exemption).lower()
                        in ("true", "1", "yes"),
                "head_repo": a.head_repo, "head_ref": a.head_ref,
                "base_repo": a.base_repo, "base_ref": a.base_ref}
    root = Path(a.root).resolve()
    cfg = dict(DEFAULTS)
    cp = Path(a.config)
    if not cp.is_absolute(): cp = root / cp
    if cp.is_file():
        try: cfg.update(json.loads(read(cp)))
        except Exception as e:
            print(f"::error::verification-gate config unreadable: {e}"); return 2
    else:
        print(f"::error::verification-gate config missing: {cp} (gate is not optional)")
        return 2
    gate = Gate(root, cfg)
    fails = gate.run(a.base, a.head, sync, event_name=event_name)
    for n in gate.notes: print(f"note: {n}")
    if fails:
        print(f"VERIFICATION GATE: FAIL ({len(fails)}) - merge blocked")
        for f in fails: print(f"::error::{f}")
        return 1
    print("VERIFICATION GATE: PASS - duplicate-nav, old-styles, clean-replace, parity-stamp, routine-isolation, whats-new-fresh, broken-styles, screenshot-evidence, stale_base")
    return 0

if __name__ == "__main__":
    sys.exit(main())
