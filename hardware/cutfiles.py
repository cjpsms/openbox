#!/usr/bin/env python3
"""openbox cabinet + side tower -> laser cut files for 3 sheets of 6 mm wood (600 x 1200).

Run:  .venv/bin/python cutfiles.py [--t 6.0] [--kerf 0.1]
      (--t = measured sheet thickness, --kerf = laser kerf; regenerate after measuring)
Writes cut/sheet1.svg|dxf, cut/sheet2.svg|dxf, cut/preview.svg, cut/assembly.svg, cut/model-data.js
(pieces + electronics + wire routes for model.html) and prints the part list.

Every piece is a 3D box. Where two boxes overlap, the overlap is shared out between them:
alternating ~25 mm fingers on L corners, tabs + through-slots on T joints, half-laps where ribs cross.
That way both sides of every joint come from the same numbers and always match.
All sizes in mm. x = left->right, y = up, z = front->back (front of the box openings is z = 0).
"""
import argparse
import json
import warnings
warnings.filterwarnings("ignore", category=DeprecationWarning)
import math
import os
import random

import numpy as np

from shapely.geometry import LineString, MultiPoint, Point, Polygon, box as sbox
from shapely.ops import transform, unary_union

ap = argparse.ArgumentParser()
ap.add_argument("--t", type=float, default=6.0, help="sheet thickness (measure it)")
ap.add_argument("--kerf", type=float, default=0.1, help="laser kerf; outlines grow by kerf/2")
ap.add_argument("--finger", type=float, default=25.0)
ap.add_argument("--tries", type=int, default=1500)
ap.add_argument("--out", default="cut")
args = ap.parse_args()

T = args.t
EPS = 1e-6
SHEET_W, SHEET_H, MARGIN, GAP = 1200.0, 600.0, 5.0, 3.0
DENSITY = 0.73e-3          # g/mm3, MDF

# ---- design numbers -------------------------------------------------------------------------
SW, LW, DIN, H = 185, 215, 315, 205      # small / large box inside width, depth, clear height: see SIZES.md
FR = 30                                   # front frame depth in front of the box openings
LEG = 32                                  # space under the base for motors, servos, solenoids
CELL_H = 12.7                             # bar load cell height
KIT = (115.0, 98.0, 2.5, 24.0)            # cj's cell kit: plastic plates 115 x 98 x 2.5, outside height 24, cell in the middle
BEARING = (26.0, 10.0, 8.0)               # 6000-2RS: outside, bore, width
TT_PIN = 11.5                             # TT gearbox: locating pin 11.5 from the shaft, shaft 10 from the gearbox end (cj)
TOWER_IN_W, TOWER_IN_D = 184, 130         # tower inside width / depth (RPi USB plugs need ~30 mm before the back panel)
IPAD_W, IPAD_H, IPAD_T = 178.5, 247.6, 6.1
SCAN_FRONT, SCAN_BACK, SCAN_LEN = (170.0, 130.0), (87.0, 55.0), 110.0   # scan hood: front window w x h, back w x h, depth
IPAD_LEG = 12.0                           # iPad stands on 2 legs this tall; the charge plug goes in between them
IPAD_SCREEN_W, IPAD_SCREEN_H = 157.8, 227.1


class Plate:
    def __init__(self, code, name, lo, hi, n, hidden, prio, group, keep_apart=False):
        self.code, self.name, self.lo, self.hi, self.n = code, name, list(lo), list(hi), n
        self.prio, self.group, self.keep_apart = prio, group, keep_apart
        assert abs(self.hi[n] - self.lo[n] - T) < 1e-6, (code, "thickness")
        E = [(1, 0, 0), (0, 1, 0), (0, 0, 1)]
        U = E[2] if n == 1 else E[1]
        f = tuple(-hidden * c for c in E[n])          # viewer stands on the hidden face, looks at it
        self.R = (U[1] * f[2] - U[2] * f[1], U[2] * f[0] - U[0] * f[2], U[0] * f[1] - U[1] * f[0])
        self.U = U
        self.pq = {0: (2, 1), 1: (0, 2), 2: (0, 1)}[n]
        self.cuts = []      # shapely geoms in world (p, q)
        self.engrave = []   # lines in the piece's own 2D frame (a, b): module outlines + names
        self.notes = []

    def to_ab(self, g):
        p0, p1 = self.pq
        ra, rb, ua, ub = self.R[p0], self.R[p1], self.U[p0], self.U[p1]
        return transform(lambda p, q: (ra * np.asarray(p) + rb * np.asarray(q), ua * np.asarray(p) + ub * np.asarray(q)), g)

    def rect_pq(self, lo, hi):
        p0, p1 = self.pq
        return sbox(lo[p0], lo[p1], hi[p0], hi[p1])


