#!/usr/bin/env python3
"""Generate UnderVolta visual assets (deterministic PIL drawings, ASCII text only).

Outputs:
  assets/v100-gpu.png      Tesla V100 illustration + RAM-only / HBM / guard callouts
  assets/install-flow.png  one-command install pipeline
  assets/guard-flow.png    boot guard + deadman architecture
  assets/stress-matrix.png verify hashes + hard stress phases + safety envelope
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

S = 2  # supersampling factor

BG0 = (9, 15, 27)
BG1 = (14, 24, 43)
CARD = (18, 30, 52)
CARD2 = (22, 37, 64)
CARD3 = (16, 28, 48)
BORDER = (45, 68, 106)
GRID = (22, 36, 58)
TEXT = (232, 240, 252)
MUTED = (148, 168, 198)
DIM = (100, 121, 152)
BLUE = (56, 189, 248)
GREEN = (52, 211, 153)
AMBER = (251, 191, 36)
PURPLE = (167, 139, 250)
RED = (248, 113, 113)
STEEL = (154, 170, 192)
STEEL_D = (78, 94, 116)
STEEL_L = (206, 218, 234)
PCB = (16, 62, 56)
PCB_TRACE = (28, 98, 84)
GOLD = (214, 176, 66)

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "assets"

_FONT_DIRS = [
    Path(r"C:\Windows\Fonts"),
    Path("/usr/share/fonts/truetype/dejavu"),
    Path("/usr/share/fonts/truetype/liberation"),
    Path("/usr/share/fonts/truetype/liberation2"),
    Path("/usr/share/fonts/dejavu"),
]
_FONT_FILES = {
    "bold": ["segoeuib.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"],
    "regular": ["segoeui.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"],
    "mono": ["consola.ttf", "DejaVuSansMono.ttf", "LiberationMono-Regular.ttf"],
    "monob": ["consolab.ttf", "DejaVuSansMono-Bold.ttf", "LiberationMono-Bold.ttf"],
}
_FONTS = {}
_FONT_PATHS = {}


def _font_path(kind):
    if kind in _FONT_PATHS:
        return _FONT_PATHS[kind]
    found = None
    for d in _FONT_DIRS:
        for name in _FONT_FILES[kind]:
            p = d / name
            if p.exists():
                found = str(p)
                break
        if found:
            break
    _FONT_PATHS[kind] = found
    return found


def font(kind, size):
    key = (kind, round(size, 2))
    if key not in _FONTS:
        path = _font_path(kind)
        px = max(6, int(round(size * S)))
        if path:
            _FONTS[key] = ImageFont.truetype(path, px)
        else:
            _FONTS[key] = ImageFont.load_default()
    return _FONTS[key]


def wrap_text(draw, s, kind, size, max_w):
    """Word-wrap text to max_w logical pixels. Honors explicit newlines."""
    f = font(kind, size)
    lines = []
    for para in s.split("\n"):
        words = para.split()
        if not words:
            lines.append("")
            continue
        cur = words[0]
        for w in words[1:]:
            trial = cur + " " + w
            if draw.textlength(trial, font=f) / S <= max_w:
                cur = trial
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
    return lines


class Canvas:
    def __init__(self, w, h, grid=False):
        self.w = w
        self.h = h
        self.img = Image.new("RGB", (w * S, h * S), BG0)
        self.d = ImageDraw.Draw(self.img)
        # subtle top-to-bottom gradient
        for y in range(h * S):
            t = y / (h * S - 1)
            c = tuple(int(BG0[i] * (1 - t) + BG1[i] * t) for i in range(3))
            self.d.line([(0, y), (w * S, y)], fill=c)
        if grid:
            for gx in range(60, w, 80):
                self.d.line([(self.sc(gx), 0), (self.sc(gx), self.sc(h))], fill=GRID, width=1)
            for gy in range(60, h, 80):
                self.d.line([(0, self.sc(gy)), (self.sc(w), self.sc(gy))], fill=GRID, width=1)

    @staticmethod
    def sc(v):
        return int(round(v * S))

    def rrect(self, x, y, w, h, fill=CARD, outline=BORDER, r=18, width=2):
        self.d.rounded_rectangle(
            [self.sc(x), self.sc(y), self.sc(x + w), self.sc(y + h)],
            radius=self.sc(r), fill=fill, outline=outline, width=max(1, self.sc(width)))

    def rect(self, x, y, w, h, fill=CARD, outline=None, width=1):
        self.d.rectangle([self.sc(x), self.sc(y), self.sc(x + w), self.sc(y + h)],
                         fill=fill, outline=outline, width=max(1, self.sc(width)))

    def line(self, x1, y1, x2, y2, col=BORDER, width=2):
        self.d.line([(self.sc(x1), self.sc(y1)), (self.sc(x2), self.sc(y2))],
                    fill=col, width=max(1, self.sc(width)))

    def circle(self, cx, cy, r, fill=None, outline=None, width=2):
        self.d.ellipse([self.sc(cx - r), self.sc(cy - r), self.sc(cx + r), self.sc(cy + r)],
                       fill=fill, outline=outline, width=max(1, self.sc(width)))

    def poly(self, pts, fill=None, outline=None):
        p = [(self.sc(x), self.sc(y)) for x, y in pts]
        self.d.polygon(p, fill=fill, outline=outline)

    def text(self, x, y, s, size=18, kind="regular", fill=TEXT, anchor="la"):
        self.d.text((self.sc(x), self.sc(y)), s, font=font(kind, size), fill=fill, anchor=anchor)

    def text_w(self, s, size=18, kind="regular"):
        return self.d.textlength(s, font=font(kind, size)) / S

    def paragraph(self, x, y, s, max_w, size=16, kind="regular", fill=TEXT, lh=None, anchor="la"):
        lh = lh or size * 1.38
        lines = wrap_text(self.d, s, kind, size, max_w)
        for i, ln in enumerate(lines):
            self.text(x, y + i * lh, ln, size, kind, fill, anchor)
        return len(lines) * lh

    def pill(self, x, y, label, col=BLUE, bg=None, size=14, kind="bold", h=30, padx=14, anchor="la"):
        tw = self.text_w(label, size, kind)
        w = tw + padx * 2
        if anchor == "ra":
            x = x - w
        elif anchor == "ma":
            x = x - w / 2.0
        self.d.rounded_rectangle([self.sc(x), self.sc(y), self.sc(x + w), self.sc(y + h)],
                                 radius=self.sc(h / 2.0), fill=bg or (22, 46, 68),
                                 outline=col, width=max(1, self.sc(1.5)))
        self.text(x + w / 2.0, y + h / 2.0, label, size, kind, col, anchor="mm")
        return w

    def pills_right(self, x_right, y, labels, gap=12, h=30, size=14):
        # labels: list of (text, color)
        widths = [self.text_w(lbl, size, "bold") + 28 for lbl, _ in labels]
        total = sum(widths) + gap * (len(labels) - 1)
        x = x_right - total
        for (lbl, col), w in zip(labels, widths):
            self.pill(x, y, lbl, col, h=h, size=size)
            x += w + gap

    def arrow_h(self, x1, x2, y, col=MUTED, width=2, head=7):
        self.line(x1, y, x2 - head * 0.4, y, col, width)
        self.poly([(x2, y), (x2 - head * 1.5, y - head), (x2 - head * 1.5, y + head)], fill=col)

    def arrow_v(self, x, y1, y2, col=MUTED, width=2, head=7):
        self.line(x, y1, x, y2 - head * 0.4, col, width)
        self.poly([(x, y2), (x - head, y2 - head * 1.5), (x + head, y2 - head * 1.5)], fill=col)

    def header(self, title, subtitle, chips, title_size=62):
        # brand mark: rounded square + bolt (same visual language as hero)
        cx, cy = 88, 78
        self.d.rounded_rectangle([self.sc(cx - 26), self.sc(cy - 28), self.sc(cx + 26), self.sc(cy + 28)],
                                 radius=self.sc(14), fill=(20, 42, 70), outline=BLUE, width=self.sc(3))
        self.poly([(cx + 4, cy - 20), (cx - 13, cy + 3), (cx - 1, cy + 3),
                   (cx - 6, cy + 21), (cx + 14, cy - 4), (cx + 1, cy - 4)], fill=AMBER)
        self.text(136, 32, title, title_size, "bold", TEXT)
        self.text(140, 32 + title_size + 14, subtitle, 25, "regular", MUTED)
        if chips:
            self.pills_right(self.w - 60, 52, chips)
        self.line(60, 164, self.w - 60, 164, BORDER, 2)

    def footer(self, left=None, right=None):
        self.line(60, 928, self.w - 60, 928, BORDER, 1.5)
        left = left or "UnderVolta  |  github.com/VideoBeeYT/UnderVolta"
        right = right or "Part of the upcoming BeeFast ecosystem"
        self.text(60, 943, left, 16, "regular", MUTED)
        self.text(self.w - 60, 943, right, 16, "bold", (240, 196, 92), anchor="ra")

    def save(self, name):
        out = OUT_DIR / name
        out.parent.mkdir(parents=True, exist_ok=True)
        self.img.resize((self.w, self.h), Image.LANCZOS).save(out, optimize=True)
        return out


# ---------------------------------------------------------------------------
# icons (logical coordinates, line/fill primitives)
# ---------------------------------------------------------------------------
def icon_chip(c, cx, cy, r, col):
    c.rrect(cx - r, cy - r, 2 * r, 2 * r, fill=(20, 40, 66), outline=col, r=r * 0.25, width=2.5)
    c.rrect(cx - r * 0.45, cy - r * 0.45, r * 0.9, r * 0.9, fill=col, r=r * 0.12, width=1)
    for dx in (-0.55, 0.0, 0.55):
        c.line(cx + dx * r, cy - r * 1.35, cx + dx * r, cy - r * 0.98, col, 2.5)
        c.line(cx + dx * r, cy + r * 0.98, cx + dx * r, cy + r * 1.35, col, 2.5)
        c.line(cx - r * 1.35, cy + dx * r, cx - r * 0.98, cy + dx * r, col, 2.5)
        c.line(cx + r * 0.98, cy + dx * r, cx + r * 1.35, cy + dx * r, col, 2.5)


def icon_check(c, cx, cy, r, col):
    c.circle(cx, cy, r, fill=(18, 46, 42), outline=col, width=2.5)
    c.line(cx - r * 0.45, cy, cx - r * 0.1, cy + r * 0.36, col, 3.2)
    c.line(cx - r * 0.12, cy + r * 0.36, cx + r * 0.5, cy - r * 0.38, col, 3.2)


def icon_doc(c, cx, cy, r, col):
    c.poly([(cx - r * 0.65, cy - r), (cx + r * 0.25, cy - r), (cx + r * 0.65, cy - r * 0.55),
            (cx + r * 0.65, cy + r), (cx - r * 0.65, cy + r)],
           fill=(20, 40, 66), outline=col)
    c.line(cx - r * 0.65, cy - r, cx + r * 0.25, cy - r, col, 2.2)
    c.line(cx + r * 0.25, cy - r, cx + r * 0.65, cy - r * 0.55, col, 2.2)
    c.line(cx + r * 0.65, cy - r * 0.55, cx + r * 0.25, cy - r * 0.55, col, 2.2)
    c.line(cx + r * 0.25, cy - r * 0.55, cx + r * 0.25, cy - r, col, 2.2)
    for dy in (-0.2, 0.25, 0.65):
        c.line(cx - r * 0.38, cy + dy * r, cx + r * 0.38, cy + dy * r, col, 2)


def icon_gear(c, cx, cy, r, col):
    import math as _m
    pts = []
    for i in range(16):
        ang = i * _m.pi / 8.0
        rr = r * (1.0 if i % 2 == 0 else 0.76)
        pts.append((cx + rr * _m.cos(ang), cy + rr * _m.sin(ang)))
    c.poly(pts, fill=(20, 40, 66), outline=col)
    c.circle(cx, cy, r * 0.36, fill=BG1, outline=col, width=2.5)


def icon_db(c, cx, cy, r, col):
    # stacked cylinders
    for i, yy in enumerate((-r * 0.55, 0.0, r * 0.55)):
        top = yy - r * 0.34
        bot = yy + r * 0.34
        c.d.ellipse([c.sc(cx - r * 0.8), c.sc(cy + top - r * 0.22),
                     c.sc(cx + r * 0.8), c.sc(cy + top + r * 0.22)],
                    fill=(20, 44, 60), outline=col, width=c.sc(2.2))
        if i == 2:
            c.d.rectangle([c.sc(cx - r * 0.8), c.sc(cy + top), c.sc(cx + r * 0.8), c.sc(cy + bot)],
                          fill=(20, 44, 60))
            c.d.arc([c.sc(cx - r * 0.8), c.sc(cy + bot - r * 0.22),
                     c.sc(cx + r * 0.8), c.sc(cy + bot + r * 0.22)],
                    0, 180, fill=col, width=c.sc(2.2))
            c.line(cx - r * 0.8, cy + top, cx - r * 0.8, cy + bot, col, 2.2)
            c.line(cx + r * 0.8, cy + top, cx + r * 0.8, cy + bot, col, 2.2)
    c.line(cx - r * 0.8, cy + r * 0.55, cx - r * 0.8, cy + r * 0.89, col, 2.2)
    c.line(cx + r * 0.8, cy + r * 0.55, cx + r * 0.8, cy + r * 0.89, col, 2.2)


def icon_bolt(c, cx, cy, r, col):
    c.poly([(cx + r * 0.15, cy - r), (cx - r * 0.62, cy + r * 0.12), (cx - r * 0.05, cy + r * 0.12),
            (cx - r * 0.25, cy + r), (cx + r * 0.62, cy - r * 0.18), (cx + r * 0.04, cy - r * 0.18)],
           fill=col)


def icon_shield(c, cx, cy, r, col):
    c.poly([(cx, cy - r), (cx + r * 0.82, cy - r * 0.62), (cx + r * 0.72, cy + r * 0.3),
            (cx, cy + r), (cx - r * 0.72, cy + r * 0.3), (cx - r * 0.82, cy - r * 0.62)],
           fill=(18, 44, 40), outline=col)
    c.line(cx - r * 0.36, cy, cx - r * 0.06, cy + r * 0.32, col, 3)
    c.line(cx - r * 0.08, cy + r * 0.32, cx + r * 0.42, cy - r * 0.3, col, 3)


def icon_lock(c, cx, cy, r, col):
    c.rrect(cx - r * 0.75, cy - r * 0.05, r * 1.5, r * 1.05, fill=(24, 44, 62), outline=col, r=r * 0.18, width=2.5)
    c.d.arc([c.sc(cx - r * 0.45), c.sc(cy - r * 0.95), c.sc(cx + r * 0.45), c.sc(cy + r * 0.35)],
            180, 360, fill=col, width=c.sc(3))
    c.line(cx - r * 0.45, cy - r * 0.3, cx - r * 0.45, cy, col, 3)
    c.line(cx + r * 0.45, cy - r * 0.3, cx + r * 0.45, cy, col, 3)
    c.circle(cx, cy + r * 0.45, r * 0.14, fill=col)


# ---------------------------------------------------------------------------
# 1) assets/v100-gpu.png
# ---------------------------------------------------------------------------
def vgrad_rrect(c, x, y, w, h, top, bot, r=0, outline=None, width=2, horizontal=False):
    """Fill a rounded rectangle with a smooth linear RGB gradient."""
    X, Y, W, H = c.sc(x), c.sc(y), max(1, c.sc(w)), max(1, c.sc(h))
    strip = Image.new("RGB", (W, H), top)
    sd = ImageDraw.Draw(strip)
    if horizontal:
        for i in range(W):
            t = i / float(max(1, W - 1))
            col = tuple(int(round(top[k] * (1 - t) + bot[k] * t)) for k in range(3))
            sd.line([(i, 0), (i, H)], fill=col)
    else:
        for j in range(H):
            t = j / float(max(1, H - 1))
            col = tuple(int(round(top[k] * (1 - t) + bot[k] * t)) for k in range(3))
            sd.line([(0, j), (W, j)], fill=col)
    mask = Image.new("L", (W, H), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([0, 0, W - 1, H - 1], radius=c.sc(r), fill=255)
    c.img.paste(strip, (X, Y), mask)
    if outline:
        c.d.rounded_rectangle([X, Y, X + W - 1, Y + H - 1], radius=c.sc(r),
                              outline=outline, width=max(1, c.sc(width)))


def rotated_text(c, cx, cy, s, kind, size, fill, angle=-90, shadow=None, sh_off=(1.5, 1.5)):
    """Draw rotated text centered at logical (cx, cy); crisp supersampled render."""
    f = font(kind, size)
    bbox = f.getbbox(s)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad = 8 * S
    w, h = tw + pad * 2, th + pad * 2

    def _layer(col):
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ImageDraw.Draw(im).text((pad - bbox[0], pad - bbox[1]), s, font=f, fill=col + (255,))
        return im.rotate(angle, expand=True, resample=Image.BICUBIC)

    if shadow:
        sm = _layer(shadow)
        px = c.sc(cx + sh_off[0]) - sm.width // 2
        py = c.sc(cy + sh_off[1]) - sm.height // 2
        c.img.paste(sm, (px, py), sm)
    im = _layer(fill)
    px = c.sc(cx) - im.width // 2
    py = c.sc(cy) - im.height // 2
    c.img.paste(im, (px, py), im)


def _hex_points(cx, cy, r):
    import math as _m
    return [(cx + r * _m.cos(_m.pi / 6 + i * _m.pi / 3),
             cy + r * _m.sin(_m.pi / 6 + i * _m.pi / 3)) for i in range(6)]


def make_gpu():
    c = Canvas(1600, 1000, grid=True)
    c.header("Tesla V100, undervolted",
             "Passive dual-slot Tesla V100 PCIe (16 GB, sm_70) with RAM-only VFE undervolt",
             [("NO FLASH WRITES", GREEN), ("STOCK 1380 MHz", BLUE), ("HBM 877 MHz", AMBER)],
             title_size=60)

    # ---------------- left illustration card ----------------
    cx0, cy0, cw, ch = 60, 192, 900, 600
    c.rrect(cx0, cy0, cw, ch, fill=CARD, outline=BORDER, r=24)
    c.text(cx0 + 28, cy0 + 20, "Passive dual-slot Tesla V100 PCIe", 28, "bold")
    c.text(cx0 + 28, cy0 + 58,
           "Champagne rail trim, black fin stack, silver bracket, 8-pin power",
           15.5, "regular", MUTED)
    # small mark
    bw = c.text_w("Built for BeeFast", 13.5, "bold")
    c.text(932, 216, "Built for BeeFast", 13.5, "bold", AMBER, anchor="ra")
    c.text(932 - bw - 14, 216, "UnderVolta  |", 13.5, "bold", BLUE, anchor="ra")

    # ---------------- shadows and rear dual-slot slab ----------------
    c.d.ellipse([c.sc(92), c.sc(602), c.sc(898), c.sc(662)], fill=(11, 20, 35))
    c.rrect(136, 302, 752, 306, fill=(8, 11, 18), outline=(30, 36, 48), r=16)

    # ---------------- PCB edge tab + gold PCIe x16 fingers ----------------
    c.rrect(178, 584, 270, 58, fill=(17, 44, 40), outline=(30, 74, 64), r=4, width=1.5)
    # connector fingers with key notch
    fx = 188.0
    while fx < 438:
        if 318 <= fx <= 330:
            fx += 3.0
            continue
        vgrad_rrect(c, fx, 598, 4.6, 38, (244, 212, 112), (168, 132, 52), r=1.2)
        c.line(fx + 0.8, 600, fx + 0.8, 634, (255, 236, 164), 0.9)
        fx += 7.5
    c.rrect(316, 592, 16, 48, fill=(12, 30, 28), r=2, width=1)
    c.line(172, 641.5, 456, 641.5, (10, 16, 26), 3)

    # ---------------- 8-pin power connector on top edge ----------------
    vgrad_rrect(c, 742, 240, 92, 60, (48, 54, 66), (20, 24, 32), r=9, outline=(78, 88, 106), width=2)
    c.rrect(748, 246, 80, 5, fill=(74, 84, 102), r=2.5, width=1)
    for col_i in range(4):
        for row_i in range(2):
            px = 758 + col_i * 19.5
            py = 261 + row_i * 19.5
            c.rrect(px, py, 12, 12, fill=(8, 10, 15), outline=(92, 102, 120), r=2.5, width=1)
            c.rrect(px + 3, py + 3, 6, 6, fill=(152, 126, 78), r=1.2, width=1)
    c.text(842, 263, "8-pin", 12.5, "bold", MUTED)

    # ---------------- front shroud ----------------
    vgrad_rrect(c, 128, 292, 756, 306, (42, 47, 58), (14, 17, 23), r=16, outline=(64, 72, 88), width=2.2)
    # top/bottom subtle edge sheen
    c.line(152, 297.5, 860, 297.5, (88, 98, 118), 1.4)
    c.line(152, 592.5, 860, 592.5, (8, 10, 14), 2)

    # ---------------- champagne-gold accent bars along both long sides ----------------
    bar_x, bar_w, bar_h = 136, 738, 24
    top_y, bot_y = 302, 564
    for by in (top_y, bot_y):
        vgrad_rrect(c, bar_x, by, bar_w, bar_h, (248, 230, 190), (146, 118, 72), r=7,
                    outline=(96, 78, 46), width=1.4)
        c.line(bar_x + 8, by + 4.2, bar_x + bar_w - 8, by + 4.2, (255, 244, 214), 1.6)
        c.line(bar_x + 8, by + bar_h - 4.2, bar_x + bar_w - 8, by + bar_h - 4.2, (122, 96, 56), 1.4)
        # brushed metal micro-lines
        for k in range(3):
            yy = by + 8 + k * 4.2
            c.line(bar_x + 24, yy, bar_x + bar_w - 24, yy, (214, 188, 134), 0.7)
        # recessed screws near ends
        for sx in (bar_x + 17, bar_x + bar_w - 17):
            c.circle(sx, by + bar_h / 2.0, 4.2, fill=(68, 53, 30), outline=(240, 220, 172), width=1)
            c.line(sx - 2.2, by + bar_h / 2.0, sx + 2.2, by + bar_h / 2.0, (196, 168, 112), 1.1)
    # NVIDIA wordmark on the lower champagne bar
    c.text(792, bot_y + bar_h / 2.0 - 1, "NVIDIA", 16.5, "bold", (22, 19, 13), anchor="mm")

    # ---------------- recessed black fin stack (center) ----------------
    fx0, fy0, fw, fh = 206, 326, 664, 238
    c.rrect(fx0, fy0, fw, fh, fill=(7, 9, 13), outline=(46, 52, 64), r=7, width=1.6)
    n_fins = 74
    pitch = fw / float(n_fins)
    for i in range(n_fins):
        fx = fx0 + 2 + i * pitch
        f_w = max(2.5, pitch * 0.62)
        vgrad_rrect(c, fx, fy0 + 4, f_w, fh - 8, (66, 73, 86), (23, 27, 34), r=1.6)
        c.line(fx + 0.7, fy0 + 8, fx + 0.7, fy0 + fh - 8, (104, 114, 132), 1.0)
        c.line(fx + f_w - 0.8, fy0 + 8, fx + f_w - 0.8, fy0 + fh - 8, (7, 9, 13), 1.2)
    # recess inner shadow
    c.rrect(fx0 + 1, fy0 + 1, fw - 2, 8, fill=(8, 10, 15), r=4, width=1)
    c.rrect(fx0 + 1, fy0 + fh - 10, fw - 2, 9, fill=(8, 10, 15), r=4, width=1)
    # cross braces over fin stack
    for bx in (426, 688):
        vgrad_rrect(c, bx, fy0 + 1, 9, fh - 2, (48, 54, 66), (19, 22, 29), r=2, outline=(72, 80, 96), width=1)
        c.circle(bx + 4.5, fy0 + 18, 2.2, fill=(18, 22, 30), outline=(96, 106, 124), width=0.9)
        c.circle(bx + 4.5, fy0 + fh - 18, 2.2, fill=(18, 22, 30), outline=(96, 106, 124), width=0.9)

    # ---------------- vertical black band with TESLA lettering ----------------
    band_x, band_w = 136, 68
    vgrad_rrect(c, band_x, 326, band_w, 238, (30, 34, 43), (11, 13, 18), r=5,
                outline=(58, 64, 78), width=1.4)
    c.line(band_x + 4, 330, band_x + 4, 560, (224, 198, 146), 1.4)
    c.line(band_x + band_w - 4, 330, band_x + band_w - 4, 560, (224, 198, 146), 1.4)
    rotated_text(c, band_x + band_w / 2.0, 445, "TESLA", "bold", 27, (236, 218, 174),
                 angle=-90, shadow=(6, 8, 12), sh_off=(1.4, 1.4))

    # ---------------- right end cap details ----------------
    for i in range(4):
        c.rrect(868, 336 + i * 52, 8, 30, fill=(8, 10, 14), outline=(44, 50, 62), r=2.5, width=0.9)

    # ---------------- silver dual-slot PCIe bracket ----------------
    # rear slot plate
    vgrad_rrect(c, 80, 282, 16, 368, (152, 162, 176), (78, 88, 102), r=4, outline=(186, 196, 208), width=1.3, horizontal=True)
    for i in range(3):
        c.circle(88, 320 + i * 140, 3.2, fill=(22, 28, 38))
    # front full-height plate
    vgrad_rrect(c, 96, 270, 36, 378, (176, 186, 200), (86, 96, 112), r=4, outline=(214, 222, 232), width=1.4, horizontal=True)
    c.line(99, 278, 99, 640, (238, 244, 252), 1.2)
    c.line(129, 278, 129, 640, (110, 122, 140), 1.3)
    # top / bottom flanges
    vgrad_rrect(c, 130, 270, 26, 16, (190, 198, 210), (118, 128, 144), r=3, outline=(212, 220, 230), width=1.2)
    c.circle(146, 278, 3.4, fill=(18, 24, 34), outline=(218, 226, 236), width=1)
    vgrad_rrect(c, 130, 628, 18, 18, (170, 180, 194), (96, 106, 122), r=3, outline=(204, 212, 224), width=1.2)
    c.circle(139, 637, 3.2, fill=(18, 24, 34), outline=(214, 222, 232), width=1)
    # geometric hexagonal / triangular perforation cutouts
    for col_i, hx in enumerate((106, 121)):
        for row_i in range(14):
            hy = 306 + row_i * 21 + (10 if col_i == 1 else 0)
            if hy > 604:
                continue
            pts = _hex_points(hx, hy, 5.0)
            c.poly(pts, fill=(12, 18, 28))
            # subtle bright lower edge and dark inner rim
            lip = [(hx - 5.0, hy), (hx - 2.5, hy + 4.3), (hx + 2.5, hy + 4.3), (hx + 5.0, hy)]
            c.line(lip[0][0], lip[0][1], lip[1][0], lip[1][1], (224, 232, 242), 0.9)
            c.line(lip[1][0], lip[1][1], lip[2][0], lip[2][1], (224, 232, 242), 0.9)
            c.line(lip[2][0], lip[2][1], lip[3][0], lip[3][1], (224, 232, 242), 0.9)
    for row_i in range(6):
        c.poly(_hex_points(88, 304 + row_i * 58, 3.4), fill=(18, 24, 34))
    c.line(96, 648, 132, 648, (10, 14, 22), 2)

    # ---------------- small callout chips inside card ----------------
    ly = 682
    w1 = c.pill(88, ly, "RAM-only VBIOS override", BLUE, h=34, size=14.5)
    w2 = c.pill(88 + w1 + 14, ly, "HBM stays stock 877 MHz", GREEN, h=34, size=14.5)
    c.pill(88 + w1 + w2 + 28, ly, "ECC + guard", AMBER, h=34, size=14.5)
    c.text(cx0 + 28, cy0 + 548,
           "Physical SPI flash is never written. Reboot or rmmod nvidia restores stock.",
           15.5, "regular", MUTED)

    # ---------------- right callout cards ----------------
    right = [
        ("RAM-ONLY VBIOS OVERRIDE", BLUE, icon_chip,
         "A per-GPU payload is written to the driver's RAM registry (vbios=) before adapters initialize. The VFE curve shifts up: lower voltage at the same 1380 MHz clock."),
        ("HBM STAYS STOCK 877 MHz", GREEN, icon_db,
         "Only the VFE voltage/frequency table is edited. HBM clock, memory timings and ECC behavior are untouched, so recovered memory pages are never put at extra risk."),
        ("ECC + GUARD", AMBER, icon_shield,
         "Four systemd units watch the cards from boot: 100 ms ECC watcher, 2 s thermal/Xid telemetry, emergency latch with snapshot, and an independent deadman timer."),
    ]
    ry = 192
    for title, col, icon, body in right:
        c.rrect(990, ry, 550, 190, fill=CARD, outline=BORDER, r=20)
        c.rrect(990, ry + 20, 6, 150, fill=col, r=3, width=1)
        c.circle(1050, ry + 50, 27, fill=(20, 38, 62), outline=col, width=2)
        icon(c, 1050, ry + 50, 15, col)
        c.text(1094, ry + 30, title, 20, "bold", col)
        c.paragraph(1022, ry + 92, body, 486, size=16, kind="regular", fill=TEXT, lh=23)
        ry += 205

    # ---------------- bottom band ----------------
    by = 812
    c.rrect(60, by, 1480, 88, fill=(15, 29, 50), outline=BORDER, r=18)
    stats = [
        ("TESTED", "2x V100-PCIE-16GB", BLUE),
        ("DEFAULT OFFSETS", "GPU0 +200  /  GPU1 +300", GREEN),
        ("FULL-LOAD SAVING", "-22.1%  /  -20.2%", AMBER),
        ("ROLLBACK", "reboot restores stock", PURPLE),
    ]
    for i, (lab, desc, col) in enumerate(stats):
        x = 86 + i * 366
        c.text(x, by + 14, lab, 14, "bold", col)
        c.text(x, by + 40, desc, 19, "regular", TEXT)

    c.footer()
    return c.save("v100-gpu.png")


# ---------------------------------------------------------------------------
# 2) assets/install-flow.png
# ---------------------------------------------------------------------------
def make_install_flow():
    c = Canvas(1600, 1000, grid=True)
    c.header("One-command install",
             "Clone, run sudo ./install.sh, and end with a verified, protected undervolt",
             [("ONE COMMAND", GREEN), ("SHA-256 MATCHED", BLUE), ("AUTO-DISABLE ON FAIL", AMBER)],
             title_size=62)

    # command bar
    c.rrect(60, 184, 1480, 52, fill=CARD2, outline=BORDER, r=14)
    cx = 88
    c.text(cx, 210, "$", 21, "monob", GREEN, anchor="lm")
    cx += c.text_w("$", 21, "monob") + 14
    for part, col, kind in (
        ("git clone https://github.com/VideoBeeYT/UnderVolta.git", TEXT, "mono"),
        ("&&", AMBER, "mono"),
        ("cd UnderVolta", TEXT, "mono"),
        ("&&", AMBER, "mono"),
        ("sudo ./install.sh", GREEN, "monob"),
    ):
        c.text(cx, 210, part, 19, kind, col, anchor="lm")
        cx += c.text_w(part, 19, kind) + 16

    steps = [
        ("1", "Detect GPUs + vBIOS", "Check root, driver and idle GPUs. Read each V100 vBIOS version and PCI BDF.", BLUE, icon_chip, "PRE-FLIGHT"),
        ("2", "Match payload", "Look up exact vBIOS + offset in manifest.tsv. Verify size and SHA-256.", GREEN, icon_doc, "MANIFEST"),
        ("3", "Build tools", "Compile bee_gpu_stress with nvcc -O3 -arch=sm_70 into /usr/local/libexec.", BLUE, icon_gear, "NVCC"),
        ("4", "Save stock hashes", "Record deterministic TC, FP64 and HBM memory hashes per GPU UUID.", PURPLE, icon_db, "REFERENCE"),
        ("5", "Apply RAM override", "Stop guard, inject vbios= per GPU, restart protection + health + deadman.", AMBER, icon_bolt, "RAM ONLY"),
        ("6", "Verify + stress", "Compare hashes with stock, then run the 30 s mix / tc / mem hard stress.", GREEN, icon_shield, "HARD GATE"),
        ("7", "Enable boot guard", "Four systemd units re-apply the payload and protect every boot.", AMBER, icon_lock, "SYSTEMD"),
    ]
    x0, cw, gap = 75, 190, 20
    y0, ch = 254, 372
    for i, (num, title, body, col, icon, tag) in enumerate(steps):
        x = x0 + i * (cw + gap)
        c.rrect(x, y0, cw, ch, fill=CARD, outline=BORDER, r=18)
        c.rrect(x, y0, cw, 7, fill=col, r=4, width=1)
        c.circle(x + 34, y0 + 48, 21, fill=(20, 40, 66), outline=col, width=2.5)
        c.text(x + 34, y0 + 48, num, 20, "bold", col, anchor="mm")
        icon(c, x + cw - 38, y0 + 48, 19, col)
        c.text(x + 18, y0 + 88, "STEP " + num, 12, "bold", MUTED)
        ty = y0 + 110
        lines = wrap_text(c.d, title, "bold", 20, cw - 36)
        for j, ln in enumerate(lines[:2]):
            c.text(x + 18, ty + j * 26, ln, 20, "bold", TEXT)
        c.line(x + 18, y0 + 172, x + cw - 18, y0 + 172, (36, 56, 86), 1.2)
        c.paragraph(x + 18, y0 + 188, body, cw - 34, size=15, kind="regular", fill=MUTED, lh=21)
        # bottom tag
        tw = c.text_w(tag, 12, "bold") + 22
        c.pill(x + 18, y0 + ch - 46, tag, col, h=26, size=12, padx=11)
        if i < len(steps) - 1:
            ax = x + cw + gap / 2.0
            c.circle(ax, y0 + 48, 12, fill=(14, 24, 43), outline=MUTED, width=1.5)
            c.arrow_h(ax - 5, ax + 6, y0 + 48, MUTED, width=1.8, head=4.5)

    # bottom info cards
    iy, ih = 654, 142
    c.rrect(60, iy, 730, ih, fill=CARD, outline=BORDER, r=18)
    icon_check(c, 100, iy + 46, 22, GREEN)
    c.text(136, iy + 24, "Safe by default", 22, "bold", GREEN)
    c.paragraph(86, iy + 68,
                "If post-apply hash verify or stress fails, all four boot services are disabled automatically. A reboot always restores stock firmware: SPI flash is never written.",
                668, size=15, kind="regular", fill=TEXT, lh=22)

    c.rrect(810, iy, 730, ih, fill=CARD, outline=BORDER, r=18)
    icon_chip(c, 850, iy + 46, 19, AMBER)
    c.text(886, iy + 24, "Before you start", 22, "bold", AMBER)
    c.paragraph(836, iy + 68,
                "Linux + systemd, python3, NVIDIA driver, CUDA toolkit (nvcc), root, idle GPUs. Without nvcc the guard is installed but the undervolt is NOT enabled. --force bypasses busy/nvcc gates (not recommended).",
                668, size=15, kind="regular", fill=TEXT, lh=22)

    c.footer()
    return c.save("install-flow.png")


# ---------------------------------------------------------------------------
# 3) assets/guard-flow.png
# ---------------------------------------------------------------------------
def make_guard_flow():
    c = Canvas(1600, 1000, grid=True)
    c.header("Boot guard + deadman",
             "Four systemd units turn a first fault into a latched, inspected stop - never a silent crash",
             [("100 ms ECC WATCHER", GREEN), ("2 s TELEMETRY", BLUE), ("NO AUTO POWEROFF", AMBER)],
             title_size=60)

    # boot order row
    c.text(60, 178, "BOOT ORDER  (after systemd-modules-load, udev, local-fs)", 13, "bold", MUTED)
    units = [
        ("1", "v100-vfe-undervolt.service", BLUE,
         "Inject per-GPU vbios= payloads from RAM before the NVIDIA adapters initialize. Uses /etc/v100/undervolt.conf."),
        ("2", "v100-dual-protection.service", BLUE,
         "Persistence on, ECC on, 200 W cap, SM lock 1380, fans 85% (PWM 217). Records the fault baseline."),
        ("3", "v100-dual-health.service", GREEN,
         "Guard daemon. Runs the 100 ms ECC watcher and 2 s telemetry loop. Writes heartbeat.json."),
        ("4", "v100-deadman.timer", AMBER,
         "Fires every 5 s after a 30 s boot delay. Independent stale-heartbeat fail-safe."),
    ]
    ux0, uw, ugap = 60, 355, 20
    uy, uh = 204, 132
    for i, (num, name, col, desc) in enumerate(units):
        x = ux0 + i * (uw + ugap)
        c.rrect(x, uy, uw, uh, fill=CARD, outline=BORDER, r=16)
        c.circle(x + 28, uy + 28, 15, fill=(20, 40, 66), outline=col, width=2)
        c.text(x + 28, uy + 28, num, 14, "bold", col, anchor="mm")
        c.text(x + 52, uy + 17, name, 17, "monob", col)
        c.paragraph(x + 16, uy + 52, desc, uw - 32, size=14.5, kind="regular", fill=MUTED, lh=19.5)
        if i < len(units) - 1:
            ax = x + uw + ugap / 2.0
            c.circle(ax, uy + uh / 2.0, 11, fill=(14, 24, 43), outline=MUTED, width=1.5)
            c.arrow_h(ax - 4.5, ax + 5.5, uy + uh / 2.0, MUTED, width=1.6, head=4.2)

    # middle: guard daemon (left) and deadman (right)
    my, mh = 360, 278
    c.rrect(60, my, 770, mh, fill=CARD, outline=BORDER, r=20)
    c.text(84, my + 18, "Guard daemon  -  v100-dual-health.service", 22, "bold", GREEN)
    # watcher card
    c.rrect(84, my + 58, 722, 88, fill=CARD2, outline=(62, 96, 128), r=12)
    c.rrect(84, my + 70, 5, 64, fill=RED, r=2, width=1)
    c.text(104, my + 68, "100 ms fast ECC watcher", 19, "bold", RED)
    c.paragraph(104, my + 96,
                "New corrected or uncorrected ECC, new retired or pending page, or ECC mode change -> emergency immediately.",
                678, size=14.5, kind="regular", fill=TEXT, lh=19.5)
    # telemetry card
    c.rrect(84, my + 158, 722, 102, fill=CARD2, outline=(62, 96, 128), r=12)
    c.rrect(84, my + 170, 5, 78, fill=BLUE, r=2, width=1)
    c.text(104, my + 168, "2 s telemetry loop", 19, "bold", BLUE)
    c.paragraph(104, my + 196,
                "New NVRM Xid, GPU temp >= 79 C, memory temp >= 80 C, 8 telemetry failures, or ECC mode/counter fault -> emergency. Thermal tiers 65/70/75 C -> cap 130/115/95 W; restore 200 W after 120 s <= 60 C.",
                678, size=14.5, kind="regular", fill=TEXT, lh=19)

    c.rrect(850, my, 690, mh, fill=CARD, outline=BORDER, r=20)
    c.text(874, my + 18, "Deadman  -  v100-deadman.timer + .py", 22, "bold", AMBER)
    bullets = [
        ("Runs every 5 s", "first check 30 s after boot"),
        ("Reads heartbeat.json", "skips if lock exists, standby, or age <= 60 s"),
        ("Skips a deliberate stop", "guard unit inactive / deactivating"),
        ("Fires on stale > 60 s", "guard active or failed -> calls guard --emergency"),
    ]
    by = my + 60
    for i, (head, sub) in enumerate(bullets):
        yy = by + i * 45
        c.circle(892, yy + 13, 5, fill=AMBER if i == 3 else GREEN)
        c.text(910, yy - 2, head, 16, "bold", TEXT)
        c.text(910, yy + 19, sub, 14, "regular", MUTED)
    c.text(874, my + mh - 21, "Independent fail-safe path to the same emergency latch.", 13.5, "regular", AMBER)

    # arrows to emergency
    ey, eh = 678, 190
    for ax, col, label in ((445, RED, "fault"), (1195, AMBER, "stale heartbeat")):
        c.arrow_v(ax, my + mh + 2, ey - 4, col, width=2.5, head=6.5)
        c.text(ax + 12, my + mh + 6, label, 13, "bold", col)

    # emergency card
    c.rrect(60, ey, 1480, eh, fill=(22, 28, 46), outline=(150, 92, 62), r=20)
    c.rrect(60, ey + 20, 6, eh - 40, fill=AMBER, r=3, width=1)
    icon_lock(c, 96, ey + 34, 14, AMBER)
    c.text(124, ey + 16, "Emergency response  -  latched, no auto poweroff", 22, "bold", AMBER)
    c.pill(1520, ey + 16, "clear only after inspection:  sudo bee-undervolt emergency-clear", AMBER, h=28, size=12.5, anchor="ra")
    boxes = [
        ("1. Latch", "/run/v100-guard/\nemergency.lock (atomic)", AMBER),
        ("2. Stop work", "Stop STOP_UNITS and kill GPU compute processes", RED),
        ("3. Make safe", "Power cap 100 W; fans at configured duty", BLUE),
        ("4. Snapshot", "/var/log/v100-emergency-<stamp>.log + latest", GREEN),
        ("5. Stay up", "No auto poweroff. Inspect logs and ECC counters first.", PURPLE),
    ]
    bx0, bgap = 84, 14
    bw = (1432 - bgap * 4) / 5.0
    bty, bh = ey + 58, 112
    for i, (head, body, col) in enumerate(boxes):
        x = bx0 + i * (bw + bgap)
        c.rrect(x, bty, bw, bh, fill=CARD2, outline=(54, 78, 116), r=12)
        c.circle(x + 18, bty + 20, 4.5, fill=col)
        c.text(x + 28, bty + 8, head, 16.5, "bold", col)
        c.paragraph(x + 14, bty + 38, body, bw - 28, size=13.5, kind="regular", fill=TEXT, lh=18)
        if i < 4:
            ax = x + bw + bgap / 2.0
            c.arrow_h(ax - 4.5, ax + 5, bty + 26, MUTED, width=1.6, head=4)

    c.footer(left="UnderVolta  |  github.com/VideoBeeYT/UnderVolta  |  guard details: docs/TECHNICAL.md")
    return c.save("guard-flow.png")


# ---------------------------------------------------------------------------
# 4) assets/stress-matrix.png
# ---------------------------------------------------------------------------
def make_stress_matrix():
    c = Canvas(1600, 1000, grid=True)
    c.header("Verify + hard stress",
             "Deterministic hashes catch silent wrong results; alternating stress phases catch unstable silicon",
             [("TC + FP64 + HBM", BLUE), ("6 PHASES", GREEN), ("2 GiB HBM BUFFER", AMBER)],
             title_size=60)

    # --- top-left: deterministic verify ---
    x, y, w, h = 60, 190, 760, 310
    c.rrect(x, y, w, h, fill=CARD, outline=BORDER, r=20)
    c.text(x + 24, y + 18, "1. Deterministic verify", 25, "bold", TEXT)
    c.text(x + 24, y + 54, "Hashes must match the stock reference saved per GPU UUID (1 GiB HBM default).", 15.5, "regular", MUTED)
    hashes = [
        ("tc_hash", BLUE, "Tensor Core + FP32 FFMA + FP64 + INT ALU kernel"),
        ("fp64_hash", PURPLE, "FP64 scalar accumulations; sensitive to voltage faults"),
        ("mem_hash", AMBER, "HBM pattern fill+verify hash + extra reversed / inverted checks"),
    ]
    bw = 222
    for i, (name, col, desc) in enumerate(hashes):
        bx = x + 24 + i * (bw + 17)
        c.rrect(bx, y + 92, bw, 142, fill=CARD2, outline=(58, 84, 122), r=14)
        c.rrect(bx, y + 104, 5, 118, fill=col, r=2.5, width=1)
        c.text(bx + 16, y + 106, name, 19, "monob", col)
        c.paragraph(bx + 16, y + 142, desc, bw - 30, size=14, kind="regular", fill=TEXT, lh=19.5)
    c.text(x + 24, y + 258, "bee-undervolt verify  ->  stock_hashes.json  |  any mismatch = FAIL", 15.5, "mono", MUTED)

    # --- top-right: safety envelope ---
    x2, y2, w2, h2 = 840, 190, 700, 310
    c.rrect(x2, y2, w2, h2, fill=CARD, outline=BORDER, r=20)
    c.text(x2 + 24, y2 + 18, "2. Safety envelope", 25, "bold", TEXT)
    c.text(x2 + 24, y2 + 54, "Always enforced by protection + guard services.", 15.5, "regular", MUTED)
    safety = [
        ("ECC ON", GREEN, "corrected & uncorrected watched"),
        ("200 W CAP", BLUE, "configured power limit"),
        ("SM 1380 MHz", PURPLE, "clock lock under load"),
        ("HBM 877 MHz", AMBER, "memory never overclocked"),
        ("FANS 85% DEFAULT", BLUE, "PWM 217 via f71882fg"),
        ("GUARD + DEADMAN", GREEN, "100 ms ECC + 2 s telemetry"),
    ]
    sw = 206
    for i, (lab, col, sub) in enumerate(safety):
        col_i, row_i = i % 3, i // 3
        bx = x2 + 24 + col_i * (sw + 15)
        by = y2 + 92 + row_i * 100
        c.rrect(bx, by, sw, 86, fill=CARD2, outline=(58, 84, 122), r=12)
        c.text(bx + 14, by + 12, lab, 17, "bold", col)
        c.paragraph(bx + 14, by + 40, sub, sw - 24, size=13.5, kind="regular", fill=MUTED, lh=17)

    # --- bottom: hard stress phases + matrix ---
    mx, my, mw, mh = 60, 525, 1480, 338
    c.rrect(mx, my, mw, mh, fill=CARD, outline=BORDER, r=20)
    c.text(mx + 24, my + 18, "3. Hard stress  -  six alternating phases", 25, "bold", TEXT)
    c.text(mx + mw - 24, my + 24, "sudo bee-undervolt stress --hard --seconds 300", 15, "monob", GREEN, anchor="ra")
    phases = [("mix", BLUE), ("tc", GREEN), ("mem", AMBER), ("mix", BLUE), ("tc", GREEN), ("mem", AMBER)]
    pl = mx + 24
    pw = (mw - 48 - 5 * 16) / 6.0
    py, ph = my + 62, 54
    for i, (nm, col) in enumerate(phases):
        px = pl + i * (pw + 16)
        c.rrect(px, py, pw, ph, fill=CARD2, outline=col, r=12, width=1.8)
        c.text(px + 16, py + 9, nm, 18, "bold", col)
        c.text(px + pw - 14, py + 13, "~50 s each" if pw > 150 else "", 12, "regular", MUTED, anchor="ra")
        c.text(px + 16, py + 32, "phase %d" % (i + 1), 12.5, "regular", MUTED)
        if i < 5:
            ax = px + pw + 8
            c.circle(ax, py + ph / 2.0, 9.5, fill=(14, 24, 43), outline=MUTED, width=1.3)
            c.arrow_h(ax - 3.8, ax + 4.5, py + ph / 2.0, MUTED, width=1.5, head=3.6)

    # matrix table
    tx0 = mx + 24
    ty = my + 132
    col_x = [tx0, tx0 + 140, tx0 + 300, tx0 + 440, tx0 + 560, tx0 + 690, tx0 + 860]
    headers = ["PHASE", "TENSOR CORE", "FP32 FFMA", "FP64", "INT ALU", "HBM INTEGRITY", "PURPOSE"]
    c.text(tx0, ty, headers[0], 12.5, "bold", MUTED)
    for i in range(1, 6):
        c.text(col_x[i] + 38, ty, headers[i], 12.5, "bold", MUTED, anchor="ma")
    c.text(col_x[6], ty, headers[6], 12.5, "bold", MUTED)
    c.line(tx0, ty + 24, mx + mw - 24, ty + 24, (40, 62, 96), 1.2)
    rows = [
        ("mix", BLUE, [True, True, True, True, True], "All engines + HBM concurrently, plus extra droop kernel"),
        ("tc", GREEN, [True, True, True, True, False], "Compute only (TC/FFMA/FP64/ALU) + extra voltage-droop kernel"),
        ("mem", AMBER, [False, False, False, False, True], "HBM fill + verify only: catches marginal or recovered pages"),
    ]
    ry = ty + 36
    for ri, (nm, col, flags, purpose) in enumerate(rows):
        if ri % 2 == 1:
            c.rrect(tx0 - 12, ry - 5, mw - 24, 38, fill=(16, 27, 47), outline=None, r=8)
        c.text(tx0, ry + 4, nm, 17, "bold", col)
        for ci, on in enumerate(flags):
            cx = col_x[ci + 1] + 38
            if on:
                c.rrect(cx - 25, ry + 2, 50, 22, fill=(20, 44, 66), outline=col, r=11, width=1.3)
                c.text(cx, ry + 13, "ON", 12, "bold", col, anchor="mm")
            else:
                c.text(cx, ry + 13, "-", 18, "bold", DIM, anchor="mm")
        c.text(col_x[6], ry + 5, purpose, 14.5, "regular", TEXT)
        ry += 42
    c.line(tx0, my + mh - 48, mx + mw - 24, my + mh - 48, (40, 62, 96), 1.2)
    c.circle(tx0 + 6, my + mh - 25, 4.5, fill=GREEN)
    c.text(tx0 + 20, my + mh - 35,
           "Monitored every 0.5 s: ECC + retired pages, new Xid, temp shutdown line 79 C / memory 80 C, phase JSON memory errors, final hash verify.",
           14.5, "regular", MUTED)

    c.footer(left="UnderVolta  |  logs: /var/log/bee-undervolt-stress-<timestamp>.log")
    return c.save("stress-matrix.png")


def main():
    outs = [make_gpu(), make_install_flow(), make_guard_flow(), make_stress_matrix()]
    for p in outs:
        print(p)


if __name__ == "__main__":
    main()
