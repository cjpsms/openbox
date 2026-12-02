#!/usr/bin/env python3
"""Rough openbox cabinet + side tower: piece list, packing onto 60x120 MDF sheets, and a hand-drawn-style sketch.

Usage: python3 sketch.py            -> prints the fit, writes sketch.svg
All sizes in cm, MDF 6 mm.
"""
import sys

T = 0.6
KERF = 0.3
SHEET_W, SHEET_H = 60.0, 120.0

# Cabinet boxes (inside): width, depth, clear height above the tray floor
SW, LW, DIN, H = 20, 24, 36, 18
# Side tower (inside width / depth): scanner bay on top, iPad bay below it.
# RPi + boards sit behind the iPad in the same bay (a separate RPi bay did not fit on 2 sheets).
TW, TD = 19, 10
SCAN, IPAD = 12, 26
RPI = 5          # bottom bay for RPi + boards; 0 = put them behind the iPad instead


def pieces():
    W = 3 * T + SW + LW
    Dc = DIN + T
    side_h = H + 7.8                       # 3 cm legs + base + load-cell gap + tray floor + H + top
    p = []
    add = lambda name, w, h, n=1: p.extend([(name, w, h)] * n)
    # Finger joints (jigsaw-style teeth, laser cut, push together + glue): a piece that fits *between*
    # two others gets +T on each jointed edge, because its teeth reach through to the outer face.
    F = T
    add("ข้างตู้", Dc, side_h, 2)
    add("ฐานหน้า", W, 7)            # carries door bushings + motors, sticks out 3 cm
    add("ฐานกลาง", W, 5)            # load cell
    add("ฐานหลัง", W, 4 + F)
    add("หลังคา", W, Dc + 3)                # lip in front for the top pins, locks hang under it
    add("หลังตู้", W, H + 4.2 + F)
    add("ผนังกั้น", DIN + F, H - 3.3 + F)
    add("ประตูเล็ก", SW + 1, H + 4.6)
    add("ประตูใหญ่", LW + 1, H + 4.6)
    add("พื้นถาด", W - 1.8, DIN - 0.6)
    add("ขอบถาด หน้า/หลัง", W - 1.8, 3 + F, 2)
    add("ขอบถาด ข้าง", DIN - 1.8 + 2 * F, 3 + F, 2)
    add("สันกลางถาด", DIN - 1.8 + 2 * F, 3 + F)
    add("กันมุม", 2.4, 2.4, 8)
    bays = 3 if RPI else 2
    th = 3 + (bays + 1) * T + SCAN + IPAD + RPI
    add("ข้างเสา", TD, th, 2)
    add("ชั้นเสา", TW + 2 * F, TD + F, bays + 1)
    add("หลังเสา", TW + 2 * F, th - 3)
    add("หน้าแสกน", TW + 2 * T, SCAN + T)
    add("กรอบ iPad (ถอดได้)", TW + 2 * T, IPAD + T)
    if RPI:
        add("ฝา RPi", TW + 2 * T, RPI + T)
    # AI CAM: no pole, the camera clips onto the top front edge of the tower
    return p, W, Dc, side_h, th