def build():
    P = []

    def add(*a, **k):
        p = Plate(*a, **k)
        P.append(p)
        return p

    def circ(p, q, d):
        return Point(p, q).buffer(d / 2, 48)

    def rect(p0, q0, p1, q1):
        return sbox(min(p0, p1), min(q0, q1), max(p0, p1), max(q0, q1))

    def stadium(p0, q0, p1, q1, w):
        return LineString([(p0, q0), (p1, q1)]).buffer(w / 2, 24)

    def rrect(p0, q0, p1, q1, r):
        return rect(p0 + r, q0 + r, p1 - r, q1 - r).buffer(r, 24)

    def mod(pl, p0, q0, p1, q1, text, h=4.5):
        """Engrave where a board sits: its outline + name, readable on the engraved face."""
        g = pl.to_ab(rect(p0, q0, p1, q1))
        pl.engrave.append(LineString(list(g.exterior.coords)))
        c = g.centroid
        bw, bh = g.bounds[2] - g.bounds[0], g.bounds[3] - g.bounds[1]
        while h > 2.5 and (len(text) * h - h / 3 > bw - 3 or h > bh - 3):
            h -= 0.5
        pl.engrave += text_lines(text, c.x, c.y, h)

    W = 3 * T + SW + LW                       # 458 outer width
    RY_ = 14.0                                # wire bundle height under C6 (through the combs)
    BT = LEG + T                              # top of the base (ledge) 38
    FU = BT + KIT[3]                          # tray floor underside: seat + cell kit (plates glued both sides)
    FT = FU + T                               # tray floor top (box floor)
    RU = FT + H                               # roof underside
    HT = RU + T                               # cabinet top
    ZB = DIN + T                              # cabinet back
    DX0, DX1 = T + SW, 2 * T + SW             # divider
    ZC = DIN / 2                              # load cell axis (z): under the tray centre
    XC = W / 2                                # tray centre (x)
    ZD = -10.0                                # door mid-plane
    TW0, TW1 = W, W + TOWER_IN_W              # tower inside x
    TX1 = TW1 + T                             # tower outer right
    TZB = -FR + T + TOWER_IN_D                # tower back z
    Y_SH = [44.0, 88.0, 356.0, 356.0]        # tower shelves (bottom of each); [2] = top of the iPad bay = roof [3] (no scan bay)
    TH = Y_SH[3] + T                          # tower top

    # doors: hinge axis (TT motor shaft below, bearing in the roof above), hinge edge 10 mm past the axis
    doors = {
        "S": dict(xa=T + 16, x0=T + 6, x1=DX0 + T / 2 - 1.5, hand="left"),
        "L": dict(xa=DX1 + 8.5, x0=DX1 - 1.5, x1=W - T - 3, hand="left"),
    }
    # lock arm + solenoid finger sit a fixed distance in from the door's free end (same as the first build)
    doors["S"].update(lock=doors["S"]["x1"] - 17.5, kick=doors["S"]["x1"] - 63.5)
    doors["L"].update(lock=doors["L"]["x1"] - 13.0, kick=doors["L"]["x1"] - 54.0)
    DY0, DY1 = BT + 8, RU - 9                   # 9 mm headroom: lift the door 6 mm to drop the hub collar into C6

    # ---------------- cabinet ----------------
    c1 = add("C1", "ข้างซ้าย", (0, 0, -FR), (T, HT, ZB), 0, +1, 90, "cab")
    # right wall in two pieces (packs on fewer sheets): C2 = front part, full tower height, shared with the tower;
    # C13 = rear part behind the tower, cabinet height. Both are fingered into the roof, base beams and back.
    c2 = add("C2", "ข้างขวา ส่วนหน้า (ผนังร่วมกับเสา)", (W - T, 0, -FR), (W, TH, TZB), 0, -1, 95, "cab")
    add("C13", "ข้างขวา ส่วนหลัง", (W - T, 0, TZB), (W, HT, ZB), 0, -1, 95, "cab")
    c2.cuts.append(stadium(34, 19, 54, 19, 20))                       # door + load cell wires: under the ledge -> control bay
    c2.cuts.append(circ(80, HT + 22, 16))                              # cam2 USB cable: cabinet roof -> iPad bay -> cable shaft
    c3 = add("C3", "หลังคา", (0, RU, -FR), (W, HT, ZB), 1, -1, 80, "cab")
    for d in doors.values():
        c3.cuts.append(circ(d["xa"], ZD, BEARING[0]))                 # 6000 bearing pressed in, 10 mm pin from the door cap
    c4 = add("C4", "แผ่นหลัง", (0, 2, DIN), (W, HT, ZB), 2, -1, 70, "cab")
    c5 = add("C5", "ผนังกั้นช่อง", (DX0, FT + 4, 0), (DX1, HT, ZB), 0, +1, 45, "cab")
    c6 = add("C6", "ขอบล่างหน้า (ยึดกลไกประตู)", (0, LEG, -FR), (W, BT, 70), 1, -1, 60, "cab")
    for k, d in doors.items():
        xa = d["xa"]
        c6.cuts.append(circ(xa, ZD, 14))                              # TT shaft + printed hub collar
        c6.cuts.append(stadium(xa, ZD + TT_PIN - 1.5, xa, ZD + TT_PIN + 1.5, 5))   # TT locating pin, slides +-1.5
        mod(c6, xa + 10, -1, xa + 50, 15, "SW")                        # limit switch board, foam tape, lever faces the door
        c6.cuts.append(circ(xa + 56, 7, 8))                             # limit switch wires down
        s = d["lock"]
        c6.cuts.append(rect(s - 34, ZD - 2.5, s + 4, ZD + 2.5))         # servo lock arm swings up through here
        kx = d["kick"]
        c6.cuts.append(rect(kx - 3, -20, kx + 3, 0))                    # solenoid finger
    add("C7", "แผ่นปิดหน้าล่าง", (0, 4, -FR), (W, BT, -FR + T), 2, -1, 55, "cab")
    c8 = add("C8", "คานหน้า (ใต้ load cell)", (0, 2, ZC - 15 - T), (W, BT, ZC - 15), 2, -1, 40, "cab")
    c9 = add("C9", "คานหลัง (ใต้ load cell)", (0, 2, ZC + 15), (W, BT, ZC + 15 + T), 2, -1, 40, "cab")
    for c in (c8, c9):
        for x in (60, W - 60):
            c.cuts.append(circ(x, 18, 20))
    mod(c8, XC - 129, 9, XC - 94, 30, "HX711")                                 # close to the cell: short analog wires
    # cell kit centred under the tray; plate may lie either way round, so keep 60 mm clear on every side
    KH = 60.0
    c10 = add("C10", "ฐาน load cell", (XC - KH, LEG, ZC - KH), (XC + KH, BT, ZC + KH), 1, +1, 30, "cab")
    cross = lambda pl: [pl.to_ab(LineString([(XC - 20, ZC), (XC + 20, ZC)])), pl.to_ab(LineString([(XC, ZC - 20), (XC, ZC + 20)])),
                        pl.to_ab(LineString(list(rect(XC - KIT[0] / 2, ZC - KIT[1] / 2, XC + KIT[0] / 2, ZC + KIT[1] / 2).exterior.coords)))]
    # cell runs left-right along the plate's 115 side (cj, 2026-12-02)
    c10.engrave += cross(c10)                                         # glue the lower plate's centre here
    add("C11", "คานยึดหลัง", (DX0, 2, ZC + 15), (DX1, BT, ZB), 0, +1, 20, "cab")
    add("C12", "ชั้นหลัง (กันน้ำหนักเกิน)", (0, LEG, DIN - 34), (W, BT, ZB), 1, -1, 50, "cab")
    # overload stops: pads under the tray's side skirts, 2 mm gap, shim with card down to ~0.5 mm
    for i, (x, z) in enumerate(((12, 55), (W - 12, 55), (12, DIN - 20), (W - 12, DIN - 20))):
        add(f"B{i + 1}", "แผ่นกันน้ำหนักเกิน", (x - 5, BT, z - 5), (x + 5, BT + T, z + 5), 1, -1, 10, "cab")

    # ---------------- doors ----------------
    for code, rcode, k in (("D1", "D3", "S"), ("D2", "D4", "L")):
        d = doors[k]
        xa, x0, x1 = d["xa"], d["x0"], d["x1"]
        nm = "ประตูเล็ก" if k == "S" else "ประตูใหญ่"
        dp = add(code, nm, (x0, DY0, ZD - T / 2), (x1, DY1, ZD + T / 2), 2, +1, 80, "door", keep_apart=True)
        dp.cuts.append(rect(x0 - 1, DY0 - 1, xa + 9, DY0 + 10))          # room for the printed hub on the TT shaft
        dp.cuts.append(rect(x0 - 1, DY1 - 10, xa + 8, DY1 + 1))          # room for the printed top cap
        add(rcode, nm.replace("ประตู", "สันหลังประตู"), (x1 - 4.5 - T, FT + 3, ZD - T / 2),
            (x1 - 4.5, RU - 12, ZD + T / 2 + 15), 0, +1, 40, "door")

    # gap covers: fixed strips just behind each door, so the 9 mm slit above the door and the 8 mm
    # slit under it cannot be reached through (1 mm clear). Behind the door they never meet it when it swings open (outwards).
    zg0 = ZD + T / 2 + 1.0
    for i, k in enumerate(("S", "L")):
        d = doors[k]
        xa, x1 = d["xa"], d["x1"]
        nm = "ประตูเล็ก" if k == "S" else "ประตูใหญ่"
        add(f"F{i + 1}", "แผ่นบังช่องบน" + nm, (xa + 33, RU - 11, zg0), (x1 - 1, HT, zg0 + T), 2, -1, 35, "cab")
        kx = d["kick"]
        # left of the solenoid finger: tabs into C6; right of it the servo clamp N sits under C6, so that one is glued on top
        add(f"F{3 + 2 * i}", "แผ่นบังช่องล่าง" + nm, (xa + 52, LEG, zg0), (kx - 5, DY0 + 2.5, zg0 + T), 2, -1, 35, "cab")
        add(f"F{4 + 2 * i}", "แผ่นบังช่องล่าง" + nm, (kx + 5, BT, zg0), (x1 - 31, DY0 + 2.5, zg0 + T), 2, -1, 35, "cab")

    # ---------------- tray (floats on the load cell) ----------------
    TX0, TX1t, TZ0, TZ1 = T + 3, W - T - 3, 4.0, DIN - 3.0
    RH = 16.0
    t1 = add("T1", "พื้นถาด", (TX0, FU, TZ0), (TX1t, FT, TZ1), 1, -1, 80, "tray", keep_apart=True)
    t1.engrave += cross(t1)                                           # upper plate's centre (underside of the floor)
    t2 = add("T2", "ขอบใต้ถาด หน้า", (TX0, FU - RH, TZ0), (TX1t, FT, TZ0 + T), 2, -1, 60, "tray")
    for d in doors.values():
        t2.cuts.append(rect(d["xa"] + 8, FU - RH - 1, d["xa"] + 52, FU - RH + 4))   # limit switch board passes under
    add("T3", "ขอบใต้ถาด หลัง", (TX0, FU - RH, TZ1 - T), (TX1t, FT, TZ1), 2, -1, 60, "tray")
    add("T4", "ขอบใต้ถาด ซ้าย", (TX0, FU - RH, TZ0), (TX0 + T, FT, TZ1), 0, +1, 60, "tray")
    add("T5", "ขอบใต้ถาด ขวา", (TX1t - T, FU - RH, TZ0), (TX1t, FT, TZ1), 0, +1, 60, "tray")
    for code, x in (("T6", XC - 85), ("T7", XC + 85)):        # clear of the 115 x 98 cell plate
        add(code, "ซี่ใต้ถาด ตามยาว", (x - T / 2, FU - RH, TZ0 + T), (x + T / 2, FT, TZ1 - T), 0, +1, 40, "tray")
    for code, z in (("T8", ZC - 63), ("T9", ZC + 63)):        # clear of the 115 x 98 plate
        add(code, "ซี่ใต้ถาด ตามขวาง", (TX0 + T, FU - RH, z - T / 2), (TX1t - T, FT, z + T / 2), 2, -1, 41, "tray")

    # ---------------- side tower (left wall = C2) ----------------
    w1 = add("W1", "ผนังเสาขวา", (TX1 - T, 0, -FR), (TX1, TH, TZB), 0, -1, 90, "tower")
    for i in range(5):
        z = -5 + 12 * i
        w1.cuts.append(stadium(z, Y_SH[0] + T + 6, z, Y_SH[1] - 4, 4))                       # vents next to the RPi
    sh = []
    for code, nm, y, hid in (("W2", "ชั้นวาง RPi", Y_SH[0], +1), ("W3", "ชั้นใต้ iPad", Y_SH[1], -1),
                             ("W5", "หลังคาเสา", Y_SH[3], -1)):
        sh.append(add(code, nm, (W - T, y, -FR), (TX1, y + T, TZB), 1, hid, 70, "tower"))
    TXC = (TW0 + TW1) / 2
    RPI = (W + 124, -12.0)                                               # RPi 4 corner (x, z): 56 wide, 85 deep, USB end at the back
    sh[0].cuts.append(circ(TW0 + 22, 20, 26))                          # UART + RPi and iPad power cables: control bay -> RPi bay
    mod(sh[0], RPI[0], RPI[1], RPI[0] + 56, RPI[1] + 85, "RPI4")
    sh[1].cuts.append(rect(TXC - 9, -FR + T, TXC + 9, -FR + T + 14))  # iPad USB-C plug goes down here
    for s_ in sh[1:]:
        s_.cuts.append(circ(TW1 - 25, 55, 26))                         # cable shaft: cameras -> RPi (USB plug fits)
    add("W6", "แผ่นปิดล่างเสา", (TW0, 0, -FR), (TX1, Y_SH[0] + T, -FR + T), 2, -1, 50, "tower")
    e1 = add("E1", "พื้นเสา (แผงคุมไฟ)", (W - T, 0, -FR), (TX1, T, TZB), 1, +1, 65, "tower")
    mod(e1, W + 8, 66, W + 24, 104, "12V")                                 # 5.5x2.5 female DC jack with screw terminals, at the back panel cord slot
    mod(e1, W + 34, 46, W + 88, 69, "5V")                                    # XL4015 step-down (54 x 23), set to 5 V
    mod(e1, W + 90, 50, W + 124, 67, "MOS1")                                  # solenoid drivers
    mod(e1, W + 134, 50, W + 168, 67, "MOS2")
    mod(e1, W + 8, -14, W + 61, 9, "STM32")
    mod(e1, W + 72, -12, W + 93, 9, "TB6612")                                # TT motor driver
    mod(e1, W + 108, -14, W + 178, 8, "5V 12V GND")                            # power split (wires twisted together + insulating tape)

    g = 0.1                              # removable panels: snug push fit (kerf is compensated)
    w7 = add("W7", "ฝาหน้าช่อง RPi", (TW0 + g, Y_SH[0] + T + g, -FR), (TW1 - g, Y_SH[1] - g, -FR + T),
             2, +1, 50, "tower", keep_apart=True)
    for i in range(7):
        x = TXC - 45 + 15 * i
        w7.cuts.append(stadium(x, Y_SH[0] + T + 8, x, Y_SH[1] - 8, 4))
    w8 = add("W8", "กรอบ iPad", (TW0 + g, Y_SH[1] + T + g, -FR), (TW1 - g, Y_SH[2] - g, -FR + T),
             2, +1, 50, "tower", keep_apart=True)
    sy0 = Y_SH[1] + T + IPAD_LEG + (IPAD_H - IPAD_SCREEN_H) / 2
    w8.cuts.append(rrect(TXC - IPAD_SCREEN_W / 2 - 1, sy0 - 1, TXC + IPAD_SCREEN_W / 2 + 1, sy0 + IPAD_SCREEN_H + 1, 4))
    add("W12", "คานกั้นหลังฝา RPi", (W - T, Y_SH[1] - 10, -FR + T), (TX1, Y_SH[1] - 2, -FR + 2 * T), 2, -1, 40, "tower")   # W7 stop
    zr = -FR + T + IPAD_T + 1.5
    # bars behind the iPad: 17 high so each end is one plain tab (slot = bar section). Not glued: push a bar out
    # sideways through W1, open the back panel and the iPad comes out the back.
    add("W9", "คานกั้นหลัง iPad ล่าง (ถอดได้)", (W - T, 110, zr), (TX1, 127, zr + T), 2, -1, 40, "tower")
    add("W10", "คานกั้นหลัง iPad บน (ถอดได้)", (W - T, 334, zr), (TX1, 351, zr + T), 2, -1, 40, "tower")
    for i, x in enumerate((TXC - IPAD_W / 2 + 18, TXC + IPAD_W / 2 - 18)):   # iPad legs, the middle stays free for the plug
        add(f"W{14 + i}", "ขาวาง iPad", (x - T / 2, Y_SH[1], -FR + T), (x + T / 2, Y_SH[1] + T + IPAD_LEG, -FR + T + 16),
            0, +1, 30, "tower")

    # back panel over the whole tower back: cj hangs it on his own hinges and fits his own lock (glue / nails / screws).
    w13 = add("W13", "ฝาหลังเสา (บานพับ + กุญแจของ cj)", (W, 0, TZB), (TX1, TH, TZB + T), 2, -1, 50, "tower", keep_apart=True)
    w13.cuts.append(rect(W + 6, -1, W + 76, 22))                       # cords out to the power strip, over the floor E1
    for i in range(5):
        x = TW1 - 66 + 12 * i
        w13.cuts.append(stadium(x, Y_SH[0] + T + 12, x, Y_SH[1] - 12, 4))   # vents behind the RPi

    # ---------------- mechanism mounts + load cell spacers ----------------
    for code, k in (("M1", "S"), ("M2", "L")):
        s = doors[k]["lock"]
        bx0, bx1 = s - 26, min(s + 14, W - T - 2)
        m = add(code, "แผ่นยึด servo " + ("ประตูเล็ก" if k == "S" else "ประตูใหญ่"),
                (bx0, 10, 2), (bx1, BT, 2 + T), 2, -1, 30, "mech")
        body_x0 = s - 16.6                   # SG90 body 22.5 x 12.2, shaft 5.9 from one end
        m.cuts.append(rect(body_x0 - 0.5, 16.6, body_x0 + 23.0, 29.2))   # 23.5 x 12.6 through hole
        # clamp in front of the ears (2.5 mm gap); M + servo + N go up into C6 together as one unit
        n_ = add("N" + code[1], "แผ่นหนีบหู servo " + ("ประตูเล็ก" if k == "S" else "ประตูใหญ่"),
                 (bx0, 10, -0.5 - T), (bx1, BT, -0.5), 2, -1, 30, "mech")
        n_.cuts.append(rect(body_x0 - 0.5, 16.6, body_x0 + 23.0, BT + 1))   # U open at the top: rises past the body

    for i, k in enumerate(("S", "L")):
        d = doors[k]
        xa, kx = d["xa"], d["kick"]
        # TT motor: lies under C6 (pin + shaft in C6) on shelf H; H + G glued as an L, pushed up so G tabs into C6
        hs = add(f"H{i + 1}", "ชั้นรองมอเตอร์เหลือง", (xa - 12, 14 - T, -FR + T + 2), (xa + 12, 14, 60), 1, +1, 25, "mech")
        hs.cuts.append(circ(xa, ZD, 10))                                # lower shaft end
        gw = add(f"G{i + 1}", "ผนังท้ายมอเตอร์เหลือง", (xa - 12, 14 - T, 60 - T), (xa + 12, BT, 60), 2, -1, 26, "mech")
        gw.cuts.append(rect(xa - 6, 17, xa + 6, 30))                    # motor wires
        # solenoid: push rod (acorn nut end) towards the door, spring end to the back
        add(f"S{i + 1}", "ชั้นรองโซลินอยด์", (kx - 11, 19 - T, 6 - T), (kx + 11, 19, 36.5 + T), 1, +1, 25, "mech")
        f = add(f"S{i + 3}", "ผนังหน้าโซลินอยด์", (kx - 11, 19 - T, 6 - T), (kx + 11, BT, 6), 2, -1, 26, "mech")
        f.cuts.append(circ(kx, 25.5, 10))                               # push rod + acorn nut
        r_ = add(f"S{i + 5}", "ผนังหลังโซลินอยด์", (kx - 11, 19 - T, 36.5), (kx + 11, BT, 36.5 + T), 2, -1, 26, "mech")
        r_.cuts.append(circ(kx, 25.5, 12))                              # plunger + spring
    # wire bundle combs: the bundle is threaded through, no ties
    dS, dL = doors["S"], doors["L"]
    for i, x in enumerate((dS["xa"] + 60, dS["lock"] - 15, dL["xa"] + 45, dL["kick"] - 50, dL["lock"] + 4)):
        pc = add(f"P{i + 1}", "หวีร้อยสาย", (x - T / 2, 6, 54), (x + T / 2, BT, 70), 0, +1, 20, "mech")
        pc.cuts.append(circ(63, RY_, 9))

    # ---------------- test pieces: cut these first ----------------
    add("K1", "ชิ้นทดสอบ มุม", (5000, 0, 0), (5060, T, 40), 1, -1, 60, "test")
    add("K2", "ชิ้นทดสอบ มุม", (5000, 0, 0), (5000 + T, 40, 40), 0, +1, 50, "test")
    add("K3", "ชิ้นทดสอบ ร่อง", (5100, 0, 0), (5150, T, 40), 1, -1, 60, "test")
    add("K4", "ชิ้นทดสอบ เดือย", (5110, -24, 17), (5140, T, 17 + T), 2, -1, 50, "test")

    # ---------------- scan hood: a square pyramid lying on the cabinet roof, wide end to the front ----------------
    # Two slanted sides + slanted top + back plate, glued (butt joints, no fingers: the panels are not square to the
    # cabinet). The roof is its floor. cj glues a clear sheet over the front opening. cam2 looks out through the back
    # plate, so the lens is SCAN_LEN behind the window.
    free = []

    def unit(v):
        v = np.asarray(v, float)
        return v / np.linalg.norm(v)

    def free_piece(code, name, pts, o, u, v, holes=()):
        u, v = unit(u), unit(v)
        w = np.cross(u, v)                                   # thickness goes this way
        poly = Polygon(pts)
        for h in holes:
            poly = poly.difference(h)
        free.append(dict(code=code, name=name, group="cab", poly=poly, o=list(map(float, o)), u=list(u), v=list(v), w=list(w)))

    (fw, fh), (bw, bh), L = SCAN_FRONT, SCAN_BACK, SCAN_LEN
    hx = W - 100.0                                           # hood centre line (x), over the large box, clear of the bearing
    zf, zb = -FR, -FR + L
    ls = math.hypot((fw - bw) / 2, L)
    lt = math.hypot(fh - bh, L)
    d0 = (fw - bw) / 2
    frames = {"V1": ((hx + fw / 2, HT, zf), (-d0, 0, L), (0, 1, 0)),
              "V2": ((hx - bw / 2, HT, zb), (-d0, 0, -L), (0, 1, 0)),
              "V3": ((hx - bw / 2, HT + bh, zb), (1, 0, 0), (0, fh - bh, -L)),
              "V4": ((hx - bw / 2, HT, zb), (1, 0, 0), (0, 1, 0))}

    def axes(code):
        o, u, v = frames[code]
        u, v = unit(u), unit(v)
        return np.asarray(o, float), u, v, np.cross(u, v)

    def slot(into, code, tab):
        """Hole (or edge notch) in `into` for a tab of `code`: the tab's 6 mm prism projected onto `into`'s plane."""
        o, u, v, w = axes(code)
        pts = [o + a * u + b * v + c * w for a, b in tab for c in (0, T)]
        if into == "C3":
            return MultiPoint([(p_[0], p_[2]) for p_ in pts]).convex_hull
        o2, u2, v2, _ = axes(into)
        return MultiPoint([((p_ - o2) @ u2, (p_ - o2) @ v2) for p_ in pts]).convex_hull

    # fingers: V1, V2, V4 tab down through the roof; V1, V2 top edges finger into V3, back ends into V4 (corner notches).
    # V3-V4 and the front frame V5 are glued.
    dz = T / (L / ls)                                        # tab length along a side so it passes V4's 6 mm
    n3 = axes("V3")[3]
    rise = T / abs(np.array([0, 1, 0]) @ n3)                 # tab height that passes V3's 6 mm, outer face flush
    rect_ab = lambda a0, b0, a1, b1: [(a0, b0), (a1, b0), (a1, b1), (a0, b1)]
    tabs = {"V1": [], "V2": []}
    notches = {"V3": [], "V4": []}
    for code, top0, top1, flip in (("V1", fh, bh, False), ("V2", bh, fh, True)):
        A = (lambda a: ls - a) if flip else (lambda a: a)   # a measured from the front
        edge = lambda a, top0=top0, top1=top1: top0 + (top1 - top0) * a / ls
        for a0, a1 in ((8, 18), (62, 92)):                   # front one clear of the F2 slot in the roof
            t = rect_ab(min(A(a0), A(a1)), -T, max(A(a0), A(a1)), 0)
            tabs[code].append(t)
            c3.cuts.append(slot("C3", code, t))
        for a0, a1 in ((22, 42), (64, 84)):
            b0, b1 = A(a0), A(a1)
            t = [(b0, edge(b0)), (b1, edge(b1)), (b1, edge(b1) + rise), (b0, edge(b0) + rise)]
            tabs[code].append(t)
            notches["V3"].append(slot("V3", code, t))
        e0, e1 = (-dz, 0) if flip else (ls, ls + dz)
        t = rect_ab(e0, 12, e1, 40)
        tabs[code].append(t)
        notches["V4"].append(slot("V4", code, t))
    v4tab = rect_ab(bw / 2 - 15, -T, bw / 2 + 15, 0)
    c3.cuts.append(slot("C3", "V4", v4tab))

    def hood_piece(code, name, pts, extra=(), holes=()):
        o, u, v = frames[code]
        poly = unary_union([Polygon(pts)] + [Polygon(t) for t in extra])
        free_piece(code, name, list(poly.exterior.coords)[:-1], o, u, v, holes=list(holes))

    hood_piece("V1", "ข้างกล่องสแกน ขวา", [(0, 0), (ls, 0), (ls, bh), (0, fh)], tabs["V1"])
    hood_piece("V2", "ข้างกล่องสแกน ซ้าย", [(0, 0), (ls, 0), (ls, fh), (0, bh)], tabs["V2"])
    hood_piece("V3", "หลังคากล่องสแกน", [(0, 0), (bw, 0), (bw + d0, lt), (-d0, lt)], holes=notches["V3"])
    hood_piece("V4", "หลังกล่องสแกน (ติดกล้อง)", [(0, 0), (bw, 0), (bw, bh), (0, bh)], [v4tab],
               holes=notches["V4"] + [Point(bw / 2, bh / 2).buffer(12, 32)])
    # front frame: glued over the hood's front edges + the roof's front edge, 2.5 mm in front so the clear sheet
    # goes in between. Opening = the window (inner faces of V1, V2; V3 underside; roof top).
    ow, gap = 6.0, 2.5
    fr_w, fr_h = fw + 2 * ow, (HT - RU) + fh + 12
    free_piece("V5", "กรอบหน้ากล่องสแกน", [(0, 0), (fr_w, 0), (fr_w, fr_h), (0, fr_h)],
               (hx - fw / 2 - ow, RU, zf - gap - T), (1, 0, 0), (0, 1, 0),
               holes=[sbox(ow + T, HT - RU, fr_w - ow - T, HT - RU + fh)])

    dims = dict(W=W, BT=BT, FU=FU, FT=FT, RU=RU, HT=HT, ZB=ZB, TH=TH, TX1=TX1, TZB=TZB, doors=doors, free=free, hx=hx,
                DY0=DY0, DY1=DY1, ZD=ZD, RH=RH, XC=XC, ZC=ZC, Y_SH=Y_SH,
                TW0=TW0, TW1=TW1, TXC=TXC, RPI=RPI, DX0=DX0, DX1=DX1)
    return P, dims


