#!/usr/bin/env python3
"""Virtual assembly of the openbox cabinet: builds every piece from the same code as cutfiles.py
(final outlines, joints and holes included) plus the bought parts, then checks

  1. no two pieces of wood overlap, and no bought part sits inside wood (holes and slots must clear it)
  2. wires do not run through wood
  3. moving parts: each door swings open, the solenoid push rod strokes 10 mm, the servo arm turns,
     the tray floats on the load cell with clearance all round
  4. assembly: each unit can slide in along its insertion path without hitting what is already in

Points are sampled on a grid (0.5 mm); a clash means sampled points inside two solids at once.
Printed parts are the real meshes from printparts.py. Part sizes are the measured / listed ones.

Run: .venv/bin/python verify.py
"""
import math
import sys

import numpy as np
import shapely

src = open(__file__.replace("verify.py", "cutfiles.py")).read()
src = src[: src.rstrip().rfind("main()")]
                 # --t / --kerf on the command line go through to cutfiles.py
ns = {"__name__": "cutfiles"}
exec(compile(src, "cutfiles.py", "exec"), ns)

P, D = ns["build"]()
regions, _ = ns["solve"](P)
ns["outlines"](P, regions)
parts, wires = ns["parts3d"](D)
T = ns["T"]
H = 0.5          # sample grid
SH = 0.02        # shrink so touching faces do not count


class Plate:
    def __init__(self, p):
        self.name, self.p = p.code, p
        self.poly = p.world.buffer(-SH, join_style=2)
        shapely.prepare(self.poly)
        self.lo = np.array(p.lo, float)
        self.hi = np.array(p.hi, float)
        self.group = p.group

    def contains(self, X):
        p = self.p
        n = p.n
        a, b = p.pq
        m = (X[:, n] > self.lo[n] + SH) & (X[:, n] < self.hi[n] - SH)
        out = np.zeros(len(X), bool)
        if m.any():
            out[m] = shapely.contains_xy(self.poly, X[m, a], X[m, b])
        return out


class Prim:
    def __init__(self, name, pr, part):
        self.name, self.part, self.kind = name, part, pr.get("k")
        if "b" in pr:
            v = pr["b"]
            self.lo, self.hi = np.array(v[:3], float), np.array(v[3:], float)
            self.cyl = None
        else:
            x, z, r, y0, y1 = pr["cy"]
            self.cyl = (x, z, r)
            self.lo, self.hi = np.array([x - r, y0, z - r]), np.array([x + r, y1, z + r])
        self.group = "part"

    def contains(self, X):
        m = np.all((X > self.lo + SH) & (X < self.hi - SH), axis=1)
        if self.cyl:
            x, z, r = self.cyl
            m &= (X[:, 0] - x) ** 2 + (X[:, 2] - z) ** 2 < (r - SH) ** 2
        return m


plates = {p.code: Plate(p) for p in P}
prims = []
for pt in parts:
    for i, pr in enumerate(pt["prims"]):
        if (pr.get("k") == "printed" or pt["kind"] == "printed") and pt["kind"] != "cell":
            continue                                     # printed parts not designed yet
        prims.append(Prim(f"{pt['id']}.{i}", pr, pt))
by = {s.name: s for s in list(plates.values()) + prims}
problems = []


def grid(lo, hi, h=H):
    ax = [np.arange(lo[k] + h / 2, hi[k], h) for k in range(3)]
    if any(len(a) == 0 for a in ax):
        return np.zeros((0, 3))
    g = np.stack(np.meshgrid(*ax, indexing="ij"), -1).reshape(-1, 3)
    return g


def points(s, h=H):
    g = grid(s.lo, s.hi, h)
    return g[s.contains(g)]


def clash(a, b, h=H):
    lo, hi = np.maximum(a.lo, b.lo), np.minimum(a.hi, b.hi)
    if np.any(hi - lo <= 2 * SH):
        return 0
    g = grid(lo, hi, h)
    return int((a.contains(g) & b.contains(g)).sum())


