#!/usr/bin/env python3
"""Rule checks that do not need the simulator: fee maths, slip extension, owner checks, pickup by
button, the rider's label photo, the cabinet iPad drop, restart recovery, a door session that hits a serial error. Plain asserts, no pytest.

    venv/bin/python tests/test_rules.py
"""

import asyncio
import os
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

os.environ.update({"STM32_SERIAL_PORT": "", "CAM1_INDEX": "-1", "ADMIN_API_KEY": "k",
                   "TELEGRAM_BOT_TOKEN": "", "COURIER_BOT_TOKEN": ""})
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import clock, config, db, doors, fees, serial_link, slipok, vision  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="openbox-test-"))
config.DB_PATH = tmp / "t.db"
config.MEDIA_DIR = tmp / "media"

from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402

failed = 0


def check(name, ok, detail=""):
    global failed
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f"  ({detail})"))
    failed += not ok


def fake_slip(amount, ref):
    slipok.check_slip = lambda path, expected=None: (200, {"success": True, "data": {"amount": amount, "transRef": ref}})


def stored_reservation(c, tg, hours_ago):
    c.post("/customers/register", data={"tg_user_id": tg, "name": f"c{tg}", "student_code": str(tg)})
    rid = c.post("/reservations", data={"tg_user_id": tg, "box_size": "small", "recipient_name": "x"}).json()["id"]
    t = clock.now() - timedelta(hours=hours_ago)
    with db.LOCK:
        db.db().execute("UPDATE reservations SET status='STORED', stored_at=?, paid_until=?, box_id=2 "
                        "WHERE id=?", (t.isoformat(), (t + timedelta(hours=24)).isoformat(), rid))
        db.db().commit()
    return rid


# ------------------------------------------------------------------ restart recovery (before the app starts)
db.init_db()
with db.LOCK:
    con = db.db()
    con.execute("INSERT INTO customers (tg_user_id, name, student_code, registered_at) VALUES (900, 'r', '900', 'x')")
    con.execute("INSERT INTO reservations (customer_id, box_size, status, box_id, amount_due_thb, created_at) "
                "VALUES (1, 'large', 'OPEN_FOR_PICKUP', 1, 35, 'x')")
    con.execute("INSERT INTO reservations (customer_id, box_size, status, box_id, amount_due_thb, created_at) "
                "VALUES (1, 'small', 'WAITING_DROP', 2, 20, 'x')")
    con.execute("UPDATE boxes SET status='OPEN_FOR_PICKUP' WHERE id=1")
    con.execute("UPDATE boxes SET status='OPEN_FOR_DROP' WHERE id=2")
    con.commit()

