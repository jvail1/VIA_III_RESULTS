#!/usr/bin/env python3
"""Generate Triple Crown celebration MP4 for Instagram (1080×1080).

Coin-flips all three VIA medals simultaneously with staggered phase offsets;
the 14 triple-crown riders fade in name-by-name below.
"""

import math
from pathlib import Path

import imageio
import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE    = Path(__file__).parent
PREVIEW = HERE / "via_medals" / "preview"
OUT     = HERE / "triple_crown.mp4"

# ── Layout & timing ────────────────────────────────────────────────────────────
SIZE   = 1080
FPS    = 24

TOTAL_S      = 22.0
INTRO_S      = 1.4   # title + medals fade in
NAME_START_S = 2.2   # first name appears
NAME_STEP_S  = 0.85  # seconds between each successive name
HOLD_GLOW_S  = 0.35  # extra glow pulse per name on appearance

SPIN_PERIOD   = 3.4  # seconds per full 360° coin flip
PHASE_OFFSETS = [0, 2 * math.pi / 3, 4 * math.pi / 3]

MEDAL_D  = 264        # medal circle diameter
MEDAL_Y  = 316        # medal circle center Y
MEDAL_XS = [180, 540, 900]

NAME_COL_X   = [82, 552]   # left-aligned X for each column
NAME_Y_START = 586
NAME_ROW_H   = 62

# ── Colour palette ─────────────────────────────────────────────────────────────
BG   = (13,  17,  23)
FG   = (230, 237, 243)
GOLD = (255, 198,  52)
DIM  = (88,  98, 110)

# ── Medal definitions ──────────────────────────────────────────────────────────
# (front_file, front_rot_cw, back_file, back_rot_cw, year_label)
MEDALS_DEF = [
    ("IMG_2050_hq.jpg", +15, "IMG_2054_hq.jpg", -5,  "VIA I · 2024"),
    ("IMG_2053_hq.jpg",  -5, "IMG_2051_hq.jpg",  0,  "VIA II · 2025"),
    ("IMG_2049_hq.jpg", -10, "IMG_2052_hq.jpg",  0,  "VIA III · 2026"),
]

# ── Riders (sorted alphabetically for display) ─────────────────────────────────
RIDERS = sorted([
    "Anisa Aubin",             "Jason Vail",
    "Adam Bialek",             "Jair Hoogland",
    "Jan-Willem Bobbink",      "Laurens Wolting",
    "Lucas Becker",            "Sam Muscat",
    "Matthew Downie",          "Bruno Wicht",
    "Enrico Halix & M. Weise", "Calvin OKeeffe",
    "Harry Johnson",           "Johannes Zapotoczky",
])


# ── Helpers ────────────────────────────────────────────────────────────────────
def _blend(c1, c2, t):
    return tuple(int(a + (b - a) * t) for a, b in zip(c1, c2))


def load_face(fname, rot_cw, size):
    """Crop to square, rotate, resize, apply circular mask → RGBA."""
    img = Image.open(PREVIEW / fname).convert("RGBA")
    w, h = img.size
    side = min(w, h)
    img = img.crop(((w - side) // 2, (h - side) // 2,
                    (w + side) // 2, (h + side) // 2))
    if rot_cw:
        img = img.rotate(-rot_cw, resample=Image.BICUBIC, expand=False)
    img = img.resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    m = size // 50
    ImageDraw.Draw(mask).ellipse([m, m, size - m, size - m], fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, mask=mask)
    return out


def coin_paste(canvas, front, back, angle, cx, cy, alpha):
    """Composite a coin-flipping medal onto canvas at (cx, cy)."""
    cos_a = math.cos(angle)
    face  = front if cos_a >= 0 else back
    scale = max(abs(cos_a), 0.015)
    w     = max(2, int(MEDAL_D * scale))
    squished = face.resize((w, MEDAL_D), Image.LANCZOS)

    # Modulate alpha channel for fade-in
    arr = np.array(squished, dtype=np.uint16)
    arr[..., 3] = (arr[..., 3] * alpha).astype(np.uint16).clip(0, 255)
    squished = Image.fromarray(arr.astype(np.uint8))

    x = cx - w // 2
    y = cy - MEDAL_D // 2
    # Clamp to canvas
    if 0 <= x <= SIZE - w and 0 <= y <= SIZE - MEDAL_D:
        canvas.paste(squished, (x, y), mask=squished.split()[3])


def draw_text_centered(draw, text, font, y, color):
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    draw.text(((SIZE - tw) // 2, y), text, font=font, fill=color)


# ── Load assets once ───────────────────────────────────────────────────────────
print("Loading medal images…")
medal_faces = []
for ff, fr, bf, br, _ in MEDALS_DEF:
    medal_faces.append((load_face(ff, fr, MEDAL_D), load_face(bf, br, MEDAL_D)))

try:
    FONT_TITLE  = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 68)
    FONT_LEGEND = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 29)
    FONT_LABEL  = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 24)
    FONT_NAME   = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 33)
