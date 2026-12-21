import pathlib, unittest
HTML = pathlib.Path(__file__).resolve().parents[1] / "app/static/index.html"
class SimpleModeUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.html = HTML.read_text(encoding="utf-8")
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
        owners = [body for attrs, body in self.scripts if "monkeybot.uiMode" in body]
        self.assertEqual(len(owners), 1)
        self.assertIn("uiModeToggle", owners[0])
    def test_state_bridge_exposed(self):
        self.assertIn("window.__monkeybotBridge", self.html)
        self.assertIn("get instances()", self.html)