OVERRIDE = {frozenset({"T6", "T8"}): ("halflap", "T8"), frozenset({"T6", "T9"}): ("halflap", "T9"),
            frozenset({"T7", "T8"}): ("halflap", "T8"), frozenset({"T7", "T9"}): ("halflap", "T9")}


def inter(*ps):
    lo = [max(p.lo[i] for p in ps) for i in range(3)]
    hi = [min(p.hi[i] for p in ps) for i in range(3)]
    if all(hi[i] - lo[i] > EPS for i in range(3)):
        return lo, hi
    return None


def segments(length, kind):
    if kind == "halflap":
        return 2
    n = max(1, int(round(length / args.finger)))
    if n % 2 == 0:
        n += 1
    if n == 1 and length >= 3 * T:
        n = 3
    return n


def solve(P):
    """Share out every overlap. Returns regions: list of (lo, hi, owner_index, involved set) + joint log."""
    regions, log = [], []
    N = len(P)
    triples = []
    for i in range(N):
        for j in range(i + 1, N):
            if not inter(P[i], P[j]):
                continue
            for k in range(j + 1, N):
                r = inter(P[i], P[j], P[k])
                if r:
                    triples.append(((i, j, k), r))
    for (i, j, k), (lo, hi) in triples:
        own = max((i, j, k), key=lambda a: (P[a].prio, -a))
        regions.append((lo, hi, own, {i, j, k}))
    for idx, ((a, b, c), (lo, hi)) in enumerate(triples):
        for d in range(len(P)):
            if d not in (a, b, c) and inter(P[a], P[b], P[c], P[d]):
                raise SystemExit(f"4-way overlap {P[a].code} {P[b].code} {P[c].code} {P[d].code}")
    for i in range(N):
        for j in range(i + 1, N):
            r = inter(P[i], P[j])
            if not r:
                continue
            A, B = P[i], P[j]
            if A.n == B.n:
                raise SystemExit(f"parallel plates overlap: {A.code} {B.code}")
            lo, hi = r
            L = 3 - A.n - B.n
            cut = sorted((tlo[L], thi[L]) for (ijk, (tlo, thi)) in triples if i in ijk and j in ijk)
            free, s = [], lo[L]
            for a0, a1 in cut:
                if a0 > s + EPS:
                    free.append((s, a0))
                s = max(s, a1)
            if hi[L] > s + EPS:
                free.append((s, hi[L]))
            ea = abs(lo[B.n] - A.lo[B.n]) < EPS or abs(hi[B.n] - A.hi[B.n]) < EPS
            eb = abs(lo[A.n] - B.lo[A.n]) < EPS or abs(hi[A.n] - B.hi[A.n]) < EPS
            ov = OVERRIDE.get(frozenset({A.code, B.code}))
            if ov and ov[0] == "halflap":
                kind = "halflap"
            elif ea and eb:
                kind = "corner"
            elif eb:
                kind, slot, tab = "T", i, j
            elif ea:
                kind, slot, tab = "T", j, i
            else:
                raise SystemExit(f"plates cross without a joint rule: {A.code} {B.code}")
            hp = i if (A.prio, -i) > (B.prio, -j) else j
            lp = j if hp == i else i
            log.append((A.code, B.code, kind, round(hi[L] - lo[L], 1)))
            for f0, f1 in free:
                ln = f1 - f0
                if ln < 0.5:
                    continue
                n = segments(ln, kind)
                for s_ in range(n):
                    a0, a1 = f0 + ln * s_ / n, f0 + ln * (s_ + 1) / n
                    if kind == "T":
                        own = tab if (n == 1 or s_ % 2 == 1) else slot
                    elif kind == "corner":
                        own = hp if s_ % 2 == 0 else lp
                    else:
                        upper = i if A.code == ov[1] else j
                        own = upper if s_ == 1 else (j if upper == i else i)
                    rlo, rhi = list(lo), list(hi)
                    rlo[L], rhi[L] = a0, a1
                    regions.append((rlo, rhi, own, {i, j}))
    return regions, log


