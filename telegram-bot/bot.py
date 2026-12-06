#!/usr/bin/env python3
"""
customer-bot (openbox smart locker — customer side)

Thin Telegram client over openbox-api (~/program/openbox/openbox-api),
which owns the DB, Claude vision calls, and SlipOK verification. Flow:

    0. Unregistered users register: photo of student ID -> Claude vision
       (via the api) extracts name + code -> confirm -> registered.
    1. Registered + no pending reservation: send an order-screenshot photo
       -> api extracts platform/order id/recipient -> confirm -> pick a
       box size -> api creates a reservation (AWAITING_PAYMENT) with the
       rent amount due.
    2. Registered + has a pending AWAITING_PAYMENT reservation: the next
       photo is treated as the payment slip -> api verifies via SlipOK ->
       on success the reservation moves to WAITING_DROP and the customer
       waits for a rider to drop the item (openbox-api pushes a Telegram
       message itself once that happens — see telegram_push.py in the
       api — this bot doesn't need to poll for it).
    3. /pickup once the api shows a STORED reservation: shows the storage
       fee status. "รับของ" asks "are you at the cabinet?"; on yes the box
       opens (only the account that booked it can do this, no QR or scan
       point since 2026-12-04). An owed fee has to be paid first
       ("ต่อเวลาฝาก" -> next photo is that slip). The rider drops the parcel
       on the cabinet iPad by typing the recipient name (since 2026-12-06),
       then the api sends "ของถึงแล้ว" here.

No token is hardcoded. It is read from ../.env (see ../.env.example for
the expected keys) - shared with the other openbox sub-projects.
"""

import asyncio
import logging
from datetime import datetime, timedelta
import os
import sys
import tempfile
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import api_client

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def load_env_file() -> None:
    """Load KEY=VALUE lines from ../.env into os.environ, if it exists."""
    if not ENV_FILE.exists():
        return
    for line in ENV_FILE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


load_env_file()

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

PROCESSING_FRAME_INTERVAL_SECONDS = 0.4
DOTS_CYCLE = ["", ".", "..", "..."]

BOX_LABELS = {
    # inside sizes from hardware/cutfiles.py (2026-12-03): width x height x depth
    "large": "กล่องใหญ่ (ของไม่เกิน 21.5x20.5x31.5 ซม.)",
    "small": "กล่องเล็ก (ของไม่เกิน 18.5x20.5x31.5 ซม.)",
}

# In-memory, transient — same pattern as the old demo's pending_registrations.
# user_id -> {"name": ..., "student_code": ...}
pending_registrations: dict[int, dict] = {}
# user_id -> extracted order dict, awaiting confirm + box-size pick
pending_orders: dict[int, dict] = {}
# user id -> reservation id whose storage-extension slip the next photo is
pending_extend: dict[int, int] = {}

THAI_MONTHS = "ม.ค. ก.พ. มี.ค. เม.ย. พ.ค. มิ.ย. ก.ค. ส.ค. ก.ย. ต.ค. พ.ย. ธ.ค.".split()


def th_time(iso: str | None) -> str:
    """ISO time from the api -> '3 ธ.ค. 14:05' in Thai time."""
    if not iso:
        return "-"
    t = datetime.fromisoformat(iso) + timedelta(hours=7)
    return f"{t.day} {THAI_MONTHS[t.month - 1]} {t:%H:%M}"


async def edit_text_safe(editable, text: str) -> None:
    """Edit a Message or CallbackQuery's text, ignoring "not modified"."""
    edit = editable.edit_text if hasattr(editable, "edit_text") else editable.edit_message_text
    try:
        await edit(text)
    except BadRequest as e:
        if "Message is not modified" not in str(e):
            raise


async def animate_processing(status_message, seconds: float) -> None:
    elapsed = 0.0
    frame = 0
    while elapsed < seconds:
        await asyncio.sleep(PROCESSING_FRAME_INTERVAL_SECONDS)
        elapsed += PROCESSING_FRAME_INTERVAL_SECONDS
        frame = (frame + 1) % len(DOTS_CYCLE)
        await edit_text_safe(status_message, f"⏳ Processing{DOTS_CYCLE[frame]}")


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/start: check this user_id's registration status (via the api) first."""
    if update.message is None or update.effective_user is None:
        return
    existing = await api_client.get_customer(update.effective_user.id)
    if existing is not None:
        await update.message.reply_text(
            f"ยินดีต้อนรับกลับมา, {existing['name']} 👋\nส่งรูปสกรีนช็อตออเดอร์เพื่อเริ่มใช้งานได้เลย"
        )
    else:
        await update.message.reply_text(
            "กรุณาลงทะเบียน / สมัครสมาชิกก่อนใช้งาน\nส่งรูปบัตรนักเรียนของคุณมาเพื่อลงทะเบียน"
        )


