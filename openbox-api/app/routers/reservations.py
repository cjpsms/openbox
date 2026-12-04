"""Customer reservation lifecycle: create -> pay (SlipOK) -> stored -> pickup.

Pickup (since 2026-12-04, no scan point; cj: "ใครจะเปิดก็เปิดมันต้องยืนยันด้วย user อยู่แล้ว"): the owner
presses รับของ in the customer bot, confirms they are at the cabinet, and the box opens. Only the
Telegram account that made the reservation can do this. Storage is free for 24 h, then a daily fee
paid in advance (fees.py); an owed fee has to be paid before the box opens."""

import asyncio
import logging
import json
import sqlite3
from datetime import timedelta

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from .. import clock, config, db, doors, fees, serial_link, slipok, telegram_push, uploads

logger = logging.getLogger("openbox.reservations")

router = APIRouter(prefix="/reservations", tags=["reservations"])


def _row_or_404(reservation_id: int) -> sqlite3.Row:
    row = db.db().execute("SELECT * FROM reservations WHERE id = ?", (reservation_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "reservation not found")
    return row


@router.post("")
async def create_reservation(
    tg_user_id: int = Form(...),
    box_size: str = Form(...),
    order_platform: str = Form(None),
    order_id: str = Form(None),
    recipient_name: str = Form(None),
    phone_last4: str = Form(None),
    tracking_no: str = Form(None),
):
    if box_size not in config.BOX_RENT_THB:
        raise HTTPException(400, f"box_size must be one of {list(config.BOX_RENT_THB)}")

    customer = db.db().execute(
        "SELECT * FROM customers WHERE tg_user_id = ?", (tg_user_id,)
    ).fetchone()
    if customer is None:
        raise HTTPException(403, "ยังไม่ได้ลงทะเบียน ส่งรูปบัตรนักเรียนก่อน")

    amount_due = config.BOX_RENT_THB[box_size]
    with db.LOCK:
        cur = db.db().execute(
            "INSERT INTO reservations (customer_id, box_size, status, order_platform, "
            "order_id, recipient_name, phone_last4, tracking_no, amount_due_thb, created_at) "
            "VALUES (?, ?, 'AWAITING_PAYMENT', ?, ?, ?, ?, ?, ?, ?)",
            (
                customer["id"], box_size, order_platform, order_id, recipient_name,
                phone_last4, tracking_no, amount_due, db.now_iso(),
            ),
        )
        db.db().commit()
        reservation_id = cur.lastrowid

    db.log_event("reservation_created", f'{{"id": {reservation_id}, "tg_user_id": {tg_user_id}}}')
    return dict(_row_or_404(reservation_id))


@router.get("/{reservation_id}")
async def get_reservation(reservation_id: int):
    return dict(_row_or_404(reservation_id))


@router.get("")
async def list_reservations(tg_user_id: int | None = None, status: str | None = None):
    query = (
        "SELECT r.* FROM reservations r JOIN customers c ON r.customer_id = c.id WHERE 1=1"
    )
    params: list = []
    if tg_user_id is not None:
        query += " AND c.tg_user_id = ?"
        params.append(tg_user_id)
    if status is not None:
        query += " AND r.status = ?"
        params.append(status)
    query += " ORDER BY r.id DESC"
    rows = db.db().execute(query, params).fetchall()
    return [dict(r) for r in rows]


@router.post("/{reservation_id}/pay")
async def pay_reservation(reservation_id: int, file: UploadFile = File(...), tg_user_id: int = Form(...)):
    reservation = _row_or_404(reservation_id)
    _owner_check(reservation, tg_user_id)
    if reservation["status"] != "AWAITING_PAYMENT":
        raise HTTPException(409, "การจองนี้จ่ายเงินไปแล้วหรือถูกยกเลิกแล้ว")

    slip_path = uploads.save_upload(await file.read(), "slips", ".jpg")
    # SlipOK is a blocking HTTP call: run it in a thread so the api keeps answering meanwhile
    status_code, body = await asyncio.to_thread(slipok.check_slip, slip_path, reservation["amount_due_thb"])

    if status_code != 200 or not slipok.is_success(body):
        raise HTTPException(400, f"สลิปไม่ผ่านการตรวจ ({_slip_reason(body)})")

    amount = slipok.slip_amount(body)
    trans_ref = slipok.slip_trans_ref(body)
    if not trans_ref:
        raise HTTPException(400, "อ่านเลขอ้างอิงในสลิปไม่ได้ ส่งรูปสลิปที่ชัดกว่านี้")
    if amount is None or amount < reservation["amount_due_thb"]:
        raise HTTPException(400, f"ยอดในสลิป {amount or 0:.0f} บาท น้อยกว่าที่ต้องจ่าย {reservation['amount_due_thb']:.0f} บาท")

    try:
        with db.LOCK:
            db.db().execute(
                "INSERT INTO payments (reservation_id, amount_thb, trans_ref, verified_at) "
                "VALUES (?, ?, ?, ?)",
                (reservation_id, amount, trans_ref, db.now_iso()),
            )
            db.db().execute(
                "UPDATE reservations SET status='WAITING_DROP', paid_at=? WHERE id=?",
                (db.now_iso(), reservation_id),
            )
            db.db().commit()
    except sqlite3.IntegrityError:
        raise HTTPException(409, "สลิปนี้เคยใช้ไปแล้ว")

    db.log_event("reservation_paid", f'{{"id": {reservation_id}, "trans_ref": "{trans_ref}"}}')
    return dict(_row_or_404(reservation_id))


def _slip_reason(body) -> str:
    msg = body.get("message") if isinstance(body, dict) else None
    return str(msg) if msg else "SlipOK ไม่ยืนยันสลิปนี้"


def _owner_check(reservation, tg_user_id: int) -> None:
    owner = db.db().execute("SELECT tg_user_id FROM customers WHERE id = ?", (reservation["customer_id"],)).fetchone()
    if owner is None or owner["tg_user_id"] != tg_user_id:
        raise HTTPException(403, "การจองนี้ไม่ใช่ของคุณ")


def _customer_tg(reservation) -> int:
    return db.db().execute("SELECT tg_user_id FROM customers WHERE id = ?", (reservation["customer_id"],)).fetchone()["tg_user_id"]


def _box(reservation):
    return db.db().execute("SELECT * FROM boxes WHERE id = ?", (reservation["box_id"],)).fetchone()


def th_time(iso: str | None) -> str:
    """'3 ธ.ค. 14:05' in Thai time, for bot messages."""
    t = clock.parse(iso)
    if t is None:
        return "-"
    t = t + timedelta(hours=7)
    months = "ม.ค. ก.พ. มี.ค. เม.ย. พ.ค. มิ.ย. ก.ค. ส.ค. ก.ย. ต.ค. พ.ย. ธ.ค.".split()
    return f"{t.day} {months[t.month - 1]} {t:%H:%M}"


@router.get("/{reservation_id}/fees")
async def get_fees(reservation_id: int):
    reservation = _row_or_404(reservation_id)
    return {"status": reservation["status"], **fees.info(reservation)}


@router.post("/{reservation_id}/extend")
async def extend_storage(reservation_id: int, file: UploadFile = File(...), tg_user_id: int = Form(...)):
    """Pay storage days with a slip (owed days first, the rest in advance)."""
    reservation = _row_or_404(reservation_id)
    _owner_check(reservation, tg_user_id)
    if reservation["status"] != "STORED":
        raise HTTPException(409, "พัสดุนี้ไม่ได้อยู่ในตู้แล้ว กด /pickup เพื่อดูสถานะล่าสุด")
    slip_path = uploads.save_upload(await file.read(), "slips", ".jpg")
    status_code, body = await asyncio.to_thread(slipok.check_slip, slip_path, None)
    if status_code != 200 or not slipok.is_success(body):
        raise HTTPException(400, f"สลิปไม่ผ่านการตรวจ ({_slip_reason(body)})")
    amount = slipok.slip_amount(body) or 0.0
    trans_ref = slipok.slip_trans_ref(body)
    if not trans_ref:
        raise HTTPException(400, "อ่านเลขอ้างอิงในสลิปไม่ได้ ส่งรูปสลิปที่ชัดกว่านี้")
    info = fees.info(reservation)
    days = fees.days_bought(amount)
    if days < max(1, info["overdue_days"]):
        need = max(1, info["overdue_days"]) * config.STORAGE_FEE_THB_PER_DAY
        raise HTTPException(400, f"ยอดในสลิป {amount:.0f} บาท ไม่พอ ต้องจ่ายอย่างน้อย {need:.0f} บาท")
    new_until = fees.paid_until(reservation) + timedelta(days=days)
    try:
        with db.LOCK:
            db.db().execute(
                "INSERT INTO payments (reservation_id, amount_thb, trans_ref, verified_at) VALUES (?, ?, ?, ?)",
                (reservation_id, amount, trans_ref, db.now_iso()),
            )
            db.db().execute("UPDATE reservations SET paid_until=?, fee_notice_at=NULL WHERE id=?",
                            (new_until.isoformat(), reservation_id))
            db.db().commit()
    except sqlite3.IntegrityError:
        db.db().rollback()
        raise HTTPException(409, "สลิปนี้เคยใช้ไปแล้ว")
    db.log_event("storage_extended", json.dumps({"id": reservation_id, "days": days, "amount": amount}))
    return {"days_added": days, **fees.info(_row_or_404(reservation_id))}


@router.post("/{reservation_id}/open")
async def open_for_owner(reservation_id: int, tg_user_id: int = Form(...)):
    """The owner is at the cabinet and pressed รับของ (then confirmed): open their box."""
    reservation = _row_or_404(reservation_id)
    _owner_check(reservation, tg_user_id)
    info = fees.info(reservation)
    with db.LOCK:
        # read and claim under one lock, so a double press opens the door only once
        r = db.db().execute("SELECT status FROM reservations WHERE id = ?", (reservation_id,)).fetchone()
        if r["status"] == "OPEN_FOR_PICKUP":
            raise HTTPException(409, "กล่องเปิดอยู่แล้ว หยิบของแล้วปิดประตูได้เลย")
        if r["status"] != "STORED":
            raise HTTPException(409, "พัสดุนี้ไม่ได้อยู่ในตู้แล้ว กด /pickup เพื่อดูสถานะล่าสุด")
        if info["owed_thb"] > 0:
            raise HTTPException(402, f"มีค่าฝากค้าง {info['owed_thb']:.0f} บาท ต้องจ่ายก่อนถึงจะเปิดกล่องได้")
        box = _box(reservation)
        db.db().execute("UPDATE boxes SET status='OPEN_FOR_PICKUP' WHERE id=?", (box["id"],))
        db.db().execute("UPDATE reservations SET status='OPEN_FOR_PICKUP' WHERE id=?", (reservation_id,))
        db.db().commit()
    db.log_event("pickup_opened", json.dumps({"reservation_id": reservation_id, "box": box["label"]}))
    asyncio.create_task(_finish_pickup(reservation_id, box["id"], box["label"], _customer_tg(reservation)))
    return {"status": "OPENING", "box_label": box["label"], "reservation_id": reservation_id}


async def _finish_pickup(reservation_id: int, box_id: int, box_label: str, tg: int) -> None:
    result = await doors.run(box_label)

    if result.closed and result.taken_out:
        with db.LOCK:
            db.db().execute("UPDATE boxes SET status='FREE' WHERE id=?", (box_id,))
            db.db().execute("UPDATE reservations SET status='DONE', picked_up_at=? WHERE id=?",
                            (db.now_iso(), reservation_id))
            db.db().commit()
        db.log_event("pickup_finished", json.dumps({"reservation_id": reservation_id, "grams": result.grams}))
        telegram_push.push_to_customer(tg, "✅ รับของเรียบร้อยแล้ว ขอบคุณที่ใช้บริการ")
        return

    # door shut but the item is still there (or the door never shut): it stays stored
    with db.LOCK:
        db.db().execute("UPDATE boxes SET status=? WHERE id=?", ("STORED" if result.closed else "FAULT", box_id))
        db.db().execute("UPDATE reservations SET status='STORED' WHERE id=?", (reservation_id,))
        db.db().commit()
    db.log_event("pickup_not_taken" if result.closed else "pickup_door_fault",
                 json.dumps({"reservation_id": reservation_id, "grams": result.grams, "auto_closed": result.auto_closed}))
    if result.closed:
        why = "ประตูเปิดค้างนานเกินไป ตู้ปิดและล็อกเอง" if result.auto_closed else "ประตูปิดและล็อกแล้ว"
        telegram_push.push_to_customer(
            tg, f"{why} แต่ของยังอยู่ในกล่อง\nกด /pickup แล้วกดรับของอีกครั้งเมื่อพร้อม")
    else:
        telegram_push.push_to_customer(tg, "⚠️ ประตูปิดไม่ได้ แจ้งแอดมินแล้ว ของยังอยู่ในกล่อง")


# --------------------------------------------------------------- fee notices + releasing unpaid boxes

async def fee_tick() -> None:
    """Run every FEE_CHECK_SECONDS: tell customers when fees start, release boxes left unpaid."""
    now = clock.now()
    rows = db.db().execute("SELECT * FROM reservations WHERE status='STORED'").fetchall()
    for r in rows:
        try:
            await _fee_check_one(r, now)
        except Exception:
            # one bad row must not stop the check for every other box
            logger.exception("fee check failed for reservation %s", r["id"])


async def _fee_check_one(r, now) -> None:
    info = fees.info(r, now)
    if info["abandon_at"] is None:
        return                        # no stored time (old row): no fee clock to run
    tg = _customer_tg(r)
    if now >= clock.parse(info["abandon_at"]):
        box = _box(r)
        with db.LOCK:
            db.db().execute("UPDATE reservations SET status='ABANDONED', abandoned_at=? WHERE id=?",
                            (db.now_iso(), r["id"]))
            db.db().execute("UPDATE boxes SET status='ABANDONED' WHERE id=?", (box["id"],))
            db.db().commit()
        await serial_link.unlock_box(box["label"])
        db.log_event("reservation_abandoned", json.dumps({"id": r["id"], "box": box["label"], "owed": info["owed_thb"]}))
        telegram_push.push_to_customer(
            tg, f"⚠️ ไม่ได้จ่ายค่าฝากเกิน {config.ABANDON_AFTER_UNPAID_DAYS:.0f} วัน "
                f"{box['label']} ถูกปลดล็อกแล้ว ตู้ไม่รับประกันของชิ้นนี้อีกต่อไป")
    elif info["owed_thb"] > 0 and not r["fee_notice_at"]:
        with db.LOCK:
            db.db().execute("UPDATE reservations SET fee_notice_at=? WHERE id=?", (db.now_iso(), r["id"]))
            db.db().commit()
        telegram_push.push_to_customer(
            tg, f"เลยเวลาฝากฟรีแล้ว ค่าฝากวันละ {config.STORAGE_FEE_THB_PER_DAY:.0f} บาท "
                f"(ตอนนี้ค้าง {info['owed_thb']:.0f} บาท) กด /pickup เพื่อจ่าย\n"
                f"ถ้าไม่จ่ายภายใน {th_time(info['abandon_at'])} กล่องจะถูกปลดล็อกและไม่รับประกันของ")


def on_serial_line(line: str) -> None:
    """A released (ABANDONED) box becomes FREE again once the weight shows the item is gone."""
    parts = line.split()
    if len(parts) != 4 or parts[:2] != ["EV", "WEIGHT"]:
        return
    try:
        n, grams = int(parts[2]), float(parts[3])
    except ValueError:
        return
    if grams > -config.WEIGHT_MIN_G:
        return
    box = db.db().execute("SELECT * FROM boxes WHERE label = ?", (f"box-{n}",)).fetchone()
    if box is None or box["status"] != "ABANDONED":
        return
    with db.LOCK:
        db.db().execute("UPDATE boxes SET status='FREE' WHERE id=?", (box["id"],))
        db.db().commit()
    db.log_event("abandoned_box_cleared", json.dumps({"box": box["label"], "grams": grams}))
    asyncio.get_running_loop().create_task(serial_link.lock_box(box["label"]))
