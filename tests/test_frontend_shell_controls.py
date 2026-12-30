import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class DesktopShellControlTests(unittest.TestCase):
    def test_desktop_pages_use_glass_dialogs_not_native_browser_popups(self):
        for relative in ("app/static/index.html", "app/static/multiplayer.html"):
            with self.subTest(page=relative):
                html = (ROOT / relative).read_text(encoding="utf-8")
                self.assertFalse(any(call in html for call in ("window.prompt(", "window.alert(", "window.confirm(", "prompt(", "alert(", "confirm(")))
                self.assertIn('id="glassDialog"', html)
                self.assertIn("glass-dialog-panel", html)

    def test_both_desktop_surfaces_show_runtime_relay_and_self_healing_controls(self):
        desktop = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
        multiplayer = (ROOT / "app/static/multiplayer.html").read_text(encoding="utf-8")
        for button_id in ("ghostRuntimeButton", "launchNestButton", "remoteRelayButton", "selfHealingButton"):
            self.assertIn('id="' + button_id + '"', desktop)
        for button_id in ("autoSetup", "launchNest", "remoteRelay", "selfHealing"):
            self.assertIn('id="' + button_id + '"', multiplayer)


    def test_whats_new_dev_history_collapsed_behind_human_panel(self):
        desktop = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
        # Human What's New first; commit feed lives in collapsed
        # developer history, never as the default wall (Antonio 2026-12-24).
        self.assertIn("whats-new-dev-details", desktop)
        self.assertLess(desktop.index("whats-new-dev-details"),
                        desktop.index('id="whatsNewCommits"'))
        self.assertIn("LATEST 10 GIT COMMITS", desktop)
        self.assertIn("What changed for you, in plain language", desktop)

    def test_shipped_monkeybot_release_cards_have_no_planned_or_legacy_badges(self):
        payload = json.loads((ROOT / "data/release_notes.json").read_text(encoding="utf-8"))
        for card in payload.get("cards", []):
            label = " ".join(str(card.get(key, "")) for key in ("category", "title", "status")).lower()
            self.assertNotIn("planned", label)
            self.assertNotIn("in review", label)
            self.assertNotIn("command ops", label)

    def test_installers_only_create_three_desktop_shortcuts_and_remove_legacy_emulator_entry(self):
        windows = (ROOT / "install_windows.ps1").read_text(encoding="utf-8")
        linux = (ROOT / "install_linux.sh").read_text(encoding="utf-8")
        windows_apps = [line.split("Name = '", 1)[1].split("'", 1)[0] for line in windows.splitlines() if line.lstrip().startswith("@{ Name = '")]
        self.assertEqual(windows_apps, ["Ant Legion Multiverse", "MonkeyBot Desktop", "Monkey MultiPlayer"])
        self.assertIn("Monkey Emulator.lnk", windows)
        self.assertNotIn("@{ Name = 'Monkey Emulator';", windows)
        self.assertIn('rm -f "$APP_DIR/monkey-emulator.desktop"', linux)
        self.assertIn('"$DESKTOP_DIR/Monkey Emulator.desktop"', linux)
        self.assertNotIn('write_desktop_entry "monkey-emulator.desktop"', linux)
        desktop_page = (ROOT / 'app/static/index.html').read_text(encoding='utf-8')
        self.assertIn('LATEST 10 GIT COMMITS', desktop_page)
        self.assertIn('feed.commits.slice(0,10)', desktop_page)


if __name__ == "__main__":
    unittest.main()