def hits(pts, solids, skip=()):
    """Which solids contain any of pts. Returns {name: count}."""
    out = {}
    if len(pts) == 0:
        return out
    lo, hi = pts.min(0), pts.max(0)
    for s in solids:
        if s.name in skip or np.any(s.hi < lo) or np.any(s.lo > hi):
            continue
        m = np.all((pts > s.lo) & (pts < s.hi), axis=1)
        if not m.any():
            continue
        c = int(s.contains(pts[m]).sum())
        if c:
            out[s.name] = c
    return out


def report(title, ok, info=""):
    print(f"{'PASS' if ok else 'FAIL'}  {title}{'  -- ' + info if info else ''}")
    if not ok:
        problems.append(title)


ALL = list(plates.values()) + prims


import importlib.util
_spec = importlib.util.spec_from_file_location("printparts", __file__.replace("verify.py", "printparts.py"))
pp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pp)


class Mesh:
    """A printed part (manifold from printparts.py). Inside-test by slicing at each sample height."""

    def __init__(self, name, m):
        self.name, self.group, self.kind = name, "printed", "printed"
        self.m = m.rotate((90, 0, 0))                       # (x, y, z) -> (x, -z, y): slice along cabinet y
        b = m.bounding_box()
        self.lo, self.hi = np.array(b[:3]), np.array(b[3:])
        self.cache = {}

    def section(self, y):
        key = round(float(y), 4)
        if key not in self.cache:
            g = None
            for ring in self.m.slice(key).to_polygons():
                pg = shapely.Polygon(ring)
                g = pg if g is None else g.symmetric_difference(pg)
            g = g.buffer(-SH) if g is not None else None
            if g is not None:
                shapely.prepare(g)
            self.cache[key] = g
        return self.cache[key]

    def contains(self, X):
        out = np.zeros(len(X), bool)
        m = np.all((X > self.lo + SH) & (X < self.hi - SH), axis=1)
        idx = np.nonzero(m)[0]
        for y in np.unique(X[idx, 1]):
            sel = idx[X[idx, 1] == y]
            g = self.section(y)
            if g is not None:
                out[sel] = shapely.contains_xy(g, X[sel, 0], -X[sel, 2])
        return out


PRM = pp.make(D, T)
PR = {n: Mesh(n, m) for n, (m, _) in PRM.items()}
for k in ("S", "L"):                                       # servo arm turned down = unlocked
    s_ = D["doors"][k]["lock"]
    PR[f"armU{k}"] = Mesh(f"armU{k}", PRM[f"arm{k}"][0].translate((-s_, -pp.ARM_Y, 0)).rotate((0, 0, 90))
                          .translate((s_, pp.ARM_Y, 0)))
by.update(PR)
hubs = {k: PR[f"hub{k}"] for k in ("S", "L")}

# ---------------- 1. static overlaps ----------------
bad = []
L = list(plates.values())
for i in range(len(L)):
    for j in range(i + 1, len(L)):
        c = clash(L[i], L[j])
        if c:
            bad.append(f"{L[i].name}/{L[j].name} {c * H ** 3:.1f} mm3")
report("wood: no two pieces overlap (after joints)", not bad, ", ".join(bad[:8]))

GLUED = {("cell.0", "cell.1"), ("cell.0", "cell.2")}      # cell bar between its own plates
bad = []
for s in prims:
    for t in ALL:
        if t is s or (s.name, t.name) in GLUED or (t.name, s.name) in GLUED:
            continue
        if isinstance(t, Prim) and (t.part is s.part or t.name < s.name):
            continue
        c = clash(s, t)
        if c:
            bad.append(f"{s.part['name']} [{s.name}] / {getattr(t, 'part', {}).get('name', t.name) if isinstance(t, Prim) else t.name} {c * H ** 3:.1f} mm3")
report("bought parts: nothing sits inside wood or inside another part", not bad, "; ".join(bad[:10]))

ALLOW = {"hub": ("tt", "cyl"), "pin": ("br", None), "arm": ("sv", "spline"), "finger": ("so", "metal")}
for n, pm in PR.items():
    if n.startswith("armU"):
        continue
    kind, k = n[:-1], n[-1]
    def allowed(t):
        a = ALLOW.get(kind)
        if not a or not isinstance(t, Prim) or t.part["id"] != a[0] + k:
            return kind == "hub" and isinstance(t, Prim) and t.part["id"] == f"ls{k}" and t.kind == "metal"
        if a[1] == "cyl":
            return t.cyl is not None and t.cyl[2] > 2.5
        if a[1] == "spline":
            return t.kind == "metal"
        return t.kind == a[1] or a[1] is None
    near = [t for t in ALL if not allowed(t)] + [q for m_, q in PR.items() if m_ != n and not m_.startswith("armU")]
    bad = [f"{t.name} {c * H ** 3:.1f} mm3" for t in near for c in [clash(pm, t)] if c]
    report(f"printed {n}: fits in place (slots take the wood, nothing inside it)", not bad, ", ".join(bad[:6]))