with TestClient(main.app) as c:
    st = {r["label"]: r["status"] for r in db.db().execute("SELECT label, status FROM boxes")}
    r1, r2 = (dict(db.db().execute("SELECT * FROM reservations WHERE id=?", (i,)).fetchone()) for i in (1, 2))
    check("restart: pickup left open goes back to STORED", st["box-1"] == "STORED" and r1["status"] == "STORED", st)
    check("restart: drop box left open is FAULT, reservation waits for a new drop",
          st["box-2"] == "FAULT" and r2["status"] == "WAITING_DROP" and r2["box_id"] is None, (st, r2))
    with db.LOCK:
        db.db().execute("UPDATE reservations SET status='DONE' WHERE id IN (1, 2)")
        db.db().execute("UPDATE boxes SET status='FREE'")
        db.db().commit()

    # ---------------------------------------------------------------- fees
    rid = stored_reservation(c, 1001, hours_ago=1)
    f = c.get(f"/reservations/{rid}/fees").json()
    check("fees: inside the free 24 h nothing is owed", f["owed_thb"] == 0, f)
    rid2 = stored_reservation(c, 1002, hours_ago=25)
    f = c.get(f"/reservations/{rid2}/fees").json()
    check("fees: 25 h after arrival 5 baht is owed", f["owed_thb"] == 5 and f["overdue_days"] == 1, f)
    r = c.post(f"/reservations/{rid2}/open", data={"tg_user_id": 1002})
    check("fees: owed fee -> the box does not open (402)", r.status_code == 402, r.status_code)

    fake_slip(4, "R1")
    r = c.post(f"/reservations/{rid2}/extend", data={"tg_user_id": 1002}, files={"file": ("s.jpg", b"x")})
    check("extend: 4 baht is less than one day -> refused", r.status_code == 400, r.status_code)
    fake_slip(20, "R2")
    r = c.post(f"/reservations/{rid2}/extend", data={"tg_user_id": 1001}, files={"file": ("s.jpg", b"x")})
    check("extend: someone else's reservation -> 403", r.status_code == 403, r.status_code)
    r = c.post(f"/reservations/{rid2}/extend", data={"tg_user_id": 1002}, files={"file": ("s.jpg", b"x")})
    check("extend: 20 baht -> 4 days, nothing owed after", r.status_code == 200 and r.json()["days_added"] == 4
          and r.json()["owed_thb"] == 0, r.text)
    r = c.post(f"/reservations/{rid2}/extend", data={"tg_user_id": 1002}, files={"file": ("s.jpg", b"x")})
    check("extend: same slip twice -> refused", r.status_code == 409, r.status_code)
    fake_slip(20, None)
    r = c.post(f"/reservations/{rid2}/extend", data={"tg_user_id": 1002}, files={"file": ("s.jpg", b"x")})
    check("extend: slip without a transaction ref -> refused", r.status_code == 400, r.status_code)
    r = c.post(f"/reservations/{rid2}/open", data={"tg_user_id": 1001})
    check("pickup: someone else's account cannot open it (403)", r.status_code == 403, r.status_code)
    r = c.post(f"/reservations/{rid2}/open", data={"tg_user_id": 1002})
    check("pickup: owner, nothing owed -> box opens", r.status_code == 200 and r.json()["status"] == "OPENING", r.text)
    r = c.post(f"/reservations/{rid2}/open", data={"tg_user_id": 1002})
    check("pickup: pressing again while it is open -> 409", r.status_code == 409, r.status_code)

    # ---------------------------------------------------------------- rider's label photo
    with db.LOCK:
        db.db().execute("INSERT INTO riders (tg_user_id, name, status, registered_at) VALUES (2001, 'rd', 'APPROVED', 'x')")
        db.db().execute("INSERT INTO riders (tg_user_id, name, status, registered_at) VALUES (2002, 'rd2', 'APPROVED', 'x')")
        db.db().commit()
    c.post("/customers/register", data={"tg_user_id": 1003, "name": "c1003", "student_code": "1003"})
    rid3 = c.post("/reservations", data={"tg_user_id": 1003, "box_size": "large", "recipient_name": "Somchai Dee",
                                         "tracking_no": "TH123"}).json()["id"]
    with db.LOCK:
        db.db().execute("UPDATE reservations SET status='WAITING_DROP' WHERE id=?", (rid3,))
        db.db().commit()

    async def fake_label(path, prompt):
        return {"is_parcel_label": True, "recipient_name": "Somchai Dee", "tracking_no": "TH123"}
    vision.extract_json = fake_label
    sid = c.post("/drop-sessions", data={"tg_user_id": 2001}).json()["id"]
    r = c.post(f"/drop-sessions/{sid}/label", data={"tg_user_id": 2002}, files={"file": ("l.jpg", b"jpg")})
    check("label: another rider's session -> 403", r.status_code == 403, r.status_code)
    r = c.post(f"/drop-sessions/{sid}/label", data={"tg_user_id": 2001}, files={"file": ("l.jpg", b"jpg")})
    check("label: photo taken, session READING", r.status_code == 200 and r.json()["status"] == "READING", r.text)
    import time
    for _ in range(50):
        st_ = c.get(f"/drop-sessions/{sid}").json()
        if st_["status"] != "READING":
            break
        time.sleep(0.05)
    check("label: read and matched to the reservation", st_["status"] == "MATCHED" and st_["reservation_id"] == rid3, st_)
    check("label: photo kept for the owner", Path(st_["label_photo_path"]).read_bytes() == b"jpg", st_)
    r = c.post(f"/drop-sessions/{sid}/label", data={"tg_user_id": 2001}, files={"file": ("l.jpg", b"jpg")})
    check("label: second photo for the same session -> 409", r.status_code == 409, r.status_code)
    sid2 = c.post("/drop-sessions", data={"tg_user_id": 2001}).json()["id"]
    with db.LOCK:
        db.db().execute("UPDATE drop_sessions SET expires_at=? WHERE id=?",
                        ((clock.now() - timedelta(seconds=1)).isoformat(), sid2))
        db.db().commit()
    r = c.post(f"/drop-sessions/{sid2}/label", data={"tg_user_id": 2001}, files={"file": ("l.jpg", b"jpg")})
    check("label: too late -> 409 and the session is EXPIRED",
          r.status_code == 409 and c.get(f"/drop-sessions/{sid2}").json()["status"] == "EXPIRED", r.text)

    # ---------------------------------------------------------------- cabinet iPad drop (no rider account)
    from app.routers import kiosk
    check("kiosk name: first name only", kiosk.name_fits("สมหญิง", "นางสาวสมหญิง รักดี"))
    check("kiosk name: one wrong letter", kiosk.name_fits("สมหญิ่ง รักดี", "สมหญิง รักดี"))
    check("kiosk name: too short -> no", not kiosk.name_fits("สม", "สมหญิง รักดี"))
    check("kiosk name: other person -> no", not kiosk.name_fits("วิชัย", "สมหญิง รักดี"))
    with db.LOCK:
        db.db().execute("UPDATE boxes SET status='FREE'")
        db.db().commit()
    rids = []
    for tg, nm, ph in ((1004, "สมหญิง รักดี", "1111"), (1005, "สมหญิง ใจงาม", "2222")):
        c.post("/customers/register", data={"tg_user_id": tg, "name": nm, "student_code": str(tg)})
        rids.append(c.post("/reservations", data={"tg_user_id": tg, "box_size": "small", "recipient_name": nm,
                                                   "phone_last4": ph}).json()["id"])
    with db.LOCK:
        db.db().execute(f"UPDATE reservations SET status='WAITING_DROP' WHERE id IN ({rids[0]}, {rids[1]})")
        db.db().commit()
    r = c.post("/kiosk/drop/find", data={"name": "สมหญิง"}).json()
    check("kiosk: same first name on two orders -> asks for the phone digits", r["result"] == "need_phone", r)
    r = c.post("/kiosk/drop/find", data={"name": "สมหญิง", "phone_last4": "2222"}).json()
    check("kiosk: phone digits pick the right order", r["result"] == "one" and r["reservation_id"] == rids[1], r)
    r = c.post("/kiosk/drop/open", data={"reservation_id": rids[0], "name": "สมหญิง", "phone_last4": "2222"})
    check("kiosk: open someone else's order with the wrong digits -> 409", r.status_code == 409, r.status_code)
    import app.routers.drop as drop_mod
    finished = []
    async def fake_finish(*a):
        finished.append(a)
    drop_mod._finish_drop = fake_finish
    r = c.post("/kiosk/drop/open", data={"reservation_id": rids[1], "name": "สมหญิง ใจงาม"})
    box2 = db.db().execute("SELECT status FROM boxes WHERE label='box-2'").fetchone()["status"]
    check("kiosk: right name -> small box opens for drop", r.status_code == 200 and r.json()["box_label"] == "box-2"
          and box2 == "OPEN_FOR_DROP", (r.text, box2))
    check("kiosk: door session started with no rider chat", finished and finished[0][4] is None, finished)
    r = c.post("/kiosk/drop/open", data={"reservation_id": rids[0], "name": "สมหญิง รักดี"})
    check("kiosk: second small order while the only small box is taken -> 409", r.status_code == 409, r.text)
    kiosk._fails.clear()
    for _ in range(5):
        c.post("/kiosk/drop/find", data={"name": "ไม่มีใครชื่อนี้"})
    r = c.post("/kiosk/drop/find", data={"name": "สมหญิง รักดี"})
    check("kiosk: 5 wrong names -> locked (429), even for a right one", r.status_code == 429, r.status_code)
    kiosk._locked_until = 0

    # ---------------------------------------------------------------- abandon
    info = fees.info(db.db().execute("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone(),
                     clock.now() + timedelta(hours=23 + 48 + 1))
    check("abandon time = paid until + 2 days", info["overdue_days"] == 3 and info["owed_thb"] == 15, info)

    # ---------------------------------------------------------------- admin
    check("admin: wrong key -> 403", c.post("/admin/boxes/box-1/open", headers={"X-Admin-Key": "no"}).status_code == 403)
    check("admin: unknown box -> 404", c.post("/admin/boxes/box-9/open", headers={"X-Admin-Key": "k"}).status_code == 404)


# ------------------------------------------------------------------ door session hitting a serial error
async def broken_open(label):
    raise OSError("cable pulled")

serial_link.open_box = broken_open
res = asyncio.run(doors.run("box-1"))
check("door session with a serial error -> 'not closed' (box gets FAULT), no crash", res.closed is False, res)

print("\nall rule checks passed" if not failed else f"\n{failed} FAILED")
sys.exit(1 if failed else 0)
