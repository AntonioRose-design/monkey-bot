#!/usr/bin/env python3
"""Generate the 256x256 Solar Banana Gold / Deep Obsidian MonkeyBot icon."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter
import math

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "monkeybot_icon.png"
SIZE = 256
im = Image.new("RGBA", (SIZE, SIZE), (5, 7, 12, 255))
pix = im.load()
for y in range(SIZE):
    for x in range(SIZE):
        glow = max(0, 1 - math.sqrt((x-128)**2 + (y-118)**2) / 185)
        pix[x, y] = (int(5+22*glow), int(7+13*glow), int(13+4*glow), 255)
halo = Image.new("RGBA", im.size, (0,0,0,0))
hd = ImageDraw.Draw(halo)
hd.ellipse((23,20,233,230), outline=(250,180,24,180), width=5)
halo = halo.filter(ImageFilter.GaussianBlur(8))
im.alpha_composite(halo)
d = ImageDraw.Draw(im)
d.ellipse((28,25,228,225), outline=(250,190,40,235), width=3)
d.ellipse((36,33,220,217), outline=(117,75,15,180), width=1)
d.ellipse((18,89,91,174), fill=(16,18,24), outline=(218,148,22), width=5)
d.ellipse((165,89,238,174), fill=(16,18,24), outline=(218,148,22), width=5)
d.ellipse((31,101,79,163), fill=(174,91,29), outline=(250,190,65), width=3)
d.ellipse((177,101,225,163), fill=(174,91,29), outline=(250,190,65), width=3)
d.ellipse((52,39,204,220), fill=(13,16,22), outline=(232,164,30), width=5)
d.polygon([(68,75),(61,47),(87,62),(98,27),(119,57),(139,23),(151,58),(180,39),(174,78)], fill=(20,22,28), outline=(237,166,36))
d.ellipse((72,79,184,191), fill=(224,137,54), outline=(255,204,92), width=3)
d.ellipse((80,91,176,169), fill=(246,184,100))
d.polygon([(79,111),(111,99),(123,112),(94,119)], fill=(20,18,18))
d.polygon([(133,112),(145,99),(177,111),(162,119)], fill=(20,18,18))
d.ellipse((91,112,119,143), fill=(255,207,45), outline=(31,24,14), width=3)
d.ellipse((137,112,165,143), fill=(255,207,45), outline=(31,24,14), width=3)
d.ellipse((100,117,113,138), fill=(13,13,16)); d.ellipse((144,117,157,138), fill=(13,13,16))
d.ellipse((103,119,108,124), fill=(255,255,230)); d.ellipse((147,119,152,124), fill=(255,255,230))
d.ellipse((91,137,165,183), fill=(255,211,145), outline=(177,103,42), width=2)
d.ellipse((119,145,137,157), fill=(45,26,22))
d.arc((105,151,151,179), start=8, end=172, fill=(50,27,18), width=3)
d.arc((45,42,211,205), start=192, end=348, fill=(255,195,35), width=8)
d.rounded_rectangle((36,105,60,160), radius=9, fill=(26,30,38), outline=(255,190,31), width=4)
d.rounded_rectangle((196,105,220,160), radius=9, fill=(26,30,38), outline=(255,190,31), width=4)
d.polygon([(75,189),(99,178),(157,178),(181,189),(195,242),(61,242)], fill=(14,18,25), outline=(205,137,23))
d.arc((96,190,160,236), start=195, end=345, fill=(255,196,37), width=8)
d.arc((145,188,239,270), start=105, end=285, fill=(255,194,20), width=13)
d.arc((153,195,229,260), start=105, end=285, fill=(255,229,93), width=5)
d.line((82,91,109,82), fill=(255,207,65), width=4)
d.line((147,82,174,91), fill=(255,207,65), width=4)
d.ellipse((25,61,31,67), fill=(255,204,51)); d.ellipse((224,65,230,71), fill=(255,204,51))
OUT.parent.mkdir(parents=True, exist_ok=True)
im.convert("RGB").resize((256,256), Image.Resampling.LANCZOS).save(OUT, "PNG", optimize=True)
print(OUT)
