"""Draws the Pressure Zero icon → pz_build/pressure_zero.ico + .png (+ a copy for the app's own window/shortcut).

Design (2026-12-22): in the style of the A330's triple pressure indicator — accumulator arc on top (yellow /
green), the two brake pressure arcs below, white needles, brake needles resting at ZERO. An own, simplified drawing
(no photo, no text) so it still reads at taskbar size.
Run: uv run python pz_build/make_icon.py   (the .ico is committed; re-run only to change the design).
"""
import math
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).parent
S = 1024
C = S / 2
WHITE, YELLOW, GREEN = (236, 238, 240, 255), (232, 214, 40, 255), (64, 190, 90, 255)


def pt(cx, cy, r, deg):
    a = math.radians(deg)
    return cx + r * math.cos(a), cy + r * math.sin(a)


def arc(d, cx, cy, r, a0, a1, colour, width):
    d.arc((cx - r, cy - r, cx + r, cy + r), a0, a1, fill=colour, width=width)


def tick(d, cx, cy, r1, r2, deg, colour, width):
    d.line((*pt(cx, cy, r1, deg), *pt(cx, cy, r2, deg)), fill=colour, width=width)


def needle(d, hub, tip, width, hub_r):
    d.line((*hub, *tip), fill=WHITE, width=width)
    d.ellipse((hub[0] - hub_r, hub[1] - hub_r, hub[0] + hub_r, hub[1] + hub_r), fill=(60, 64, 70, 255))


def draw() -> Image.Image:
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((24, 24, S - 24, S - 24), radius=170, fill=(118, 124, 132, 255))        # panel
    d.rounded_rectangle((70, 70, S - 70, S - 70), radius=140, fill=(88, 93, 100, 255))          # bezel
    d.ellipse((110, 110, S - 110, S - 110), fill=(8, 9, 11, 255))                              # dial face

    # top: accumulator pressure — yellow low band, green normal band
    tx, ty, tr = C, 470, 250
    arc(d, tx, ty, tr, 205, 335, WHITE, 30)
    arc(d, tx, ty, tr, 207, 245, YELLOW, 46)
    arc(d, tx, ty, tr, 282, 333, GREEN, 46)
    for deg in (205, 270, 335):
        tick(d, tx, ty, tr - 10, tr - 60, deg, WHITE, 22)
    needle(d, (tx, ty), pt(tx, ty, tr - 40, 300), 42, 30)                     # accumulator charged

    # bottom: the two brake pressure gauges — each needle pivots at its own side, its arc curves around the pivot
    # from 3 (up) down to 0 (bottom centre); both needles rest at ZERO.
    br = 230
    for hx, sign in ((232, 1), (S - 232, -1)):
        hub = (hx, 640)
        lo, hi = (-48, 32) if sign > 0 else (148, 228)               # degrees, PIL (clockwise from east)
        zero_deg = 32 if sign > 0 else 148
        three_deg = -48 if sign > 0 else 228
        arc(d, *hub, br, lo, hi, WHITE, 28)
        g0, g1 = (-22, 4) if sign > 0 else (176, 202)
        arc(d, *hub, br, g0, g1, GREEN, 44)
        tick(d, *hub, br - 8, br - 60, three_deg, WHITE, 22)
        tick(d, *hub, br + 6, br - 70, zero_deg, WHITE, 30)         # the 0 mark, bold
        needle(d, hub, pt(*hub, br - 30, zero_deg), 40, 34)
    return im


if __name__ == "__main__":
    im = draw()
    im.resize((256, 256), Image.LANCZOS).save(HERE / "pressure_zero.png")
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    im.save(HERE / "pressure_zero.ico", sizes=sizes)
    im.save(HERE.parent / "src" / "manuals" / "static" / "app.ico", sizes=sizes)
    small = Image.new("RGBA", (256 + 64 + 48 + 32 + 16 + 40, 256), (40, 44, 50, 255))   # preview at real sizes
    x = 0
    for s in (256, 64, 48, 32, 16):
        small.paste(im.resize((s, s), Image.LANCZOS), (x, 256 - s)); x += s + 8
    small.save(HERE / "pressure_zero_sizes.png")
    print("wrote", HERE / "pressure_zero.ico")
