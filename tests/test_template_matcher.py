from __future__ import annotations

import numpy as np
import pytest
from PIL import Image, ImageDraw

from app import template_matcher as matcher


@pytest.mark.parametrize("size", [(540, 960), (900, 1600), (1080, 1920)])
def test_multiscale_template_matches_resolution_independently(tmp_path, monkeypatch, size):
    monkeypatch.setattr(matcher, "TEMPLATE_DIR", tmp_path)
    rng = np.random.default_rng(42)
    icon = Image.fromarray(rng.integers(0, 255, (48, 48, 3), dtype=np.uint8), "RGB")
    icon.save(tmp_path / "nest_hud_ladybug.png")
    width, height = size
    screen = Image.new("RGB", size, (12, 16, 24))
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
    assert hit is not None
    assert abs(hit.x_norm - (x + rendered.width / 2) / width) < .04
    assert abs(hit.y_norm - (y + rendered.height / 2) / height) < .04


def test_blocked_ladybug_template_is_not_returned(tmp_path, monkeypatch):
    monkeypatch.setattr(matcher, "TEMPLATE_DIR", tmp_path)
    icon = Image.new("RGB", (48, 48), (220, 20, 30))
    icon.save(tmp_path / "nest_hud_ladybug.png")
    screen = Image.new("RGB", (540, 960), (0, 0, 0))
    screen.paste(icon, (430, 290))
    assert matcher.find_ladybug_hud_icon(screen, [(420, 280, 490, 360)]) is None


def test_red_badge_and_gold_active_detectors():
    image = Image.new("RGB", (200, 100), (25, 25, 25))
    draw = ImageDraw.Draw(image)
    draw.ellipse((30, 20, 48, 38), fill=(230, 20, 25))
    draw.rounded_rectangle((100, 30, 180, 75), radius=8, fill=(235, 170, 30))
    assert matcher.region_has_red_badge(image, (.10, .10, .30, .50))
    assert matcher.button_is_gold_active(image, (100, 30, 180, 75))
    assert not matcher.button_is_gold_active(image, (0, 0, 80, 15))