for k, hb in hubs.items():
    lever = [p for p in prims if p.part["id"] == f"ls{k}" and p.kind == "metal"][0]
    press = hb.hi[2] - lever.lo[2]
    body = [p for p in prims if p.part["id"] == f"ls{k}" and p.kind != "metal"]
    gap = min(b.lo[2] for b in body) - hb.hi[2]
    report(f"hub {k}: rear face presses the switch lever {press:.1f} mm, {gap:.1f} mm short of the switch body",
           0.5 <= press <= 2.5 and gap >= 1.0)

# ---------------- 2. wires ----------------
bad = []
for w in wires:
    pts = []
    for a, b in zip(w["pts"], w["pts"][1:]):
        a, b = np.array(a, float), np.array(b, float)
        n = max(2, int(np.linalg.norm(b - a)))
        pts.append(a + (b - a) * np.linspace(0, 1, n)[:, None])
    pts = np.concatenate(pts)
    h = hits(pts, list(plates.values()))
    if h:
        bad.append(f"{w['name'] or w['id']}: {', '.join(h)}")
report("wires: no wire runs through wood", not bad, "; ".join(bad))

# ---------------- 3. moving parts ----------------
static_wood = [s for s in plates.values() if s.group not in ("door",)]
doorparts = {"D1": ("S", ["D1", "D3"]), "D2": ("L", ["D2", "D4"])}


def rot_y(pts, xa, zd, deg):
    t = math.radians(deg)
    dx, dz = pts[:, 0] - xa, pts[:, 2] - zd
    q = pts.copy()
    q[:, 0] = xa + dx * math.cos(t) + dz * math.sin(t)
    q[:, 2] = zd - dx * math.sin(t) + dz * math.cos(t)
    return q


def rot_z(pts, x0, y0, deg):
    t = math.radians(deg)
    dx, dy = pts[:, 0] - x0, pts[:, 1] - y0
    q = pts.copy()
    q[:, 0] = x0 + dx * math.cos(t) - dy * math.sin(t)
    q[:, 1] = y0 + dx * math.sin(t) + dy * math.cos(t)
    return q