except OSError:
    FONT_TITLE = FONT_LEGEND = FONT_LABEL = FONT_NAME = ImageFont.load_default()


# ── Frame renderer ─────────────────────────────────────────────────────────────
def render_frame(t):
    canvas = Image.new("RGB", (SIZE, SIZE), BG)
    draw   = ImageDraw.Draw(canvas)

    global_a = min(1.0, t / INTRO_S)   # 0→1 during fade-in

    # ── Title ──────────────────────────────────────────────────────────────────
    title_color = _blend(BG, GOLD, global_a)
    draw_text_centered(draw, "VIA TRIPLE CROWN", FONT_TITLE, 44, title_color)

    legend_color = _blend(BG, DIM, global_a)
    draw_text_centered(draw, "Triple Crown Participants  ·  2024 · 2025 · 2026",
                       FONT_LEGEND, 128, legend_color)

    # ── Medals ─────────────────────────────────────────────────────────────────
    for i, ((front, back), (_, _, _, _, label)) in enumerate(
            zip(medal_faces, MEDALS_DEF)):
        angle = 2 * math.pi * t / SPIN_PERIOD + PHASE_OFFSETS[i]
        coin_paste(canvas, front, back, angle, MEDAL_XS[i], MEDAL_Y, global_a)

        label_color = _blend(BG, DIM, global_a)
        bbox = draw.textbbox((0, 0), label, font=FONT_LABEL)
        lw = bbox[2] - bbox[0]
        draw.text((MEDAL_XS[i] - lw // 2, MEDAL_Y + MEDAL_D // 2 + 12),
                  label, font=FONT_LABEL, fill=label_color)

    # ── Separator ──────────────────────────────────────────────────────────────
    sep_color = _blend(BG, (38, 48, 60), global_a)
    draw.line([(60, 553), (SIZE - 60, 553)], fill=sep_color, width=1)

    # ── Names ──────────────────────────────────────────────────────────────────
    for i, name in enumerate(RIDERS):
        appear_t  = NAME_START_S + i * NAME_STEP_S
        name_a    = max(0.0, min(1.0, (t - appear_t) / 0.45))
        if name_a <= 0:
            continue

        # Brief glow on appearance
        glow_t  = max(0.0, (t - appear_t) / HOLD_GLOW_S)
        glow    = max(0.0, 1.0 - glow_t) * name_a   # fades out quickly
        txt_col = _blend(_blend(BG, FG, name_a), GOLD, glow * 0.6)

        col = i // 7
        row = i % 7
        x   = NAME_COL_X[col]
        y   = NAME_Y_START + row * NAME_ROW_H
        draw.text((x, y), name, font=FONT_NAME, fill=txt_col)

    return np.array(canvas)


# ── Render & write ─────────────────────────────────────────────────────────────
total_frames = int(TOTAL_S * FPS)
print(f"Rendering {total_frames} frames at {FPS} fps → {OUT.name}")

writer = imageio.get_writer(str(OUT), fps=FPS, codec="libx264",
                            quality=9, macro_block_size=1)
for n in range(total_frames):
    t = n / FPS
    writer.append_data(render_frame(t))
    if n % 48 == 0 or n == total_frames - 1:
        print(f"  {n + 1}/{total_frames}  ({t:.1f}s)")

writer.close()
size_mb = OUT.stat().st_size / 1_048_576
print(f"Done — {size_mb:.1f} MB  →  {OUT}")
