"""
Rider drop-off flow (since 2026-12-04 there is no scan point camera, cj: "เอาออกเลย"):
/drop opens a session, the rider sends a photo of the parcel label from the phone, Claude vision
reads it, it is matched against a WAITING_DROP reservation, the rider confirms, a box opens and
the weight decides. Once the item is in, the label photo goes to the customer (cj: "ส่งที่ไรเดอร์ถ่าย
ให้เจ้าของด้วย").

Session status: OPEN (waiting for the photo) -> READING -> MATCHED / MULTI_MATCH / NO_MATCH / ERROR
-> COMPLETED; OPEN past expires_at -> EXPIRED.

Door rules (cj, 2026-12-02): the door is always locked once shut, even if nothing went in.
The weight change decides: item put in -> STORED; nothing -> the box is free again and the
rider is told to /drop again. A door left open is shut by the motor after DOOR_OPEN_MAX_SECONDS.

The cabinet iPad has its own drop path in kiosk.py (rider types the recipient name, no Telegram);
it shares claim_box and _finish_drop with this one.
"""

import asyncio
import json
from datetime import timedelta

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from .. import clock, config, db, doors, matching, telegram_push, uploads, vision

router = APIRouter(prefix="/drop-sessions", tags=["drop"])


def _row_or_404(session_id: int):
    row = db.db().execute("SELECT * FROM drop_sessions WHERE id = ?", (session_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "drop session not found")
    return row


@router.post("")
async def start_drop_session(tg_user_id: int = Form(...)):
    rider = db.db().execute("SELECT * FROM riders WHERE tg_user_id = ?", (tg_user_id,)).fetchone()
    if rider is None:
        raise HTTPException(403, "ยังไม่ได้สมัครไรเดอร์ พิมพ์ /start เพื่อสมัคร")
    if rider["status"] != "APPROVED":
        raise HTTPException(403, "บัญชีไรเดอร์ยังไม่ได้รับอนุมัติจากแอดมิน")

    now = db.now_iso()
    expires_at = (clock.now() + timedelta(seconds=config.DROP_SESSION_TTL_SECONDS)).isoformat()

    with db.LOCK:
        # a rider has one session waiting for a photo at a time: an older one ends here
        db.db().execute("UPDATE drop_sessions SET status='EXPIRED', note='new /drop' "
                        "WHERE rider_id=? AND status='OPEN'", (rider["id"],))
        cur = db.db().execute(
            "INSERT INTO drop_sessions (rider_id, status, created_at, expires_at) "
            "VALUES (?, 'OPEN', ?, ?)",
            (rider["id"], now, expires_at),
        )
        db.db().commit()
        session_id = cur.lastrowid

    db.log_event("drop_session_opened", f'{{"id": {session_id}, "rider_tg_id": {tg_user_id}}}')
    return {**dict(_row_or_404(session_id)), "ttl_seconds": config.DROP_SESSION_TTL_SECONDS}


@router.post("/{session_id}/label")
async def send_label_photo(session_id: int, file: UploadFile = File(...), tg_user_id: int = Form(...)):
    """The rider's photo of the parcel label. Vision + matching run in the background; poll the session."""
    session = _row_or_404(session_id)
    _rider_check(session, tg_user_id)
    if session["status"] != "OPEN":
        raise HTTPException(409, "รอบฝากของนี้ได้รูปฉลากไปแล้วหรือหมดอายุแล้ว พิมพ์ /drop ใหม่")
    if clock.now() > clock.parse(session["expires_at"]):
        _set_session(session_id, "EXPIRED", note="ไม่ได้ส่งรูปฉลากภายในเวลาที่กำหนด")
        raise HTTPException(409, "หมดเวลาส่งรูปฉลากแล้ว พิมพ์ /drop ใหม่")
    path = uploads.save_upload(await file.read(), "label_photos")
    with db.LOCK:
        db.db().execute("UPDATE drop_sessions SET status='READING', label_photo_path=? WHERE id=?",
                        (path, session_id))
        db.db().commit()
    asyncio.create_task(_read_label(session_id, path))
    return dict(_row_or_404(session_id))


async def _read_label(session_id: int, photo_path: str) -> None:
    try:
        label = await vision.extract_json(photo_path, vision.PARCEL_LABEL_PROMPT)
    except RuntimeError as e:
        _set_session(session_id, "ERROR", note=f"vision extraction failed: {e}")
        return

    candidates = _match_reservations(label)
    if not candidates:
        _set_session(session_id, "NO_MATCH", note=json.dumps(label, ensure_ascii=False))
    elif len(candidates) == 1:
        _set_session(session_id, "MATCHED", reservation_id=candidates[0]["id"])
    else:
        _set_session(
            session_id, "MULTI_MATCH",
            note=json.dumps([c["id"] for c in candidates]),
        )

    db.log_event(
        "drop_session_matched",
        json.dumps({"id": session_id, "candidates": [c["id"] for c in candidates]}),
    )


def _match_reservations(label: dict) -> list:
    rows = db.db().execute("SELECT * FROM reservations WHERE status='WAITING_DROP'").fetchall()
    tracking_no = (label.get("tracking_no") or "").strip()
    recipient_name = label.get("recipient_name")
    phone_last4 = (label.get("phone_last4") or "").strip()

    if tracking_no:
        exact = [r for r in rows if (r["tracking_no"] or "").strip() == tracking_no]
        if exact:
            return exact

    candidates = []
    for r in rows:
        name_ok = matching.names_match(recipient_name, r["recipient_name"], threshold=0.6)
        phone_ok = bool(phone_last4) and phone_last4 == (r["phone_last4"] or "").strip()
        if name_ok and (phone_ok or not r["phone_last4"]):
            candidates.append(r)
    return candidates


def _set_session(session_id: int, status: str, reservation_id: int | None = None, note: str | None = None) -> None:
    with db.LOCK:
        db.db().execute(
            "UPDATE drop_sessions SET status=?, reservation_id=?, note=? WHERE id=?",
            (status, reservation_id, note, session_id),
        )
        db.db().commit()


def claim_box(reservation, extra_sql=None):
    """Take a free box of the reservation's size for a drop (shared by the rider bot and the cabinet iPad).
    Raises 409 when none is free."""
    with db.LOCK:
        box = db.db().execute(
            "SELECT * FROM boxes WHERE status='FREE' AND size=? LIMIT 1", (reservation["box_size"],)
        ).fetchone()
        if box is None:
            raise HTTPException(409, f"ไม่มีกล่อง{'ใหญ่' if reservation['box_size'] == 'large' else 'เล็ก'}ว่างตอนนี้")
        db.db().execute("UPDATE boxes SET status='OPEN_FOR_DROP' WHERE id=?", (box["id"],))
        db.db().execute("UPDATE reservations SET box_id=? WHERE id=?", (box["id"], reservation["id"]))
        if extra_sql:
            db.db().execute(*extra_sql)
        db.db().commit()
    return box


@router.get("/{session_id}")
async def get_drop_session(session_id: int):
    return dict(_row_or_404(session_id))


def _rider_check(session, tg_user_id: int) -> None:
    rider = db.db().execute("SELECT id FROM riders WHERE tg_user_id = ?", (tg_user_id,)).fetchone()
    if rider is None or rider["id"] != session["rider_id"]:
        raise HTTPException(403, "รอบฝากของนี้เป็นของไรเดอร์คนอื่น")


@router.post("/{session_id}/pick")
async def pick_candidate(session_id: int, reservation_id: int = Form(...), tg_user_id: int = Form(...)):
    session = _row_or_404(session_id)
    _rider_check(session, tg_user_id)
    if session["status"] != "MULTI_MATCH":
        raise HTTPException(409, "รอบฝากของนี้เลือกออเดอร์ไปแล้ว")
    candidate_ids = json.loads(session["note"] or "[]")
    if reservation_id not in candidate_ids:
        raise HTTPException(400, "ออเดอร์นี้ไม่อยู่ในตัวเลือก")
    _set_session(session_id, "MATCHED", reservation_id=reservation_id)
    return dict(_row_or_404(session_id))


@router.post("/{session_id}/confirm")
async def confirm_drop(session_id: int, tg_user_id: int = Form(...)):
    session = _row_or_404(session_id)
    _rider_check(session, tg_user_id)
    if session["status"] != "MATCHED":
        raise HTTPException(409, "รอบฝากของนี้ยืนยันไปแล้วหรือหมดอายุแล้ว พิมพ์ /drop ใหม่")

    reservation = db.db().execute(
        "SELECT * FROM reservations WHERE id = ?", (session["reservation_id"],)
    ).fetchone()
    if reservation is None or reservation["status"] != "WAITING_DROP":
        raise HTTPException(409, "ออเดอร์นี้มีของในตู้แล้วหรือถูกยกเลิก")

    box = claim_box(reservation, extra_sql=("UPDATE drop_sessions SET status='COMPLETED' WHERE id=?", (session_id,)))

    db.log_event(
        "drop_confirmed",
        json.dumps({"session_id": session_id, "reservation_id": reservation["id"], "box": box["label"]}),
    )
    rider_tg_id = db.db().execute(
        "SELECT tg_user_id FROM riders WHERE id = ?", (session["rider_id"],)
    ).fetchone()["tg_user_id"]
    customer_tg_id = db.db().execute(
        "SELECT tg_user_id FROM customers WHERE id = ?", (reservation["customer_id"],)
    ).fetchone()["tg_user_id"]
    asyncio.create_task(_finish_drop(reservation["id"], box["id"], box["label"], customer_tg_id, rider_tg_id,
                                     session["label_photo_path"]))

    return {"status": "OPENING", "box_label": box["label"], "reservation_id": reservation["id"]}


async def _finish_drop(reservation_id: int, box_id: int, box_label: str, customer_tg_id: int,
                       rider_tg_id: int | None, label_photo: str | None) -> None:
    """Runs the door session. rider_tg_id is None for a drop made on the cabinet iPad (no rider chat)."""
    from . import reservations as res_router

    result = await doors.run(box_label)
    info = {"reservation_id": reservation_id, "box": box_label, "closed": result.closed,
            "auto_closed": result.auto_closed, "grams": result.grams}

    if not result.closed:
        with db.LOCK:
            db.db().execute("UPDATE boxes SET status='FAULT' WHERE id=?", (box_id,))
            db.db().commit()
        db.log_event("drop_door_fault", json.dumps(info))
        if rider_tg_id:
            telegram_push.push_to_rider(rider_tg_id, f"⚠️ ประตู {box_label} ปิดไม่ได้ แจ้งแอดมินแล้ว")
        return

    if not result.put_in:
        # shut and locked, but the weight says nothing went in: the box is free again
        with db.LOCK:
            db.db().execute("UPDATE boxes SET status='FREE' WHERE id=?", (box_id,))
            db.db().execute("UPDATE reservations SET box_id=NULL WHERE id=?", (reservation_id,))
            db.db().commit()
        db.log_event("drop_nothing_put_in", json.dumps(info))
        why = "ประตูเปิดค้างนานเกินไป ตู้ปิดและล็อกเอง" if result.auto_closed else "ประตูปิดแล้ว"
        if rider_tg_id:
            telegram_push.push_to_rider(rider_tg_id, f"{why} แต่ไม่พบของในกล่อง ถ้ายังต้องฝากอยู่ กด /drop ใหม่")
        return

    now = clock.now()
    paid_until = now + timedelta(hours=config.FREE_STORAGE_HOURS)
    with db.LOCK:
        db.db().execute("UPDATE boxes SET status='STORED' WHERE id=?", (box_id,))
        db.db().execute(
            "UPDATE reservations SET status='STORED', stored_at=?, paid_until=?, fee_notice_at=NULL WHERE id=?",
            (now.isoformat(), paid_until.isoformat(), reservation_id),
        )
        db.db().commit()
    db.log_event("drop_finished", json.dumps(info))
    if rider_tg_id:
        telegram_push.push_to_rider(rider_tg_id, f"✅ ฝากของเข้า {box_label} เรียบร้อย ขอบคุณครับ")
    text = (f"📦 ของถึงแล้ว! อยู่ใน {box_label}\n"
            f"ฝากฟรีถึง {res_router.th_time(paid_until.isoformat())} หลังจากนั้นวันละ "
            f"{config.STORAGE_FEE_THB_PER_DAY:.0f} บาท\nมาถึงตู้แล้วกด /pickup แล้วกดรับของ กล่องจะเปิดให้")
    if label_photo:
        telegram_push.push_photo_to_customer(customer_tg_id, label_photo, "รูปฉลากที่ไรเดอร์ถ่ายตอนฝาก\n" + text)
    else:
        telegram_push.push_to_customer(customer_tg_id, text)
