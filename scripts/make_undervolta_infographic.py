#!/usr/bin/env python3
"""Generate the UnderVolta infographic (assets/undervolta.png)."""
from PIL import Image, ImageDraw, ImageFont
from pathlib import Path

W, H, S = 1600, 1000, 2
BG0 = (9, 15, 27)
BG1 = (14, 24, 43)
CARD = (18, 30, 52)
CARD2 = (22, 37, 64)
BORDER = (45, 68, 106)
TEXT = (232, 240, 252)
MUTED = (148, 168, 198)
BLUE = (56, 189, 248)
GREEN = (52, 211, 153)
AMBER = (251, 191, 36)
RED = (248, 113, 113)

FONT_DIR = Path(r"C:\Windows\Fonts")
def font(name, size):
    return ImageFont.truetype(str(FONT_DIR / name), int(size * S))

F_TITLE = font("segoeuib.ttf", 82)
F_SUB = font("segoeui.ttf", 30)
F_H2 = font("segoeuib.ttf", 30)
F_H3 = font("segoeuib.ttf", 22)
F_BODY = font("segoeui.ttf", 21)
F_SMALL = font("segoeui.ttf", 17)
F_TINY = font("segoeuib.ttf", 15)
F_METRIC = font("segoeuib.ttf", 52)
F_METRIC_S = font("segoeuib.ttf", 38)
F_LABEL = font("segoeuib.ttf", 18)
F_AXIS = font("segoeui.ttf", 16)

img = Image.new("RGB", (W * S, H * S), BG0)
d = ImageDraw.Draw(img)
# subtle top gradient
for y in range(H * S):
    t = y / (H * S - 1)
    c = tuple(int(BG0[i] * (1 - t) + BG1[i] * t) for i in range(3))
    d.line([(0, y), (W * S, y)], fill=c)

def sc(v):
    return int(round(v * S))

def rrect(x, y, w, h, fill=CARD, outline=BORDER, r=20, width=2):
    d.rounded_rectangle([sc(x), sc(y), sc(x + w), sc(y + h)], radius=sc(r), fill=fill,
                        outline=outline, width=max(1, sc(width)))

def text(x, y, s, fnt, fill=TEXT, anchor="la"):
    d.text((sc(x), sc(y)), s, font=fnt, fill=fill, anchor=anchor)

def center_text(cx, y, s, fnt, fill=TEXT):
    d.text((sc(cx), sc(y)), s, font=fnt, fill=fill, anchor="ma")

def chip(x, y, label, color=BLUE, bg=None, fnt=F_TINY, padx=14, h=32):
    tw = d.textlength(label, font=fnt) / S
    w = tw + padx * 2
    d.rounded_rectangle([sc(x), sc(y), sc(x + w), sc(y + h)], radius=sc(h / 2),
                        fill=bg or (22, 46, 68), outline=color, width=sc(1.5))
    text(x + padx, y + h / 2 - 1, label, fnt, color, anchor="lm")
    return w

# ---------- header ----------
# brand mark: volt/bolt-like hexagon
cx, cy = 88, 82
d.rounded_rectangle([sc(cx - 26), sc(cy - 28), sc(cx + 26), sc(cy + 28)], radius=sc(14),
                    fill=(20, 42, 70), outline=BLUE, width=sc(3))
d.polygon([(sc(cx + 4), sc(cy - 20)), (sc(cx - 13), sc(cy + 3)), (sc(cx - 1), sc(cy + 3)),
           (sc(cx - 6), sc(cy + 21)), (sc(cx + 14), sc(cy - 4)), (sc(cx + 1), sc(cy - 4))],
          fill=AMBER)

text(136, 38, "UnderVolta", F_TITLE, TEXT)
text(140, 132, "RAM-only VFE undervolt for Tesla V100 and V100S (sm_70)", F_SUB, MUTED)
_chips = [("NO FLASH WRITES", GREEN), ("V100: 1380 MHz", BLUE), ("ECC + GUARD", AMBER)]
_cw = [d.textlength(lbl, font=F_TINY) / S + 28 for lbl, _ in _chips]
_cx = W - 60 - sum(_cw) - 12 * (len(_chips) - 1)
for (lbl, col), w in zip(_chips, _cw):
    chip(_cx, 58, lbl, col)
    _cx += w + 12

# divider
d.line([(sc(60), sc(186)), (sc(W - 60), sc(186))], fill=BORDER, width=sc(2))

