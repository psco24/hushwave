"""Draws the app icon and writes assets/icon.ico, icon.icns (+ PNG previews).

Every size is drawn on its own (8x supersampled, then downscaled) so the small
sizes use heavier shapes instead of a blurry shrink of the large artwork.

    python make_icon.py            -> assets/icon.ico, assets/icon.png
    python make_icon.py --sheet X  -> also a comparison sheet of all concepts at X
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

# Includes the odd sizes Windows asks for at 125-225% display scaling (20, 36, 40, 54, 72)
ICO_SIZES = [16, 20, 24, 32, 36, 40, 48, 54, 64, 72, 96, 128, 256]
SS = 8  # supersampling factor

WHITE = (255, 255, 255, 255)
CLEAR = (0, 0, 0, 0)

PALETTES = {
    # top-left colour, bottom-right colour
    "violet": ((150, 104, 255), (67, 47, 196)),
    "night": ((100, 84, 236), (30, 26, 90)),
}


def _hex(rgb):
    return tuple(int(c) for c in rgb)


class Canvas:
    """Tile-space drawing helper: coordinates are 0..1000 across the tile."""

    def __init__(self, size: int):
        self.size = size
        self.n = size * SS
        # Full-bleed tile, matching other tile-style taskbar icons (WhatsApp, Spotify...).
        # A transparent margin here made it look ~20% smaller on the taskbar.
        self.pad = 0
        self.k = (self.n - 2 * self.pad) / 1000.0
        self.glyph = Image.new("RGBA", (self.n, self.n), CLEAR)
        self.d = ImageDraw.Draw(self.glyph)

    def p(self, v):
        return self.pad + v * self.k

    def box(self, x0, y0, x1, y1):
        return [self.p(x0), self.p(y0), self.p(x1), self.p(y1)]

    def rrect(self, x0, y0, x1, y1, r, fill=WHITE):
        self.d.rounded_rectangle(self.box(x0, y0, x1, y1), radius=r * self.k, fill=fill)

    def circle(self, cx, cy, r, fill=WHITE):
        self.d.ellipse(self.box(cx - r, cy - r, cx + r, cy + r), fill=fill)

    def arc(self, cx, cy, r, start, end, width, fill=WHITE):
        # Pillow strokes inward from the bbox edge, so grow the bbox by half the width.
        R = r + width / 2
        self.d.arc(self.box(cx - R, cy - R, cx + R, cy + R), start, end, fill=fill,
                   width=max(1, round(width * self.k)))


# ---------------------------------------------------------------- glyphs --

def _bars(c: Canvas, cx, cy, heights, bw, gp):
    total = len(heights) * bw + (len(heights) - 1) * gp
    x = cx - total / 2
    for h in heights:
        c.rrect(x, cy - h / 2, x + bw, cy + h / 2, bw / 2)
        x += bw + gp


def glyph_headphones_tv(c: Canvas, screen: str = "bars"):
    """Headphones around a small TV. At the tiniest sizes the TV becomes sound bars."""
    s = c.size
    small = s <= 36
    band_w = 112 if small else 80
    cup_w, cup_h = (172, 290) if small else (150, 262)
    cup_cx, cup_cy = (200, 800), 600
    band_cy = cup_cy - 30
    c.arc(500, band_cy, (cup_cx[1] - cup_cx[0]) / 2, 180, 360, band_w)
    for cx in cup_cx:
        c.rrect(cx - cup_w / 2, cup_cy - cup_h / 2, cx + cup_w / 2, cup_cy + cup_h / 2, 70)

    if s <= 20:
        _bars(c, 500, cup_cy + 10, [150, 270, 150], 96, 52)
        return

    # TV: solid body with the screen knocked out, plus a small stand
    tv = (328, 452, 672, 680) if small else (322, 440, 678, 668)
    bezel = 74 if small else 44
    c.rrect(*tv, 64 if small else 56)
    sx0, sy0, sx1, sy1 = tv[0] + bezel, tv[1] + bezel, tv[2] - bezel, tv[3] - bezel
    c.rrect(sx0, sy0, sx1, sy1, 22 if small else 18, fill=CLEAR)
    c.rrect(430 if small else 445, tv[3] + (38 if small else 30),
            570 if small else 555, tv[3] + (100 if small else 62), 30 if small else 16)

    if s < 48:  # screen detail would only be a smudge
        return
    mx, my = (sx0 + sx1) / 2, (sy0 + sy1) / 2
    if screen == "bars":
        _bars(c, mx, my, [58, 104, 72, 118, 64], 24, 20)
    elif screen == "moon":
        r = 52 if s >= 64 else 62
        c.circle(mx - r * 0.12, my + r * 0.06, r)
        c.circle(mx + r * 0.38, my - r * 0.33, r * 0.84, fill=CLEAR)


def glyph_headphones_eq(c: Canvas):
    """Big headphones with an equaliser between the cups."""
    small = c.size <= 32
    band_w = 110 if small else 78
    cup_w, cup_h = (170, 300) if small else (150, 270)
    cup_cx, cup_cy = (205, 795), 600
    c.arc(500, cup_cy - 40, (cup_cx[1] - cup_cx[0]) / 2, 180, 360, band_w)
    for cx in cup_cx:
        c.rrect(cx - cup_w / 2, cup_cy - cup_h / 2, cx + cup_w / 2, cup_cy + cup_h / 2, 64)
    if small:
        _bars(c, 500, cup_cy, [120, 240, 150], 70, 46)
    else:
        _bars(c, 500, cup_cy, [110, 220, 300, 200, 120], 46, 30)


CONCEPTS = {
    "night": ("night", lambda c: glyph_headphones_tv(c, "moon")),
    "violet": ("violet", lambda c: glyph_headphones_tv(c, "moon")),
    "sound": ("violet", lambda c: glyph_headphones_tv(c, "bars")),
    "headphones": ("violet", glyph_headphones_eq),
}


# ---------------------------------------------------------------- render --

def _tile(c: Canvas, palette) -> Image.Image:
    n, pad = c.n, c.pad
    c0, c1 = (np.array(v, dtype=np.float32) for v in PALETTES[palette])
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    t = np.clip(((xx - pad) * 0.35 + (yy - pad)) / (1.35 * (n - 2 * pad)), 0, 1)[..., None]
    rgb = c0 * (1 - t) + c1 * t
    # Soft light from the top-left
    hl = np.clip(1 - np.hypot(xx - pad - 0.2 * (n - 2 * pad), yy - pad) / (0.9 * n), 0, 1)
    rgb = rgb + (255 - rgb) * (0.18 * hl ** 2)[..., None]
    tile = Image.fromarray(np.dstack([rgb, np.full((n, n), 255, np.float32)])
                           .clip(0, 255).astype(np.uint8), "RGBA")
    mask = Image.new("L", (n, n), 0)
    radius = (n - 2 * pad) * (0.25 if c.size <= 20 else 0.22)
    ImageDraw.Draw(mask).rounded_rectangle([pad, pad, n - pad - 1, n - pad - 1], radius=radius, fill=255)
    tile.putalpha(mask)
    return tile


def render(concept: str, size: int) -> Image.Image:
    palette, draw = CONCEPTS[concept]
    c = Canvas(size)
    tile = _tile(c, palette)
    draw(c)
    glyph = c.glyph
    if size >= 48:
        # Gentle drop shadow under the glyph, kept inside the tile
        sh = Image.new("L", glyph.size, 0)
        sh.paste(glyph.getchannel("A").filter(ImageFilter.GaussianBlur(c.n * 0.014)),
                 (0, round(c.n * 0.012)))
        sh = Image.fromarray((np.asarray(sh, np.float32) * 0.30).astype(np.uint8), "L")
        shadow = Image.new("RGBA", glyph.size, (10, 6, 40, 0))
        shadow.putalpha(sh)
        tile = Image.alpha_composite(tile, shadow)
    # Clip the glyph to the tile and composite
    ga = np.minimum(np.asarray(glyph.getchannel("A")), np.asarray(tile.getchannel("A")))
    glyph.putalpha(Image.fromarray(ga))
    out = Image.alpha_composite(tile, glyph)
    out = out.convert("RGBa").resize((size, size), Image.Resampling.LANCZOS).convert("RGBA")
    return out


def write_ico(concept: str, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    imgs = [render(concept, s) for s in ICO_SIZES]
    big = imgs[-1]
    ico = out_dir / "icon.ico"
    big.save(ico, format="ICO", sizes=[(s, s) for s in ICO_SIZES],
             append_images=imgs[:-1], bitmap_format="bmp")
    render(concept, 512).save(out_dir / "icon.png")
    write_icns(concept, out_dir)
    return ico


def write_icns(concept: str, out_dir: Path) -> Path:
    """macOS icon. Mac icons sit inside Apple's grid (an 824 px tile on a 1024 px
    canvas), unlike the edge-to-edge Windows tile, so they match the Dock."""
    canvas = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    tile = render(concept, 824)
    canvas.paste(tile, (100, 100), tile)
    icns = out_dir / "icon.icns"
    canvas.save(icns, format="ICNS")
    return icns


def sheet(path: Path):
    """Comparison sheet: each concept at several sizes, on dark and light backdrops."""
    sizes = [256, 64, 48, 32, 24, 16]
    row_h, gutter = 300, 24
    mag_w = lambda s: s if s >= 64 else (s * 4 if s <= 24 else s * 2)
    width = 40 + sum(mag_w(s) + gutter for s in sizes) + 40
    concepts = list(CONCEPTS)
    img = Image.new("RGBA", (width, 2 * len(concepts) * row_h), (0, 0, 0, 255))
    d = ImageDraw.Draw(img)
    for bi, bg in enumerate([(32, 32, 32, 255), (243, 243, 243, 255)]):
        for ci, name in enumerate(concepts):
            y0 = (bi * len(concepts) + ci) * row_h
            d.rectangle([0, y0, width, y0 + row_h], fill=bg)
            d.text((16, y0 + 8), f"{name}", fill=(128, 128, 128, 255))
            x = 40
            for s in sizes:
                im = render(name, s)
                if s < 64:  # show small sizes magnified (pixel-exact) and actual size
                    mag = im.resize((s * 4 if s <= 24 else s * 2,) * 2, Image.Resampling.NEAREST)
                    img.alpha_composite(mag, (x, y0 + 40))
                    img.alpha_composite(im, (x, y0 + 50 + mag.height))
                    x += mag.width + gutter
                else:
                    img.alpha_composite(im, (x, y0 + 30))
                    x += s + gutter
    img.convert("RGB").save(path)


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    concept = "violet"
    args = sys.argv[1:]
    if "--concept" in args:
        concept = args[args.index("--concept") + 1]
    if "--sheet" in args:
        sheet(Path(args[args.index("--sheet") + 1]))
    print(write_ico(concept, here / "assets"))
