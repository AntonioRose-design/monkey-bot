"""Generate the Beard & Monkey Ant Legion Universe app icons."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "universe_icon.png"


def font(size: int, bold: bool = False):
    candidates = (
        ["C:/Windows/Fonts/arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
        if bold else
        ["C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    )
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default()


def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    size = 512
    image = Image.new("RGBA", (size, size), (8, 11, 17, 255))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((22, 22, 490, 490), radius=104, fill=(18, 23, 32, 255), outline=(245, 197, 66, 255), width=10)
    draw.ellipse((72, 72, 440, 440), outline=(190, 139, 43, 220), width=7)
    draw.polygon([(140, 205), (180, 108), (255, 174), (330, 108), (372, 205), (345, 260), (167, 260)], fill=(245, 197, 66, 255))
    draw.line((160, 270, 352, 270), fill=(255, 232, 160, 255), width=9)
    # Twin founder marks: a beard silhouette and a monkey head, unified under one crest.
    draw.ellipse((146, 288, 242, 384), fill=(225, 229, 235, 255))
    draw.polygon([(146, 337), (163, 383), (194, 411), (225, 383), (242, 337), (220, 350), (194, 359), (168, 350)], fill=(225, 229, 235, 255))
    draw.ellipse((268, 288, 366, 386), fill=(173, 115, 48, 255))
    draw.ellipse((258, 313, 290, 351), fill=(224, 173, 93, 255))
    draw.ellipse((346, 313, 378, 351), fill=(224, 173, 93, 255))
    draw.ellipse((288, 319, 301, 332), fill=(18, 23, 32, 255))
    draw.ellipse((333, 319, 346, 332), fill=(18, 23, 32, 255))
    draw.ellipse((305, 344, 329, 360), fill=(245, 197, 66, 255))
    title = "ANT LEGION"
    box = draw.textbbox((0, 0), title, font=font(27, True))
    draw.text(((size-(box[2]-box[0]))/2, 420), title, font=font(27, True), fill=(255, 241, 194, 255))
    image.save(OUT, "PNG", optimize=True)
    image.save(ROOT / "assets" / "universe_icon.ico", sizes=[(256,256),(128,128),(64,64),(32,32),(16,16)])
    print(f"Generated {OUT}")


if __name__ == "__main__":
    main()
