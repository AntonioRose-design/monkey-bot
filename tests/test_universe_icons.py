from __future__ import annotations

import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
ICON_ROOT = ROOT / "assets" / "icons"
NAMES = (
    "ant_legion_universe",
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
                    self.assertEqual(image.size, (512, 512))
                    image.verify()

    def test_universe_icon_is_rasterized_from_the_approved_founders_crest(self):
        source = ICON_ROOT / "universe-icon-512.png"
        self.assertTrue(source.is_file(), f"Missing approved founders crest: {source}")
        with Image.open(source) as original, Image.open(ICON_ROOT / "ant_legion_universe.png") as generated:
            expected = original.convert("RGBA").resize((1024, 1024), Image.Resampling.LANCZOS).resize((512, 512), Image.Resampling.LANCZOS)
            self.assertEqual(generated.convert("RGBA").tobytes(), expected.tobytes())

    def test_product_icons_use_their_distinct_brand_generators(self):
        generator = (ROOT / "scripts" / "generate_universe_icons.py").read_text(encoding="utf-8")
        self.assertIn("from app.desktop_icon import _draw_icon", generator)
        self.assertIn("from app.multiplayer_icon import _icon", generator)
        self.assertNotIn("emerald = (16, 185, 129, 255)", generator)

    def test_all_four_ico_assets_have_required_windows_sizes(self):
        required = {(16, 16), (32, 32), (48, 48), (256, 256)}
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

    def test_linux_desktop_entries_use_distinct_icon_pngs(self):
        script = (ROOT / "install_linux.sh").read_text(encoding="utf-8")
        self.assertIn('ICON_ROOT="$ROOT/assets/icons"', script)
        # Three Linux desktop entries; monkey_emulator is the legacy
        # duplicate entry the installer removes, not an entry it writes.
        self.assertIn("for name in ant_legion_universe monkeybot_desktop monkey_multiplayer; do", script)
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