def pack_once(items):
    """MaxRects, best short side fit, 90 degree rotation allowed. Returns list of sheets of placements."""
    order = items
    sheets = []
    for name, w, h in order:
        w2, h2 = w + KERF, h + KERF
        placed = False
        for sh in sheets:
            best = None
            for fr in sh["free"]:
                for (pw, ph, rot) in ((w2, h2, False), (h2, w2, True)):
                    if pw <= fr[2] + 1e-9 and ph <= fr[3] + 1e-9:
                        score = min(fr[2] - pw, fr[3] - ph)
                        if best is None or score < best[0]:
                            best = (score, fr[0], fr[1], pw, ph, rot)
            if best:
                _, x, y, pw, ph, rot = best
                sh["used"].append((name, x, y, pw - KERF, ph - KERF, rot))
                newfree = []
                for fr in sh["free"]:
                    fx, fy, fw, fh = fr
                    if x >= fx + fw or x + pw <= fx or y >= fy + fh or y + ph <= fy:
                        newfree.append(fr)
                        continue
                    if x > fx: newfree.append((fx, fy, x - fx, fh))
                    if x + pw < fx + fw: newfree.append((x + pw, fy, fx + fw - x - pw, fh))
                    if y > fy: newfree.append((fx, fy, fw, y - fy))
                    if y + ph < fy + fh: newfree.append((fx, y + ph, fw, fy + fh - y - ph))
                sh["free"] = [a for a in newfree if not any(
                    a is not b and a[0] >= b[0] and a[1] >= b[1] and a[0] + a[2] <= b[0] + b[2] and a[1] + a[3] <= b[1] + b[3]
                    for b in newfree)]
                placed = True
                break
        if not placed:
            sheets.append({"free": [(0, 0, SHEET_W, SHEET_H)], "used": []})
            sheets_before = len(sheets)
            # retry on the new sheet
            sh = sheets[-1]
            rot = w2 > SHEET_W
            pw, ph = (h2, w2) if rot else (w2, h2)
            sh["used"].append((name, 0, 0, pw - KERF, ph - KERF, rot))
            sh["free"] = [(pw, 0, SHEET_W - pw, SHEET_H), (0, ph, SHEET_W, SHEET_H - ph)]
    return sheets


def pack(items):
    """Try a few orders (fixed seed, so the layout is the same every run) and keep the one with fewest sheets."""
    import random
    rnd = random.Random(2)
    orders = [sorted(items, key=k) for k in (lambda it: -it[1] * it[2], lambda it: -max(it[1], it[2]))]
    orders += [rnd.sample(items, len(items)) for _ in range(3000)]
    best = None
    for o in orders:
        r = pack_once(o)
        if best is None or len(r) < len(best):
            best = r
    return best


def joints(name, w, h):
    """Finger joints of one piece in its own frame (x along w, y down along h, y=0 = top edge).
    edges: N/E/S/W -> 'A' (teeth on even segments) or 'B' (teeth on odd segments), None = plain edge.
    slots: ('h', y, x0, x1) or ('v', x, y0, y1) for T-joints, where another piece's teeth go through."""
    W = 3 * T + SW + LW
    Dc = DIN + T
    div = T + SW + T / 2
    bays = 3 if RPI else 2
    th = 3 + (bays + 1) * T + SCAN + IPAD + RPI
    tower_y = [T + SCAN + T / 2, 2 * T + SCAN + IPAD + T / 2] + ([3 * T + SCAN + IPAD + RPI + T / 2] if RPI else [])
    E = {}
    S = []
    if name == "ข้างตู้":            # x=0 front, y=0 top
        E = {"N": "B", "E": "B"}
        yb = h - 3 - T / 2
        S = [("h", yb, 0.5, 4), ("h", yb, Dc / 2 - 2.5, Dc / 2 + 2.5), ("h", yb, Dc - T - 4, Dc - T - 0.3)]
    elif name.startswith("ฐาน"):
        E = {"W": "A", "E": "A"}
    elif name == "หลังคา":           # y=0 front lip
        E = {"W": "A", "E": "A", "S": "A"}
        S = [("v", div, 3.5, 3 + DIN)]
    elif name == "หลังตู้":          # y=0 top
        E = {"W": "A", "E": "A", "N": "B"}
        S = [("v", div, T, H - 3.3)]
    elif name == "ผนังกั้น":
        E = {"E": "A", "N": "A"}
    elif name == "พื้นถาด":
        E = {"N": "B", "E": "B", "S": "B", "W": "B"}
        S = [("v", div - 0.9, 0.8, h - 0.8)]
    elif name.startswith("ขอบถาด หน้า"):
        E = {"S": "A", "W": "A", "E": "A"}
        S = [("v", div - 0.9, 0.2, h - T)]
    elif name.startswith("ขอบถาด ข้าง"):
        E = {"S": "A", "W": "B", "E": "B"}
    elif name == "สันกลางถาด":
        E = {"S": "A", "W": "A", "E": "A"}
    elif name == "ข้างเสา":          # y=0 top
        E = {"N": "B", "E": "B"}
        S = [("h", y, 0.4, w - 0.4) for y in tower_y]
    elif name == "ชั้นเสา":
        E = {"W": "A", "E": "A", "S": "A"}
    elif name == "หลังเสา":
        E = {"W": "A", "E": "A", "N": "B"}
        S = [("h", y, 0.4, w - 0.4) for y in tower_y]
    return E, S