def dropped(P, lo, hi, own):
    """The owner cut this shared region away on purpose (e.g. N's open top): the other plate keeps it."""
    o = P[own]
    if not o.cuts:
        return False
    c = [(lo[k] + hi[k]) / 2 for k in range(3)]
    a, b = o.pq
    return unary_union(o.cuts).contains(Point(c[a], c[b]))


def outlines(P, regions):
    regions[:] = [r for r in regions if not dropped(P, r[0], r[1], r[2])]
    polys = []
    for idx, p in enumerate(P):
        base = p.rect_pq(p.lo, p.hi)
        rem = [p.rect_pq(lo, hi) for lo, hi, own, inv in regions if idx in inv and own != idx]
        shape = base.difference(unary_union(rem + p.cuts)) if (rem or p.cuts) else base
        if shape.geom_type != "Polygon":
            parts = sorted(getattr(shape, "geoms", []), key=lambda g: -g.area)
            raise SystemExit(f"{p.code} falls apart into {len(parts)} pieces: {[round(g.area) for g in parts]}")
        p.world = shape
        polys.append(p.to_ab(shape))
    return polys


def check(P, regions, polys):
    """Sample every shared region: each sample point must belong to exactly one finished plate."""
    def inside(idx, pt):
        p = P[idx]
        if not (p.lo[p.n] - EPS <= pt[p.n] <= p.hi[p.n] + EPS):
            return False
        a = sum(pt[k] * p.R[k] for k in range(3))
        b = sum(pt[k] * p.U[k] for k in range(3))
        return polys[idx].buffer(1e-6).contains(Point(a, b))
    bad = 0
    for lo, hi, own, inv in regions:
        c = [(lo[k] + hi[k]) / 2 for k in range(3)]
        owners = [i for i in inv if inside(i, c)]
        if owners != [own]:
            bad += 1
            print("  CHECK FAIL", [P[i].code for i in inv], "owner", P[own].code, "claimed by", [P[i].code for i in owners])
    groups = {}
    for i, p in enumerate(P):
        groups.setdefault(p.group, []).append(i)
    apart = [("tray", "cab"), ("tray", "door"), ("tray", "mech"), ("door", "cab"), ("door", "mech")]
    for ga, gb in apart:
        for i in groups.get(ga, []):
            for j in groups.get(gb, []):
                gap = max(max(P[i].lo[k] - P[j].hi[k], P[j].lo[k] - P[i].hi[k]) for k in range(3))
                if gap < 1.0:
                    bad += 1
                    print(f"  CLEARANCE {P[i].code}-{P[j].code} only {gap:.1f} mm")
    return bad


# ---------------- tiny single-stroke font for engraved part codes ----------------
GLYPH = {
    "0": [[(0, 0), (4, 0), (4, 6), (0, 6), (0, 0)]], "1": [[(1, 5), (2, 6), (2, 0)], [(1, 0), (3, 0)]],
    "2": [[(0, 6), (4, 6), (4, 3), (0, 3), (0, 0), (4, 0)]], "3": [[(0, 6), (4, 6), (4, 0), (0, 0)], [(1, 3), (4, 3)]],
    "4": [[(0, 6), (0, 3), (4, 3)], [(3, 6), (3, 0)]], "5": [[(4, 6), (0, 6), (0, 3), (4, 3), (4, 0), (0, 0)]],
    "6": [[(4, 6), (0, 6), (0, 0), (4, 0), (4, 3), (0, 3)]], "7": [[(0, 6), (4, 6), (1, 0)]],
    "8": [[(0, 0), (4, 0), (4, 6), (0, 6), (0, 0)], [(0, 3), (4, 3)]],
    "9": [[(4, 3), (0, 3), (0, 6), (4, 6), (4, 0), (0, 0)]],
    "C": [[(4, 6), (0, 6), (0, 0), (4, 0)]], "D": [[(0, 0), (0, 6), (3, 6), (4, 5), (4, 1), (3, 0), (0, 0)]],
    "T": [[(0, 6), (4, 6)], [(2, 6), (2, 0)]], "W": [[(0, 6), (1, 0), (2, 4), (3, 0), (4, 6)]],
    "M": [[(0, 0), (0, 6), (2, 3), (4, 6), (4, 0)]], "K": [[(0, 0), (0, 6)], [(4, 6), (0, 3), (4, 0)]],
    "^": [[(2, 0), (2, 6)], [(0, 4), (2, 6), (4, 4)]],
    " ": [], "F": [[(0, 0), (0, 6), (4, 6)], [(0, 3), (3, 3)]], "E": [[(4, 6), (0, 6), (0, 0), (4, 0)], [(0, 3), (3, 3)]], "V":[[(0, 6), (2, 0), (4, 6)]], "N": [[(0, 0), (0, 6), (4, 0), (4, 6)]],
    "O": [[(1, 0), (3, 0), (4, 1), (4, 5), (3, 6), (1, 6), (0, 5), (0, 1), (1, 0)]],
    "S": [[(4, 5), (3, 6), (1, 6), (0, 5), (0, 4), (4, 2), (4, 1), (3, 0), (1, 0), (0, 1)]],
    "P": [[(0, 0), (0, 6), (4, 6), (4, 3), (0, 3)]], "R": [[(0, 0), (0, 6), (4, 6), (4, 3), (0, 3)], [(2, 3), (4, 0)]],
    "I": [[(2, 0), (2, 6)], [(1, 0), (3, 0)], [(1, 6), (3, 6)]], "H": [[(0, 0), (0, 6)], [(4, 0), (4, 6)], [(0, 3), (4, 3)]],
    "X": [[(0, 0), (4, 6)], [(0, 6), (4, 0)]], "G": [[(4, 5), (3, 6), (1, 6), (0, 5), (0, 1), (1, 0), (3, 0), (4, 1), (4, 3), (2, 3)]],
    "B": [[(0, 0), (0, 6), (3, 6), (4, 5), (4, 4), (3, 3), (0, 3)], [(3, 3), (4, 2), (4, 1), (3, 0), (0, 0)]],
}


def text_lines(s, x, y, h):
    """Lines for string s, centred on (x, y), cap height h, in a y-up frame."""
    k = h / 6
    out = []
    width = len(s) * 6 * k - 2 * k
    x0 = x - width / 2
    for ch in s:
        for stroke in GLYPH[ch]:
            out.append(LineString([(x0 + px * k, y - h / 2 + py * k) for px, py in stroke]))
        x0 += 6 * k
    return out


def label_for(poly, code, avoid=None):
    for h in (7, 5, 3.5):
        room = poly.buffer(-(h * 0.9))
        if room.is_empty:
            continue
        w = len(code) * h
        cands = [room.representative_point()]
        if room.geom_type == "Polygon":
            cands += [Point(x, y) for x, y in room.exterior.coords][::7]
            x0, y0, x1, y1 = room.bounds
            cands += [Point(x0 + (x1 - x0) * i / 8, y0 + (y1 - y0) * j / 6) for i in range(9) for j in range(7)]
        for c in cands:
            bb = sbox(c.x - w / 2 - 1, c.y - h / 2 - 1, c.x + w / 2 + 1, c.y + h / 2 + 1)
            if poly.buffer(-0.8).contains(bb) and (avoid is None or not bb.intersects(avoid)):
                return text_lines(code, c.x, c.y, h)
    return []


# ---------------- packing (MaxRects, best short side fit, holes reused) ----------------
def free_holes(poly, w, h):
    """Empty rectangles inside a part's bounding box (window cut-outs, the corner of the L wall).
    Small parts can be nested there."""
    polyS = poly.buffer(GAP, join_style=2)
    rest = sbox(0, 0, w, h).difference(polyS)
    out = []
    for comp in getattr(rest, "geoms", [rest]):
        if comp.is_empty or comp.area < 600:
            continue
        x0, y0, x1, y1 = comp.bounds
        ok = comp.buffer(0.01)
        for _ in range(40):
            if x1 - x0 < 15 or y1 - y0 < 15 or ok.contains(sbox(x0, y0, x1, y1)):
                break
            # shrink only the sides whose edge strip pokes outside the free area
            for side in range(4):
                strip = [sbox(x0, y0, x0 + 1, y1), sbox(x0, y0, x1, y0 + 1),
                         sbox(x1 - 1, y0, x1, y1), sbox(x0, y1 - 1, x1, y1)][side]
                if not ok.contains(strip):
                    if side == 0: x0 += 1
                    elif side == 1: y0 += 1
                    elif side == 2: x1 -= 1
                    else: y1 -= 1
        if x1 - x0 >= 15 and y1 - y0 >= 15 and ok.contains(sbox(x0, y0, x1, y1)):
            out.append((x0, y0, x1 - x0, y1 - y0))
    return out


