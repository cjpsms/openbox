#!/usr/bin/env python3
"""openbox whole-system simulator.

Runs the real openbox-api and both real Telegram bots, and fakes everything around them:
  - a Telegram Bot API server (the bots poll it, the api pushes to it); the page plays the customer and the rider
  - the STM32 board on a pseudo-terminal (firmware.py), so the api's real pyserial code is used
  - the scan point camera (drop mode: a parcel label; pickup mode: the QR from the customer chat),
    Claude vision and SlipOK: no AI or SlipOK is called, each photo carries the answer chosen when it was sent
  - the clock: can be moved forward to try the storage fee and unpaid-box rules
  - the people at the cabinet: put / take a parcel, push a door shut, pull a locked door

Run with openbox-api's venv:  ../openbox-api/venv/bin/python sim.py   then open http://127.0.0.1:4034
Everything the run writes (DB, photos, logs) goes to sim/run/ and is wiped on start and on reset.
"""

import argparse
import asyncio
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import cv2
import numpy as np
import requests
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from firmware import Firmware

HERE = Path(__file__).resolve().parent
OPENBOX = HERE.parent

ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, default=4034)
ap.add_argument("--api-port", type=int, default=4035)
ap.add_argument("--run-dir", default=str(HERE / "run"))
ap.add_argument("--drop-ttl", type=int, default=300, help="seconds the scanner waits for a label")
ap.add_argument("--door-max", type=float, default=60,
                help="seconds before the motor shuts an open door (the real cabinet uses 600)")
ap.add_argument("--weight-wait", type=float, default=8)
ap.add_argument("--scan-window", type=float, default=600, help="seconds pickup mode stays on")
args = ap.parse_args()

SIM = f"http://127.0.0.1:{args.port}"
API = f"http://127.0.0.1:{args.api_port}"
RUN = Path(args.run_dir)

app = FastAPI(title="openbox-sim")
fw = Firmware()
sim_log: list[dict] = []


def note(who: str, text: str) -> None:
    sim_log.append({"t": round(time.time(), 2), "who": who, "text": text})
    del sim_log[:-200]


# =====================================================================================
# fake Telegram Bot API
# =====================================================================================
USERS = {1001: "ลูกค้าทดสอบ", 2001: "ไรเดอร์ทดสอบ"}


class Bot:
    def __init__(self, key: str, token: str, name: str, username: str, user_id: int):
        self.key, self.token, self.name, self.username, self.user_id = key, token, name, username, user_id
        self.id = int(token.split(":")[0])
        self.updates: list[dict] = []
        self.next_update = 1
        self.event = asyncio.Event()
        self.last_poll = 0.0
        self.epoch = 0                  # bumped on reset so polls from killed bots stop counting
        self.epoch_polls = {}
        self.messages: list[dict] = []
        self.next_msg = 1
        self.keyboard = None            # reply keyboard rows, or None
        self.files: dict[str, bytes] = {}

    def polling(self) -> bool:
        return self.epoch_polls.get(self.epoch, 0) > 0 or time.time() - self.last_poll < 3

    def as_user(self) -> dict:
        return {"id": self.id, "is_bot": True, "first_name": self.name, "username": self.username}


BOTS = {
    "customer": Bot("customer", "1111111111:SIM-customer-bot", "openbox ลูกค้า", "openbox_sim_customer_bot", 1001),
    "rider": Bot("rider", "2222222222:SIM-courier-bot", "openbox ไรเดอร์", "openbox_sim_courier_bot", 2001),
}
BY_TOKEN = {b.token: b for b in BOTS.values()}
chat_version = 0


def bump() -> None:
    global chat_version
    chat_version += 1