for dcode, (k, codes) in doorparts.items():
    o = "L" if k == "S" else "S"
    xa, zd = D["doors"][k]["xa"], D["ZD"]
    carried = [f"hub{k}", f"cap{k}", f"catch{k}"]
    pts = np.concatenate([points(plates[c], 1.0) for c in codes] + [points(PR[n]) for n in carried])
    base = [s for s in ALL if s.name not in codes and not s.name.startswith(("br", "tt"))
            and not (s.name.startswith("ls") and s.kind == "metal")]
    printed_fixed = [PR[n] for n in (f"hub{o}", f"cap{o}", f"catch{o}", f"armU{k}", f"armU{o}", f"finger{k}", f"finger{o}",
                                     f"ring{k}", f"ring{o}")]
    first = None
    for deg in range(0, 111, 5):
        h = hits(rot_y(pts, xa, zd, deg), base + printed_fixed)
        if h:
            first = (deg, h)
            break
    report(f"door {dcode} (+ hub, cap, catch) swings open to 110 deg with the arm down", first is None,
           f"hits {', '.join(first[1])} at {first[0]} deg" if first else "")
    lock_at = next((d for d in np.arange(0.1, 3.01, 0.1) if hits(rot_y(pts, xa, zd, d), [PR[f"arm{k}"]])), None)
    report(f"door {dcode} locked: with the arm up, the catch hits the arm"
           f"{f' after {lock_at:.1f} deg' if lock_at else ''} (must be under 3 deg)", lock_at is not None)
    h = hits(pts - (0, 0, 1.5), [PR[f"arm{k}"]])
    report(f"door {dcode} locked: pulling it straight out 1.5 mm also hits the arm", bool(h))
    # lifting the locked door: door + printed parts + ring + glued pin go up until something stops them
    # (the bearing is modelled solid, so the pin itself is only tested against the rest)
    lift_pts = np.concatenate([pts, points(PR[f"ring{k}"])])
    pin_pts = points(PR[f"pin{k}"])
    stop_at = [s for s in ALL if s.name not in codes and not s.name.startswith("tt")
               and not (s.name.startswith("ls") and s.kind == "metal")]
    no_br = [s for s in stop_at if not s.name.startswith("br")]
    stopped = lambda dy, P_: bool(hits(P_ + (0, dy, 0), stop_at) or hits(pin_pts + (0, dy, 0), no_br))
    up = next((dy for dy in np.arange(0.1, 10.01, 0.1) if stopped(dy, lift_pts)), None)
    held = up is not None and next((d for d in np.arange(0.1, 3.01, 0.1)
                                    if hits(rot_y(pts + (0, up, 0), xa, zd, d), [PR[f"arm{k}"]])), None) is not None
    report(f"door {dcode} locked: lifting it is stopped after {up if up is None else round(up, 1)} mm (must be under 1) "
           "and the arm still holds it there", up is not None and up <= 1.0 and held)
    pin_up = next((dy for dy in np.arange(0.1, 10.01, 0.1) if stopped(dy, points(PR[f"ring{k}"]))), None)
    report(f"pin {k}: glued to the ring, pulling it up from the roof is stopped after "
           f"{pin_up if pin_up is None else round(pin_up, 1)} mm (must be under 1)", pin_up is not None and pin_up <= 1.0)

for k in ("S", "L"):
    kx = D["doors"][k]["kick"]
    sol = [p for p in prims if p.part["id"] == f"so{k}" and p.kind == "metal" and p.lo[2] < 6]
    pts = np.concatenate([points(s) for s in sol] + [points(PR[f"finger{k}"])])
    worst = {}
    for dz in np.arange(0, 10.01, 1.0):
        worst.update(hits(pts - [0, 0, dz], static_wood))
    report(f"solenoid {k}: rod + finger stroke 10 mm through the C6 slot freely", not worst, ", ".join(worst))
    fin = PR[f"finger{k}"]
    rest = (fin.lo[2]) - (D["ZD"] + T / 2)                       # finger front face to the door's back face
    report(f"solenoid {k}: finger reaches above the door bottom ({fin.hi[1]:.0f} > {D['DY0']:.0f}) and pushes the door "
           f"{10 - rest:.0f} mm (starts {rest:.0f} mm behind it)", fin.hi[1] > D["DY0"] + 3 and 3 <= 10 - rest <= 9)

for k in ("S", "L"):
    s_ = D["doors"][k]["lock"]
    arm = points(PR[f"arm{k}"])
    fixed = static_wood + [plates[c] for c in doorparts["D1" if k == "S" else "D2"][1]] + [PR[f"catch{k}"], PR[f"hub{k}"]]
    worst = {}
    for deg in range(0, 91, 3):
        worst.update({f"{n} at {deg} deg": c for n, c in hits(rot_z(arm, s_, pp.ARM_Y, deg), fixed).items()})
    report(f"servo {k}: printed arm turns 90 deg out of the catch and down, door shut", not worst,
           ", ".join(list(worst)[:4]))

tray = [s for s in plates.values() if s.group == "tray"] + [p for p in prims if p.name == "cell.2"]
tpts = np.concatenate([points(s) for s in tray])
others = [s for s in ALL if s not in tray and s.name not in ("cell.0", "cell.1")]
bad = []
for v, lab in (((0.8, 0, 0), "right"), ((-0.8, 0, 0), "left"), ((0, 0, 0.8), "back"), ((0, 0, -0.8), "front"),
               ((0, -0.4, 0), "down 0.4")):
    h = hits(tpts + v, others)
    if h:
        bad.append(f"{lab}: {', '.join(h)}")