# ---------- metric cards ----------
cards = [
    ("GPU0 POWER", "-22.1%", "113 W -> 88 W (+300 short test)", BLUE),
    ("GPU1 POWER", "-20.2%", "114 W -> 91-92 W (+300 short test)", GREEN),
    ("FLASH WRITES", "0", "RAM registry override only", AMBER),
    ("HASH MATCH", "100%", "FFMA + MMA identical to stock", (167, 139, 250)),
]
cw, cg, cy0, ch = 355, 20, 212, 148
for i, (label, metric, sub, col) in enumerate(cards):
    x = 60 + i * (cw + cg)
    rrect(x, cy0, cw, ch, fill=CARD, outline=BORDER, r=18)
    d.rounded_rectangle([sc(x), sc(cy0 + 18), sc(x + 6), sc(cy0 + ch - 18)], radius=sc(3), fill=col)
    text(x + 26, cy0 + 18, label, F_TINY, MUTED)
    text(x + 24, cy0 + 44, metric, F_METRIC, col)
    text(x + 26, cy0 + 110, sub, F_SMALL, TEXT)

# ---------- power ladder chart ----------
px, py, pw, ph = 60, 382, 930, 438
rrect(px, py, pw, ph, fill=CARD, outline=BORDER, r=20)
text(px + 28, py + 22, "Power vs VFE curve offset", F_H2, TEXT)
text(px + 28, py + 62, "Our 2 cards: SM 1380 MHz locked, HBM 877 MHz, 200 W cap, 85% fans", F_SMALL, MUTED)
text(px + 28, py + 88, "Default +100; GPU0 stayed +200; GPU1 failed +300 300 s soak (Xid 172/48)", F_AXIS, AMBER)
# legend
lx = px + 618
d.line([(sc(lx), sc(py + 31)), (sc(lx + 28), sc(py + 31))], fill=BLUE, width=sc(3))
text(lx + 36, py + 21, "GPU0", F_SMALL, TEXT)
d.line([(sc(lx), sc(py + 60)), (sc(lx + 28), sc(py + 60))], fill=GREEN, width=sc(3))
text(lx + 36, py + 50, "GPU1", F_SMALL, TEXT)

plot_l, plot_r = px + 74, px + pw - 38
plot_t, plot_b = py + 118, py + ph - 74
y_min, y_max = 80.0, 120.0
def X(off):
    return plot_l + (plot_r - plot_l) * (off / 500.0)
def Y(watt):
    return plot_b - (plot_b - plot_t) * ((watt - y_min) / (y_max - y_min))

# grid
for wv in (80, 90, 100, 110, 120):
    yy = Y(wv)
    d.line([(sc(plot_l), sc(yy)), (sc(plot_r), sc(yy))], fill=(36, 55, 86), width=sc(1.2))
    text(plot_l - 12, yy - 10, "%d W" % wv, F_AXIS, MUTED, anchor="ra")
for off in (0, 50, 100, 150, 200, 250, 300, 400, 500):
    xx = X(off)
    d.line([(sc(xx), sc(plot_t)), (sc(xx), sc(plot_b))], fill=(29, 45, 72), width=sc(1))
    text(xx, plot_b + 14, "+%d" % off, F_AXIS, MUTED, anchor="ma")
text(plot_r, plot_b + 42, "VFE curve offset (MHz-equivalent)", F_AXIS, MUTED, anchor="ra")

gpu0 = [(0, 113), (200, 94), (300, 88), (400, 87), (500, 87)]
gpu1 = [(0, 114), (50, 109), (75, 107), (100, 105), (125, 103), (150, 102),
        (175, 98), (200, 97), (250, 92), (300, 91.5), (400, 92), (500, 92)]
# highlight +300 column
xx300 = X(300)
for yy in range(plot_t, plot_b, 12):
    d.line([(sc(xx300), sc(yy)), (sc(xx300), sc(min(yy + 6, plot_b)))], fill=(80, 105, 140), width=sc(1))
text(xx300 + 8, plot_t + 4, "+300: 88 W / 91-92 W", F_SMALL, TEXT)

