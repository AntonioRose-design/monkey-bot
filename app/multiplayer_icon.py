"""Generate a distinct Cyber Violet / Neon Cyan Monkey MultiPlayer app icon."""
from __future__ import annotations
from pathlib import Path
from PIL import Image, ImageDraw

def _icon(size: int = 512) -> Image.Image:
    scale = size / 512
    px = lambda value: int(round(value * scale))
    image = Image.new("RGBA", (size, size), (7, 9, 18, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((px(12), px(12), size-px(12), size-px(12)), radius=px(112),
                           fill=(10, 12, 25, 255), outline=(139, 92, 246, 255), width=px(12))
    draw.rounded_rectangle((px(30), px(30), size-px(30), size-px(30)), radius=px(92),
                           outline=(6, 182, 212, 180), width=px(4))
    draw.ellipse((px(82), px(82), px(430), px(430)), outline=(139, 92, 246, 255), width=px(12))
    draw.arc((px(55), px(126), px(457), px(394)), 198, 344, fill=(6, 182, 212, 255), width=px(17))
    draw.arc((px(55), px(126), px(457), px(394)), 18, 164, fill=(167, 139, 250, 255), width=px(13))
    for cx, cy, radius, color in (
        (148, 210, 30, (6, 182, 212, 255)),
        (364, 210, 30, (139, 92, 246, 255)),
        (256, 352, 41, (103, 232, 249, 255)),
    ):
        draw.ellipse((px(cx-radius), px(cy-radius), px(cx+radius), px(cy+radius)),
                     fill=(14, 19, 34, 255), outline=color, width=px(11))
    draw.rounded_rectangle((px(192), px(160), px(320), px(286)), radius=px(18),
                           fill=(20, 25, 44, 255), outline=(139, 92, 246, 255), width=px(9))
    draw.line((px(214), px(194), px(298), px(194)), fill=(6, 182, 212, 255), width=px(10))
    draw.line((px(214), px(220), px(274), px(220)), fill=(167, 139, 250, 255), width=px(10))
    draw.line((px(214), px(246), px(286), px(246)), fill=(6, 182, 212, 255), width=px(10))
    return image

def ensure_multiplayer_icons(root: Path | None = None) -> tuple[Path, Path]:
    repository = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    assets = repository / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    image = _icon(512)
    png = assets / "monkey_multiplayer_icon.png"
    ico = assets / "monkey_multiplayer_icon.ico"
    image.resize((256, 256), Image.Resampling.LANCZOS).save(png, "PNG", optimize=True)
    image.save(ico, "ICO", sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])
    return png, ico

def main() -> int:
    png, ico = ensure_multiplayer_icons()
    print(f"Generated {png} and {ico}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
