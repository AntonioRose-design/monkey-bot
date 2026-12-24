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
  mb: m.cssFor('monkeybot'),
  emu: m.cssFor('emulator'),
  tokens: m.TOKENS,
};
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

    def test_monkeybot_is_amber_fleet_engine(self):
        css = self.out["mb"].lower()
        for token in ("#14100a", "#1f1a12", "#f59e0b", "#f97316", "#d4a94e"):
            self.assertIn(token, css)
        # Riveted plates + industrial type + chunky pressable buttons.
        self.assertIn("text-transform:uppercase", css)
        self.assertIn("box-shadow:0 4px 0 #7c4a03", css)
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
        for token in ("#0d0618", "#180d2e", "#8b5cf6", "#c4b5fd"):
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
        self.assertNotIn("#2ee66b", css)   # Ant META emerald

    def test_wiring_exactly_once_in_head_of_each_page(self):
        tag = '<script src="/static/identity-restyle.js"></script>'
        for page in (self.index, self.multi):
            self.assertEqual(page.count(tag), 1)
            self.assertLess(page.index(tag), page.index("</head>"))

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
