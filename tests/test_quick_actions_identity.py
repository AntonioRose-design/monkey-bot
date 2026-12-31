"""Quick Actions identity: MonkeyBot amber, MultiPlayer violet, grouped.

Beard 2026-12-24: no generic navy/gold command list anywhere.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
MULTIPLAYER = (ROOT / "app/static/multiplayer.html").read_text(encoding="utf-8")

ACTIONS = [
    "start-all-farms", "stop-all-farms", "open-multiplayer",
    "scan-pc-emulators",
    "switch-accountmaster", "switch-ant-meta",
    "switch-monkeybot", "switch-multiplayer",
]


class QuickActionsIdentityTests(unittest.TestCase):
    def test_monkeybot_is_amber_and_grouped(self):
        self.assertIn("MonkeyBot Quick Actions", INDEX)
        self.assertIn("Amber fleet engine", INDEX)
        self.assertIn("#f59e0b", INDEX)

    def test_multiplayer_is_violet_not_gold(self):
        self.assertIn("Monkey MultiPlayer Quick Actions", MULTIPLAYER)
        self.assertIn("Your nests and windows", MULTIPLAYER)
        panel = MULTIPLAYER.split(".quick-actions-panel{", 1)[1].split("}", 1)[0]
        self.assertIn("#8b5cf6", panel)
        self.assertNotIn("#f5c542", panel)

    def test_both_grouped_searchable_keyboard_complete(self):
        for page in (INDEX, MULTIPLAYER):
            self.assertIn("Engine commands", page)
            self.assertIn("Universe Portal", page)
            self.assertIn('id="quickActionsSearch"', page)
            self.assertIn("qaFilterActions", page)
            for key in ("ArrowDown", "ArrowUp", "Home", "End", "PageDown", "PageUp"):
                self.assertIn(key, page)
            for action in ACTIONS:
                self.assertIn(f'data-quick-action="{action}"', page)
            # Auto-Setup has exactly one entry per page (the hero button);
            # the Quick Actions duplicate was deleted 2026-12-25.
            self.assertNotIn('data-quick-action="auto-setup-emulator"', page)
        # What's New has exactly one entry per universe surface
        # (Beard 2026-12-25): MonkeyBot's top-bar pill (no Quick Actions
        # duplicate), MultiPlayer's single Quick Actions entry.
        # Extract Local is gone from MonkeyBot Home (Beard 2026-12-27,
        # What's New: official store only). MultiPlayer's copy sits in
        # multiplayer.html and is sequenced behind #311, not asserted here.
        self.assertNotIn('data-quick-action="sync-ant-legion-apk"', INDEX)
        self.assertNotIn('data-quick-action="open-whats-new"', INDEX)
        self.assertEqual(INDEX.count('id="whatsNewButton"'), 1)
        self.assertEqual(
            MULTIPLAYER.count('data-quick-action="open-whats-new"'), 1)
        self.assertNotIn('id="whatsNewButton"', MULTIPLAYER)

    def test_no_generic_navy_palette_paint(self):
        for page in (INDEX, MULTIPLAYER):
            qa_css = page.split("Quick Actions —", 1)[1].split("@media(prefers-reduced-motion", 1)[0]
            for navy in ("#0f131c", "#151b26", "#111723", "#090b10"):
                self.assertNotIn(navy, qa_css)

    def test_pet_removed_entirely(self):
        # Beard: pet removed completely, no toggle in Quick Actions.
        self.assertNotIn("Companion Pet", INDEX)
        self.assertNotIn("data-companion-toggle", INDEX)
        self.assertNotIn("companion.js", INDEX)


if __name__ == "__main__":
    unittest.main()
