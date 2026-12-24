"""Per-universe identity restyle: MonkeyBot amber fleet engine, Monkey
Emulator violet/cyan runtime. Execution-path tests: the module is run in
Node the way the pages load it, and the injected CSS is asserted."""
import json
import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"


def run_module():
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node unavailable")
    script = """
const m = require(process.argv[1]);
const out = {
  desktop: m.identityFor('/', 'MonkeyBot Desktop'),
  multiplayerPath: m.identityFor('/multiplayer', ''),
  multiplayerTitle: m.identityFor('/', 'Monkey MultiPlayer · Instance Command'),
  // The real live entry: app/main.py serves multiplayer.html at
  // /?view=multiplayer, and <head> script runs before <title> is parsed
  // if it precedes it, so title can be ''. This regressed to amber live.
  liveQuery: m.identityFor('/', '', '?view=multiplayer'),
  liveQueryInPath: m.identityFor('/?view=multiplayer', ''),
  desktopQuery: m.identityFor('/', '', '?view=desktop'),
  mb: m.cssFor('monkeybot'),
  emu: m.cssFor('emulator'),
  tokens: m.TOKENS,
};
// Render assertion: apply() the way the browser boots it on the live URL,
// with an unparsed (empty) title, and capture scope class + injected CSS.
function fakeDoc() {
  const classes = [];
  const head = { children: [], appendChild(el) { this.children.push(el); } };
  return {
    title: '', head, classes,
    documentElement: { classList: { add(c) { classes.push(c); } } },
    createElement() { return {}; },
    querySelector() { return null; },
  };
}
const liveDoc = fakeDoc();
out.liveApply = m.apply(liveDoc, { pathname: '/', search: '?view=multiplayer' });
out.liveScope = liveDoc.classes;
out.liveCss = liveDoc.head.children[0].textContent;
const deskDoc = fakeDoc();
out.desktopApply = m.apply(deskDoc, { pathname: '/', search: '' });
out.desktopScope = deskDoc.classes;
console.log(JSON.stringify(out));
"""
    proc = subprocess.run(
        [node, "-e", script, str(STATIC / "identity-restyle.js")],
        capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


class IdentityRestyleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = run_module()
        cls.index = (STATIC / "index.html").read_text(encoding="utf-8")
        cls.multi = (STATIC / "multiplayer.html").read_text(encoding="utf-8")

    def test_identity_detection(self):
        self.assertEqual(self.out["desktop"], "monkeybot")
        self.assertEqual(self.out["multiplayerPath"], "emulator")
        self.assertEqual(self.out["multiplayerTitle"], "emulator")
        self.assertEqual(self.out["liveQuery"], "emulator")
        self.assertEqual(self.out["liveQueryInPath"], "emulator")
        self.assertEqual(self.out["desktopQuery"], "monkeybot")

    def test_live_multiplayer_render_is_violet_not_amber(self):
        # Regression: live was brown/amber body + orange primary buttons
        # with only the .mp-card tiles violet, because MonkeyBot identity
        # was applied to /?view=multiplayer.
        self.assertEqual(self.out["liveApply"], "emulator")
        self.assertEqual(self.out["liveScope"], ["universe-monkey-emulator"])
        css = self.out["liveCss"].lower()
        self.assertIn("--bg:#0d0618", css)
        self.assertIn("button.primary{background:linear-gradient(120deg,#6d28d9,#8b5cf6)", css)
        self.assertIn("button.btn-big{background:linear-gradient(135deg,#a78bfa,#8b5cf6", css)
        for amber in ("#14100a", "#f59e0b", "#f97316"):
            self.assertNotIn(amber, css)
        self.assertEqual(self.out["desktopApply"], "monkeybot")
        self.assertEqual(self.out["desktopScope"], ["universe-monkeybot"])

    def test_monkeybot_is_amber_fleet_engine(self):
        # Approved top-page preview palette exactly; brown mono deck was
        # rejected live 2026-12-24. Figma primary/accent retained.
        css = self.out["mb"].lower()
        for token in ("#07090f", "#0e1320", "#121a2c", "#26324d",
                      "#f59e0b", "#fbbf24", "#f5c542", "#2ee6a8"):
            self.assertIn(token, css)
        for brown in ("#14100a", "#1f1a12", "#2a2317", "#453a26"):
            self.assertNotIn(brown, css)
        self.assertIn(".simple-kpi", css)
        self.assertIn(".onboard-step", css)
        # Top page / telemetry and relay/self-healing dialog surfaces.
        for sel in (".tp-card", ".tp-bar", ".tp-chip", ".glass-dialog-panel",
                    ".remote-relay-grid", ".routine-card"):
            self.assertIn(sel, css)

    def test_monkeybot_borrows_no_other_universe(self):
        css = self.out["mb"].lower()
        self.assertNotIn("#22d3ee", css)   # AccountMaster ice cyan
        self.assertNotIn("#06b6d4", css)   # old cyan accent, evicted
        self.assertNotIn("#2ee66b", css)   # Ant META emerald
        self.assertNotIn("#8b5cf6", css)   # Emulator violet

    def test_emulator_is_violet_runtime_cyan_rim_only(self):
        css = self.out["emu"].lower()
        for token in ("#0d0618", "#1b0f33", "#4c1d95", "#8b5cf6", "#c4b5fd"):
            self.assertIn(token, css)
        # Cyan exists only as rim/focus, never the dominant fill.
        self.assertIn("#22d3ee", css)
        self.assertLess(css.count("#22d3ee"), css.count("#8b5cf6"))
        # Device frames, scanlines, terminal mono, pill controls.
        for sel in (".instance.pro-instance", ".instance-preview:after",
                    "repeating-linear-gradient", "ui-monospace",
                    "border-radius:999px", ".quick-actions-panel",
                    ".setup-live-card", ".glass-dialog-panel"):
            self.assertIn(sel, css)

    def test_emulator_borrows_no_other_universe(self):
        css = self.out["emu"].lower()
        self.assertNotIn("#f59e0b", css)   # MonkeyBot amber
        self.assertNotIn("#f97316", css)   # MonkeyBot flame/orange primary
        self.assertNotIn("#07090f", css)   # MonkeyBot preview bg
        self.assertNotIn("#2ee66b", css)   # Ant META emerald

    def test_wiring_exactly_once_in_head_of_each_page(self):
        tag = '<script src="/static/identity-restyle.js"></script>'
        for page in (self.index, self.multi):
            self.assertEqual(page.count(tag), 1)
            self.assertLess(page.index(tag), page.index("</head>"))
            # Last in head, after the inline sheet: the injected sheet is
            # appended where the script runs, so running before <style>
            # made equal-specificity identity rules lose to the page CSS,
            # and <title> was not parsed yet for surface detection.
            self.assertGreater(page.index(tag), page.index("</style>"))
            self.assertGreater(page.index(tag), page.index("</title>"))

    def test_bar_track_is_groove_fill_carries_tone(self):
        css = self.out["mb"].lower()
        # Regression: track painted amber = every bar looked full.
        self.assertIn(".tp-bar{background:#1c2740}", css)
        self.assertIn(".tp-bar i.tp-good{background:#2ee6a8}", css)
        self.assertIn(".tp-bar i.tp-mid{background:linear-gradient", css)
        # Donut is SVG: identity must set stroke, not background.
        self.assertIn(".tp-track{stroke:#24304d}", css)
        self.assertIn(".tp-arc-good{stroke:#2ee6a8}", css)
        # Front-door hard-coded cyan/navy surfaces are remapped.
        self.assertIn(".runtime-control-strip{", css)
        self.assertIn(".runtime-primary{", css)
        self.assertIn(".simple-kpi{", css)

    def test_multiplayer_stopped_card_is_nest_plate_not_empty(self):
        for marker in ("mp-nest-plate", "mp-hex", "mp-plate-name",
                       "Stopped — Start opens its window"):
            self.assertIn(marker, self.multi)
        self.assertNotIn("No live preview — Start opens its window", self.multi)

    def test_pet_off_and_shield_never_gated_untouched(self):
        self.assertIn("Companion Pet: Off", self.index)
        self.assertIn("Shield protection is never gated", self.index)

    def test_no_version_stamps_added(self):
        module = (STATIC / "identity-restyle.js").read_text(encoding="utf-8")
        for stamp in ("R36", "38.0", "buildHash", "version"):
            self.assertNotIn(stamp, module)

    def test_reduced_motion_respected(self):
        self.assertIn("prefers-reduced-motion", self.out["mb"])
        self.assertIn("prefers-reduced-motion", self.out["emu"])


if __name__ == "__main__":
    unittest.main()