def segments(L):
    n = max(3, int(L / 3.0))
    if n % 2 == 0:
        n += 1
    return n, L / n


def outline(name, w, h):
    """Closed polygon (cm, piece frame) with finger notches cut F deep on jointed edges, plus slot rectangles."""
    E, S = joints(name, w, h)
    d = T
    pts = []
    # (start, direction, inward normal, length, edge key)
    for (sx, sy), (dx, dy), (nx, ny), L, key in (((0, 0), (1, 0), (0, 1), w, "N"), ((w, 0), (0, 1), (-1, 0), h, "E"),
                                                ((w, h), (-1, 0), (0, -1), w, "S"), ((0, h), (0, -1), (1, 0), h, "W")):
        kind = E.get(key)
        if not kind:
            pts += [(sx, sy), (sx + dx * L, sy + dy * L)]
            continue
        n, seg = segments(L)
        for i in range(n):
            tooth = (i % 2 == 0) if kind == "A" else (i % 2 == 1)
            a = (sx + dx * seg * i, sy + dy * seg * i)
            b = (sx + dx * seg * (i + 1), sy + dy * seg * (i + 1))
            if tooth:
                pts += [a, b]
            else:
                pts += [(a[0] + nx * d, a[1] + ny * d), (b[0] + nx * d, b[1] + ny * d)]
    rects = []
    for kind, pos, a0, a1 in S:
        n, seg = segments(a1 - a0)
        for i in range(0, n, 2):
            lo, hi = a0 + seg * i, a0 + seg * (i + 1)
            rects.append((lo, pos - T / 2, hi, pos + T / 2) if kind == "h" else (pos - T / 2, lo, pos + T / 2, hi))
    return pts, rects


