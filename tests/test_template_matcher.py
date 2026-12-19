from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from app import template_matcher as matcher


class TemplateMatcherTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.template_dir = Path(self.temp_dir.name)
        self.patch_dir = patch.object(matcher, "TEMPLATE_DIR", self.template_dir)
        self.patch_dir.start()
        self.addCleanup(self.patch_dir.stop)

    def test_multiscale_template_matches_all_supported_resolutions(self):
        rng = np.random.default_rng(42)
        icon = Image.fromarray(rng.integers(0, 255, (48, 48, 3), dtype=np.uint8), "RGB")
        icon.save(self.template_dir / "nest_hud_ladybug.png")
        for width, height in ((540, 960), (900, 1600), (1080, 1920)):
            with self.subTest(size=(width, height)):
                screen = Image.new("RGB", (width, height), (12, 16, 24))
                scale = height / 960
                rendered = icon.resize((round(48 * scale), round(48 * scale)))
                x, y = round(width * .82), round(height * .31)
                screen.paste(rendered, (x, y))
                hit = matcher.match_template_multiscale(
                    screen, "nest_hud_ladybug",
                    search_region_norm=(.74, .22, .98, .48),
                    scales=(.5, .65, .75, .85, .95, 1, 1.05, 1.15, 1.3, 1.5, 1.7, 1.85, 2.0),
                    threshold=.70,
                )
                self.assertIsNotNone(hit)
                self.assertLess(abs(hit.x_norm - (x + rendered.width / 2) / width), .04)
                self.assertLess(abs(hit.y_norm - (y + rendered.height / 2) / height), .04)

    def test_blocked_ladybug_template_is_not_returned(self):
        icon = Image.new("RGB", (48, 48), (220, 20, 30))
        icon.save(self.template_dir / "nest_hud_ladybug.png")
        screen = Image.new("RGB", (540, 960), (0, 0, 0))
        screen.paste(icon, (430, 290))
        self.assertIsNone(matcher.find_ladybug_hud_icon(screen, [(420, 280, 490, 360)]))

    def test_red_badge_and_gold_active_detectors(self):
        image = Image.new("RGB", (200, 100), (25, 25, 25))
        draw = ImageDraw.Draw(image)
        draw.ellipse((30, 20, 48, 38), fill=(230, 20, 25))
        draw.rounded_rectangle((100, 30, 180, 75), radius=8, fill=(235, 170, 30))
        self.assertTrue(matcher.region_has_red_badge(image, (.10, .10, .30, .50)))
        self.assertTrue(matcher.button_is_gold_active(image, (100, 30, 180, 75)))
        self.assertFalse(matcher.button_is_gold_active(image, (0, 0, 80, 15)))


if __name__ == "__main__":
    unittest.main()