def line(points, col, dash=False):
    pts = [(X(off), Y(w)) for off, w in points]
    if dash:
        for a, b in zip(pts, pts[1:]):
            # simple dashed segment
            import math
            dx, dy = b[0] - a[0], b[1] - a[1]
            dist = math.hypot(dx, dy)
            n = max(1, int(dist / 10))
            for i in range(n):
                if i % 2 == 0:
                    t0, t1 = i / n, min(1.0, (i + 0.7) / n)
                    d.line([(sc(a[0] + dx * t0), sc(a[1] + dy * t0)),
                            (sc(a[0] + dx * t1), sc(a[1] + dy * t1))], fill=col, width=sc(3))
    else:
        d.line([(sc(x), sc(y)) for x, y in pts], fill=col, width=sc(4), joint="curve")
    for x, y in pts:
        r = 5
        d.ellipse([sc(x - r), sc(y - r), sc(x + r), sc(y + r)], fill=BG1, outline=col, width=sc(3))

line(gpu0, BLUE, dash=True)
line(gpu1, GREEN)
# annotate endpoints
text(X(500) + 8, Y(87) - 10, "87 W", F_TINY, BLUE)
text(X(300) + 12, Y(91.5) + 6, "91-92 W", F_TINY, GREEN)
text(X(0) - 6, Y(113) - 30, "113 W", F_TINY, BLUE, anchor="la")
text(X(0) + 22, Y(114) + 10, "114 W", F_TINY, GREEN, anchor="la")

# ---------- right column: how it works ----------
rx, ry, rw, rh = 1018, 382, 522, 214
rrect(rx, ry, rw, rh, fill=CARD, outline=BORDER, r=20)
text(rx + 24, ry + 18, "How it works", F_H2, TEXT)
steps = [
    ("1", "Dump your vBIOS, build payload for it"),
    ("2", "Inject into RAM registry before adapters open"),
    ("3", "VFE curve shifts up: lower voltage at 1380 MHz"),
    ("4", "Reboot restores stock; persist when proven"),
]
for i, (n, desc) in enumerate(steps):
    yy = ry + 66 + i * 34
    d.ellipse([sc(rx + 26), sc(yy - 2), sc(rx + 52), sc(yy + 24)], fill=(24, 52, 82), outline=BLUE, width=sc(2))
    text(rx + 39, yy + 9, n, F_TINY, BLUE, anchor="mm")
    text(rx + 64, yy + 1, desc, F_BODY, TEXT)

# ---------- right column: boot guard ----------
gy = 614
rrect(rx, gy, rw, 206, fill=CARD, outline=BORDER, r=20)
text(rx + 24, gy + 18, "Boot guard + opt-in persistence", F_H2, TEXT)
items = [
    ("100 ms", "ECC / retired-page watcher"),
    ("2 s", "temp, power, Xid telemetry"),
    ("Latch", "stop GPU work + snapshot"),
    ("Deadman", "stale heartbeat fail-safe"),
]
for i, (a, b) in enumerate(items):
    col = i % 2
    row = i // 2
    bx = rx + 24 + col * 244
    by = gy + 70 + row * 60
    d.rounded_rectangle([sc(bx), sc(by), sc(bx + 228), sc(by + 48)], radius=sc(12),
                        fill=CARD2, outline=(50, 76, 116), width=sc(1.5))
    text(bx + 14, by + 7, a, F_LABEL, AMBER if i < 2 else GREEN)
    text(bx + 14, by + 26, b, F_TINY, MUTED)

# ---------- bottom band ----------
by = 842
rrect(60, by, W - 120, 92, fill=(15, 29, 50), outline=BORDER, r=18)
bottoms = [
    ("TESTED", "2x V100-PCIE-16GB", BLUE),
    ("STOCK MEMORY", "HBM 877 MHz untouched", GREEN),
    ("SAFETY", "200 W cap / ECC / 85% fans", AMBER),
    ("VERIFY", "TC + FP64 + HBM integrity hashes", (167, 139, 250)),
]
for i, (lab, desc, col) in enumerate(bottoms):
    x = 86 + i * 366
    text(x, by + 18, lab, F_TINY, col)
    text(x, by + 42, desc, F_BODY, TEXT)

text(60, 954, "github.com/VideoBeeYT/UnderVolta  |  No shipped firmware  |  BeeFast ecosystem", F_SMALL, MUTED)
text(W - 60, 954, "RAM-only  |  No SPI flash writes  |  Reboot restores stock", F_SMALL, MUTED, anchor="ra")

out = Path(__file__).resolve().parent.parent / "assets" / "undervolta.png"
out.parent.mkdir(parents=True, exist_ok=True)
img.resize((W, H), Image.LANCZOS).save(out, optimize=True)
print(out)
