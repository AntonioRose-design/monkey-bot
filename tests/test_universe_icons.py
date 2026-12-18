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
        self.assertIn("for name in ant_legion_universe monkeybot_desktop monkey_multiplayer monkey_emulator; do", script)
        self.assertIn('test -s "$ICON_ROOT/$name.png"', script)
        self.assertIn('install -m 0644 "$ICON_ROOT/$name.png"', script)
        self.assertIn("Icon=$ICON_ROOT/$icon.png", script)
        self.assertIn("gtk-update-icon-cache", script)
        self.assertIn("update-desktop-database", script)


if __name__ == "__main__":
    unittest.main()