def _fee_text(fees: dict) -> str:
    per_day = f"{fees['fee_per_day_thb']:.0f}"
    if fees["owed_thb"] > 0:
        return (f"ค้างค่าฝาก {fees['owed_thb']:.0f} บาท (วันละ {per_day} บาท) ต้องจ่ายก่อนถึงจะเปิดกล่องได้\n"
                f"ถ้าไม่จ่ายภายใน {th_time(fees['abandon_at'])} กล่องจะถูกปลดล็อกและไม่รับประกันของ")
    return f"ฝากได้ถึง {th_time(fees['paid_until'])} หลังจากนั้นวันละ {per_day} บาท"


async def handle_pickup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None or update.effective_user is None:
        return
    user_id = update.effective_user.id
    rows = await api_client.list_reservations(user_id)
    opened = [r for r in rows if r["status"] == "OPEN_FOR_PICKUP"]
    if opened:
        await update.message.reply_text("กล่องเปิดอยู่แล้ว หยิบของแล้วปิดประตูให้สนิท")
        return
    stored = [r for r in rows if r["status"] == "STORED"]
    if not stored:
        if any(r["status"] == "ABANDONED" for r in rows):
            await update.message.reply_text(
                "ไม่ได้จ่ายค่าฝากตามกำหนด กล่องถูกปลดล็อกแล้ว ตู้ไม่รับประกันของชิ้นนั้น ติดต่อแอดมินถ้ามีปัญหา")
        else:
            await update.message.reply_text("ยังไม่พบพัสดุที่พร้อมให้รับตอนนี้")
        return
    for r in stored:
        fees = await api_client.get_fees(r["id"])
        if fees["owed_thb"] > 0:
            buttons = [InlineKeyboardButton(f"จ่ายค่าฝาก {fees['owed_thb']:.0f} บาท", callback_data=f"extend_{r['id']}")]
        else:
            buttons = [InlineKeyboardButton("📥 รับของ", callback_data=f"pickup_{r['id']}"),
                       InlineKeyboardButton("ต่อเวลาฝาก", callback_data=f"extend_{r['id']}")]
        title = r.get("order_platform") or "พัสดุ"
        await update.message.reply_text(
            f"{title} {r.get('order_id') or ''}\n{_fee_text(fees)}",
            reply_markup=InlineKeyboardMarkup([buttons]),
        )


async def handle_pickup_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """รับของ: ask first, so a press from home does not open the box with nobody there."""
    query = update.callback_query
    if query is None or update.effective_user is None:
        return
    await query.answer()
    reservation_id = int(query.data.split("_", 1)[1])
    buttons = [InlineKeyboardButton("อยู่หน้าตู้แล้ว เปิดเลย", callback_data=f"pickopen_{reservation_id}"),
               InlineKeyboardButton("ยังไม่ถึง", callback_data=f"pickwait_{reservation_id}")]
    await query.edit_message_text("อยู่หน้าตู้แล้วใช่ไหม? กล่องจะเปิดทันทีที่กด และปิดเองถ้าเปิดค้างนานเกินไป",
                                  reply_markup=InlineKeyboardMarkup([buttons]))