report("tray floats: 0.8 mm clear sideways, 0.4 mm down (stops at 0.5)", not bad, "; ".join(bad))
stops = [Prim(f"stop.{i}", pr, pt) for pt in parts if pt["id"] == "stop" for i, pr in enumerate(pt["prims"])]
h = hits(tpts + (0, -0.8, 0), stops)
report("tray lands on the overload stops before 1 mm", bool(h))

# ---------------- 4. assembly paths ----------------
def slide(title, moving, fixed_skip, vec, dist=40.0, step=1.0, also_fixed=(), offset=(0, 0, 0)):
    pts = np.concatenate([points(by[n]) for n in moving]) + np.array(offset)
    fixed = [s for s in ALL if s.name not in moving and s.name not in fixed_skip] + list(also_fixed)
    worst = {}
    for d in np.arange(step, dist + 0.01, step):
        h = hits(pts - np.array(vec) * d, fixed)
        for n, c in h.items():
            worst.setdefault(n, round(d, 1))
    report(title, not worst, ", ".join(f"{n} {d} mm before home" for n, d in list(worst.items())[:5]))


doors = ["D1", "D2", "D3", "D4"]
for i, k in enumerate(("S", "L")):
    n = i + 1
    tt = [p.name for p in prims if p.part["id"] == f"tt{k}"]
    sv = [p.name for p in prims if p.part["id"] == f"sv{k}"]
    so = [p.name for p in prims if p.part["id"] == f"so{k}"]
    ls = [p.name for p in prims if p.part["id"] == f"ls{k}"]
    mn = f"M{n}"
    later = doors + [f"H{n}", f"G{n}"]
    shaft = [p.name for p in prims if p.part["id"] == f"tt{k}" and p.cyl and p.cyl[2] > 2.5]
    # door + hub are in already; the shaft vs the bore is settled by the fit-test print
    slide(f"TT motor {k}: pushed up from below into C6 and the hub (door in place)", [t for t in tt if t not in shaft],
          [f"H{n}", f"G{n}"] + shaft, (0, 1, 0), also_fixed=[hubs[k]])
    slide(f"TT motor {k}: shaft passes C6", shaft, [f"H{n}", f"G{n}"] + tt, (0, 1, 0))
    slide(f"H{n}+G{n} (glued L) pushed up under the motor, G tabs into C6", [f"H{n}", f"G{n}"], [], (0, 1, 0),
          also_fixed=[hubs[k]])
    slide(f"servo {k}: slides into {mn} from the front (on the table)", sv,
          [s.name for s in ALL if s.name != mn], (0, 0, 1), 30)
    slide(f"N{n}: slides up over the servo (on the table)", [f"N{n}"],
          [s.name for s in ALL if s.name not in [mn] + sv], (0, 1, 0))
    slide(f"{mn}+servo+N{n} pushed up into C6 together", [mn, f"N{n}"] + sv, doors, (0, 1, 0))
    slide(f"solenoid {k} box (S{n}, S{n + 2}, S{n + 4} + solenoid) pushed up into C6",
          [f"S{n}", f"S{n + 2}", f"S{n + 4}"] + so, doors, (0, 1, 0))
    slide(f"limit switch {k}: slid in from the front under the tray (door open)", ls, doors, (0, 0, 1))
for i, k in enumerate(("S", "L")):
    dc = ["D1", "D3"] if k == "S" else ["D2", "D4"]
    n = i + 1
    skip = [p.name for p in prims if p.part["id"] in (f"br{k}", f"tt{k}", f"ls{k}")] + [f"H{n}", f"G{n}"] + [f"F{n}"]  # top strip goes in after
    # roof is on: door goes in from the front lifted 6 mm, then drops so the hub collar sits in C6
    mv = dc + [f"hub{k}", f"cap{k}", f"catch{k}"]
    down = [PR[f"armU{k}"], PR[f"finger{k}"]]
    slide(f"door {dc[0]} + hub, cap, catch: in from the front, lifted 6 mm, roof on", mv, skip, (0, 0, 1), 60,
          offset=(0, 6, 0), also_fixed=down)
    slide(f"door {dc[0]} + hub, cap, catch: drops 6 mm into place, collar into C6", mv, skip, (0, -1, 0), 6, 0.5,
          also_fixed=down)
    slide(f"ring {k}: slid in from the front onto the cap, under the roof (door in place)", [f"ring{k}"], skip, (0, 0, 1), 60,
          also_fixed=[PR[f"cap{k}"], PR[f"hub{k}"], PR[f"catch{k}"]] + [plates[c] for c in dc])
    slide(f"pin {k}: pushed down through the bearing and the ring into the cap", [f"pin{k}"],
          [p.name for p in prims if p.part["id"] == f"br{k}"], (0, -1, 0), 30,
          also_fixed=[PR[f"cap{k}"], PR[f"hub{k}"], PR[f"catch{k}"], PR[f"ring{k}"]] + [plates[c] for c in dc])
    slide(f"servo arm {k}: pushed onto the spline from the front (arm down)", [f"armU{k}"],
          doors + [p.name for p in prims if p.part["id"] == f"sv{k}" and p.kind == "metal"], (0, 0, 1), 8)
    slide(f"finger {k}: slid onto the push rod from the front, inside the C6 slot", [f"finger{k}"],
          doors + [p.name for p in prims if p.part["id"] == f"so{k}" and p.kind == "metal"], (0, 0, 1), 8)