def tg_message(bot: Bot, m: dict) -> dict:
    uid = bot.user_id
    d = {"message_id": m["id"], "date": int(m["date"]),
         "chat": {"id": uid, "type": "private", "first_name": USERS[uid]}}
    d["from"] = bot.as_user() if m["from"] == "bot" else {"id": uid, "is_bot": False, "first_name": USERS[uid],
                                                           "language_code": "th"}
    if m.get("text") is not None:
        d["text"] = m["text"]
        if m["from"] == "user" and m["text"].startswith("/"):
            d["entities"] = [{"type": "bot_command", "offset": 0, "length": len(m["text"].split()[0])}]
    if m.get("file_id"):
        n = len(bot.files[m["file_id"]])
        d["photo"] = [{"file_id": m["file_id"], "file_unique_id": m["file_id"], "width": 320, "height": 240,
                       "file_size": n}]
    if m.get("caption"):
        d["caption"] = m["caption"]
    if m.get("contact"):
        d["contact"] = m["contact"]
    if m.get("inline"):
        d["reply_markup"] = {"inline_keyboard": m["inline"]}
    return d


def add_message(bot: Bot, frm: str, **kw) -> dict:
    m = {"id": bot.next_msg, "from": frm, "date": time.time(), "edited": False, "inline": None, **kw}
    bot.next_msg += 1
    bot.messages.append(m)
    bump()
    return m


def push_update(bot: Bot, upd: dict) -> None:
    upd["update_id"] = bot.next_update
    bot.next_update += 1
    bot.updates.append(upd)
    bot.event.set()


async def read_params(request: Request) -> dict:
    params = dict(request.query_params)
    ctype = request.headers.get("content-type", "")
    if "json" in ctype:
        body = await request.body()
        if body:
            params.update(json.loads(body))
    elif "form" in ctype:
        form = await request.form()
        params.update({k: v for k, v in form.items() if isinstance(v, str)})
    for k in ("reply_markup", "allowed_updates"):
        if isinstance(params.get(k), str) and params[k][:1] in "{[":
            params[k] = json.loads(params[k])
    for k in ("chat_id", "message_id", "offset", "limit"):
        if k in params and params[k] is not None and params[k] != "":
            params[k] = int(params[k])
    if "timeout" in params:
        params["timeout"] = float(params["timeout"])
    return params


def tg_ok(result):
    return JSONResponse({"ok": True, "result": result})


def tg_err(code: int, desc: str):
    return JSONResponse({"ok": False, "error_code": code, "description": desc}, status_code=code)


def find_msg(bot: Bot, message_id: int) -> dict:
    for m in bot.messages:
        if m["id"] == message_id:
            return m
    raise HTTPException(400, "message not found")


def apply_markup(bot: Bot, markup) -> list | None:
    """Returns the inline keyboard to store on the message; reply keyboards go on the chat."""
    if not markup:
        return None
    if "inline_keyboard" in markup:
        return [[{"text": b["text"], "callback_data": b.get("callback_data")} for b in row]
                for row in markup["inline_keyboard"]]
    if "keyboard" in markup:
        bot.keyboard = [[b if isinstance(b, dict) else {"text": b} for b in row] for row in markup["keyboard"]]
    elif markup.get("remove_keyboard"):
        bot.keyboard = None
    return None


