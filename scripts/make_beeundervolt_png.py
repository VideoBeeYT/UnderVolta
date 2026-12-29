#!/usr/bin/env python3
"""Generate the beeundervolt-v100 infographic (clean, code-drawn PNG)."""
from PIL import Image, ImageDraw, ImageFont, ImageFilter
import math, os

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "beeundervolt-v100.png")
W, H, S = 1920, 1080, 2
W2, H2 = W * S, H * S

# palette
BG0 = (9, 14, 26)
BG1 = (14, 25, 44)
CARD = (20, 31, 52)
CARD2 = (24, 37, 61)
BORDER = (48, 67, 98)
WHITE = (242, 246, 255)
MUTED = (150, 168, 195)
DIM = (108, 126, 156)
GREEN = (62, 232, 176)
GREEN_D = (20, 120, 96)
BLUE = (80, 170, 255)
AMBER = (255, 190, 90)
RED = (255, 110, 120)

FONT_DIR = r"C:\Windows\Fonts"
def font(name, size):
    return ImageFont.truetype(os.path.join(FONT_DIR, name), int(size * S))

f_title = font("bahnschrift.ttf", 108)
f_sub = font("segoeui.ttf", 30)
f_tag = font("segoeuib.ttf", 22)
f_label = font("segoeuib.ttf", 24)
f_big = font("bahnschrift.ttf", 78)
f_big2 = font("bahnschrift.ttf", 62)
f_delta = font("segoeuib.ttf", 30)
f_h = font("segoeuib.ttf", 27)
f_body = font("segoeui.ttf", 24)
f_small = font("segoeui.ttf", 20)
f_tiny = font("segoeui.ttf", 17)
f_mono = font("consola.ttf", 19)
f_chip = font("segoeuib.ttf", 20)
f_soon = font("bahnschrift.ttf", 50)
f_arrow = font("segoeui.ttf", 46)

img = Image.new("RGB", (W2, H2), BG0)
d = ImageDraw.Draw(img, "RGBA")

# vertical gradient
for yy in range(H2):
    t = yy / (H2 - 1)
    c = tuple(int(BG0[i] + (BG1[i] - BG0[i]) * t) for i in range(3))
    d.line([(0, yy), (W2, yy)], fill=c)