def pack_once(items, order, mode=0):
    sheets = []

    def new_sheet():
        return {"free": [(MARGIN, MARGIN, SHEET_W - 2 * MARGIN + GAP, SHEET_H - 2 * MARGIN + GAP)], "used": []}

    for it in order:
        w0, h0 = items[it]["w"], items[it]["h"]
        placed = False
        for sh in sheets + [None]:
            if sh is None:
                sh = new_sheet()
                sheets.append(sh)
            best = None
            for rot in (False, True):
                w, h = (h0, w0) if rot else (w0, h0)
                fw, fh = w + GAP, h + GAP
                for fx, fy, ffw, ffh in sh["free"]:
                    if fw <= ffw + EPS and fh <= ffh + EPS:
                        if mode == 0:
                            sc = (min(ffw - fw, ffh - fh), max(ffw - fw, ffh - fh))   # best short side
                        elif mode == 1:
                            sc = (ffw * ffh - fw * fh, min(ffw - fw, ffh - fh))       # best area
                        else:
                            sc = (fx, fy)                                             # left first
                        if best is None or sc < best[0]:
                            best = (sc, fx, fy, rot, fw, fh)
            if best:
                _, x, y, rot, fw, fh = best
                newfree = []
                for fr in sh["free"]:
                    fx, fy, ffw, ffh = fr
                    if x >= fx + ffw or x + fw <= fx or y >= fy + ffh or y + fh <= fy:
                        newfree.append(fr)
                        continue
                    if x > fx: newfree.append((fx, fy, x - fx, ffh))
                    if x + fw < fx + ffw: newfree.append((x + fw, fy, fx + ffw - x - fw, ffh))
                    if y > fy: newfree.append((fx, fy, ffw, y - fy))
                    if y + fh < fy + ffh: newfree.append((fx, y + fh, ffw, fy + ffh - y - fh))
                for hx, hy, hw, hh in items[it]["holes_rot" if rot else "holes"]:
                    newfree.append((x + hx, y + hy, hw + GAP, hh + GAP))
                sh["free"] = [a for a in newfree if not any(
                    a is not b and a[0] >= b[0] - EPS and a[1] >= b[1] - EPS and a[0] + a[2] <= b[0] + b[2] + EPS
                    and a[1] + a[3] <= b[1] + b[3] + EPS for b in newfree)]
                sh["used"].append((it, x, y, rot))
                placed = True
                break
        assert placed
    return sheets


def pack(items):
    rnd = random.Random(7)
    keys = list(range(len(items)))
    orders = [sorted(keys, key=lambda k: -items[k]["w"] * items[k]["h"]),
              sorted(keys, key=lambda k: -max(items[k]["w"], items[k]["h"]))]
    for _ in range(args.tries):
        orders.append(sorted(keys, key=lambda k: -items[k]["w"] * items[k]["h"] * rnd.uniform(0.6, 1.4)))
    best, best_sc = None, None
    for o, mode in ((o, m) for o in orders for m in (0, 1, 2)):
        r = pack_once(items, o, mode)
        last = r[-1]["used"]
        fill = max(x + (items[i]["h"] if rot else items[i]["w"]) for i, x, y, rot in last)
        sc = (len(r), fill)
        if best is None or sc < best_sc:
            best, best_sc = r, sc
    return best


# ---------------- output ----------------
def rings(g):
    gs = getattr(g, "geoms", [g])
    holes, outer = [], []
    for p in gs:
        outer.append(list(p.exterior.coords))
        holes += [list(r.coords) for r in p.interiors]
    return holes, outer


def path_d(pts):
    return "M" + " L".join(f"{x:.3f},{y:.3f}" for x, y in pts[:-1]) + " Z"


def write_dxf(path, closed, opened):
    o = ["0", "SECTION", "2", "HEADER", "9", "$ACADVER", "1", "AC1009", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
         "0", "SECTION", "2", "ENTITIES"]

    def poly(pts, layer, color, close):
        o.extend(["0", "POLYLINE", "8", layer, "62", str(color), "66", "1", "70", "1" if close else "0",
                  "10", "0", "20", "0", "30", "0"])
        for x, y in (pts[:-1] if close else pts):
            o.extend(["0", "VERTEX", "8", layer, "10", f"{x:.3f}", "20", f"{SHEET_H - y:.3f}", "30", "0"])
        o.extend(["0", "SEQEND", "8", layer])
    for pts in closed:
        poly(pts, "CUT", 1, True)
    for pts in opened:
        poly(pts, "MARK", 5, False)
    o.extend(["0", "ENDSEC", "0", "EOF"])
    open(path, "w").write("\n".join(o) + "\n")


def main():
    P, dims = build()
    regions, log = solve(P)
    polys = outlines(P, regions)
    bad = check(P, regions, polys)
    os.makedirs(args.out, exist_ok=True)
    for f in os.listdir(args.out):
        if f.startswith("sheet"):
            os.remove(os.path.join(args.out, f))

    items = []
    for p, poly in zip(P, polys):
        g = poly.buffer(args.kerf / 2, join_style=2, mitre_limit=10) if args.kerf else poly
        x0, y0, x1, y1 = g.bounds
        flip = lambda a, b, x0=x0, y1=y1: (np.asarray(a) - x0, y1 - np.asarray(b))          # screen: y down, same face up
        avoid = unary_union([e.envelope.buffer(1.5) for e in p.engrave]) if p.engrave else None
        marks = [transform(flip, m) for m in label_for(poly, p.code, avoid) + p.engrave]
        gs = transform(flip, g)
        w, h = x1 - x0, y1 - y0
        holes = free_holes(gs, w, h)
        holes_rot = [(h - (hy + hh), hx, hh, hw) for hx, hy, hw, hh in holes]
        items.append(dict(p=p, poly=poly, g=gs, marks=marks, w=w, h=h, holes=holes, holes_rot=holes_rot,
                          area=poly.area, mass=poly.area * T * DENSITY))
    for fp in dims["free"]:
        p = type("FreePiece", (), dict(code=fp["code"], name=fp["name"], group=fp["group"], engrave=[]))()
        poly = fp["poly"]
        g = poly.buffer(args.kerf / 2, join_style=2, mitre_limit=10) if args.kerf else poly
        x0, y0, x1, y1 = g.bounds
        flip = lambda a, b, x0=x0, y1=y1: (np.asarray(a) - x0, y1 - np.asarray(b))
        marks = [transform(flip, m) for m in label_for(poly, p.code)]
        gs = transform(flip, g)
        w, h = x1 - x0, y1 - y0
        holes = free_holes(gs, w, h)
        items.append(dict(p=p, poly=poly, g=gs, marks=marks, w=w, h=h, holes=holes,
                          holes_rot=[(h - (hy + hh), hx, hh, hw) for hx, hy, hw, hh in holes], area=poly.area, mass=poly.area * T * DENSITY))
    sheets = pack(items)

    for si, sh in enumerate(sheets):
        closed_h, closed_o, opened = [], [], []
        for it, x, y, rot in sh["used"]:
            I = items[it]
            if rot:
                f = lambda a, b, I=I, x=x, y=y: (x + I["h"] - np.asarray(b), y + np.asarray(a))
            else:
                f = lambda a, b, x=x, y=y: (x + np.asarray(a), y + np.asarray(b))
            I["placed"] = (si, transform(f, I["g"]), [transform(f, m) for m in I["marks"]])
            hs, os_ = rings(I["placed"][1])
            closed_h += hs
            closed_o += os_
            opened += [list(m.coords) for m in I["placed"][2]]
        svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{SHEET_W:g}mm" height="{SHEET_H:g}mm" '
               f'viewBox="0 0 {SHEET_W:g} {SHEET_H:g}">',
               '<g id="cut-inner-first" fill="none" stroke="#ff0000" stroke-width="0.1">']
        svg += [f'<path d="{path_d(r)}"/>' for r in closed_h]
        svg += ['</g>', '<g id="cut-outer" fill="none" stroke="#ff0000" stroke-width="0.1">']
        svg += [f'<path d="{path_d(r)}"/>' for r in closed_o]
        svg += ['</g>', '<g id="engrave-codes" fill="none" stroke="#0000ff" stroke-width="0.1">']
        svg += ['<path d="M' + " L".join(f"{a:.3f},{b:.3f}" for a, b in m) + '"/>' for m in opened]
        svg += ['</g>', '</svg>']
        open(f"{args.out}/sheet{si + 1}.svg", "w").write("\n".join(svg) + "\n")
        write_dxf(f"{args.out}/sheet{si + 1}.dxf", closed_h + closed_o, opened)

    write_preview(items, sheets)
    write_assembly(P, dims)
    write_model(P, dims)
    report(items, sheets, log, bad, dims)


