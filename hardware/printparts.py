#!/usr/bin/env python3
"""3D printed parts of the openbox cabinet, built in cabinet coordinates from the same numbers as
cutfiles.py (x = left->right, y = up, z = front->back, door mid-plane z = ZD), so verify.py can test
them in place. Both doors hinge on the left, so every part is the same for both doors except the
lock catch and the arms, which only differ in where they sit.

  hub      bottom hinge: collar in the 14 mm C6 hole on the TT shaft (double-D bore, through), door glued
           in a slot, a key fills the door's corner notch; rear face presses the limit switch lever
  cap      top hinge: door top glued in a slot, key in the top notch, 10.2 hole for the pin
  pin      10 mm pin with a 14 mm head: through the bearing in the roof and the ring, down into the cap
  ring     6.5 mm ring on the cap under the roof: the door can rise only 0.5 mm, so it cannot be lifted
           off the lock arm; glued to the pin, so the pin cannot be pulled out from outside
  catch    under the free end of the door: a channel the servo arm swings up into; its rear lip
           stops the door opening while the arm is up
  arm      servo lock arm: pushes onto the SG90 spline (+ the small screw from the servo bag), 6 x 3 bar
  finger   on the solenoid push rod, held between the rod's own nut and acorn nut; pokes up through
           C6 and kicks the door open

Run: .venv/bin/python printparts.py [--t 6.0] [--bore 5.5 3.8]
Writes print/<part>.stl laid out for printing (no supports) + print/hub-fit-test.stl.
"""
import argparse
import math
import os
import struct
import sys

import numpy as np
from manifold3d import CrossSection, Manifold, OpType

SEG = 96
SLOT = 0.3                # extra room round the wood in a slot (glue fills it)
BORE = (5.5, 3.8)         # TT shaft bore: round diameter, across the flats (pick with hub-fit-test.stl)
ARM_Y = 22.9              # servo shaft height
ROD_Y = 25.5              # solenoid rod height


def box(x0, y0, z0, x1, y1, z1):
    return Manifold.cube((x1 - x0, y1 - y0, z1 - z0)).translate((x0, y0, z0))


def ycyl(x, z, r, y0, y1, seg=SEG):
    """Upright cylinder."""
    return Manifold.cylinder(y1 - y0, r, r, seg).rotate((-90, 0, 0)).translate((x, y0, z))


def zcyl(x, y, r, z0, z1, seg=SEG):
    """Cylinder along z (front -> back)."""
    return Manifold.cylinder(z1 - z0, r, r, seg).translate((x, y, z0))


def dshaft(x, z, dia, flats, y0, y1):
    sec = CrossSection.circle(dia / 2, SEG) ^ CrossSection.square((flats, dia + 2), center=True)
    return sec.extrude(y1 - y0).rotate((-90, 0, 0)).translate((x, y0, z))


def make(D, T, bore=BORE):
    """All printed parts in place. Returns {name: (manifold, carried_by)}."""
    out = {}
    s = T + SLOT
    zd, RU, DY0, DY1 = D["ZD"], D["RU"], D["DY0"], D["DY1"]
    for k, d in D["doors"].items():
        xa, x1, lock, kick = d["xa"], d["x1"], d["lock"], d["kick"]
        door_slot = lambda y0, y1: box(xa - 30, y0, zd - s / 2, x1 + 10, y1, zd + s / 2)

        # bottom hub: door bottom corner is notched (xa-11 .. xa+9, up to DY0+10)
        hub = ycyl(xa, zd, 6.5, 33, 41) + box(xa - 8, 40, zd - 7, xa + 32, 58, zd + 7)
        hub -= door_slot(DY0 - SLOT / 2, 70) - box(xa - 30, 0, zd - s, xa + 9 - SLOT / 2, DY0 + 10 - SLOT / 2, zd + s)
        hub -= dshaft(xa, zd, bore[0], bore[1], 30, DY0 + 10 - SLOT / 2)
        out[f"hub{k}"] = (hub, f"door{k}")

        # top cap: door top corner notched (xa-11 .. xa+8, from DY1-10)
        cap = box(xa - 8, DY1 - 14, zd - 7, xa + 32, DY1 + 2, zd + 7)
        cap -= door_slot(0, DY1 + SLOT / 2) - box(xa - 30, DY1 - 10 + SLOT / 2, zd - s, xa + 8 - SLOT / 2, DY1 + 100, zd + s)
        cap -= ycyl(xa, zd, 5.1, DY1 - 8, DY1 + 3)
        out[f"cap{k}"] = (cap, f"door{k}")

        # pin: through the bearing (inner race 10 mm), head sits on the inner race
        pin = ycyl(xa, zd, 5.0, DY1 - 7.5, RU + 8) + ycyl(xa, zd, 7.0, RU + 8, RU + 10)
        out[f"pin{k}"] = (pin, f"pin{k}")

        # ring between the cap and the roof: fills the fitting headroom so the door cannot be lifted off
        # the lock arm; the pin passes through it and is glued to it, so the pin cannot be pulled out from the roof
        ring = ycyl(xa, zd, 7.0, DY1 + 2, RU - 0.5) - ycyl(xa, zd, 5.1, DY1, RU)
        out[f"ring{k}"] = (ring, f"pin{k}")

        # lock catch under the door's free end; channel for the arm (arm z ZD-2..ZD+1 -> channel ZD-2.5..ZD+1.5)
        cat = box(x1 - 30, 40, zd - 7, x1 - 2, 58, zd + 7)
        cat -= door_slot(DY0 - SLOT / 2, 70)
        cat -= box(x1 - 40, 30, zd - 2.5, x1 + 10, 45, zd + 1.5)
        out[f"catch{k}"] = (cat, f"door{k}")

        # servo arm: hub on the spline (spline z -8.8..-4.8 -> socket from the servo side), bar up to y 44
        arm = zcyl(lock, ARM_Y, 4.0, -12, -5.3) + box(lock - 3, ARM_Y, -12, lock + 3, 41, -9) + zcyl(lock, 41, 3, -12, -9)
        arm -= zcyl(lock, ARM_Y, 2.3, -8.8, -5.2)            # spline socket, push fit (PLA bites the spline)
        arm -= zcyl(lock, ARM_Y, 1.1, -13, -5)               # small screw from the servo bag
        out[f"arm{k}"] = (arm, f"servo{k}")

        # solenoid finger on the push rod (rod end at z -3), between the rod's nut and acorn nut
        fin = zcyl(kick, ROD_Y, 5.0, -4, -1) + box(kick - 2.5, ROD_Y, -4, kick + 2.5, 52, -1)
        fin -= zcyl(kick, ROD_Y, 2.25, -5, 0)
        out[f"finger{k}"] = (fin, f"sol{k}")
    return out


