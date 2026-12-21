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
