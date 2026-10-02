"""
Generate via_medals/medals_rotating.gif
Order: 2024 year-side → 2024 animal → 2025 year-side → 2025 animal → 2026 year-side → 2026 animal
Each frame held for 1.8 s; crossfade of 8 blend frames between each (100 ms each).
"""

from pathlib import Path
from PIL import Image, ImageDraw
import numpy as np

BASE   = Path("via_medals/preview")
OUT    = Path("via_medals/medals_rotating.gif")
SIZE   = 280          # output square px
HOLD   = 180          # centiseconds a full frame is shown (1.8 s)
FADE   = 10           # centiseconds per crossfade step
STEPS  = 6            # crossfade blend frames
PALETTE_COLORS = 128  # GIF colour depth

# 2024: year-side (IMG_2050 / Hannibal) → animal-side (IMG_2054 / elephant)
# 2025: year-side (IMG_2053 / VIA Race Germany) → animal-side (IMG_2051 / eagle)
# 2026: year-side (IMG_2049 / Ultima Thule) → animal-side (IMG_2052 / orca)
# rotation: degrees CW to bring medal hole to 12 o'clock
SEQUENCE = [
    ("2050", "VIA I · 2024",            +15),
    ("2054", "VIA I · 2024 · Elephant",  -5),
    ("2053", "VIA II · 2025",            -5),
    ("2051", "VIA II · 2025 · Eagle",     0),
    ("2049", "VIA III · 2026",           -10),
    ("2052", "VIA III · 2026 · Orca",     0),
]


def load_square(num: str, size: int, rotation: int = 0) -> Image.Image:
    """Load a JPEG, centre-crop to square, rotate to 12 o'clock, resize, apply circular mask."""
    img = Image.open(BASE / f"IMG_{num}_hq.jpg").convert("RGBA")
    w, h = img.size
    side = min(w, h)
    left = (w - side) // 2
    top  = (h - side) // 2
    img  = img.crop((left, top, left + side, top + side))

    # Rotate before resizing so we work at full resolution; expand=False keeps square
    if rotation:
        img = img.rotate(-rotation, resample=Image.BICUBIC, expand=False)

    img  = img.resize((size, size), Image.LANCZOS)

    # Circular mask
    mask = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(mask)
    margin = size // 40
    draw.ellipse([margin, margin, size - margin, size - margin], fill=255)

    bg = Image.new("RGBA", (size, size), (245, 245, 245, 255))
    bg.paste(img, mask=mask)
    return bg.convert("RGB")


def crossfade(img_a: Image.Image, img_b: Image.Image, steps: int):
    a = np.array(img_a, dtype=np.float32)
    b = np.array(img_b, dtype=np.float32)
    frames = []
    for i in range(1, steps + 1):
        t = i / (steps + 1)
        blended = (a * (1 - t) + b * t).astype(np.uint8)
        frames.append(Image.fromarray(blended).quantize(colors=PALETTE_COLORS))
    return frames


print("Loading images…")
imgs = [load_square(num, SIZE, rot) for num, _, rot in SEQUENCE]

frames = []
durations = []

for i, img in enumerate(imgs):
    frames.append(img.quantize(colors=PALETTE_COLORS))
    durations.append(HOLD * 10)   # PIL uses milliseconds

    next_img = imgs[(i + 1) % len(imgs)]
    fade_frames = crossfade(img, next_img, STEPS)
    frames.extend(fade_frames)
    durations.extend([FADE * 10] * STEPS)

print(f"Saving {OUT}  ({len(frames)} frames)…")
frames[0].save(
    OUT,
    save_all=True,
    append_images=frames[1:],
    duration=durations,
    loop=0,
    optimize=False,
)
print("Done →", OUT)