def fit_test():
    rings = []
    for i, (d, f) in enumerate(((5.4, 3.6), (5.5, 3.8), (5.6, 4.0))):
        r = ycyl(0, 0, 6.5, 0, 8) - dshaft(0, 0, d, f, -1, 9)
        for n in range(i + 1):                               # nicks on the rim: 1 tight, 2 middle, 3 loose
            c = (n - i / 2) * 2.2
            r -= box(c - 0.6, 6.5, 5.5, c + 0.6, 9, 8)
        rings.append(r.translate((i * 16, 0, 0)))
    return Manifold.batch_boolean(rings, OpType.Add)


# print orientation: rotation that puts the flat face down, no supports
R_UPSIDE_DOWN = lambda m: m.warp(lambda p: (p[0], p[2], -p[1]))    # y down: slot faces on the bed
R_UPRIGHT = lambda m: m.warp(lambda p: (p[0], -p[2], p[1]))        # y up
R_FLAT_Z = lambda m: m                                              # z is already up (lies on its back face)
PRINT = {"hub": (R_UPSIDE_DOWN, "คว่ำ ด้านร่องลงฐาน"), "cap": (R_UPRIGHT, "ด้านร่องลงฐาน"),
         "pin": (R_UPSIDE_DOWN, "หัวลงฐาน ตั้งตรง infill 100%"),
         "ring": (R_UPRIGHT, "นอนราบ"),
         "catch": (R_UPSIDE_DOWN, "คว่ำ ด้านร่องลงฐาน"),
         "arm": (R_FLAT_Z, "นอน หน้าแท่งลงฐาน"),
         "finger": (R_FLAT_Z, "นอนราบ")}


def save_stl(m, path):
    mesh = m.to_mesh()
    v = np.asarray(mesh.vert_properties)[:, :3]
    f = np.asarray(mesh.tri_verts)
    v = v - v.min(0)
    with open(path, "wb") as fh:
        fh.write(b"openbox printed part".ljust(80, b" "))
        fh.write(struct.pack("<I", len(f)))
        for a, b, c in f:
            p, q, r = v[a], v[b], v[c]
            n = np.cross(q - p, r - p)
            n = n / (np.linalg.norm(n) or 1)
            fh.write(struct.pack("<12fH", *n, *p, *q, *r, 0))
    return v.max(0)


def load_dims(T):
    here = os.path.dirname(os.path.abspath(__file__))
    src = open(os.path.join(here, "cutfiles.py")).read()
    src = src[: src.rstrip().rfind("main()")]
    argv, sys.argv = sys.argv, [sys.argv[0], "--t", str(T)]
    ns = {"__name__": "cutfiles"}
    exec(compile(src, "cutfiles.py", "exec"), ns)
    sys.argv = argv
    return ns["build"]()[1]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--t", type=float, default=6.0, help="door wood thickness (measure it)")
    ap.add_argument("--bore", type=float, nargs=2, default=list(BORE), metavar=("DIA", "FLATS"))
    ap.add_argument("--out", default="print")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    parts = make(load_dims(a.t), a.t, a.bore)
    for name, (m, _) in parts.items():
        if not name.endswith("S"):                         # door S and door L parts are the same shape
            continue
        kind = name[:-1]
        rot, how = PRINT[kind]
        assert m.status().name == "NoError", name
        size = save_stl(rot(m), f"{a.out}/{kind}.stl")
        print(f"{kind}.stl  {size[0]:.1f} x {size[1]:.1f} x {size[2]:.1f} mm  {m.volume() / 1000:.1f} cm3  print x2  ({how})")
    size = save_stl(fit_test().warp(lambda p: (p[0], -p[2], p[1])), f"{a.out}/hub-fit-test.stl")
    print(f"hub-fit-test.stl  {size[0]:.1f} x {size[1]:.1f} x {size[2]:.1f} mm  print x1 first")
