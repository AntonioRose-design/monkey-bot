import unittest
from pathlib import Path


class MonkeyEmulatorAutoUpdateUiTests(unittest.TestCase):
    def test_desktop_exposes_local_extractor_version_badge_and_auto_update_toggle(self):
        html = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="extractMonkeyEmuApk"', html)
        self.assertIn('id="monkeyEmuGameVersion"', html)
        self.assertIn('id="monkeyEmuUpdateStatus"', html)
        self.assertIn('id="autoUpdateAntLegion"', html)
        self.assertIn("Extract From Local Emulator", html)
        self.assertIn("Auto-Update Game", html)
        self.assertIn("/api/monkey-emulator/extract-local-apk", html)
        self.assertIn("/api/monkey-emulator/game-update", html)
        self.assertIn("/api/monkey-emulator/sync-game-update", html)

    def test_desktop_requests_vision_check_but_never_claims_update_before_api_result(self):
        html = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("vision_check:true", html)
        self.assertIn("update_available", html)
        self.assertIn("Boolean(game.update_available)", html)


if __name__ == "__main__":
    unittest.main()
