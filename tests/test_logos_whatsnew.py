"""Execution-path tests for approved logos + per-universe What's New.

The static module is executed in Node (its real runtime for the pure
render path); page wiring is asserted on the shipped HTML. Pet
default-off and shield-never-gated copy must survive untouched.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
MODULE = STATIC / "logos-whatsnew.js"


@unittest.skipUnless(shutil.which("node"), "node is required")
class LogosWhatsNewModuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        script = """
const m = require(process.argv[1]);
const out = {
  counts: Object.fromEntries(
    Object.entries(m.whatsNew).map(([k, v]) => [k, v.length])),
  whatsNew: m.whatsNew,
  logoPrefixes: Object.fromEntries(
    Object.entries(m.logos).map(([k, v]) => [k, v.slice(0, 22)])),
  logoBytes: Object.fromEntries(Object.entries(m.logos).map(([k, v]) => {
    const b = Buffer.from(v.split(",")[1], "base64");
    return [k, [b.length, b.toString("ascii", 0, 4), b.toString("ascii", 8, 12)]];
  })),
  monkeybotHtml: m.renderWhatsNewHtml("monkeybot"),
  emulatorHtml: m.renderWhatsNewHtml("monkey-emulator"),
  panelHtml: m.panelHtml("monkey-emulator"),
  escaped: m.escapeHtml('<img src=x onerror="1">'),
};
console.log(JSON.stringify(out));
"""
        result = subprocess.run(
            ["node", "-e", script, str(MODULE)],
            capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
        )
        assert result.returncode == 0, result.stderr
        cls.out = json.loads(result.stdout)

    def test_entry_counts_per_universe(self) -> None:
        # Counts grow as merged PRs auto-generate entries
        # (scripts/generate_whats_new.py); both universes stay populated
        # and capped, never a mixed dump.
        self.assertEqual(set(self.out["counts"]), {"monkeybot", "monkey-emulator"})
        for count in self.out["counts"].values():
            self.assertGreaterEqual(count, 3)
            self.assertLessEqual(count, 14)

    def test_module_data_matches_whats_new_json(self) -> None:
        on_disk = json.loads((STATIC / "whats-new.json").read_text(encoding="utf-8"))
        self.assertEqual(self.out["whatsNew"], on_disk)

    def test_logos_are_real_webp_data_uris(self) -> None:
        self.assertEqual(
            set(self.out["logoPrefixes"]),
            {"monkeybot", "monkeyEmulator", "antLegionMultiverse"},
        )
        for prefix in self.out["logoPrefixes"].values():
            self.assertEqual(prefix, "data:image/webp;base64")
        for length, riff, webp in self.out["logoBytes"].values():
            self.assertGreater(length, 4000)
            self.assertEqual((riff, webp), ("RIFF", "WEBP"))

    def test_badges_and_honest_coming(self) -> None:
        html = self.out["monkeybotHtml"] + self.out["emulatorHtml"]
        for badge in ("New", "Fixed", "Improved"):
            self.assertIn(f">{badge}<", html)
        # Every Coming entry is labelled not-live, never dressed as shipped.
        # Merged work must not stay "Coming": auto-generated entries render
        # their merged-not-live-proven status instead.
        self.assertEqual(html.count("Not live yet"), html.count(">Coming<"))
        merged = sum(
            1
            for entries in self.out["whatsNew"].values()
            for entry in entries
            if entry.get("status") == "merged-not-live-proven"
        )
        self.assertGreater(merged, 0)
        self.assertEqual(html.count("not proven on a real setup yet"), merged)
        for entries in self.out["whatsNew"].values():
            for entry in entries:
                if entry.get("pr") is not None:
                    self.assertNotEqual(entry["badge"], "Coming", entry)

    def test_universes_never_mixed(self) -> None:
        # Cap-14 rotation dropped the oldest MonkeyBot entry
        # (membership pricing, 2026-12-30 Multiverse rename entry);
        # pin a surviving title.
        self.assertIn("Ant Legion Multiverse: the new name", self.out["monkeybotHtml"])
        self.assertNotIn("Ant Legion Multiverse: the new name", self.out["emulatorHtml"])
        self.assertIn("MultiPlayer actually connects", self.out["emulatorHtml"])
        self.assertNotIn("MultiPlayer actually connects", self.out["monkeybotHtml"])

    def test_no_snake_case_or_internal_stamps_in_render(self) -> None:
        html = self.out["monkeybotHtml"] + self.out["emulatorHtml"]
        visible = re.sub(r'data:image/webp;base64,[A-Za-z0-9+/=]+', "", html)
        visible = re.sub(r"<[^>]+>", " ", visible)
        self.assertIsNone(re.search(r"[a-z]+_[a-z]+", visible), visible)
        self.assertNotIn("R36", visible)

    def test_panel_tabs_and_escaping(self) -> None:
        self.assertIn('data-wn-universe="monkeybot"', self.out["panelHtml"])
        self.assertIn('data-wn-universe="monkey-emulator"', self.out["panelHtml"])
        self.assertNotIn("<img", self.out["escaped"])


class LogosWhatsNewWiringTests(unittest.TestCase):
    def test_pages_load_module_exactly_once(self) -> None:
        for page in ("index.html", "multiplayer.html"):
            html = (STATIC / page).read_text(encoding="utf-8")
            self.assertEqual(
                html.count('<script src="/static/logos-whatsnew.js" defer></script>'),
                1, page,
            )

    def test_pet_removed_and_shield_ungated_copy_untouched(self) -> None:
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("Companion Pet", html)
        self.assertIn("Shield protection is never gated", html)
        module = MODULE.read_text(encoding="utf-8")
        self.assertNotIn("companion", module.lower())
        self.assertNotIn("shield", module.lower())

    def test_installer_icons_embedded_art_only_no_fallback(self) -> None:
        # Clean replacement: no hand-drop override, no drawn fallback.
        generator = (ROOT / "scripts" / "generate_universe_icons.py").read_text(
            encoding="utf-8")
        self.assertNotIn('APPROVED = OUT / "approved"', generator)
        self.assertNotIn("fallback()", generator)
        self.assertIn("embedded_approved_icon(name) for name in EMBEDDED_APPROVED", generator)
        docs = (ROOT / "docs" / "LOGOS-WHATSNEW.md").read_text(encoding="utf-8")
        self.assertNotIn(r"assets\icons\approved\monkeybot.png", docs)
        self.assertIn("EMBEDDED_APPROVED", docs)
        self.assertIn("create_desktop_shortcut.ps1", docs)
        self.assertIn("generate_universe_icons.py", docs)
        self.assertIn("build_installer.ps1", docs)


if __name__ == "__main__":
    unittest.main()
