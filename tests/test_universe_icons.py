from __future__ import annotations

import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
ICON_ROOT = ROOT / "assets" / "icons"
NAMES = (
    "ant_legion_multiverse",
    "monkeybot_desktop",
    "monkey_multiplayer",
    "monkey_emulator",
)


class UniverseIconAssetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import subprocess
        import sys
        generator = ROOT / "scripts" / "generate_universe_icons.py"
        subprocess.run([sys.executable, str(generator)], cwd=ROOT, check=True, timeout=60)

    def test_all_four_png_assets_are_valid_and_high_resolution(self):
        for name in NAMES:
            with self.subTest(name=name):
                path = ICON_ROOT / f"{name}.png"
                self.assertTrue(path.is_file(), f"Missing PNG icon: {path}")
                with Image.open(path) as image:
                    self.assertEqual(image.format, "PNG")
                    self.assertEqual(image.size, (1024, 1024) if name == "ant_legion_multiverse" else (512, 512))
                    image.verify()

    def test_universe_icon_is_the_approved_realistic_logo_not_the_banner_crest(self):
        # Regression (Antonio, 2026-12-24, 5-6 reports): the Universe
        # desktop icon used universe-icon-512.png, a wide banner crest
        # squished into a square .ico. The approved mark is the
        # ant-shield logo embedded in the generator, like the other
        # three. Generated art must match the embedded approved logo
        # pixel-for-pixel and must NOT match the banner crest.
        import ast
        import base64
        import io
        generator = (ROOT / "scripts" / "generate_universe_icons.py").read_text(encoding="utf-8")
        embedded = None
        for node in ast.parse(generator).body:
            if isinstance(node, ast.Assign) and node.targets[0].id == "EMBEDDED_APPROVED":
                embedded = ast.literal_eval(node.value)
        self.assertIsNotNone(embedded)
        self.assertEqual(set(embedded), set(NAMES) - {"ant_legion_multiverse"})
        for name in embedded:
            with self.subTest(name=name):
                raw = base64.b64decode(embedded[name])
                self.assertEqual((raw[:4], raw[8:12]), (b"RIFF", b"WEBP"))
                with Image.open(io.BytesIO(raw)) as approved, Image.open(
                    ICON_ROOT / f"{name}.png"
                ) as generated:
                    expected = (
                        approved.convert("RGBA")
                        .resize((1024, 1024), Image.Resampling.LANCZOS)
                        .resize((512, 512), Image.Resampling.LANCZOS)
                    )
                    self.assertEqual(
                        generated.convert("RGBA").tobytes(), expected.tobytes(), name
                    )
        # Clean replacement: the old banner crest file itself is deleted,
        # not kept around as a fallback.
        self.assertFalse((ICON_ROOT / "universe-icon-512.png").exists())

    def test_no_drawn_cartoon_icon_fallbacks_remain(self):
        # Clean replacement (Antonio, 2026-12-24): embedded approved art
        # is the only icon source; drawn/cartoon generators are deleted.
        generator = (ROOT / "scripts" / "generate_universe_icons.py").read_text(encoding="utf-8")
        self.assertNotIn("_draw_icon", generator)
        self.assertNotIn("multiplayer_icon", generator)
        self.assertNotIn("ImageDraw", generator)
        for gone in (
            "scripts/generate_monkeybot_icon.py",
            "scripts/generate_universe_icon.py",
            "app/multiplayer_icon.py",
            "assets/login-hero.png",
            "app/static/login-hero.avif",
        ):
            self.assertFalse((ROOT / gone).exists(), gone)

    def test_all_four_ico_assets_have_required_windows_sizes(self):
        required = {(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)}
        for name in NAMES:
            with self.subTest(name=name):
                path = ICON_ROOT / f"{name}.ico"
                self.assertTrue(path.is_file(), f"Missing ICO icon: {path}")
                with Image.open(path) as image:
                    self.assertEqual(image.format, "ICO")
                    self.assertTrue(required.issubset(image.ico.sizes()), image.ico.sizes())

    def test_windows_shortcuts_are_replaced_with_explicit_icons_and_cache_refresh(self):
        script = (ROOT / "install_windows.ps1").read_text(encoding="utf-8")
        self.assertIn("$shortcut.IconLocation = \"$($app.Icon),0\"", script)
        self.assertIn("Remove-Item -LiteralPath $path -Force", script)
        self.assertIn("SHChangeNotify", script)
        self.assertIn("ie4uinit.exe", script)
        for name in NAMES:
            self.assertIn(f"{name}.ico", script)

    def test_hyphen_alias_icons_match_underscore_icons(self):
        # The standalone desktop-icons package points shortcuts at
        # hyphen filenames; regeneration must refresh those too.
        aliases = {
            "ant_legion_multiverse": "ant-legion-multiverse",
            "monkeybot_desktop": "monkeybot-desktop",
            "monkey_multiplayer": "monkey-multiplayer",
            "monkey_emulator": "monkey-emulator",
        }
        for name, alias in aliases.items():
            for suffix in (".png", ".ico"):
                with self.subTest(alias=alias + suffix):
                    self.assertEqual(
                        (ICON_ROOT / f"{alias}{suffix}").read_bytes(),
                        (ICON_ROOT / f"{name}{suffix}").read_bytes(),
                    )

    def test_shortcut_repair_covers_all_three_apps_and_busts_icon_cache(self):
        script = (ROOT / "scripts" / "create_desktop_shortcut.ps1").read_text(encoding="utf-8")
        for name in ("Ant Legion Multiverse", "MonkeyBot Desktop", "Monkey MultiPlayer"):
            self.assertIn(name, script)
        for icon in ("ant_legion_multiverse.ico", "monkeybot_desktop.ico", "monkey_multiplayer.ico"):
            self.assertIn(icon, script)
        self.assertIn('$shortcut.IconLocation = "$($app.Icon),0"', script)
        self.assertIn("User Pinned\\TaskBar", script)
        self.assertIn("SHChangeNotify", script)
        self.assertIn("ie4uinit.exe", script)
        # Every launcher regenerates icons then repairs shortcuts, so
        # launching any one app fixes all three desktop icons.
        universe = (ROOT / "app" / "universe_desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("ensure_desktop_icons(ROOT)", universe)
        self.assertIn("create_desktop_shortcut.ps1", universe)
        multiplayer = (ROOT / "app" / "multiplayer_launcher.py").read_text(encoding="utf-8")
        self.assertIn("_refresh_desktop_icons_and_shortcuts", multiplayer)
        self.assertIn("ensure_desktop_icons(root)", multiplayer)
        self.assertIn("create_desktop_shortcut.ps1", multiplayer)

    def test_linux_desktop_entries_use_distinct_icon_pngs(self):
        script = (ROOT / "install_linux.sh").read_text(encoding="utf-8")
        self.assertIn('ICON_ROOT="$ROOT/assets/icons"', script)
        # Three Linux desktop entries; monkey_emulator is the legacy
        # duplicate entry the installer removes, not an entry it writes.
        self.assertIn("for name in ant_legion_multiverse monkeybot_desktop monkey_multiplayer; do", script)
        self.assertIn('test -s "$ICON_ROOT/$name.png"', script)
        self.assertIn('install -m 0644 "$ICON_ROOT/$name.png" "$ICON_THEME/512x512/apps/$name.png"', script)
        # Icon is a hicolor theme name (installed above), not an absolute
        # path, so entries keep working if the checkout moves.
        self.assertIn("Icon=$icon", script)
        self.assertNotIn("Icon=$ICON_ROOT", script)
        self.assertIn('rm -f "$APP_DIR/monkey-emulator.desktop"', script)
        self.assertIn("gtk-update-icon-cache", script)
        self.assertIn("update-desktop-database", script)


if __name__ == "__main__":
    unittest.main()
