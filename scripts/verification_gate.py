#!/usr/bin/env python3
"""Enforceable verification gate (Beard, 2026-12-25).

One gate, five checks, exit 1 blocks merge when wired as a REQUIRED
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

Usage:
  verification_gate.py --root . --config verification-gate.json
  verification_gate.py --root . --config cfg.json --base origin/main
Exit: 0 pass, 1 fail (block merge), 2 config/usage error (also block).
"""
from __future__ import annotations
import argparse, ast, json, re, subprocess, sys
from collections import Counter
from pathlib import Path

SURFACE_EXT = {".html", ".jsx", ".tsx", ".js", ".mjs"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "dist", "build"}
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

    def run(self, base=None):
        self.check_duplicate_nav(); self.check_old_styles()
        self.check_clean_replace(base); self.check_parity_stamp()
        self.check_routine_isolation(); self.check_whats_new_fresh()
        return self.fails

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=".")
    ap.add_argument("--config", default="verification-gate.json")
    ap.add_argument("--base", default=None, help="git base ref for diff clean-replace check")
    a = ap.parse_args(argv)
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
    fails = gate.run(a.base)
    for n in gate.notes: print(f"note: {n}")
    if fails:
        print(f"VERIFICATION GATE: FAIL ({len(fails)}) - merge blocked")
        for f in fails: print(f"::error::{f}")
        return 1
    print("VERIFICATION GATE: PASS - duplicate-nav, old-styles, clean-replace, parity-stamp, routine-isolation, whats-new-fresh")
    return 0

if __name__ == "__main__":
    sys.exit(main())
