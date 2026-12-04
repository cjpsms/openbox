"""Signs cut from the leftover wood (cj, 2026-12-04): a size plate for each box, an "openbox" plate
shaped as a rounded square, and a round "cj" key ring.

Each sign is a flat piece: an outline to cut (with holes), letters to fill-engrave (closed outlines,
layer FILL) and thin lines to engrave (layer MARK). Coordinates are mm, y up, readable from the side
that faces the laser (the engraved face is the front of the sign).

Letters come from fonts on this machine through fontTools (no shaping: Thai marks sit where the font
draws them, which is fine for the short words used here).
"""

import math

from fontTools.pens.basePen import BasePen
from fontTools.ttLib import TTCollection, TTFont
from shapely.affinity import scale as sscale, translate
from shapely.geometry import LineString, Point, Polygon, box as sbox
from shapely.ops import unary_union

INTER = "/usr/share/fonts/inter/Inter.ttc"
INTER_DISPLAY_BLACK, INTER_BLACK_ITALIC, INTER_EXTRABOLD = 18, 2, 16
THAI = "/usr/share/fonts/noto/NotoSansThai-ExtraBold.ttf"

_fonts = {}


def _font(path, index=None):
    key = (path, index)
    if key not in _fonts:
        _fonts[key] = TTCollection(path).fonts[index] if index is not None else TTFont(path)
    return _fonts[key]


class _Flatten(BasePen):
    """Glyph outline -> list of closed point rings (curves cut into short straight pieces)."""

    def __init__(self, glyphset, steps=8):
        super().__init__(glyphset)
        self.rings, self.cur, self.steps = [], [], steps

    def _moveTo(self, p):
        self.cur = [p]

    def _lineTo(self, p):
        self.cur.append(p)

    def _curveToOne(self, p1, p2, p3):
        p0 = self.cur[-1]
        for i in range(1, self.steps + 1):
            t = i / self.steps
            u = 1 - t
            self.cur.append((u ** 3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t ** 3 * p3[0],
                             u ** 3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t ** 3 * p3[1]))

    def _qCurveToOne(self, p1, p2):
        p0 = self.cur[-1]
        for i in range(1, self.steps + 1):
            t = i / self.steps
            u = 1 - t
            self.cur.append((u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0],
                             u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1]))

    def _closePath(self):
        if len(self.cur) >= 3:
            self.rings.append(self.cur)
        self.cur = []

    _endPath = _closePath


def text(s, path, index=None, height=10.0, tracking=0.0):
    """Filled outline of s (a shapely geometry), baseline at y=0, starting at x=0.
    height = cap height in mm (from the font's OS/2 table). tracking = extra mm between letters.
    A character the font lacks (digits and Latin in the Thai font) comes from Inter ExtraBold."""
    shapes, x = [], 0.0
    for ch in s:
        for fp, fi in ((path, index), (INTER, INTER_EXTRABOLD)):
            f = _font(fp, fi)
            name = f.getBestCmap().get(ord(ch))
            if name is not None:
                break
        else:
            raise ValueError(f"no font has a glyph for {ch!r}")
        cap = getattr(f["OS/2"], "sCapHeight", 0) or f["head"].unitsPerEm * 0.7
        k = height / cap
        gs = f.getGlyphSet()
        pen = _Flatten(gs)
        gs[name].draw(pen)
        glyph = None
        for r in pen.rings:                       # even-odd: holes in letters (o, b, ...) come out
            p = Polygon(r).buffer(0)
            glyph = p if glyph is None else glyph.symmetric_difference(p)
        adv = f["hmtx"][name][0] * k
        if glyph is not None and not glyph.is_empty:
            shapes.append(translate(sscale(glyph, k, k, origin=(0, 0)), x, 0))
        x += adv + (tracking if adv else 0)
    return unary_union(shapes)


def place(g, cx, cy):
    """Move g so its bounding box is centred on (cx, cy)."""
    x0, y0, x1, y1 = g.bounds
    return translate(g, cx - (x0 + x1) / 2, cy - (y0 + y1) / 2)


def fit(g, w, h):
    """Scale g down (never up) to fit inside w x h."""
    x0, y0, x1, y1 = g.bounds
    k = min(1.0, w / (x1 - x0), h / (y1 - y0))
    return sscale(g, k, k, origin=(0, 0))


def rrect(w, h, r):
    return sbox(r, r, w - r, h - r).buffer(r, 32)


def signs(sizes):
    """sizes = {1: (w, d, h), 2: (w, d, h)} inside sizes in mm. Returns [(code, name, outline, fills, lines)]."""
    out = []

    # openbox: rounded square, "open" over "box"
    S = 90.0
    plate = rrect(S, S, 20)
    w1 = text("open", INTER, INTER_DISPLAY_BLACK, 20)
    w2 = text("box", INTER, INTER_DISPLAY_BLACK, 20)
    k = min(66 / (w1.bounds[2] - w1.bounds[0]), 66 / (w2.bounds[2] - w2.bounds[0]))
    w1, w2 = sscale(w1, k, k, origin=(0, 0)), sscale(w2, k, k, origin=(0, 0))
    word = unary_union([translate(w1, 0, 0), translate(w2, 0, -(w1.bounds[3] - w1.bounds[1]) - 6)])
    out.append(("X1", "ป้าย openbox", plate, place(word, S / 2, S / 2), []))

    # size plates, one per box (box-1 = large door, box-2 = small door)
    PW, PH = 140.0, 40.0
    for code, n, nm in (("X2", 1, "ใหญ่"), ("X3", 2, "เล็ก")):
        w, d, h = sizes[n]
        plate = rrect(PW, PH, 6)
        num = place(text(str(n), INTER, INTER_DISPLAY_BLACK, 26), 20, PH / 2)
        title = text(f"ช่อง {n} {nm}", THAI, None, 8.5)
        line2 = text(f"กว้าง {w / 10:g} ลึก {d / 10:g} สูง {h / 10:g} ซม.", THAI, None, 4.6)
        title = fit(title, PW - 48, 14)
        line2 = fit(line2, PW - 48, 9)
        title = translate(title, 40 - title.bounds[0], 21 - title.bounds[1])
        line2 = translate(line2, 40 - line2.bounds[0], 8 - line2.bounds[1])
        sep = LineString([(34, 8), (34, PH - 8)])
        out.append((code, f"ป้ายบอกขนาดช่อง {n}", plate, unary_union([num, title, line2]), [sep]))

    # cj key ring: 40 mm disc, 5 mm ring hole, engraved rim
    R = 20.0
    disc = Point(0, 0).buffer(R, 64)
    hole = Point(0, R - 5.5).buffer(2.6, 32)
    tag = translate(disc.difference(hole), R, R)
    cj = fit(text("cj", INTER, INTER_BLACK_ITALIC, 20), 24, 22)
    cj = place(cj, R, R - 2.5)
    rim = translate(Point(0, 0).buffer(R - 2.2, 64).exterior, R, R)
    rim = LineString(list(rim.coords)).difference(Point(R, 2 * R - 5.5).buffer(4.2, 32))
    rims = list(getattr(rim, "geoms", [rim]))
    out.append(("X4", "พวงกุญแจ cj", tag, cj, rims))
    return out


if __name__ == "__main__":
    for code, name, o, f, l in signs({1: (215, 315, 205), 2: (185, 315, 205)}):
        print(code, name, [round(v, 1) for v in o.bounds], "fill ok" if o.contains(f) else "FILL OUTSIDE")
