"""Customer registration + order-screenshot verification."""

import logging
import sqlite3

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from .. import config, db, uploads, vision

logger = logging.getLogger("openbox.customers")

router = APIRouter(prefix="/customers", tags=["customers"])


@router.post("/verify-id")
async def verify_student_id(file: UploadFile = File(...)):
    """Run the uploaded student-ID photo through Claude vision. Does NOT
    register anyone — the bot calls /customers/register after the user
    confirms the extracted name/code."""
    image_path = uploads.save_upload(await file.read(), "student_ids", ".jpg")
    try:
        result = await vision.extract_json(image_path, vision.STUDENT_ID_PROMPT)
    except RuntimeError as e:
        logger.warning("vision failed: %s", e)
        raise HTTPException(502, "อ่านรูปไม่สำเร็จ (ระบบ AI ขัดข้อง) ลองส่งใหม่อีกครั้ง")
    result["image_path"] = image_path
    return result


@router.post("/register")
async def register_customer(tg_user_id: int = Form(...), name: str = Form(...), student_code: str = Form(...)):
    conn = db.db()
    try:
        with db.LOCK:
            conn.execute(
                "INSERT INTO customers (tg_user_id, name, student_code, registered_at) "
                "VALUES (?, ?, ?, ?)",
                (tg_user_id, name, student_code, db.now_iso()),
            )
            conn.commit()
    except sqlite3.IntegrityError:
        raise HTTPException(409, "ลงทะเบียนไว้แล้ว")
    db.log_event("customer_registered", f'{{"tg_user_id": {tg_user_id}}}')
    return await get_customer(tg_user_id)


@router.get("/{tg_user_id}")
async def get_customer(tg_user_id: int):
    row = db.db().execute("SELECT * FROM customers WHERE tg_user_id = ?", (tg_user_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "not registered")
    return dict(row)


@router.post("/orders/verify")
async def verify_order_screenshot(file: UploadFile = File(...)):
    """Extract order info from a shopping-app screenshot. Does NOT create
    a reservation — the bot calls POST /reservations after confirmation."""
    image_path = uploads.save_upload(await file.read(), "order_screenshots", ".jpg")
    try:
        result = await vision.extract_json(image_path, vision.ORDER_SCREENSHOT_PROMPT)
    except RuntimeError as e:
        logger.warning("vision failed: %s", e)
        raise HTTPException(502, "อ่านรูปไม่สำเร็จ (ระบบ AI ขัดข้อง) ลองส่งใหม่อีกครั้ง")
    result["image_path"] = image_path
    return result