def parts3d(d):
    """Mechanisms, boards, printed parts and wire routes for model.html. Sizes are rough (parts not measured)."""
    W, BT, ZD, FU, TH, RH = d["W"], d["BT"], d["ZD"], d["FU"], d["TH"], d["RH"]
    TW0, TW1, TXC, Y = d["TW0"], d["TW1"], d["TXC"], d["Y_SH"]
    parts, wires = [], []

    def part(pid, name, zone, kind, prims, info, on="", approx=False, door=None):
        parts.append(dict(id=pid, name=name, zone=zone, kind=kind, prims=prims, info=info, on=on,
                          approx=approx, door=door))

    def B(x0, y0, z0, x1, y1, z1, k=None):
        return dict(b=[round(v, 1) for v in (x0, y0, z0, x1, y1, z1)], k=k)

    def CY(x, z, r, y0, y1, k=None):          # upright cylinder
        return dict(cy=[round(v, 1) for v in (x, z, r, y0, y1)], k=k)

    def wire(wid, name, kind, pts, info, r=1.6, group=None):
        wires.append(dict(id=wid, name=name, kind=kind, pts=[[round(v, 1) for v in p] for p in pts], info=info,
                          r=r, group=group))

    RY, RZ = 14.0, 63.0                       # wire bundle under the ledge, threaded through the combs P1-P5
    for k, dd in d["doors"].items():
        nm = "ประตูเล็ก" if k == "S" else "ประตูใหญ่"
        door, bracket = ("D1", "M1") if k == "S" else ("D2", "M2")
        xa, s, kx, x1 = dd["xa"], dd["lock"], dd["kick"], dd["x1"]
        zone = "กลไก" + nm
        part(f"tt{k}", "มอเตอร์เหลือง (หมุนปิดประตู)", zone, "tt",
             [B(xa - 11, 14, -20, xa + 11, 32, 50), CY(xa, ZD, 2.7, 5, 46, "metal"),
              CY(xa, ZD + TT_PIN, 2, 32, 34, "metal")],
             "นอนบนชั้นไม้ H ใต้ C6 ไม่ใช้น็อตหรือเคเบิลไทร์ แกนบนโผล่ขึ้นทางรู 14 มม. เข้าดุมพิมพ์ 3D ที่มุมล่างของประตู "
             "หมุดเล็กบนกล่องเกียร์เสียบร่องใน C6 (เลื่อนปรับได้ 1.5 มม.) กันตัวหมุน ปลายกล่องเกียร์ชน C7 ท้ายชนผนัง G "
             "แกนล่างลอดรูในชั้น H ถ้าหลวมแปะเทปโฟมบนชั้น สาย 2 เส้นลอดช่องใน G ไป TB6612 ในช่องคุมไฟ",
             on=f"C6, H{1 if k == 'S' else 2}, G{1 if k == 'S' else 2}")
        bx = s - 16.6
        part(f"sv{k}", "servo SG90 (ล็อกประตู)", zone, "servo",
             [B(bx, 16.8, -4.8, bx + 22.5, 29, 17.9), B(bx - 4.85, 16.8, -0.5, bx + 27.35, 29, 2),
              B(s - 2.5, 20.4, -8.8, s + 2.5, 25.4, -4.8, "metal"), B(s - 4, 18.9, -11, s + 4, 26.9, -5.3, "printed"), B(s - 3, 22.9, -12, s + 3, 44, -9, "printed")],
             f"ตัว servo เสียบผ่านช่อง 23.5 x 12.6 ใน {bracket} หูทั้งสองข้างถูกหนีบระหว่าง {bracket} กับแผ่น N ที่สวมขึ้นจากด้านล่าง "
             "ไม่ใช้สกรู แขนพิมพ์ 3D หมุนขึ้นทางร่องใน C6 เข้าตัวเกี่ยวที่มุมล่างของประตู "
             "แรงดึงประตูลงที่ขอบร่องไม้ ไม่ลงที่เฟือง servo สาย 3 เส้น: สัญญาณไป STM32 ไฟ 5V กับ GND ไปจุดแยกไฟ",
             on=f"C6, {bracket}, N{bracket[1]}")
        part(f"so{k}", "โซลินอยด์ JF-0530B (ดันประตูให้เด้งออก)", zone, "sol",
             [B(kx - 7.5, 19, 6, kx + 7.5, 32, 36), B(kx - 2, 23.5, -3, kx + 2, 27.5, 6, "metal"),
              B(kx - 3, 22.5, 36, kx + 3, 28.5, 58, "metal"), B(kx - 5, 20.5, -4, kx + 5, 30.5, -1, "printed"), B(kx - 2.5, 25.5, -4, kx + 2.5, 52, -1, "printed")],
             "ตัว 30 x 13 x 15 นอนบนชั้นไม้ S ใต้ C6 ระหว่างผนังหน้ากับผนังหลัง ไม่ใช้เคเบิลไทร์ "
             "หันปลายแกนที่มีน็อตหัวมนเข้าหาประตู ตอนจ่ายไฟแกนฝั่งนี้ดันออก 10 มม. นิ้วพิมพ์ 3D ที่ปลายแกนโผล่ขึ้นทางร่องใน C6 "
             "ดันหลังประตูให้เด้งออก ฝั่งสปริงลอดรู 12 มม. ในผนังหลัง จ่ายไฟทีละไม่เกิน 1 วินาที (ตัวร้อนเร็ว) "
             "ใช้ไฟ 12V 1A ผ่านบอร์ด MOSFET ในช่องคุมไฟ ใส่ไดโอด 1N5819 หรือ 1N4007 คร่อมขั้ว", on="C6, S1-S6")
        part(f"ls{k}", "limit switch (ประตูปิดสนิทหรือยัง)", zone, "switch",
             [B(xa + 10, BT + 1, -1, xa + 50, BT + 2.6, 15), B(xa + 14, BT + 2.6, -1, xa + 34, BT + 9, 9, "dark"),
              B(xa + 12, BT + 4, -4, xa + 34, BT + 5, -1, "metal")],
             "บอร์ด endstop 40 x 16 มีไฟ LED แปะเทปโฟมหนาบน C6 ตรงกรอบ SW ที่ยิงไว้ (เทปช่วยให้ขาบัดกรีลอยพ้นไม้) "
             "ก้านสวิตช์ขยับขนานกับบอร์ด ยื่นออกทางขอบหน้าเข้าหาประตู ครีบพิมพ์ 3D ที่ดุมประตูกดก้านตอนประตูปิดสนิท "
             "เลื่อนบอร์ดหน้าหลังก่อนกดเทปให้แน่นเพื่อตั้งจุดกด ขอบใต้ถาด T2 เว้าขึ้นให้บอร์ดลอดได้ "
             "ปลั๊ก 3 สาย (สัญญาณ GND VCC 3.3V) ลอดรู 8 มม. ลงไปใต้ C6", on="C6")
        part(f"pr{k}", "ชิ้นพิมพ์ 3D ที่ประตู (ดุมล่าง, ฝาบน, ตัวรับกลอน)", zone, "printed",
             [CY(xa, ZD, 6.5, 33, 41), B(xa - 8, 40, ZD - 7, xa + 32, 58, ZD + 7),
              B(xa - 8, d["DY1"] - 14, ZD - 7, xa + 32, d["DY1"] + 2, ZD + 7),
              B(x1 - 30, 40, ZD - 7, x1 - 2, 58, ZD + 7)],
             "ดุมล่าง (print/hub.stl ออกแบบแล้ว): ปลอกล่างลงรู 14 มม. ใน C6 สวมแกนมอเตอร์ ประตูเสียบร่องในดุมแล้วทากาว "
             "ก้อนในร่องเติมช่องเว้ามุมประตูพอดีจึงหมุนฟรีไม่ได้ หน้าหลังของดุมกดก้าน limit switch ตอนปิด "
             "ฝาบน (print/cap.stl) เสียบขอบบนประตูแล้วทากาว มีรูรับหมุดจาก bearing "
             "ตัวรับกลอน (print/catch.stl) ใต้ปลายประตูอีกข้าง มีร่องให้แขน servo หมุนขึ้นเข้าไป ขอบหลังของร่องกันประตูเปิดตอนล็อก",
             on=door, approx=True, door=door)
        part(f"br{k}", "bearing 6000 + หมุด 10 มม. (แกนบน)", zone, "metal",
             [CY(xa, ZD, BEARING[0] / 2, d["RU"], d["RU"] + BEARING[2]),
              CY(xa, ZD, 5.0, d["DY1"] - 7.5, d["RU"] + 8, "printed"), CY(xa, ZD, 7.0, d["RU"] + 8, d["RU"] + 10, "printed"),
              CY(xa, ZD, 7.0, d["DY1"] + 2, d["RU"] - 0.5, "printed")],
             "bearing อัดลงรู 26 มม. ในหลังคา C3 (หนากว่าไม้ 2 มม. โผล่ด้านบนเล็กน้อย ทากาวรอบนอก) "
             "หมุดพิมพ์ 3D (print/pin.stl) 10 มม. หัว 14 มม. สอดลงจากด้านบนผ่าน bearing และห่วง (print/ring.stl) ที่วางบนฝาบน เข้าฝาบนของประตู ทากาวหมุดกับห่วง ห่วงเต็มช่องว่างใต้หลังคา ประตูจึงยกขึ้นหลุดแขนล็อกไม่ได้ และดึงหมุดออกจากบนหลังคาไม่ได้", on="C3")
        wire(f"dt{k}", "", "bundle", [(xa, 22, 50), (xa, 22, 60), (xa, RY, RZ)], "", 1.4, "run")
        wire(f"ds{k}", "", "bundle", [(s - 5, 22, 17), (s - 5, RY, RZ)], "", 1.4, "run")
        wire(f"do{k}", "", "bundle", [(kx + 7.5, 25, 30), (kx + 13, 25, 30), (kx + 13, RY, RZ)], "", 1.4, "run")
        wire(f"dl{k}", "", "bundle", [(xa + 50, BT + 2, 7), (xa + 56, BT + 2, 7), (xa + 56, 26, 7), (xa + 56, RY, RZ)],
             "", 1.2, "run")

    XC, ZC = d["XC"], d["ZC"]
    x0c, x1c = XC - 37.5, XC + 37.5
    yc0 = BT + KIT[2] + (KIT[3] - 2 * KIT[2] - CELL_H) / 2
    part("cell", "load cell 5 กก. (ตัวเดียว ใช้ร่วมสองช่อง)", "ใต้ถาด", "cell",
         [B(x0c, yc0, ZC - CELL_H / 2, x1c, yc0 + CELL_H, ZC + CELL_H / 2),
          B(XC - KIT[0] / 2, BT, ZC - KIT[1] / 2, XC + KIT[0] / 2, BT + KIT[2], ZC + KIT[1] / 2, "printed"),
          B(XC - KIT[0] / 2, FU - KIT[2], ZC - KIT[1] / 2, XC + KIT[0] / 2, FU, ZC + KIT[1] / 2, "printed")],
         "มาเป็นชุดพร้อมแผ่นพลาสติก 2 แผ่น ทากาวแผ่นล่างกับฐาน C10 และแผ่นบนกับใต้พื้นถาด T1 ให้กลางแผ่นตรงกากบาทที่ยิงไว้ "
         "ถาดทั้งใบลอยอยู่บนนี้ตัวเดียว ไม่ต้องใช้น็อต", on="C10, T1")
    part("hx", "HX711 (ตัวอ่านค่า load cell)", "ใต้ถาด", "board", [B(XC - 129, 9, ZC - 19 - T, XC - 94, 30, ZC - 15 - T)],
         "แปะเทปโฟมไว้หน้าคาน C8 ตรงที่ยิงกรอบไว้ ใกล้ load cell เพื่อให้สายสัญญาณอ่อนสั้นที่สุด "
         "จากตรงนี้มีสาย 4 เส้นไป STM32", on="C8")
    part("stop", "กระดาษรองกันน้ำหนักเกิน (บนแผ่น B1-B4)", "ใต้ถาด", "printed",
         [B(x - 5, BT + T, z - 5, x + 5, FU - RH - 0.5, z + 5) for x in (12, W - 12) for z in (55, DIN - 20)],
         "แผ่นไม้ B1-B4 ทากาวบน C6 กับ C12 ใต้ขอบถาดด้านข้าง เหลือช่องราว 2 มม. แปะกระดาษแข็งหรือเทปซ้อนจนเหลือช่อง "
         "ราว 0.5 มม. (ลองสอดกระดาษ A4 สองทบ) ถ้ามีคนกดถาดแรงๆ ถาดจะลงไปพักบนแผ่นนี้แทน load cell",
         on="C6, C12", approx=True)

    E, zone = T, "ช่องคุมไฟ (ล่างสุดของเสา)"
    part("jack", "ขั้วเสียบไฟ 12V (แจ็คตัวเมีย 5.5x2.5 ขั้วสกรู)", zone, "dark", [B(W + 8, E, 66, W + 24, E + 13, 104)],
         "อยู่ตรงร่องสายที่ขอบล่างของฝาหลังเสา หัวอะแดปเตอร์ (5.5x2.5 มม.) เสียบผ่านร่องนี้ "
         "อะแดปเตอร์เป็นแบบปรับไฟ 3-24V ต้องตั้งไว้ 12V ก่อนเสียบทุกครั้ง", on="E1")
    part("buck", "ตัวแปลงไฟ XL4015 (12V เป็น 5V, 5A)", zone, "board", [B(W + 34, E, 46, W + 88, E + 14, 69)],
         "จ่ายไฟ 5V ให้ servo, มอเตอร์เหลือง (ผ่าน TB6612) และ STM32 แยกจากไฟของ RPi "
         "ปรับค่าได้ ต้องหมุนตั้งให้ได้ 5.0V (วัดด้วยมัลติมิเตอร์) ก่อนต่อเข้าบอร์ดอื่น", on="E1")
    part("mos1", "บอร์ด MOSFET 1 (โซลินอยด์ประตูเล็ก)", zone, "board", [B(W + 90, E, 50, W + 124, E + 10, 67)],
         "รับ 12V จากจุดแยกไฟ STM32 สั่งผ่านขา PA6 ต่อโซลินอยด์ตัวเดียว", on="E1")
    part("mos2", "บอร์ด MOSFET 2 (โซลินอยด์ประตูใหญ่)", zone, "board", [B(W + 134, E, 50, W + 168, E + 10, 67)],
         "รับ 12V จากจุดแยกไฟ STM32 สั่งผ่านขา PA7", on="E1")
    part("stm", "STM32 Blue Pill", zone, "bluepill", [B(W + 8, E, -14, W + 61, E + 10, 9)],
         "คุมกลไกทั้งหมด: servo, โซลินอยด์, มอเตอร์, limit switch, HX711 คุยกับ RPi ทาง UART "
         "ติดเทปโฟมสองหน้าตรงกรอบที่ยิงไว้ ช่องนี้ด้านหน้าเป็น W6 ที่ติดกาวตาย เข้าถึงได้ทางฝาหลังเสาที่ล็อกกุญแจ", on="E1")
    part("tb", "TB6612 (ขับมอเตอร์เหลือง 2 ตัว)", zone, "board", [B(W + 72, E, -12, W + 93, E + 8, 9)],
         "ไฟมอเตอร์ 5V จากจุดแยกไฟ ขาคุมต่อ STM32", on="E1")
    part("split", "จุดแยกไฟ 5V / 12V / GND", zone, "dark", [B(W + 108, E, -14, W + 178, E + 12, 8)],
         "บิดสายรวมกันแล้วพันเทปพันสายไฟ แยกไฟไป servo 2 ตัว, TB6612, STM32 และ MOSFET 2 ตัว "
         "ใส่ตัวเก็บประจุ 1000µF คร่อม 5V กับ GND ที่นี่ 1 ตัว และที่ขั้วไฟ servo อีก 1 ตัว (ขาสั้นคือ GND) กัน STM32 รีเซ็ตตอน servo หมุน "
         "GND ทุกเส้นรวมกันที่นี่ รวมถึง GND ของสาย UART", on="E1")

    rx, rz = d["RPI"]
    yb = Y[0] + T
    part("rpi", "Raspberry Pi 4", "ช่อง RPi", "rpi",
         [B(rx, yb + 1.5, rz, rx + 56, yb + 3.1, rz + 85),
          B(rx + 2, yb + 3.1, rz + 64, rx + 54, yb + 19.1, rz + 88, "metal"),
          B(rx + 16, yb + 3.1, rz + 22, rx + 38, yb + 10.5, rz + 44, "metal"),
          B(rx + 50, yb + 3.1, rz + 7, rx + 55, yb + 11.5, rz + 58, "dark")]
         ,
         "แปะเทปโฟมบน W2 ตรงกรอบที่ยิงไว้ ตอนเสียบหรือถอดสายให้จับบอร์ดไว้ ช่อง USB หันไปทางหลังเสา มีที่ว่างราว 30 มม. ให้หัวปลั๊กก่อนถึงฝาหลัง (เปิดฝาหลังแล้วเสียบสายกล้องได้) "
         "ช่อง USB-C (ไฟ) หันเข้ากลางเสา ขา GPIO อยู่ฝั่งผนัง W1 ใช้ต่อ UART อากาศเข้าทางช่องระบายใน W1, W7 และฝาหลัง W13", on="W2")
    ipx = TXC - IPAD_W / 2
    part("ipad", "iPad (จอ)", "ช่อง iPad", "ipad",
         [B(ipx, Y[1] + T + IPAD_LEG, -FR + T, ipx + IPAD_W, Y[1] + T + IPAD_LEG + IPAD_H, -FR + T + IPAD_T)],
         "วางตั้งหลังกรอบ W8 ช่องชาร์จอยู่ด้านล่าง สายลอดร่องใน W3 ลงช่อง RPi ลงรูใน W2 แล้วออกทางร่องสายที่ขอบล่างของฝาหลังเสา ด้านหลังมีคาน W9, W10 กันล้ม",
         on="W3, W8")
    # cj's USB webcams: head 71 x 39 x 22, gooseneck 135, cone base 60 high (base width not measured: ~90 assumed)
    CW, CH, CT, NECK, BASE_H, BASE_R = 71.0, 39.0, 22.0, 135.0, 60.0, 45.0
    HT_, hx = d["HT"], d["hx"]
    zb_ = -FR + SCAN_LEN + T                                   # back face of the hood's back plate V4
    cy_ = HT_ + SCAN_BACK[1] / 2                               # lens height (centre of V4)
    part("cam2", "กล้อง cam2 (จุดสแกน: ฉลากพัสดุ และ QR รับของ)", "กล่องสแกน", "cam",
         [B(hx - CW / 2, cy_ - CH / 2, zb_, hx + CW / 2, cy_ + CH / 2, zb_ + CT),
          B(hx - 8, cy_ - 8, zb_ - 4, hx + 8, cy_ + 8, zb_, "dark")],          # lens in the 24 mm hole
         "เว็บแคม USB ที่มีอยู่ ถอดขาคองูออก ติดหัวกล้องหลังแผ่น V4 ให้เลนส์ตรงรู 24 มม. (กาวร้อนหรือเทปโฟม) มองออกทางปากกล่องด้านหน้า "
         f"เลนส์ห่างแผ่นใสราว {SCAN_LEN / 10:.0f} ซม. หมุนเลนส์ตั้งโฟกัสที่ระยะนี้ ไฟ LED ในตัวกล้องส่องฉลาก "
         "ไรเดอร์ยื่นฉลากพัสดุแนบแผ่นใส ลูกค้ายื่นจอมือถือที่มี QR แนบแผ่นใส "
         "สาย USB วิ่งบนหลังคาตู้ เข้าเสาทางรู 16 มม. ใน C2 แล้วลงรูช่องสายไป RPi", on="V4", approx=True)
    part("cam1", "กล้อง cam1 (มองหน้าตู้)", "บนเสา", "cam",
         [CY(TXC, 40, BASE_R, TH, TH + BASE_H, "dark"), CY(TXC, 40, 4, TH + BASE_H, TH + BASE_H + NECK, "dark"),
          B(TXC - CW / 2, TH + BASE_H + NECK, 40 - CT / 2, TXC + CW / 2, TH + BASE_H + NECK + CH, 40 + CT / 2)],
         "เว็บแคม USB ตัวเดียวกับ cam2 (หัว 7.1 x 3.9 x 2.2 ซม. คอ 13.5 ซม. ฐานทรงกรวยสูง 6 ซม.) ตั้งบนหลังคาเสาด้วยขาตั้งของมันเอง "
         "ดัดคอให้มองหน้าตู้ สาย USB วิ่งบนหลังคาไปลงรูช่องสาย",
         on="W5", approx=True)
    part("strip", "ปลั๊กพ่วง + อะแดปเตอร์ 3 ตัว", "นอกตู้", "dark",
         [B(W + 102, 0, 260, W + 182, 35, 360), B(W + 112, 35, 270, W + 142, 75, 305, "jack"), B(W + 148, 35, 270, W + 174, 70, 298, "jack"),
          B(W + 112, 35, 315, W + 142, 65, 345, "jack")],
         "วางหลังเสา: อะแดปเตอร์ 12V 3A (กลไก), อะแดปเตอร์ USB-C 5V 3A (RPi), ที่ชาร์จ iPad "
         "สายทั้ง 3 เส้นเข้าเสาทางร่องที่ขอบล่างของฝาหลังเสา RPi ไม่ใช้ไฟร่วมกับมอเตอร์ จะได้ไม่ดับตอนมอเตอร์กินไฟกระชาก", approx=True)

    hole_y, hole_z = 19.0, 44.0
    wire("run", "มัดสายกลไกประตูทั้งสองบาน", "bundle",
         [(d["doors"]["S"]["xa"], RY, RZ), (W - 12, RY, RZ), (W - T / 2, hole_y + 2, hole_z + 4),
          (TW0 + 14, 14, 30), (W + 42, 14, 14)],
         "สายมอเตอร์ servo โซลินอยด์ และ limit switch ของทั้งสองประตู มัดเป็นเส้นเดียวใต้ C6 "
         "ร้อยผ่านรูในหวีไม้ P1-P5 ก่อนเสียบปลั๊ก (ไม่ใช้เคเบิลไทร์) แล้วลอดรูวงรีใน C2 เข้าช่องคุมไฟ แยกเข้าแต่ละบอร์ดที่นั่น", 3.0)
    wire("cellw", "load cell ไป HX711", "cell", [(x0c, yc0 + 6, d["ZC"]), (XC - 79, 44, ZC - 8), (XC - 99, 44, ZC - 23), (XC - 111, 30, ZC - 23)],
         "สายสัญญาณอ่อน 4 เส้นของ load cell ให้สั้นที่สุด ข้ามสันคาน C8 ลงมาที่ HX711 ไม่พันกับสายมอเตอร์", 1.2)
    wire("hxw", "HX711 ไป STM32", "cell",
         [(XC - 111, 12, ZC - 26), (XC - 111, 18, ZC - 70), (XC - 111, RY - 1.5, RZ + 1.5), (W - 12, RY - 1.5, RZ + 1.5), (W - T / 2, hole_y - 3, hole_z + 6),
          (TW0 + 10, 12, 36), (W + 34, 12, 9)],
         "4 เส้น (VCC GND DT SCK) วิ่งคู่กับมัดสายประตูเข้าช่องคุมไฟ", 1.2)
    wire("uart", "UART: STM32 กับ RPi", "uart",
         [(W + 47, E + 10, 0), (TW0 + 22, 32, 20), (TW0 + 22, yb + 6, 20), (rx + 30, yb + 8, 22), (rx + 52, yb + 12, rz + 30)],
         "3 เส้น: TX, RX, GND ลอดรูใน W2 ขึ้นไปขา GPIO ของ RPi (ขา 8, 10, 6)", 1.3)
    wire("p12in", "ไฟ 12V จากอะแดปเตอร์", "p12", [(W + 127, 40, 288), (W + 16, 12, 140), (W + 16, 12, 104)],
         "ลอดร่องสายใต้ฝาหลังเสา เสียบขั้ว DC jack", 1.6)
    wire("p12", "ไฟ 12V ในช่องคุมไฟ", "p12",
         [(W + 20, 12, 50), (W + 87, 11, 36), (W + 142, 12, 8), (W + 154, 11, 34), (W + 151, 12, 50)],
         "12V ไปตัวแปลงไฟ, จุดแยกไฟ และบอร์ด MOSFET", 1.2)
    wire("p12b", "", "p12", [(W + 142, 12, 8), (W + 108, 11, 34), (W + 107, 12, 50)], "", 1.2, "p12")
    wire("p12c", "", "p12", [(W + 20, 12, 50), (W + 34, 12, 57)], "", 1.2, "p12")
    wire("p5", "ไฟ 5V จากตัวแปลง", "p5",
         [(W + 57, 12, 44), (W + 102, 11, 28), (W + 127, 12, 8), (W + 102, 11, 2), (W + 82, 12, 0), (W + 57, 12, 0)],
         "5V ไปจุดแยกไฟ แล้วไป servo, TB6612, STM32", 1.2)
    wire("prpi", "ไฟ RPi (USB-C)", "pdc", [(W + 127, 40, 288), (W + 40, 14, 140), (W + 40, 14, 100), (W + 40, 30, 90),
         (TW0 + 26, 30, 24), (TW0 + 26, yb + 8, 24), (W + 107, yb + 13, -1), (rx, yb + 13, -1)],
         "อะแดปเตอร์ USB-C 5V 3A ของ RPi เอง ลอดร่องสายใต้ฝาหลังเสา ขึ้นรูใน W2", 1.6)
    wire("pipad", "สายชาร์จ iPad", "pdc",
         [(TXC, Y[1] + T, -21), (TXC, Y[1] - 3, -17), (TXC, yb + 32, -10), (TW0 + 16, yb + 20, 26), (TW0 + 16, 30, 26),
          (W + 60, 30, 90), (W + 60, 14, 100), (W + 60, 14, 140), (W + 160, 40, 284)],
         "ลอดร่องใน W3 ลงช่อง RPi ลงรูใน W2 แล้วออกร่องสายใต้ฝาหลังเสาไปที่ชาร์จ", 1.6)
    wire("usb1", "USB: cam1 ไป RPi", "usb",
         [(TXC, TH + 4, -5), (TXC, TH + 4, 50), (TW1 - 22, TH + 4, 55), (TW1 - 22, yb + 36, 55), (TW1 - 22, yb + 30, 92),
          (rx + 42, yb + 11, 92), (rx + 42, yb + 11, rz + 88)],
         "บนหลังคาเสา ลงรูช่องสายผ่าน W5, W3 แล้วเสียบ USB ของ RPi จากด้านหลัง", 1.6)
    wire("usb2", "USB: cam2 ไป RPi", "usb",
         [(hx + CW / 2 - 4, cy_, zb_ + CT / 2), (hx + CW / 2 + 8, HT_ + 4, zb_ + CT / 2), (W - 20, HT_ + 4, 80), (W - 8, HT_ + 22, 80),
          (W + 10, HT_ + 22, 80), (TW1 - 28, HT_ + 22, 52),
          (TW1 - 28, yb + 26, 52), (TW1 - 28, yb + 26, 92), (rx + 18, yb + 11, 92), (rx + 18, yb + 11, rz + 88)],
         "จากหลังกล่องสแกนวิ่งบนหลังคาตู้ ลอดรูใน C2 เข้าช่อง iPad ด้านหลัง ลงรูช่องสายใน W3 ไป RPi", 1.6)
    return parts, wires