# soft glows
glow = Image.new("RGBA", (W2, H2), (0, 0, 0, 0))
gd = ImageDraw.Draw(glow)
for (cx, cy, r, col, a) in [
    (260, 120, 620, (40, 190, 160), 55),
    (1750, 130, 560, (60, 120, 255), 55),
    (1500, 980, 520, (40, 210, 160), 35),
]:
    gd.ellipse([(cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S], fill=col + (a,))
glow = glow.filter(ImageFilter.GaussianBlur(160 * S))
img = Image.alpha_composite(img.convert("RGBA"), glow).convert("RGB")
d = ImageDraw.Draw(img, "RGBA")

# faint grid
for x in range(0, W, 80):
    d.line([(x * S, 0), (x * S, H2)], fill=(255, 255, 255, 6), width=1)
for y in range(0, H, 80):
    d.line([(0, y * S), (W2, y * S)], fill=(255, 255, 255, 6), width=1)

def rr(x, y, w, h, r, fill, outline=None, width=2):
    d.rounded_rectangle([x * S, y * S, (x + w) * S, (y + h) * S], radius=r * S, fill=fill,
                        outline=outline, width=width * S)

def text(x, y, s, f, fill=WHITE, anchor="la"):
    d.text((x * S, y * S), s, font=f, fill=fill, anchor=anchor)

def tw(s, f):
    b = d.textbbox((0, 0), s, font=f)
    return (b[2] - b[0]) / S

# header
rr(90, 68, 340, 44, 22, (30, 54, 78), None)
text(110, 78, "PROJECT BEEUNDERVOLT", f_tag, GREEN)
text(88, 128, "beeundervolt-v100", f_title, WHITE)
text(94, 252, "2× Tesla V100-PCIE-16GB  ·  VFE curve undervolt  ·  RAM-only, zero flash", f_sub, MUTED)

# coming soon badge
bx, by, bw, bh = 1438, 76, 392, 118
rr(bx, by, bw, bh, 24, (48, 37, 18), AMBER, 3)
text(bx + bw / 2, by + 21, "COMING SOON", f_soon, AMBER, "ma")
text(bx + bw / 2, by + 86, "beeundervolt-v100 release", f_small, (228, 198, 150), "ma")

# metric cards
card_y, card_h, card_w = 320, 272, 560
# GPU0 card
x0 = 90
rr(x0, card_y, card_w, card_h, 26, CARD, BORDER, 2)
text(x0 + 30, card_y + 26, "GPU0  ·  0000:02:00.0", f_label, BLUE)
sx0 = x0 + 30
sw0 = tw("113 W", f_big2)
text(sx0, card_y + 82, "113 W", f_big2, (185, 196, 214))
text(sx0 + sw0 + 14, card_y + 92, "→", f_arrow, DIM)
text(sx0 + sw0 + 66, card_y + 82, "88 W", f_big, GREEN)
pw0 = tw("−22.1% power", f_delta) + 44
rr(sx0, card_y + 182, pw0, 48, 24, (18, 70, 57), None)
text(sx0 + 22, card_y + 191, "−22.1% power", f_delta, GREEN)
text(sx0 + pw0 + 18, card_y + 192, "same 1380 MHz clock", f_small, MUTED)
text(sx0, card_y + 240, "Peak temp  43 °C → ", f_small, MUTED)
text(sx0 + tw("Peak temp  43 °C → ", f_small), card_y + 240, "40 °C", f_small, GREEN)

# GPU1 card
x1 = 680
rr(x1, card_y, card_w, card_h, 26, CARD, BORDER, 2)
text(x1 + 30, card_y + 26, "GPU1  ·  0000:03:00.0", f_label, BLUE)
sx1 = x1 + 30
sw1 = tw("114 W", f_big2)
text(sx1, card_y + 82, "114 W", f_big2, (185, 196, 214))
text(sx1 + sw1 + 14, card_y + 92, "→", f_arrow, DIM)
text(sx1 + sw1 + 66, card_y + 82, "91 W", f_big, GREEN)
pw1 = tw("−20.2% power", f_delta) + 44
rr(sx1, card_y + 182, pw1, 48, 24, (18, 70, 57), None)
text(sx1 + 22, card_y + 191, "−20.2% power", f_delta, GREEN)
text(sx1 + pw1 + 18, card_y + 192, "same 1380 MHz clock", f_small, MUTED)
text(sx1, card_y + 240, "Peak temp  41 °C → ", f_small, MUTED)
text(sx1 + tw("Peak temp  41 °C → ", f_small), card_y + 240, "39 °C", f_small, GREEN)

# method card
x2 = 1270
rr(x2, card_y, 560, card_h, 26, CARD2, BORDER, 2)
text(x2 + 30, card_y + 26, "HOW IT WORKS", f_label, AMBER)
text(x2 + 30, card_y + 72, "VFE +300 MHz curve shift", f_h, WHITE)
text(x2 + 30, card_y + 116, "Same voltage → +300 MHz headroom.", f_body, MUTED)
text(x2 + 30, card_y + 148, "At stock 1380 MHz the PMU picks a", f_body, MUTED)
text(x2 + 30, card_y + 180, "lower voltage step. No clock was raised.", f_body, MUTED)
rr(x2 + 30, card_y + 214, 498, 30, 15, (20, 45, 66), None)
text(x2 + 44, card_y + 218, "RAM vBIOS override · physical flash untouched", f_tiny, (190, 220, 240))

# chart card
cy, ch = 614, 292
rr(90, cy, 1110, ch, 26, CARD, BORDER, 2)
text(122, cy + 24, "MEDIAN GPU BOARD POWER UNDER IDENTICAL LOAD", f_label, (210, 222, 240))
rr(918, cy + 18, 252, 40, 20, (18, 70, 57), None)
text(1044, cy + 25, "−20 to −22% vs stock", f_body, GREEN, "ma")
# bars
bars = [
    ("GPU0 stock", 113, (112, 128, 154)),
    ("GPU0 +300", 88, GREEN),
    ("GPU1 stock", 114, (112, 128, 154)),
    ("GPU1 +300", 91, GREEN),
]
bx0 = 260
bmax = 114.0
bwmax = 760.0
by0 = cy + 80
row_h = 43
for i, (label, val, col) in enumerate(bars):
    yy = by0 + i * row_h
    text(122, yy + 6, label, f_body, WHITE if "+300" in label else MUTED)
    xbar = bx0
    wbar = bwmax * (val / bmax)
    rr(xbar, yy, bwmax, 30, 15, (26, 38, 60), None)
    rr(xbar, yy, wbar, 30, 15, col, None)
    text(xbar + wbar + 16, yy + 3, f"{val} W", f_delta, col)
text(1170, cy + 260, "Deterministic TC + FFMA stress · 60 s soak each", f_small, DIM, "ra")

# verification card
vx = 1230
rr(vx, cy, 600, ch, 26, CARD, BORDER, 2)
text(vx + 30, cy + 24, "VERIFIED AT THE EDGE", f_label, GREEN)
items = [
    "1380 MHz locked · no clock increase",
    "FFMA + MMA hashes bit-identical",
    "60 s combined soak per GPU, clean",
    "ECC 0 / 0 · 0 retired pages",
    "+500 reached voltage floor",
    "Backed off to +300 for margin",
]
for i, it in enumerate(items):
    yy = cy + 68 + i * 35
    d.ellipse([(vx + 32) * S, (yy + 8) * S, (vx + 42) * S, (yy + 18) * S], fill=GREEN)
    text(vx + 54, yy, it, f_body, WHITE if i < 4 else MUTED)

# footer feature chips
features = [
    "100 ms ECC kill-switch guard",
    "ECC on · 200 W cap · 85% fans",
    "HBM 877.5 MHz untouched",
    "Boot service · per-GPU payloads",
    "Reboot = 100% stock",
]
fx = 90
fy = 936
for i, ft in enumerate(features):
    w = tw(ft, f_chip) + 48
    rr(fx, fy, w, 46, 23, (18, 32, 52), BORDER, 1)
    d.ellipse([(fx + 18) * S, (fy + 18) * S, (fx + 28) * S, (fy + 28) * S], fill=GREEN if i != 1 else AMBER)
    text(fx + 36, fy + 10, ft, f_chip, (215, 226, 242))
    fx += w + 12

# footer note
text(90, 1012, "Measured 28 Dec 2026 · Tesla V100-PCIE-16GB 16GB · stock 877.5 MHz HBM · deterministic hard_stress / verify_kernel / verify_mma", f_tiny, DIM)
text(1830, 1012, "beeundervolt-v100", f_mono, (130, 160, 190), "ra")

img = img.resize((W, H), Image.LANCZOS)
img.save(OUT, "PNG", optimize=True)
print("saved", OUT, img.size, os.path.getsize(OUT))
