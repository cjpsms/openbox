"""
Drop-off on the cabinet iPad (cj, 2026-12-06: riders don't use Telegram, they type the recipient
name printed on the parcel). Like a condo parcel locker: no rider account, the name has to match a
paid reservation that is waiting for its parcel, then that reservation's box opens and the weight
decides as before (drop._finish_drop).

The api listens on 127.0.0.1 only; screen/server.py is the one that calls these, after checking the
iPad's key. Answers never say whether a name exists, only whether it has a parcel being waited for.
"""

import asyncio
import difflib
import json
import re
import time
from collections import deque

from fastapi import APIRouter, Form, HTTPException

from .. import db, matching
from . import drop

router = APIRouter(prefix="/kiosk", tags=["kiosk"])

# wrong names in a row: 5 inside 5 minutes locks the search for 1 minute
FAIL_LIMIT, FAIL_WINDOW, LOCK_SECONDS = 5, 300, 60
_fails: deque = deque()
_locked_until = 0.0

_PREFIX = re.compile(r"^(นางสาว|นาง|นาย|น\.ส\.?|ด\.ช\.?|ด\.ญ\.?|เด็กชาย|เด็กหญิง|mr|mrs|ms|miss)\.?\s*")


def _clean(name: str | None) -> str:
    n = (name or "").strip().lower()
    n = _PREFIX.sub("", n)
    return matching.normalize_name(n)


def name_fits(typed: str | None, on_order: str | None) -> bool:
    """The typed name (often just the first name, maybe with a typo) against the order's recipient."""
    t, s = _clean(typed), _clean(on_order)
    if len(t.replace(" ", "")) < 3 or not s:
        return False
    if t == s:
        return True
    words = s.split()
    if all(any(difflib.SequenceMatcher(None, tw, w).ratio() >= 0.8 for w in words) for tw in t.split()):
        return True
    return difflib.SequenceMatcher(None, t, s).ratio() >= 0.75


def _locked() -> int:
    """Seconds left on the lock, 0 if not locked."""
    return max(0, int(_locked_until - time.monotonic() + 0.999))


def _failed() -> None:
    global _locked_until
    now = time.monotonic()
    _fails.append(now)
    while _fails and now - _fails[0] > FAIL_WINDOW:
        _fails.popleft()
    if len(_fails) >= FAIL_LIMIT:
        _locked_until = now + LOCK_SECONDS
        _fails.clear()


def _candidates(name: str, phone_last4: str) -> list:
    rows = db.db().execute("SELECT * FROM reservations WHERE status='WAITING_DROP' ORDER BY id").fetchall()
    found = [r for r in rows if name_fits(name, r["recipient_name"])]
    if phone_last4:
        found = [r for r in found if not r["phone_last4"] or r["phone_last4"].strip() == phone_last4]
    return found


def _phone(p: str | None) -> str:
    p = re.sub(r"\D", "", p or "")
    if p and len(p) != 4:
        raise HTTPException(400, "เลขท้ายเบอร์ต้องมี 4 ตัว")
    return p


@router.post("/drop/find")
async def find(name: str = Form(...), phone_last4: str = Form("")):
    if (left := _locked()):
        raise HTTPException(429, f"ลองผิดหลายครั้ง รอ {left} วินาทีแล้วลองใหม่")
    phone = _phone(phone_last4)
    found = _candidates(name, phone)
    if not found:
        _failed()
        return {"result": "none"}
    options = [{"reservation_id": r["id"], "size": r["box_size"]} for r in found]
    if len(found) == 1:
        return {"result": "one", **options[0]}
    if not phone and len({r["customer_id"] for r in found}) > 1:
        return {"result": "need_phone"}
    return {"result": "choose", "options": options}


@router.post("/drop/open")
async def open_for_drop(reservation_id: int = Form(...), name: str = Form(...), phone_last4: str = Form("")):
    """Open a box for the reservation picked by find(); the name is checked again here."""
    if (left := _locked()):
        raise HTTPException(429, f"ลองผิดหลายครั้ง รอ {left} วินาทีแล้วลองใหม่")
    phone = _phone(phone_last4)
    reservation = next((r for r in _candidates(name, phone) if r["id"] == reservation_id), None)
    if reservation is None:
        _failed()
        raise HTTPException(409, "ไม่พบการจองที่รอของสำหรับชื่อนี้")
    box = drop.claim_box(reservation)
    customer_tg_id = db.db().execute(
        "SELECT tg_user_id FROM customers WHERE id = ?", (reservation["customer_id"],)
    ).fetchone()["tg_user_id"]
    db.log_event("kiosk_drop", json.dumps({"reservation_id": reservation["id"], "box": box["label"],
                                           "typed_name": name, "phone_last4": phone}, ensure_ascii=False))
    asyncio.create_task(drop._finish_drop(reservation["id"], box["id"], box["label"], customer_tg_id, None, None))
    return {"status": "OPENING", "box_label": box["label"], "size": reservation["box_size"]}