def write_model(P, d):
    plates = []
    for p in P:
        if p.group == "test" or p.code in ("M5", "M6"):
            continue
        ring = lambda r: [[round(a, 2), round(b, 2)] for a, b in list(r.coords)[:-1]]
        plates.append(dict(code=p.code, name=p.name, group=p.group, n=p.n, pq=list(p.pq), lo=round(p.lo[p.n], 3),
                           t=round(p.hi[p.n] - p.lo[p.n], 3), outer=ring(p.world.exterior),
                           holes=[ring(h) for h in p.world.interiors]))
    for fp in d["free"]:
        ring = lambda r: [[round(a, 2), round(b, 2)] for a, b in list(r.coords)[:-1]]
        u, v, w, o = fp["u"], fp["v"], fp["w"], fp["o"]
        plates.append(dict(code=fp["code"], name=fp["name"], group=fp["group"], n=2, pq=[0, 1], lo=0, t=T,
                           outer=ring(fp["poly"].exterior), holes=[ring(h) for h in fp["poly"].interiors],
                           mat=[u[0], v[0], w[0], o[0], u[1], v[1], w[1], o[1], u[2], v[2], w[2], o[2]]))
    parts, wires = parts3d(d)
    doors = {("D1" if k == "S" else "D2"): dict(xa=v["xa"], x1=v["x1"], lock=v["lock"], rib=("D3" if k == "S" else "D4"))
             for k, v in d["doors"].items()}
    data = dict(plates=plates, parts=parts, wires=wires, doors=doors, zd=d["ZD"], t=T, floor=d["FT"], clear=d["RU"] - d["FT"], cab_w=d["W"],
                size=[d["TX1"], d["TH"], d["ZB"]])
    with open(f"{args.out}/model-data.js", "w") as f:
        f.write("// written by cutfiles.py, regenerate instead of editing\nwindow.MODEL = "
                + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";\n")


