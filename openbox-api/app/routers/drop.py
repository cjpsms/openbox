"""
Rider drop-off flow: arm the scanner (drop mode), capture the parcel label, match it
against a WAITING_DROP reservation, assign a box, open it, and let the weight decide.

Door rules (cj, 2026-12-02): the door is always locked once shut, even if nothing went in.
The weight change decides: item put in -> STORED; nothing -> the box is free again and the
rider is told to /drop again. A door left open is shut by the motor after DOOR_OPEN_MAX_SECONDS.

cam2 (scanner) is disabled on cj's dev laptop by default (only one
physical webcam — see camera.py) so _run_drop_session below will end in
status ERROR until CAM2_INDEX is set; everything else in this router
(matching, box assignment, serial_link) works standalone and can be
exercised via POST /drop-sessions/{id}/pick + /confirm using a manually
inserted label_photo/candidates for now.
"""

import asyncio
import json
import uuid
from datetime import timedelta

from fastapi import APIRouter, Form, HTTPException

from .. import camera, clock, config, db, doors, matching, scanner, telegram_push, vision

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

    try:
        scanner.begin_drop(config.DROP_SESSION_TTL_SECONDS + 5)
    except scanner.Busy:
        raise HTTPException(409, "จุดสแกนกำลังใช้รับของให้ลูกค้าอยู่ รอสักครู่แล้ว /drop ใหม่")

    now = db.now_iso()
    expires_at = (clock.now() + timedelta(seconds=config.DROP_SESSION_TTL_SECONDS)).isoformat()

    with db.LOCK:
        cur = db.db().execute(
            "INSERT INTO drop_sessions (rider_id, status, created_at, expires_at) "
            "VALUES (?, 'OPEN', ?, ?)",
            (rider["id"], now, expires_at),
        )
        db.db().commit()
        session_id = cur.lastrowid

    db.log_event("drop_session_opened", f'{{"id": {session_id}, "rider_tg_id": {tg_user_id}}}')
    asyncio.create_task(_run_drop_session(session_id))
    return dict(_row_or_404(session_id))


async def _run_drop_session(session_id: int) -> None:
    save_path = config.MEDIA_DIR / "label_photos" / f"{uuid.uuid4().hex}.jpg"
    try:
        photo_path = await camera.capture_label_photo(save_path, timeout_seconds=config.DROP_SESSION_TTL_SECONDS)
    except camera.ScannerTimeout:
        _set_session(session_id, "EXPIRED", note="ไม่พบพัสดุมาแปะสแกนเนอร์ภายในเวลาที่กำหนด")
        return
    except RuntimeError as e:
        _set_session(session_id, "ERROR", note=str(e))
        return
    finally:
        scanner.end_drop()

    with db.LOCK:
        db.db().execute(
            "UPDATE drop_sessions SET label_photo_path=? WHERE id=?", (str(photo_path), session_id)
        )
        db.db().commit()

    try:
        label = await vision.extract_json(str(photo_path), vision.PARCEL_LABEL_PROMPT)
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

    box = db.db().execute(
        "SELECT * FROM boxes WHERE status='FREE' AND size=? LIMIT 1", (reservation["box_size"],)
    ).fetchone()
    if box is None:
        raise HTTPException(409, f"ไม่มีกล่อง{'ใหญ่' if reservation['box_size'] == 'large' else 'เล็ก'}ว่างตอนนี้")

    with db.LOCK:
        db.db().execute("UPDATE boxes SET status='OPEN_FOR_DROP' WHERE id=?", (box["id"],))
        db.db().execute(
            "UPDATE reservations SET box_id=? WHERE id=?", (box["id"], reservation["id"])
        )
        db.db().execute("UPDATE drop_sessions SET status='COMPLETED' WHERE id=?", (session_id,))
        db.db().commit()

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
    asyncio.create_task(_finish_drop(reservation["id"], box["id"], box["label"], customer_tg_id, rider_tg_id))

    return {"status": "OPENING", "box_label": box["label"], "reservation_id": reservation["id"]}


async def _finish_drop(reservation_id: int, box_id: int, box_label: str, customer_tg_id: int, rider_tg_id: int) -> None:
    from . import reservations as res_router

    result = await doors.run(box_label)
    info = {"reservation_id": reservation_id, "box": box_label, "closed": result.closed,
            "auto_closed": result.auto_closed, "grams": result.grams}

    if not result.closed:
        with db.LOCK:
            db.db().execute("UPDATE boxes SET status='FAULT' WHERE id=?", (box_id,))
            db.db().commit()
        db.log_event("drop_door_fault", json.dumps(info))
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
        telegram_push.push_to_rider(rider_tg_id, f"{why} แต่ไม่พบของในกล่อง ถ้ายังต้องฝากอยู่ กด /drop ใหม่")
        return

    now = clock.now()
    paid_until = now + timedelta(hours=config.FREE_STORAGE_HOURS)
    code = "OBX1:" + __import__("secrets").token_urlsafe(12)
    with db.LOCK:
        db.db().execute("UPDATE boxes SET status='STORED' WHERE id=?", (box_id,))
        db.db().execute(
            "UPDATE reservations SET status='STORED', stored_at=?, paid_until=?, pickup_code=?, "
            "pickup_code_used_at=NULL, fee_notice_at=NULL WHERE id=?",
            (now.isoformat(), paid_until.isoformat(), code, reservation_id),
        )
        db.db().commit()
    db.log_event("drop_finished", json.dumps(info))
    telegram_push.push_to_rider(rider_tg_id, f"✅ ฝากของเข้า {box_label} เรียบร้อย ขอบคุณครับ")
    telegram_push.push_to_customer(
        customer_tg_id,
        f"📦 ของถึงแล้ว! อยู่ใน {box_label}\n"
        f"ฝากฟรีถึง {res_router.th_time(paid_until.isoformat())} หลังจากนั้นวันละ "
        f"{config.STORAGE_FEE_THB_PER_DAY:.0f} บาท\nมารับเมื่อไหร่ กด /pickup แล้วเอา QR ไปสแกนที่จุดสแกนหน้าตู้",
    )
