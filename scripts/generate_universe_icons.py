"""Generate the four Ant Legion Universe desktop icon assets."""
from __future__ import annotations
from pathlib import Path
import sys
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
OUT = ROOT / "assets" / "icons"
SIZE = 1024
# Approved realistic logo sources (Antonio, 2026-12-24). Binary art cannot
# ride the text-only push path, so these PNGs are dropped in by hand per
# docs/LOGOS-WHATSNEW.md; when present they win, otherwise the drawn
# fallbacks below keep a clean checkout building exactly as before.
APPROVED = OUT / "approved"
APPROVED_SOURCES = {
    "ant_legion_universe": "ant-legion-universe.png",
    "monkeybot_desktop": "monkeybot.png",
    "monkey_multiplayer": "monkey-emulator.png",
    "monkey_emulator": "monkey-emulator.png",
}


def approved_icon(name):
    source = APPROVED / APPROVED_SOURCES[name]
    if not source.is_file():
        return None
    with Image.open(source) as artwork:
        return artwork.convert("RGBA").resize((SIZE, SIZE), Image.Resampling.LANCZOS)


def base(bg=(9, 11, 16, 255), rim=(245, 197, 66, 255)):
    im = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((35, 35, 989, 989), radius=220, fill=bg, outline=rim, width=24)
    d.rounded_rectangle((66, 66, 958, 958), radius=190, outline=(255, 255, 255, 28), width=4)
    return im, d


def universe_icon():
    """Use the approved Beard & Monkey shield artwork as the canonical icon."""
    source = OUT / "universe-icon-512.png"
    if not source.is_file():
        raise FileNotFoundError(f"Approved Universe crest artwork is missing: {source}")
    with Image.open(source) as artwork:
        return artwork.convert("RGBA").resize((SIZE, SIZE), Image.Resampling.LANCZOS)

def monkeybot_icon():
    """Use the canonical Solar Banana Gold MonkeyBot emblem."""
    from app.desktop_icon import _draw_icon
    return _draw_icon(SIZE)

def multiplayer_icon():
    """Use the dedicated Cyber Violet / Neon Cyan MultiPlayer emblem."""
    from app.multiplayer_icon import _icon
    return _icon(SIZE)

def emulator_icon():
    im, d = base((9, 11, 16, 255), (6, 182, 212, 255))
    cyan = (6, 182, 212, 255)
    pale = (165, 243, 252, 255)
    gold = (245, 197, 66, 255)
    emerald = (6, 182, 212, 255)
    dark = (15, 19, 28, 255)
    d.rounded_rectangle((150, 190, 874, 830), radius=88, fill=dark, outline=cyan, width=28)
    d.ellipse((220, 260, 266, 306), fill=(251, 113, 133, 255))
    d.ellipse((294, 260, 340, 306), fill=gold)
    d.ellipse((368, 260, 414, 306), fill=emerald)
    d.line((235, 390, 350, 500), fill=cyan, width=33)
    d.line((350, 500, 235, 610), fill=cyan, width=33)
    d.line((420, 610, 600, 610), fill=pale, width=28)
    d.arc((570, 410, 780, 700), 200, 340, fill=gold, width=22)
    d.line((675, 455, 650, 385), fill=gold, width=18)
    d.line((735, 455, 760, 385), fill=gold, width=18)
    d.ellipse((618, 490, 652, 524), fill=cyan)
    d.ellipse((708, 490, 742, 524), fill=cyan)
    d.rounded_rectangle((604, 570, 756, 630), radius=30, outline=gold, width=12)
    return im


def generate() -> list[Path]:
    OUT.mkdir(parents=True, exist_ok=True)
    fallbacks = {
        "ant_legion_universe": universe_icon,
        "monkeybot_desktop": monkeybot_icon,
        "monkey_multiplayer": multiplayer_icon,
        "monkey_emulator": emulator_icon,
    }
    definitions = {
        name: approved_icon(name) or fallback()
        for name, fallback in fallbacks.items()
    }
    created = []
    for name, image in definitions.items():
        png = OUT / f"{name}.png"
        ico = OUT / f"{name}.ico"
        image.resize((512, 512), Image.Resampling.LANCZOS).save(png, "PNG", optimize=True)
        image.save(ico, "ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (256, 256)])
        created.extend([png, ico])
    return created


if __name__ == "__main__":
    for path in generate():
        print(path)