@app.api_route("/bot{token}/{method}", methods=["GET", "POST"])
async def bot_api(token: str, method: str, request: Request):
    bot = BY_TOKEN.get(token)
    if bot is None:
        return tg_err(401, "Unauthorized")
    p = await read_params(request)
    if method == "getMe":
        return tg_ok({**bot.as_user(), "can_join_groups": False, "can_read_all_group_messages": False,
                      "supports_inline_queries": False})
    if method in ("deleteWebhook", "setWebhook", "close", "logOut", "setMyCommands", "answerCallbackQuery",
                  "sendChatAction"):
        return tg_ok(True)
    if method == "getWebhookInfo":
        return tg_ok({"url": "", "has_custom_certificate": False, "pending_update_count": len(bot.updates)})
    if method == "getUpdates":
        bot.last_poll = time.time()
        offset = p.get("offset") or 0
        if offset:
            bot.updates = [u for u in bot.updates if u["update_id"] >= offset]
        if not bot.updates:
            bot.event.clear()
            ep = bot.epoch
            bot.epoch_polls[ep] = bot.epoch_polls.get(ep, 0) + 1
            try:
                await asyncio.wait_for(bot.event.wait(), timeout=min(p.get("timeout") or 0, 20))
            except asyncio.TimeoutError:
                pass
            finally:
                bot.epoch_polls[ep] -= 1
        bot.last_poll = time.time()
        return tg_ok(bot.updates[: p.get("limit") or 100])
    if method == "sendMessage":
        if p.get("chat_id") != bot.user_id:
            return tg_err(400, "Bad Request: chat not found")
        inline = apply_markup(bot, p.get("reply_markup"))
        m = add_message(bot, "bot", text=p.get("text", ""), inline=inline)
        return tg_ok(tg_message(bot, m))
    if method == "sendPhoto":
        form = await request.form() if "form" in request.headers.get("content-type", "") else {}
        photo = form.get("photo") if form else p.get("photo")
        if hasattr(photo, "read"):
            data = await photo.read()
        elif isinstance(photo, str) and photo in bot.files:
            data = bot.files[photo]
        else:
            return tg_err(400, "Bad Request: the simulator only takes uploaded photos")
        fid = f"b{bot.key[0]}{bot.next_msg}x{int(time.time() * 1000) % 100000}"
        bot.files[fid] = data
        inline = apply_markup(bot, p.get("reply_markup"))
        m = add_message(bot, "bot", text=None, file_id=fid, caption=p.get("caption"), inline=inline)
        if bot.key == "customer" and data[:4] == b"\x89PNG":
            last_qr["png"] = data
            last_qr["all"].append(data)
        return tg_ok(tg_message(bot, m))
    if method == "editMessageText":
        m = find_msg(bot, p["message_id"])
        inline = apply_markup(bot, p.get("reply_markup"))
        if m.get("text") == p.get("text") and m.get("inline") == inline:
            return tg_err(400, "Bad Request: message is not modified: specified new message content and reply "
                               "markup are exactly the same as a current content and reply markup of the message")
        m.update(text=p.get("text"), inline=inline, edited=True)
        bump()
        return tg_ok(tg_message(bot, m))
    if method == "editMessageReplyMarkup":
        m = find_msg(bot, p["message_id"])
        inline = apply_markup(bot, p.get("reply_markup"))
        if m.get("inline") == inline:
            return tg_err(400, "Bad Request: message is not modified: specified new message content and reply "
                               "markup are exactly the same as a current content and reply markup of the message")
        m.update(inline=inline, edited=True)
        bump()
        return tg_ok(tg_message(bot, m))
    if method == "getFile":
        fid = p.get("file_id")
        if fid not in bot.files:
            return tg_err(400, "Bad Request: invalid file_id")
        return tg_ok({"file_id": fid, "file_unique_id": fid, "file_size": len(bot.files[fid]),
                      "file_path": f"photos/{fid}.jpg"})
    note("telegram", f"{bot.key} bot called {method} (the fake Telegram does not implement it)")
    return tg_ok(True)


@app.get("/file/bot{token}/photos/{name}")
async def bot_file(token: str, name: str):
    bot = BY_TOKEN.get(token)
    fid = name.rsplit(".", 1)[0]
    if bot is None or fid not in bot.files:
        raise HTTPException(404)
    data = bot.files[fid]
    return Response(data, media_type="image/png" if data[:4] == b"\x89PNG" else "image/jpeg")


@app.get("/sim/photo/{chat}/{fid}")
async def page_photo(chat: str, fid: str):
    bot = BOTS.get(chat)
    if bot is None or fid not in bot.files:
        raise HTTPException(404)
    data = bot.files[fid]
    kind = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
    return Response(data, media_type=kind, headers={"Cache-Control": "max-age=3600"})


# =====================================================================================
# photos: a small real JPEG with "what it shows" hidden in a comment segment
# =====================================================================================
PHOTO_TH = {"student_id": "บัตรนักเรียน", "order": "คำสั่งซื้อ", "slip": "สลิป", "rider_card": "บัตรพนักงาน",
            "label": "ฉลากพัสดุ", "other": "อื่นๆ", "card": "บัตรพนักงาน"}
PHOTO_TITLE = {"student_id": "STUDENT ID", "order": "ORDER", "slip": "BANK SLIP", "rider_card": "RIDER CARD",
               "label": "PARCEL LABEL", "other": "RANDOM PHOTO"}


