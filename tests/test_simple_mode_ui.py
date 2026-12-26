import pathlib, unittest
ROOT = pathlib.Path(__file__).resolve().parents[1]
HTML = ROOT / "app/static/index.html"
SIMPLE_JS = ROOT / "app/static/simple-mode.js"
class SimpleModeUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.html = HTML.read_text(encoding="utf-8") + SIMPLE_JS.read_text(encoding="utf-8")
    def test_toggle_and_panel_exist(self):
        for marker in ('id="uiModeToggle"','id="simpleModePanel"','id="onboardingSteps"','data-simple-preset="standard_daily_farm"','id="simpleStart"'):
            self.assertIn(marker, self.html)
    def test_default_and_persistence_logic(self):
        self.assertIn("monkeybot.uiMode", self.html)
        self.assertIn("scannedCount()===0&&enabledCount()===0", self.html)
        self.assertIn("monkeybot.onboardingSkipped", self.html)
    def test_simple_mode_hides_advanced_panels(self):
        self.assertIn("body.simple-mode #fleetCommandDrawer", self.html)
        self.assertIn("body.simple-mode .routine-options", self.html)
    def test_plain_status_language(self):
        self.assertIn("Needs first run", self.html)
if __name__ == "__main__": unittest.main()

class SimpleModeScriptPlacementTests(unittest.TestCase):
    """Regression: PR #155 put Simple Mode JS inside <script src=companion.js>,
    where browsers ignore inline code, so the toggle was dead live."""
    @classmethod
    def setUpClass(cls):
        import re
        cls.html = HTML.read_text(encoding="utf-8")
        cls.scripts = re.findall(r"<script([^>]*)>(.*?)</script>", cls.html, re.S)
    def test_no_inline_code_inside_src_script(self):
        for attrs, body in self.scripts:
            if "src=" in attrs:
                self.assertEqual(body.strip(), "", f"inline code in src script {attrs!r} never runs")
    def test_simple_mode_in_own_script(self):
        # External file: CI requires exactly one inline script in index.html,
        # and inline code inside a src script never runs (PR #155 bug).
        self.assertIn('<script src="/static/simple-mode.js" defer></script>', self.html)
        js = SIMPLE_JS.read_text(encoding="utf-8")
        self.assertIn("monkeybot.uiMode", js)
        self.assertIn("uiModeToggle", js)
    def test_exactly_one_inline_script(self):
        inline = [body for attrs, body in self.scripts if "src=" not in attrs]
        self.assertEqual(len(inline), 1)
    def test_state_bridge_exposed(self):
        self.assertIn("window.__monkeybotBridge", self.html)
        self.assertIn("get instances()", self.html)
