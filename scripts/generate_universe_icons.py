"""Generate the four Ant Legion Universe desktop icon assets."""
from __future__ import annotations
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "icons"
SIZE = 1024


def base(bg=(9, 11, 16, 255), rim=(245, 197, 66, 255)):
    im = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((35, 35, 989, 989), radius=220, fill=bg, outline=rim, width=24)
    d.rounded_rectangle((66, 66, 958, 958), radius=190, outline=(255, 255, 255, 28), width=4)
    return im, d


def universe_icon():
    im, d = base()
    gold = (245, 197, 66, 255)
    pale = (255, 229, 154, 255)
    cyan = (6, 182, 212, 255)
    d.ellipse((190, 190, 834, 834), outline=gold, width=18)
    d.ellipse((280, 105, 744, 919), outline=(245, 197, 66, 170), width=9)
    d.ellipse((105, 340, 919, 684), outline=(6, 182, 212, 190), width=8)
    d.ellipse((350, 350, 674, 674), fill=(20, 27, 39, 255), outline=gold, width=24)
    d.ellipse((417, 275, 607, 465), fill=gold)
    d.ellipse((450, 428, 574, 637), fill=pale)
    d.ellipse((340, 483, 454, 632), fill=gold)
    d.ellipse((570, 483, 684, 632), fill=gold)
    d.ellipse((450, 615, 574, 756), fill=gold)
    d.ellipse((462, 641, 562, 726), fill=(9, 11, 16, 255))
    for cx, cy in ((255, 255), (770, 310), (710, 785)):
        d.ellipse((cx - 18, cy - 18, cx + 18, cy + 18), fill=cyan)
    return im


def monkeybot_icon():
    im, d = base((9, 11, 16, 255), (245, 197, 66, 255))
    gold = (245, 197, 66, 255)
    emerald = (16, 185, 129, 255)
    cyan = (6, 182, 212, 255)
    dark = (15, 19, 28, 255)
    d.arc((220, 130, 804, 770), 190, 350, fill=gold, width=25)
    d.line((512, 145, 512, 260), fill=cyan, width=26)
    d.ellipse((470, 105, 554, 189), fill=cyan)
    d.rounded_rectangle((210, 280, 814, 770), radius=180, fill=dark, outline=emerald, width=28)
    d.ellipse((290, 376, 420, 510), fill=gold)
    d.ellipse((604, 376, 734, 510), fill=gold)
    d.ellipse((325, 405, 385, 475), fill=dark)
    d.ellipse((639, 405, 699, 475), fill=dark)
    d.rounded_rectangle((380, 555, 644, 690), radius=65, fill=emerald)
    d.arc((420, 565, 604, 670), 0, 180, fill=gold, width=18)
    d.line((260, 730, 205, 825), fill=cyan, width=26)
    d.line((764, 730, 819, 825), fill=cyan, width=26)
    return im


def multiplayer_icon():
    im, d = base((9, 11, 16, 255), (139, 92, 246, 255))
    violet = (139, 92, 246, 255)
    cyan = (6, 182, 212, 255)
    pale = (220, 210, 255, 255)
    d.rounded_rectangle((180, 180, 844, 844), radius=90, outline=violet, width=24)
    gap, x0, y0, cell = 32, 245, 245, 235
    for row in range(2):
        for col in range(2):
            x = x0 + col * (cell + gap)
            y = y0 + row * (cell + gap)
            color = violet if (row + col) % 2 == 0 else cyan
            d.rounded_rectangle((x, y, x + cell, y + cell), radius=44, fill=(20, 24, 40, 255), outline=color, width=20)
            d.ellipse((x + 82, y + 65, x + 153, y + 136), fill=color)
            d.rounded_rectangle((x + 58, y + 151, x + 178, y + 195), radius=20, fill=pale)
    d.arc((300, 110, 724, 340), 205, 335, fill=cyan, width=13)
    return im


def emulator_icon():
    im, d = base((9, 11, 16, 255), (6, 182, 212, 255))
    cyan = (6, 182, 212, 255)
    pale = (165, 243, 252, 255)
    gold = (245, 197, 66, 255)
    emerald = (16, 185, 129, 255)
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
    definitions = {
        "ant_legion_universe": universe_icon(),
        "monkeybot_desktop": monkeybot_icon(),
        "monkey_multiplayer": multiplayer_icon(),
        "monkey_emulator": emulator_icon(),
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