def draw(sheets, W, Dc, side_h, th, path):
    S = 7.0                      # px per cm, front view
    ox, floor = 40, 720          # front view origin (left edge, floor line)
    out = []
    X = lambda x: ox + x * S
    Y = lambda y: floor - y * S
    def rect(x0, y0, x1, y1, extra=""):
        out.append(f'<rect x="{X(x0):.1f}" y="{Y(y1):.1f}" width="{(x1 - x0) * S:.1f}" height="{(y1 - y0) * S:.1f}" {extra}/>')
    def text(x, y, s, size=15, anchor="middle", extra=""):
        out.append(f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" {extra}>{s}</text>')
    def line(x0, y0, x1, y1, extra=""):
        out.append(f'<line x1="{X(x0):.1f}" y1="{Y(y0):.1f}" x2="{X(x1):.1f}" y2="{Y(y1):.1f}" {extra}/>')

    out.append(f'<line x1="10" y1="{floor}" x2="{X(W + 24)}" y2="{floor}" stroke-dasharray="6 5"/>')
    # Cabinet (front view)
    rect(0, 0, T, side_h); rect(W - T, 0, W, side_h)             # sides, also the legs
    rect(-0.0, side_h - T, W, side_h)                           # top
    rect(0, 3, W, 3 + T)                                        # base front strip
    div = T + SW
    rect(0.3, 3.8, div + 0.25, side_h - 0.8, 'fill="#fff"')    # small door
    rect(div + 0.35, 3.8, W - 0.3, side_h - 0.8, 'fill="#fff"')
    text(X((0.3 + div) / 2), Y(side_h / 2 + 2), "ช่องเล็ก")
    text(X((0.3 + div) / 2), Y(side_h / 2 + 2) + 20, f"{SW} x {H} x {DIN}", 13)
    text(X((div + W) / 2), Y(side_h / 2 + 2), "ช่องใหญ่")
    text(X((div + W) / 2), Y(side_h / 2 + 2) + 20, f"{LW} x {H} x {DIN}", 13)
    for mx in (0.4, W - 6.4):                                   # yellow motors in the leg space
        rect(mx, 0.4, mx + 6, 2.6, 'fill="#f2c230"')
    text(X(W / 2), Y(1.3) + 5, "มอเตอร์เหลือง = แกนประตู", 12)
    text(X(W / 2), Y(side_h) - 8, "ถาดใบเดียวบน load cell, servo + โซลินอยด์ใต้หลังคา", 12)
    text(X(W / 2), floor + 24, f"กว้าง {W:.1f}  สูง {side_h:.1f}  ลึก {Dc:.1f} ซม.", 14)

    # Side tower
    tx = W + 1.0
    tw = TW + 2 * T
    rect(tx, 0, tx + T, th); rect(tx + tw - T, 0, tx + tw, th)
    rect(tx, th - T, tx + tw, th)
    y_rpi0 = 3 + T
    y_ipad0 = y_rpi0 + (RPI + T if RPI else 0)
    y_scan0 = y_ipad0 + IPAD + T
    rect(tx, 3, tx + tw, 3 + T)
    rect(tx, y_scan0 - T, tx + tw, y_scan0)
    if RPI:
        rect(tx, y_ipad0 - T, tx + tw, y_ipad0)
        text(X(tx + tw / 2), Y(y_rpi0 + RPI / 2) + 5, "RPi + บอร์ด", 13)
    ix0 = tx + (tw - 17.85) / 2
    rect(ix0, y_ipad0 + 0.6, ix0 + 17.85, y_ipad0 + 0.6 + 24.8, 'fill="#dfe9f5"')
    text(X(tx + tw / 2), Y(y_ipad0 + 14), "iPad (จอ)", 15)
    if not RPI:
        text(X(tx + tw / 2), Y(y_ipad0 + 14) + 20, "RPi + บอร์ด อยู่ข้างหลัง", 11)
    rect(tx + 3, y_scan0 + 2, tx + tw - 3, y_scan0 + SCAN - 2, 'fill="#eef7ee"')
    text(X(tx + tw / 2), Y(y_scan0 + SCAN / 2) + 5, "แสกน", 15)
    text(X(tx + tw / 2), Y(y_scan0 + SCAN / 2) + 22, "กล้อง 2 + ไฟ", 11)
    text(X(tx + tw / 2), floor + 24, f"{tw:.1f} x {th:.1f} x {TD + T:.1f}", 13)

    # AI cam: clipped onto the tower's top edge, looking down at the cabinet doors
    px = tx + 3
    rect(px - 1.5, th, px + 1.5, th + 2.5, 'fill="#fff"')     # clip over the top edge
    out.append(f'<ellipse cx="{X(px - 1):.1f}" cy="{Y(th + 4.5):.1f}" rx="16" ry="11" fill="#fff"/>')
    text(X(px - 1), Y(th + 4.5) - 18, "AI CAM (กล้อง 1)", 15)
    text(X(px - 1), Y(th + 4.5) - 36, "หนีบขอบบนเสา หันลงมาที่ประตู", 11)

    # Joint detail: two boards pulled apart, teeth on one fill the gaps on the other
    jx, jy, seg, k = 660, 600, 18, 16
    a = [f"M{jx},{jy}", f"H{jx + 170}"]
    for i in range(5):
        a += [f"h{k}", f"v{seg}", f"h{-k}"] if i % 2 == 0 else [f"v{seg}"]
    a += [f"H{jx}", "Z"]
    out.append(f'<path d="{" ".join(a)}" fill="#fff"/>')
    bx = jx + 170 + 60
    b = [f"M{bx},{jy}", f"h70", f"v{5 * seg}", f"h-70"]
    for i in reversed(range(5)):
        b += [f"h{-k}", f"v{-seg}", f"h{k}"] if i % 2 else [f"v{-seg}"]
    b += ["Z"]
    out.append(f'<path d="{" ".join(b)}" fill="#fff"/>')
    out.append(f'<line x1="{jx + 195}" y1="{jy + 45}" x2="{bx - 25}" y2="{jy + 45}" stroke-width="1.5"/>')
    out.append(f'<path d="M{bx - 25},{jy + 45} l-9,-5 v10 Z" fill="#222" stroke-width="1"/>')
    text(jx, jy - 18, "ต่อแบบฟันสลับ (เหมือนจิ๊กซอว์): ตัดเลเซอร์ เสียบกัน แล้วทากาว", 14, "start")
    text(jx, jy + 5 * seg + 26, f"ฟันยาว = ความหนาไม้ {T * 10:.0f} มม. ใช้กับตู้ เสา และถาด, ประตูกับฝาไม่ใช้", 12, "start")

    # Cut layout
    C = 3.6
    sx0, sy0 = 640, 70
    text(sx0 + 2 * (SHEET_W * C) / 2 + 20, 40, f"วางชิ้นบน MDF 6 มม. 60 x 120 ซม. ({len(sheets)} แผ่น)", 16)
    for i, sh in enumerate(sheets):
        bx = sx0 + i * (SHEET_W * C + 40)
        out.append(f'<rect x="{bx}" y="{sy0}" width="{SHEET_W * C}" height="{SHEET_H * C}" fill="#f6efe2"/>')
        text(bx + SHEET_W * C / 2, sy0 + SHEET_H * C + 22, f"แผ่น {i + 1}", 14)
        for name, x, y, w, h, rot in sh["used"]:
            rx, ry = bx + x * C, sy0 + y * C
            lw, lh = (h, w) if rot else (w, h)          # piece's own frame
            place = (lambda px, py: (rx + (lh - py) * C, ry + px * C)) if rot else (lambda px, py: (rx + px * C, ry + py * C))
            pts, rects = outline(name, lw, lh)
            d = "M" + " L".join(f"{a:.1f},{b:.1f}" for a, b in (place(*q) for q in pts)) + " Z"
            out.append(f'<path d="{d}" fill="#fff" stroke-width="1"/>')
            for x0, y0, x1, y1 in rects:
                (ax, ay), (bx2, by2) = place(x0, y0), place(x1, y1)
                out.append(f'<rect x="{min(ax, bx2):.1f}" y="{min(ay, by2):.1f}" width="{abs(bx2 - ax):.1f}" height="{abs(by2 - ay):.1f}" fill="#f6efe2" stroke-width="0.8"/>')
            if min(w, h) >= 4.5 and max(w, h) >= 8:   # thin strips (rims, poles) stay unlabeled
                cxp, cyp = rx + w * C / 2, ry + h * C / 2
                tr = f'transform="rotate(-90 {cxp:.1f} {cyp:.1f})"' if h > w * 1.6 and w * C < 60 else ""
                text(cxp, cyp - 1, name, 10, "middle", tr)
                text(cxp, cyp + 11, f"{w:.1f}x{h:.1f}" if not rot else f"{h:.1f}x{w:.1f}", 8.5, "middle", tr)

    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{int(sx0 + 2 * (SHEET_W * C + 40) + 10)}" height="760" '
           f'font-family="sans-serif">\n<rect width="100%" height="100%" fill="#fff"/>\n'
           f'<g fill="none" stroke="#222" stroke-width="2">\n' + "\n".join(o for o in out if not o.startswith("<text")) +
           '\n</g>\n<g fill="#222">\n' + "\n".join(o for o in out if o.startswith("<text")) + "\n</g>\n</svg>\n")
    open(path, "w").write(svg)


if __name__ == "__main__":
    p, W, Dc, side_h, th = pieces()
    area = sum(w * h for _, w, h in p)
    sheets = pack(p)
    print(f"cabinet outer {W:.1f} x {side_h:.1f} x {Dc:.1f}, tower {TW + 2*T:.1f} x {th:.1f} x {TD + T:.1f}")
    print(f"pieces {len(p)}, area {area:.0f} cm2 = {area / 7200:.2f} sheets, packed onto {len(sheets)} sheets")
    draw(sheets, W, Dc, side_h, th, "sketch.svg")
    if len(sys.argv) > 1:
        for i, sh in enumerate(sheets):
            print("sheet", i + 1)
            for u in sh["used"]:
                print("  ", u)