def make_jpeg(desc: dict) -> bytes:
    img = np.full((240, 320, 3), 238, np.uint8)
    cv2.rectangle(img, (12, 12), (308, 228), (51, 18, 13), 2)
    cv2.putText(img, PHOTO_TITLE.get(desc.get("sim"), "PHOTO"), (24, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.9,
                (51, 18, 13), 2)
    cv2.putText(img, "openbox simulator", (24, 200), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (120, 100, 90), 1)
    ok, enc = cv2.imencode(".jpg", img)
    b = enc.tobytes()
    payload = json.dumps(desc, ensure_ascii=False).encode()
    return b[:2] + b"\xff\xfe" + (len(payload) + 2).to_bytes(2, "big") + payload + b[2:]


# =====================================================================================
# the people: customer and rider chats
# =====================================================================================
def get_bot(chat: str) -> Bot:
    if chat not in BOTS:
        raise HTTPException(404, "chat is customer or rider")
    return BOTS[chat]


@app.post("/sim/chat/{chat}/text")
async def chat_text(chat: str, request: Request):
    bot = get_bot(chat)
    text = ((await request.json()).get("text") or "").strip()
    if not text:
        raise HTTPException(400, "empty text")
    m = add_message(bot, "user", text=text)
    push_update(bot, {"message": tg_message(bot, m)})
    return {"ok": True, "message_id": m["id"]}


@app.post("/sim/chat/{chat}/photo")
async def chat_photo(chat: str, request: Request):
    bot = get_bot(chat)
    desc = await request.json()
    if desc.get("sim") not in PHOTO_TITLE:
        raise HTTPException(400, "unknown photo kind")
    fid = f"p{bot.key[0]}{bot.next_msg}x{int(time.time() * 1000) % 100000}"
    bot.files[fid] = make_jpeg(desc)
    m = add_message(bot, "user", file_id=fid, photo=desc)
    push_update(bot, {"message": tg_message(bot, m)})
    note(chat, f"ส่งรูป{PHOTO_TH[desc['sim']]} ({'ผ่าน' if desc.get('ok') else 'ไม่ผ่าน'})")
    return {"ok": True, "message_id": m["id"]}


@app.post("/sim/chat/{chat}/contact")
async def chat_contact(chat: str):
    bot = get_bot(chat)
    contact = {"phone_number": "+66800000000", "first_name": USERS[bot.user_id], "user_id": bot.user_id}
    m = add_message(bot, "user", contact=contact, text=None)
    bot.keyboard = None
    push_update(bot, {"message": tg_message(bot, m)})
    return {"ok": True, "message_id": m["id"]}


@app.post("/sim/chat/{chat}/press")
async def chat_press(chat: str, request: Request):
    bot = get_bot(chat)
    body = await request.json()
    m = find_msg(bot, int(body["message_id"]))
    data = body["data"]
    if not m.get("inline") or not any(b.get("callback_data") == data for row in m["inline"] for b in row):
        raise HTTPException(409, "that button is no longer on the message")
    push_update(bot, {"callback_query": {"id": f"cq{time.time_ns()}", "chat_instance": f"ci{bot.user_id}",
                                         "from": tg_message(bot, {"id": 0, "from": "user", "date": 0})["from"],
                                         "message": tg_message(bot, m), "data": data}})
    return {"ok": True}


# =====================================================================================
# the cabinet: scan point, doors, parcels, clock
# =====================================================================================
scanner = {"armed": False, "mode": None, "until": 0.0, "fut": None, "last": None}
last_qr = {"png": None, "all": []}  # QR photos the customer bot sent (newest in png)
clock_state = {"offset": 0.0}
SCAN_MODE_TH = {"drop": "รับฉลากพัสดุ", "pickup": "รับ QR"}


@app.post("/sim/scanner/arm")
async def scanner_arm(request: Request):
    """Called by openbox-api's scan point camera. Waits for a label (drop mode) or a QR held up
    (pickup mode), or the timeout."""
    body = await request.json()
    timeout = float(body.get("timeout", 60))
    mode = body.get("mode", "drop")
    fut = asyncio.get_running_loop().create_future()
    was = scanner["armed"] and scanner["mode"] == mode
    scanner.update(armed=True, mode=mode, until=time.time() + timeout, fut=fut)
    if not was:
        note("scanner", f"จุดสแกนเปิดโหมด{SCAN_MODE_TH[mode]}")
    try:
        got = await asyncio.wait_for(fut, timeout)
    except asyncio.TimeoutError:
        note("scanner", f"หมดเวลาโหมด{SCAN_MODE_TH[mode]}")
        scanner.update(armed=False, mode=None, fut=None)
        return {"timeout": True}
    scanner.update(armed=False, fut=None)       # mode stays shown until the api arms again or the time runs out
    if mode == "pickup":
        return {"png_hex": got.hex()}
    scanner["mode"] = None
    return {"jpeg_hex": make_jpeg(got).hex()}


@app.post("/sim/scanner/label")
async def scanner_label(request: Request):
    desc = {"sim": "label", **(await request.json())}
    fut = scanner["fut"]
    if not scanner["armed"] or scanner["mode"] != "drop" or fut is None or fut.done():
        raise HTTPException(409, "จุดสแกนไม่ได้รอฉลากอยู่ (ไรเดอร์ต้องส่ง /drop ก่อน)")
    fut.set_result(desc)
    note("scanner", f"แปะฉลาก ผู้รับ {desc.get('recipient_name') or '-'} ({'อ่านออก' if desc.get('ok') else 'อ่านไม่ออก'})")
    return {"ok": True}


def _qr_png(text: str) -> bytes:
    m = cv2.QRCodeEncoder.create().encode(text)
    img = cv2.copyMakeBorder(cv2.resize(m, None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST),
                             32, 32, 32, 32, cv2.BORDER_CONSTANT, value=255)
    return cv2.imencode(".png", img)[1].tobytes()


@app.post("/sim/scanner/qr")
async def scanner_qr(request: Request):
    """Hold a QR up to the scan point: the newest one from the customer chat, or a made-up one."""
    which = (await request.json()).get("which", "latest")
    if which == "latest":
        if last_qr["png"] is None:
            raise HTTPException(409, "ลูกค้ายังไม่ได้รับ QR (กด /pickup แล้วกดรับของก่อน)")
        png = last_qr["png"]
    elif which == "first":
        if not last_qr["all"]:
            raise HTTPException(409, "ลูกค้ายังไม่ได้รับ QR")
        png = last_qr["all"][0]
    else:
        png = _qr_png("OBX1:not-a-real-code")
    fut = scanner["fut"]
    if not scanner["armed"] or scanner["mode"] != "pickup" or fut is None or fut.done():
        raise HTTPException(409, "จุดสแกนไม่ได้อยู่ในโหมดรับ QR (ลูกค้าต้องกดรับของในบอทก่อน)")
    fut.set_result(png)
    scanner["last"] = None
    note("scanner", "ส่อง QR " + {"latest": "จากแชทลูกค้า", "first": "ใบแรกของลูกค้า"}.get(which, "ปลอม"))
    return {"ok": True}


DOOR_NAME = {"S": "ประตูเล็ก (box-2)", "L": "ประตูใหญ่ (box-1)"}


@app.post("/sim/cabinet/{k}/{action}")
async def cabinet(k: str, action: str, request: Request):
    if k not in ("S", "L"):
        raise HTTPException(404)
    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    if action == "shut":
        ok = fw.push_shut(k)
        msg = f"ปิด{DOOR_NAME[k]}" if ok else "ประตูนี้ปิดอยู่แล้ว"
    elif action == "pull":
        r = fw.pull_locked(k)
        ok = r in ("locked", "opened")
        msg = f"ดึง{DOOR_NAME[k]}: " + {"locked": "ล็อกอยู่ ดึงไม่ออก", "opened": "ไม่ได้ล็อก เปิดออกมาได้",
                                        "already open": "เปิดอยู่แล้ว"}[r]
    elif action == "put":
        g = float(body.get("grams", 500))
        ok = fw.put(k, g)
        msg = f"ใส่พัสดุ {g:.0f} กรัม ใน{DOOR_NAME[k]}" if ok else "ประตูต้องเปิดก่อนถึงจะใส่ของได้"
    elif action == "take":
        ok = fw.take(k)
        msg = f"หยิบพัสดุออกจาก{DOOR_NAME[k]}" if ok else "ประตูต้องเปิดและต้องมีของอยู่ข้างใน"
    else:
        raise HTTPException(404)
    note("cabinet", msg)
    return {"ok": ok, "message": msg}


# =====================================================================================
# admin (no admin bot exists yet: these call the api's stopgap approve / reject endpoints)
# =====================================================================================
@app.post("/sim/admin/{tg}/{action}")
async def admin(tg: int, action: str):
    if action not in ("approve", "reject"):
        raise HTTPException(404)
    data = {"reason": "แอดมินกดไม่อนุมัติในตัวจำลอง"} if action == "reject" else None
    r = await asyncio.to_thread(requests.post, f"{API}/riders/{tg}/{action}", data=data, timeout=10)
    note("admin", f"{'อนุมัติ' if action == 'approve' else 'ไม่อนุมัติ'}ไรเดอร์ {tg}: {r.status_code}")
    return JSONResponse(r.json(), status_code=r.status_code)


@app.post("/sim/force-open/{label}")
async def force_open(label: str, request: Request):
    """The admin force-open button. key=false sends no admin key, to check the api refuses it."""
    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    headers = {} if body.get("key") is False else {"X-Admin-Key": "sim-admin"}
    r = await asyncio.to_thread(requests.post, f"{API}/admin/boxes/{label}/open", headers=headers, timeout=10)
    note("admin", f"บังคับเปิด {label}: " + ("กำลังเปิด" if r.ok else f"ไม่ได้ ({r.status_code})"))
    return JSONResponse(r.json(), status_code=r.status_code)


@app.post("/sim/clock")
async def move_clock(request: Request):
    body = await request.json()
    offset = 0.0 if body.get("reset") else clock_state["offset"] + float(body.get("add_hours", 0)) * 3600
    r = await asyncio.to_thread(requests.post, f"{API}/sim-clock", json={"offset": offset}, timeout=5)
    if not r.ok:
        raise HTTPException(502, "api did not take the clock change")
    clock_state["offset"] = offset
    note("clock", "เวลากลับเป็นปัจจุบัน" if offset == 0 else f"เลื่อนเวลาไป +{offset / 3600:.0f} ชม.")
    return {"offset_hours": offset / 3600}


@app.post("/sim/note")
async def api_note(request: Request):
    b = await request.json()
    d = b["data"]
    if b["kind"] == "vision":
        r = d["result"]
        passed = next((v for k, v in r.items() if k.startswith("is_")), False)
        note("ai", f"แทน AI: อ่านรูป{PHOTO_TH.get(d['kind'], d['kind'])} {'ผ่าน' if passed else 'ไม่ผ่าน'}")
    elif b["kind"] == "qr":
        note("scanner", "อ่าน QR ไม่ออก" if not d["read"] else ("QR ถูกต้อง เปิดกล่อง" if d["ok"] else "QR ใช้ไม่ได้ (ไม่มีอยู่จริง ใช้ไปแล้ว หรือยังค้างค่าฝาก)"))
        scanner["last"] = "ok" if d["ok"] else ("unread" if not d["read"] else "refused")
        if d["ok"]:
            scanner.update(mode=None, until=0.0)
    elif b["kind"] == "slipok":
        note("ai", f"แทน SlipOK: {'สลิปผ่าน' if d['status'] == 200 else 'สลิปไม่ผ่าน'}")
    return {"ok": True}


# =====================================================================================
# processes: openbox-api + both bots
# =====================================================================================
procs: dict[str, subprocess.Popen] = {}
logs = {}


def start_children() -> None:
    RUN.mkdir(parents=True, exist_ok=True)
    py_api = OPENBOX / "openbox-api" / "venv" / "bin" / "python"
    cmds = {
        "api": [str(py_api), str(HERE / "run_api.py"), "--port", str(args.api_port), "--sim", SIM, "--serial", fw.port,
                "--run-dir", str(RUN), "--drop-ttl", str(args.drop_ttl), "--door-max", str(args.door_max),
                "--weight-wait", str(args.weight_wait), "--scan-window", str(args.scan_window)],
        "customer-bot": [str(OPENBOX / "telegram-bot" / "venv" / "bin" / "python"), str(HERE / "run_bot.py"),
                         "customer", "--sim", SIM, "--api", API],
        "courier-bot": [str(OPENBOX / "courier-bot" / "venv" / "bin" / "python"), str(HERE / "run_bot.py"),
                        "courier", "--sim", SIM, "--api", API],
    }
    for name, cmd in cmds.items():
        logs[name] = open(RUN / f"{name}.log", "w")
        procs[name] = subprocess.Popen(cmd, stdout=logs[name], stderr=subprocess.STDOUT, cwd=str(HERE),
                                       start_new_session=True)
    note("system", "เริ่ม openbox-api และบอททั้งสองตัว")


def stop_children() -> None:
    if not procs:
        return
    for p in procs.values():
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    for p in procs.values():
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
    for f in logs.values():
        f.close()
    procs.clear()
    logs.clear()


def wipe_run() -> None:
    if RUN.exists():
        shutil.rmtree(RUN)
    RUN.mkdir(parents=True)


async def wait_ready(timeout: float = 40) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            ok = (await asyncio.to_thread(requests.get, f"{API}/health", timeout=1)).ok
        except requests.RequestException:
            ok = False
        if ok and all(b.polling() for b in BOTS.values()):
            return True
        await asyncio.sleep(0.3)
    return False


def reset_state() -> None:
    for b in BOTS.values():
        b.updates.clear()
        b.messages.clear()
        b.files.clear()
        b.keyboard = None
        b.last_poll = 0.0
        b.epoch += 1
    bump()
    fw.reset()
    sim_log.clear()
    fut = scanner["fut"]
    if fut and not fut.done():
        fut.cancel()
    scanner.update(armed=False, mode=None, fut=None, last=None)
    last_qr.update(png=None, all=[])
    clock_state["offset"] = 0.0


async def startup():
    wipe_run()

    async def later():
        await asyncio.sleep(0.5)
        start_children()
        ready = await wait_ready()
        note("system", "พร้อมใช้งาน" if ready else "ระบบยังไม่พร้อม ดู log ใน sim/run/")

    asyncio.create_task(later())


async def shutdown():
    stop_children()


@asynccontextmanager
async def lifespan(_app):
    await startup()
    yield
    await shutdown()


app.router.lifespan_context = lifespan


@app.post("/sim/reset")
async def reset():
    await asyncio.to_thread(stop_children)
    reset_state()
    wipe_run()
    start_children()
    ready = await wait_ready()
    note("system", "เริ่มใหม่ทั้งระบบ" + ("" if ready else " (ยังไม่พร้อม)"))
    return {"ready": ready}


@app.get("/sim/ready")
async def ready():
    alive = all(p.poll() is None for p in procs.values()) and len(procs) == 3
    polling = all(b.polling() for b in BOTS.values())
    return {"ready": alive and polling, "procs": {n: p.poll() for n, p in procs.items()}}


# =====================================================================================
# autoplay: runs test_flows.py against this simulator so you can watch it
# =====================================================================================
autoplay = {"proc": None, "log": None}


@app.post("/sim/autoplay")
async def start_autoplay():
    p = autoplay["proc"]
    if p and p.poll() is None:
        raise HTTPException(409, "autoplay is already running")
    out = HERE / "autoplay.log"
    autoplay["log"] = out
    autoplay["proc"] = subprocess.Popen([sys.executable, str(HERE / "test_flows.py"), "--url", SIM, "--watch"],
                                        stdout=open(out, "w"), stderr=subprocess.STDOUT, cwd=str(HERE))
    return {"ok": True}


@app.post("/sim/autoplay/stop")
async def stop_autoplay():
    p = autoplay["proc"]
    if p and p.poll() is None:
        p.terminate()
    return {"ok": True}


def autoplay_state() -> dict:
    p, out = autoplay["proc"], autoplay["log"]
    lines = out.read_text(errors="replace").splitlines()[-40:] if out and out.exists() else []
    return {"running": bool(p and p.poll() is None), "lines": lines}


# =====================================================================================
# state for the page
# =====================================================================================
def db_snapshot() -> dict:
    path = RUN / "openbox.db"
    if not path.exists():
        return {}
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1)
        con.row_factory = sqlite3.Row
        q = lambda s: [dict(r) for r in con.execute(s).fetchall()]
        out = {
            "boxes": q("SELECT id, label, size, status FROM boxes ORDER BY id"),
            "reservations": q("SELECT r.id, r.status, r.box_size, r.box_id, r.recipient_name, r.tracking_no, "
                              "r.phone_last4, r.order_id, r.amount_due_thb, r.stored_at, r.paid_until, "
                              "r.pickup_code IS NOT NULL AS has_qr, r.pickup_code_used_at, c.name AS customer "
                              "FROM reservations r JOIN customers c ON c.id = r.customer_id ORDER BY r.id DESC LIMIT 12"),
            "riders": q("SELECT tg_user_id, name, phone, company, status, card_reason FROM riders ORDER BY id"),
            "customers": q("SELECT tg_user_id, name, student_code FROM customers ORDER BY id"),
            "drops": q("SELECT id, status, reservation_id, note FROM drop_sessions ORDER BY id DESC LIMIT 5"),
            "events": q("SELECT ts, kind, detail_json FROM events ORDER BY id DESC LIMIT 40"),
        }
        con.close()
        return out
    except sqlite3.Error:
        return {}