for c in ("P1", "P2", "P3", "P4", "P5"):
    slide(f"comb {c} pushed up into C6", [c], doors, (0, 1, 0))
door_parts = doors + [p.name for p in prims if p.part["id"].startswith("pr")] + \
    [f"{a}{k}" for a in ("hub", "cap", "catch", "ring", "pin", "armU", "finger") for k in ("S", "L")]
for c in ("F1", "F2"):
    slide(f"gap cover {c}: after the doors, door open, pushed up into its roof slot", [c], door_parts, (0, 1, 0), 20)
for c in ("F3", "F4", "F5", "F6"):
    slide(f"gap cover {c}: door open, put down onto C6", [c], door_parts, (0, -1, 0), 20)
tray_names = [s.name for s in plates.values() if s.group == "tray"]
slide("tray lowered onto the cell (before C5 and C3)", tray_names, doors + ["C3", "C5"] + [p.name for p in prims if p.part["id"].startswith("ls")],
      (0, -1, 0), 60, 2.0)
slide("W12 slides onto C2 before W1 goes on", ["W12"], ["W1", "W7", "W8"], (-1, 0, 0), 30)
slide("W7 pushed into its opening from the front", ["W7"], [], (0, 0, 1), 20)
slide("W8 pushed into its opening from the front", ["W8"], [], (0, 0, 1), 20)
slide("W13 back panel put on from behind", ["W13"], [], (0, 0, -1), 30)
# scan hood V1-V5: slanted, own hand-made fingers, so they are not in the box joint solver; check them on their own
hood = {}
for fp in D["free"]:
    poly = fp["poly"].buffer(-0.3)
    a0, b0, a1, b1 = poly.bounds
    A, B_ = np.meshgrid(np.arange(a0, a1, 1.0), np.arange(b0, b1, 1.0))
    A, B_ = A.ravel(), B_.ravel()
    keep = shapely.contains_xy(poly, A, B_)
    o, u, v, w = (np.array(fp[k]) for k in ("o", "u", "v", "w"))
    hood[fp["code"]] = np.concatenate([o + np.outer(A[keep], u) + np.outer(B_[keep], v) + c * w for c in (0.5, T / 2, T - 0.5)])
for c, pts in hood.items():
    h = hits(pts, ALL)
    report(f"scan hood {c} clear of every piece and part", not h, ", ".join(h))
for c in ("V1", "V2", "V4"):
    report(f"scan hood {c}: tabs go through the roof and stop at its underside",
           abs(hood[c][:, 1].min() - (D["RU"] + 0.5)) < 1.0, f"lowest {hood[c][:, 1].min():.1f}")
for c in ("W9", "W10"):
    slide(f"{c} (not glued) pushed out sideways through W1", [c], [], (-1, 0, 0), 200)
ipad = [p.name for p in prims if p.part["id"] == "ipad"]
flex = [p.name for p in ALL if getattr(p, "part", None) and p.part.get("kind") == "wire"]
slide("iPad taken out the back (W9, W10 out, back panel open)", ipad, ["W9", "W10", "W13"] + flex, (0, 0, -1), 140)

print()
print("ALL OK" if not problems else f"{len(problems)} FAILED: " + "; ".join(problems))
