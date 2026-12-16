"""Generate the Solar Banana Gold & Obsidian desktop icon using Pillow."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

try:
    from PIL import Image, ImageDraw
except ImportError as exc:  # Icon generation is optional at runtime.
    Image = ImageDraw = None


def _draw_icon(size: int = 512) -> Image.Image:
    scale = size / 512
    px = lambda value: int(round(value * scale))
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    # Obsidian tile with a restrained Solar Banana gold rim.
    margin = px(14)
    draw.rounded_rectangle(
        (margin, margin, size - margin, size - margin),
        radius=px(112),
        fill=(10, 13, 20, 255),
        outline=(250, 204, 21, 255),
        width=max(1, px(9)),
    )
    draw.rounded_rectangle(
        (px(30), px(30), size - px(30), size - px(30)),
        radius=px(94),
        outline=(95, 76, 20, 255),
        width=max(1, px(2)),
    )

    # Solar disc and banana crescent crown.
    draw.ellipse((px(169), px(54), px(343), px(228)), fill=(250, 204, 21, 255))
    draw.ellipse((px(209), px(45), px(362), px(194)), fill=(10, 13, 20, 255))
    draw.arc((px(143), px(50), px(370), px(260)), 205, 333,
             fill=(255, 226, 92, 255), width=px(18))

    # Ears and head silhouette.
    draw.ellipse((px(72), px(195), px(205), px(336)), fill=(235, 177, 25, 255))
    draw.ellipse((px(307), px(195), px(440), px(336)), fill=(235, 177, 25, 255))
    draw.ellipse((px(91), px(215), px(192), px(316)), fill=(30, 35, 43, 255))
    draw.ellipse((px(320), px(215), px(421), px(316)), fill=(30, 35, 43, 255))
    draw.ellipse((px(108), px(139), px(404), px(445)), fill=(229, 171, 28, 255))
    draw.ellipse((px(125), px(157), px(387), px(428)), fill=(18, 23, 32, 255))

    # Golden brow/face mask gives the mark a clear monkey silhouette.
    draw.ellipse((px(139), px(197), px(373), px(406)), fill=(250, 204, 21, 255))
    draw.ellipse((px(158), px(211), px(354), px(370)), fill=(255, 231, 147, 255))
    draw.ellipse((px(180), px(220), px(232), px(285)), fill=(18, 23, 32, 255))
    draw.ellipse((px(280), px(220), px(332), px(285)), fill=(18, 23, 32, 255))
    draw.ellipse((px(195), px(231), px(211), px(247)), fill=(255, 250, 220, 255))
    draw.ellipse((px(295), px(231), px(311), px(247)), fill=(255, 250, 220, 255))

    # Muzzle and small smile.
    draw.ellipse((px(194), px(277), px(318), px(365)), fill=(250, 204, 21, 255))
    draw.ellipse((px(224), px(291), px(288), px(330)), fill=(18, 23, 32, 255))
    draw.ellipse((px(239), px(301), px(273), px(316)), fill=(245, 190, 35, 255))
    draw.arc((px(219), px(312), px(293), px(359)), 15, 165,
             fill=(18, 23, 32, 255), width=px(7))

    # Small side glints make the silhouette distinct at medium/large sizes.
    draw.ellipse((px(70), px(91), px(85), px(106)), fill=(255, 236, 158, 255))
    draw.ellipse((px(426), px(111), px(438), px(123)), fill=(255, 236, 158, 255))
    return image


def ensure_desktop_icons(repository_root: Path) -> tuple[Path, Path, Path]:
    """Generate all four canonical icons and keep the MonkeyBot web favicon current."""
    root = Path(repository_root).resolve()
    source_root = Path(__file__).resolve().parents[1]
    generator = root / "scripts" / "generate_universe_icons.py"
    generation_root = root
    if not generator.is_file():
        # Test callers may pass a temporary repository root. Generate in the
        # installed package checkout, then copy the real binary artifacts.
        generator = source_root / "scripts" / "generate_universe_icons.py"
        generation_root = source_root
    if not generator.is_file():
        raise FileNotFoundError("The four-Universe icon generator is missing.")
    subprocess.run([sys.executable, str(generator)], cwd=generation_root, check=True, timeout=60)
    generated_icons = generation_root / "assets" / "icons"
    icons = root / "assets" / "icons"
    icons.mkdir(parents=True, exist_ok=True)
    if generated_icons.resolve() != icons.resolve():
        for name in ("ant_legion_universe", "monkeybot_desktop", "monkey_multiplayer", "monkey_emulator"):
            for suffix in (".png", ".ico"):
                source = generated_icons / (name + suffix)
                if source.is_file():
                    shutil.copy2(source, icons / source.name)
    ico_path = icons / "monkeybot_desktop.ico"
    png_path = icons / "monkeybot_desktop.png"
    favicon_path = root / "app" / "static" / "favicon.png"
    if not ico_path.is_file() or not png_path.is_file():
        raise RuntimeError("The four-Universe icon generator did not create the MonkeyBot assets.")
    favicon_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(png_path) as source:
        favicon = source.convert("RGBA").resize((256, 256), Image.Resampling.LANCZOS)
        favicon.save(favicon_path, format="PNG", optimize=True)
    return ico_path, png_path, favicon_path