def chats_snapshot() -> dict:
    return {k: {"name": b.name, "messages": [{kk: v for kk, v in m.items() if kk != "date"} | {"t": m["date"]}
                                             for m in b.messages[-120:]],
                "keyboard": b.keyboard} for k, b in BOTS.items()}


def snapshot(full: bool) -> dict:
    left = max(0, round(scanner["until"] - time.time()))
    s = {"t": time.time(), "fw": fw.snapshot(), "clock_hours": clock_state["offset"] / 3600,
         "scanner": {"armed": scanner["armed"], "mode": scanner["mode"] if left else None, "left": left,
                     "last": scanner["last"], "has_qr": last_qr["png"] is not None},
         "procs": {n: p.poll() is None for n, p in procs.items()},
         "polling": {k: b.polling() for k, b in BOTS.items()}}
    if full:
        s.update(db=db_snapshot(), log=sim_log[-80:], drop_ttl=args.drop_ttl, door_max=args.door_max, autoplay=autoplay_state(), chat_version=chat_version,
                 chats=chats_snapshot())
    return s


@app.get("/sim/state")
async def state():
    return snapshot(True)


@app.get("/sim/stream")
async def stream(request: Request):
    async def gen():
        last_full = 0.0
        while not await request.is_disconnected():
            now = time.time()
            full = now - last_full > 0.5
            if full:
                last_full = now
            yield f"data: {json.dumps(snapshot(full), ensure_ascii=False)}\n\n"
            await asyncio.sleep(0.1)
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})


# =====================================================================================
# page
# =====================================================================================
@app.get("/")
async def index():
    return FileResponse(HERE / "web" / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/web/{name}")
async def web(name: str):
    f = HERE / "web" / name
    if not f.is_file() or f.parent != HERE / "web":
        raise HTTPException(404)
    return FileResponse(f, headers={"Cache-Control": "no-store"})


@app.get("/model-data.js")
async def model_data():
    return FileResponse(OPENBOX / "hardware" / "cut" / "model-data.js", media_type="text/javascript")


if __name__ == "__main__":
    import atexit

    atexit.register(stop_children)      # also when uvicorn is stopped before the lifespan shutdown runs
    # the page keeps a live stream open; without a timeout uvicorn would wait for it forever on Ctrl+C
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning", timeout_graceful_shutdown=2)