def write_preview(items, sheets):
    S = 1.0
    gx = 40
    hgt = len(sheets) * (SHEET_H + gx) + 60
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{SHEET_W + 2 * gx:g}" height="{hgt:g}" '
           f'font-family="Noto Sans Thai, sans-serif"><rect width="100%" height="100%" fill="#fff"/>']
    colors = {"cab": "#f3e6cf", "door": "#d9e7f5", "tray": "#e3f1dc", "tower": "#f1e0ef", "mech": "#fde9c9", "test": "#ddd"}
    for si in range(len(sheets)):
        oy = 40 + si * (SHEET_H + gx)
        out.append(f'<text x="{gx}" y="{oy - 10}" font-size="18" fill="#222">แผ่นที่ {si + 1}  (ไม้ 6 มม. 600 x 1200)</text>')
        out.append(f'<rect x="{gx}" y="{oy}" width="{SHEET_W}" height="{SHEET_H}" fill="#c9b48f" stroke="#555"/>')
        for I in items:
            s, g, marks = I["placed"]
            if s != si:
                continue
            hs, os_ = rings(g)
            d = " ".join(path_d([(x + gx, y + oy) for x, y in r]) for r in os_ + hs)
            out.append(f'<path d="{d}" fill="{colors[I["p"].group]}" fill-rule="evenodd" stroke="#333" stroke-width="0.6"/>')
            c = g.buffer(-8).representative_point() if g.area >= 4000 and not g.buffer(-8).is_empty else g.representative_point()
            big = min(g.bounds[2] - g.bounds[0], g.bounds[3] - g.bounds[1]) > 28
            out.append(f'<text x="{c.x + gx:.1f}" y="{c.y + oy + 5:.1f}" font-size="{13 if big else 9}" '
                       f'text-anchor="middle" fill="#111" font-weight="bold">{I["p"].code}</text>')
            if big and g.area > 9000:
                out.append(f'<text x="{c.x + gx:.1f}" y="{c.y + oy + 20:.1f}" font-size="10" text-anchor="middle" '
                           f'fill="#333">{I["p"].name}</text>')
    out.append("</svg>")
    open(f"{args.out}/preview.svg", "w").write("\n".join(out) + "\n")


def write_assembly(P, d):
    """Front view and side section, drawn straight from the plate boxes (rough, for orientation)."""
    S = 1.0
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="1220" height="600" font-family="Noto Sans Thai, sans-serif">',
           '<rect width="100%" height="100%" fill="#fff"/>']
    col = {"cab": "#e8d3ad", "door": "#9cc3e6", "tray": "#9fd18b", "tower": "#e2b5dc", "mech": "#f5b862", "test": "#ccc"}

    def view(ox, oy, ax, title, order, cut=None):
        out.append(f'<text x="{ox - (d["ZB"] * S if ax == 2 else 0)}" y="{oy - d["TH"] * S - 20}" font-size="18">{title}</text>')
        for p in sorted(P, key=order):
            if p.group == "test" or p.code in ("M5", "M6"):
                continue
            if cut and not (p.lo[cut[0]] - EPS <= cut[1] <= p.hi[cut[0]] + EPS):
                continue
            a0, a1 = p.lo[ax], p.hi[ax]
            if ax == 2:
                a0, a1 = -p.hi[2], -p.lo[2]
            x0 = ox + a0 * S
            out.append(f'<rect x="{x0:.1f}" y="{oy - p.hi[1] * S:.1f}" width="{(a1 - a0) * S:.1f}" '
                       f'height="{(p.hi[1] - p.lo[1]) * S:.1f}" fill="{col[p.group]}" fill-opacity="0.85" '
                       f'stroke="#333" stroke-width="0.7"/>')
        out.append(f'<line x1="{ox - 20}" y1="{oy}" x2="{ox + 720 * S}" y2="{oy}" stroke="#999" stroke-dasharray="5 4"/>')

    view(40, 540, 0, "มองจากด้านหน้า (ประตูปิด)", lambda p: -p.hi[2])
    view(760 + d["ZB"] * S, 540, 2, "ตัดขวางกลางช่องใหญ่ มองจากด้านขวา", lambda p: -p.hi[0], cut=(0, 330))
    out.append('<text x="760" y="570" font-size="13">ซ้าย = หลังตู้, ขวา = หน้าตู้ (ฟ้า = ประตู, เขียว = ถาดชั่ง)</text>')
    out.append("</svg>")
    open(f"{args.out}/assembly.svg", "w").write("\n".join(out) + "\n")


def report(items, sheets, log, bad, d):
    print(f"T={T} kerf={args.kerf}  cabinet {d['W']:.1f} W x {d['HT']:.1f} H x {d['ZB'] + FR:.1f} D, "
          f"tower to {d['TX1']:.0f} wide x {d['TH']:.0f} high; total width {d['TX1']:.0f}")
    print(f"box floor at {d['FT']:.1f}, roof underside {d['RU']:.1f} -> clear height {d['RU'] - d['FT']:.1f}")
    tot = sum(I["mass"] for I in items)
    tray = sum(I["mass"] for I in items if I["p"].group == "tray")
    print(f"wood mass {tot / 1000:.2f} kg; on the load cell: tray {tray:.0f} g (+ upper plastic plate)")
    area = sum(I["area"] for I in items)
    print(f"pieces {len(items)}, wood area {area / 100:.0f} cm2 = {area / (SHEET_W * SHEET_H):.2f} sheets; "
          f"packed on {len(sheets)} sheets")
    for si, sh in enumerate(sheets):
        print(f" sheet {si + 1}: " + " ".join(sorted((items[i]['p'].code for i, *_ in sh['used']),
                                                    key=lambda c: (c[0], int(c[1:])))))
    print("joints:", ", ".join(f"{a}-{b} {k}" for a, b, k, _ in log))
    print("part list:")
    for I in sorted(items, key=lambda I: (I["p"].code[0], int(I["p"].code[1:]))):
        x0, y0, x1, y1 = I["poly"].bounds
        print(f"  {I['p'].code:4s} {x1 - x0:6.1f} x {y1 - y0:6.1f}  {I['mass']:5.0f} g  {I['p'].name}")
    print("CHECK:", "OK" if not bad else f"{bad} problems")


main()