async def handle_pickup_open(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or update.effective_user is None:
        return
    await query.answer()
    reservation_id = int(query.data.split("_", 1)[1])
    try:
        got = await api_client.open_box(reservation_id, update.effective_user.id)
    except api_client.ApiError as e:
        await edit_text_safe(query, f"⚠️ เปิดกล่องไม่สำเร็จ: {e.detail}")
        return
    await edit_text_safe(query, f"🔓 กำลังเปิด {got['box_label']} หยิบของแล้วปิดประตูให้สนิท")


async def handle_pickup_wait(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    await query.answer()
    await edit_text_safe(query, "ได้เลย มาถึงตู้แล้วกด /pickup แล้วกดรับของอีกครั้ง")


async def handle_extend_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or update.effective_user is None:
        return
    await query.answer()
    reservation_id = int(query.data.split("_", 1)[1])
    try:
        fees = await api_client.get_fees(reservation_id)
    except api_client.ApiError as e:
        await edit_text_safe(query, f"⚠️ {e.detail}")
        return
    pending_extend[update.effective_user.id] = reservation_id
    per_day = fees["fee_per_day_thb"]
    need = max(fees["owed_thb"], per_day)
    await edit_text_safe(
        query,
        f"ค่าฝากวันละ {per_day:.0f} บาท โอนเท่าไหร่ก็ได้ตั้งแต่ {need:.0f} บาทขึ้นไป "
        f"(เช่น {4 * per_day:.0f} บาท = 4 วัน) แล้วส่งรูปสลิปมาที่นี่\n"
        "ถ้าค้างอยู่ ระบบจะหักวันที่ค้างก่อน",
    )


async def handle_extend_slip(update: Update, context: ContextTypes.DEFAULT_TYPE, reservation_id: int) -> None:
    status = await update.message.reply_text("⏳ กำลังตรวจสอบสลิป...")
    tg_file = await update.message.photo[-1].get_file()
    with tempfile.TemporaryDirectory() as tmp_dir:
        image_path = str(Path(tmp_dir) / "slip.jpg")
        await tg_file.download_to_drive(image_path)
        try:
            got = await api_client.extend_storage(reservation_id, image_path, update.effective_user.id)
        except api_client.ApiError as e:
            await edit_text_safe(status, f"⚠️ ตรวจสอบสลิปไม่สำเร็จ: {e.detail}\n"
                                         "กด /pickup แล้วกดต่อเวลาฝากอีกครั้ง ก่อนส่งสลิปใหม่")
            return
    await edit_text_safe(
        status,
        f"จ่ายแล้ว ✅ ได้เพิ่ม {got['days_added']} วัน ฝากได้ถึง {th_time(got['paid_until'])}\n"
        "พร้อมรับเมื่อไหร่ กด /pickup",
    )


# ---------------------------------------------------------- registration

async def handle_id_card_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Registration step: photo in -> Claude vision (via api) -> confirm."""
    if update.message is None or update.effective_user is None:
        return
    user_id = update.effective_user.id
    status = await update.message.reply_text("⏳ กำลังตรวจสอบบัตรนักเรียน...")

    photo = update.message.photo[-1]
    tg_file = await photo.get_file()
    with tempfile.TemporaryDirectory() as tmp_dir:
        image_path = str(Path(tmp_dir) / "student_id.jpg")
        await tg_file.download_to_drive(image_path)
        try:
            result = await api_client.verify_student_id(image_path)
        except api_client.ApiError as e:
            logger.error("student ID extraction failed: %s", e)
            await edit_text_safe(status, "⚠️ ตรวจสอบบัตรไม่สำเร็จ (ระบบขัดข้อง) กรุณาลองส่งรูปใหม่อีกครั้ง")
            return

    if not result.get("is_student_id") or not result.get("name") or not result.get("student_code"):
        reason = result.get("reason") or "ไม่พบข้อมูลบัตรนักเรียนที่ชัดเจนในรูปนี้"
        await edit_text_safe(status, f"⚠️ {reason}\nกรุณาถ่ายรูปบัตรนักเรียนใหม่ให้ชัดเจน แล้วส่งอีกครั้ง")
        return

    pending_registrations[user_id] = {"name": result["name"], "student_code": result["student_code"]}
    keyboard = [[
        InlineKeyboardButton("✅ ยืนยัน", callback_data="regconfirm"),
        InlineKeyboardButton("🔁 ถ่ายใหม่", callback_data="regretry"),
    ]]
    await edit_text_safe(
        status,
        f"ตรวจพบข้อมูล:\nชื่อ: {result['name']}\nรหัสนักเรียน: {result['student_code']}\n\nถูกต้องไหม?",
    )
    await status.edit_reply_markup(reply_markup=InlineKeyboardMarkup(keyboard))


async def handle_reg_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or update.effective_user is None:
        return
    await query.answer()
    user_id = update.effective_user.id
    pending = pending_registrations.pop(user_id, None)
    if pending is None:
        await edit_text_safe(query, "ไม่พบข้อมูลที่รอยืนยัน กรุณาส่งรูปบัตรนักเรียนใหม่อีกครั้ง")
        return
    try:
        await api_client.register_customer(user_id, pending["name"], pending["student_code"])
    except api_client.ApiError as e:
        await edit_text_safe(query, f"⚠️ ลงทะเบียนไม่สำเร็จ: {e.detail}")
        return
    await edit_text_safe(
        query,
        f"ลงทะเบียนสำเร็จ ✅\nชื่อ: {pending['name']}\nรหัสนักเรียน: {pending['student_code']}\n\n"
        "ส่งรูปสกรีนช็อตออเดอร์เพื่อเริ่มใช้งานได้เลย",
    )


async def handle_reg_retry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or update.effective_user is None:
        return
    await query.answer()
    pending_registrations.pop(update.effective_user.id, None)
    await edit_text_safe(query, "กรุณาถ่ายรูปบัตรนักเรียนใหม่อีกครั้ง แล้วส่งเข้ามา")


# --------------------------------------------------------------- order flow

async def handle_order_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None or update.effective_user is None:
        return
    user_id = update.effective_user.id

    status = await update.message.reply_text("⏳ Processing")
    await context.bot.send_chat_action(chat_id=update.message.chat_id, action=ChatAction.TYPING)

    photo = update.message.photo[-1]
    tg_file = await photo.get_file()
    with tempfile.TemporaryDirectory() as tmp_dir:
        image_path = str(Path(tmp_dir) / "order.jpg")
        await tg_file.download_to_drive(image_path)
        animate_task = asyncio.create_task(animate_processing(status, 2.0))
        try:
            result = await api_client.verify_order_screenshot(image_path)
        except api_client.ApiError as e:
            animate_task.cancel()
            await edit_text_safe(status, f"⚠️ อ่านสกรีนช็อตไม่สำเร็จ: {e.detail}")
            return
        await animate_task

    if not result.get("is_order_screenshot"):
        reason = result.get("reason") or "ไม่แน่ใจว่าเป็นสกรีนช็อตออเดอร์"
        await edit_text_safe(status, f"⚠️ {reason}\nกรุณาส่งสกรีนช็อตออเดอร์จากแอปช้อปปิ้งอีกครั้ง")
        return

    pending_orders[user_id] = result
    lines = [
        "ตรวจพบออเดอร์:",
        f"แพลตฟอร์ม: {result.get('platform') or '-'}",
        f"เลขที่ออเดอร์: {result.get('order_id') or '-'}",
        f"ร้าน: {result.get('shop') or '-'}",
        f"ผู้รับ: {result.get('recipient_name') or '-'}",
        "",
        "ถูกต้องไหม?",
    ]
    keyboard = [[
        InlineKeyboardButton("✅ ยืนยัน", callback_data="orderconfirm"),
        InlineKeyboardButton("🔁 ส่งรูปใหม่", callback_data="orderretry"),
    ]]
    await edit_text_safe(status, "\n".join(lines))
    await status.edit_reply_markup(reply_markup=InlineKeyboardMarkup(keyboard))


async def handle_order_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or update.effective_user is None:
        return
    await query.answer()
    if update.effective_user.id not in pending_orders:
        await edit_text_safe(query, "ไม่พบออเดอร์ที่รอยืนยัน กรุณาส่งสกรีนช็อตใหม่อีกครั้ง")
        return
    keyboard = [
        [InlineKeyboardButton(BOX_LABELS["large"], callback_data="boxsize_large")],
        [InlineKeyboardButton(BOX_LABELS["small"], callback_data="boxsize_small")],
    ]
    await edit_text_safe(query, "เลือกขนาดล็อกเกอร์ที่ต้องการ:")
    await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup(keyboard))


async def handle_order_retry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or update.effective_user is None:
        return
    await query.answer()
    pending_orders.pop(update.effective_user.id, None)
    await edit_text_safe(query, "กรุณาส่งสกรีนช็อตออเดอร์ใหม่อีกครั้ง")


async def handle_box_size_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or update.effective_user is None:
        return
    await query.answer()
    user_id = update.effective_user.id
    order = pending_orders.pop(user_id, None)
    if order is None:
        await edit_text_safe(query, "ไม่พบออเดอร์ที่รอยืนยัน กรุณาส่งสกรีนช็อตใหม่อีกครั้ง")
        return

    box_size = query.data.split("_", 1)[1]  # "large" | "small"
    try:
        reservation = await api_client.create_reservation(user_id, box_size, order)
    except api_client.ApiError as e:
        await edit_text_safe(query, f"⚠️ จองไม่สำเร็จ: {e.detail}")
        return

    await edit_text_safe(
        query,
        f"จอง{BOX_LABELS[box_size]}แล้ว ✅\n"
        f"ค่าเช่า: {reservation['amount_due_thb']:.0f} บาท\n\n"
        "กรุณาโอนเงินแล้วส่งรูปสลิปมาที่แชทนี้เพื่อยืนยันการชำระเงิน",
    )


# --------------------------------------------------------------- payment

async def handle_slip_photo(update: Update, context: ContextTypes.DEFAULT_TYPE, reservation: dict) -> None:
    if update.message is None:
        return
    status = await update.message.reply_text("⏳ กำลังตรวจสอบสลิป...")
    photo = update.message.photo[-1]
    tg_file = await photo.get_file()
    with tempfile.TemporaryDirectory() as tmp_dir:
        image_path = str(Path(tmp_dir) / "slip.jpg")
        await tg_file.download_to_drive(image_path)
        try:
            updated = await api_client.pay_reservation(reservation["id"], image_path, update.effective_user.id)
        except api_client.ApiError as e:
            await edit_text_safe(status, f"⚠️ ตรวจสอบสลิปไม่สำเร็จ: {e.detail}\nกรุณาลองส่งสลิปใหม่อีกครั้ง")
            return

    await edit_text_safe(
        status,
        f"ชำระเงินสำเร็จ ✅ (สถานะ: {updated['status']})\n"
        "รอไรเดอร์มาส่งของ จะแจ้งเตือนทันทีที่ของถึง\n\n"
        "ที่ตู้ ไรเดอร์จะพิมพ์ชื่อผู้รับที่อยู่บนกล่องเพื่อเปิดช่อง"
        + (f" ชื่อผู้รับในแอปที่สั่งของต้องเป็น \"{updated['recipient_name']}\""
           if updated.get("recipient_name") else " ชื่อผู้รับในแอปที่สั่งของต้องตรงกับในหลักฐานที่ส่งมา"),
    )


# --------------------------------------------------------------- dispatch

async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Dispatch a photo based on where this user currently is in the flow."""
    if update.message is None or update.effective_user is None:
        return
    user_id = update.effective_user.id

    customer = await api_client.get_customer(user_id)
    if customer is None:
        await handle_id_card_photo(update, context)
        return

    extend_id = pending_extend.pop(user_id, None)
    if extend_id is not None:
        await handle_extend_slip(update, context, extend_id)
        return

    pending_reservation = await api_client.get_pending_reservation(user_id)
    if pending_reservation is not None:
        await handle_slip_photo(update, context, pending_reservation)
        return

    await handle_order_photo(update, context)


async def handle_other_messages(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None or update.effective_user is None:
        return
    customer = await api_client.get_customer(update.effective_user.id)
    if customer is None:
        await update.message.reply_text("กรุณาถ่ายรูปบัตรนักเรียนส่งมาเพื่อลงทะเบียนก่อนใช้งาน")
    else:
        await update.message.reply_text(
            "ส่งรูปสกรีนช็อตออเดอร์เพื่อจองล็อกเกอร์ หรือพิมพ์ /pickup เพื่อรับของ"
        )


def build_application() -> Application:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        sys.exit(
            "ERROR: TELEGRAM_BOT_TOKEN is not set.\n\n"
            f"Copy {ENV_FILE.parent / '.env.example'} to {ENV_FILE} and "
            "fill in TELEGRAM_BOT_TOKEN, or set it in the environment.\n"
        )

    application = Application.builder().token(token).build()

    application.add_handler(CommandHandler("start", handle_start))
    application.add_handler(CommandHandler("pickup", handle_pickup))
    application.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    application.add_handler(CallbackQueryHandler(handle_reg_confirm, pattern="^regconfirm$"))
    application.add_handler(CallbackQueryHandler(handle_reg_retry, pattern="^regretry$"))
    application.add_handler(CallbackQueryHandler(handle_order_confirm, pattern="^orderconfirm$"))
    application.add_handler(CallbackQueryHandler(handle_order_retry, pattern="^orderretry$"))
    application.add_handler(CallbackQueryHandler(handle_box_size_choice, pattern="^boxsize_"))
    application.add_handler(CallbackQueryHandler(handle_pickup_button, pattern="^pickup_"))
    application.add_handler(CallbackQueryHandler(handle_pickup_open, pattern="^pickopen_"))
    application.add_handler(CallbackQueryHandler(handle_pickup_wait, pattern="^pickwait_"))
    application.add_handler(CallbackQueryHandler(handle_extend_button, pattern="^extend_"))
    application.add_handler(
        MessageHandler(filters.ALL & ~filters.PHOTO & ~filters.COMMAND, handle_other_messages)
    )

    return application


def main() -> None:
    application = build_application()
    logger.info("Starting bot (polling)... API base: %s", api_client.API_BASE)
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
