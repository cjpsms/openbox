#!/usr/bin/env python3
"""Plays every openbox flow against the simulator and prints PASS / FAIL for each check.

    ../openbox-api/venv/bin/python test_flows.py            # starts its own simulator on ports 4036/4037
    ../openbox-api/venv/bin/python test_flows.py --url http://127.0.0.1:4034 --watch
                                                           # drives a simulator that is already open (slowed down)

Each scenario starts from a clean system (POST /sim/reset). A check states how the system SHOULD
behave, so a FAIL here can be a real problem in openbox-api or the bots, not only in the test.
"""

import argparse
import itertools
import json
import os
import signal
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument("--url", help="attach to a running simulator instead of starting one")
ap.add_argument("--watch", action="store_true", help="pause between steps so a person can follow on the page")
ap.add_argument("--only", help="run only scenarios whose name contains this text")
args = ap.parse_args()

results: list[tuple[str, str, bool, str]] = []   # scenario, check, ok, detail
scenario = ""


class StepFail(Exception):
    pass


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((scenario, name, bool(ok), detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""), flush=True)
    return bool(ok)


class Sim:
    def __init__(self, url: str):
        self.url = url.rstrip("/")
        self.s = requests.Session()

    def _post(self, path: str, body=None, ok_codes=(200,)):
        r = self.s.post(self.url + path, json=body or {}, timeout=60)
        if r.status_code not in ok_codes:
            raise StepFail(f"POST {path} -> {r.status_code} {r.text[:200]}")
        return r.json()

    def pause(self, s: float = 0.7):
        if args.watch:
            time.sleep(s)

    def state(self) -> dict:
        return self.s.get(self.url + "/sim/state", timeout=10).json()

    def reset(self):
        r = self._post("/sim/reset")
        if not r.get("ready"):
            raise StepFail("simulator did not come back up after reset")

    # ---------------- chats
    def last_id(self, chat: str) -> int:
        msgs = self.state()["chats"][chat]["messages"]
        return msgs[-1]["id"] if msgs else 0

    def text(self, chat: str, text: str):
        self.pause()
        return self._post(f"/sim/chat/{chat}/text", {"text": text})

    def photo(self, chat: str, **desc):
        self.pause()
        return self._post(f"/sim/chat/{chat}/photo", desc)

    def contact(self, chat: str):
        self.pause()
        return self._post(f"/sim/chat/{chat}/contact")

    def wait(self, cond, what: str, timeout: float = 15.0):
        end = time.time() + timeout
        while time.time() < end:
            st = self.state()
            v = cond(st)
            if v:
                return v
            time.sleep(0.2)
        raise StepFail(f"timed out waiting for: {what}")

    def bot_said(self, chat: str, after: int, text: str, timeout: float = 15.0) -> dict:
        def cond(st):
            for m in st["chats"][chat]["messages"]:
                if m["from"] == "bot" and m["id"] > after and text in (m.get("text") or ""):
                    return m
        return self.wait(cond, f"{chat} bot says '{text}'", timeout)

    def button(self, chat: str, prefix: str, after: int = 0, timeout: float = 15.0) -> tuple[int, str]:
        def cond(st):
            for m in reversed(st["chats"][chat]["messages"]):
                if m["id"] <= after:
                    continue
                for row in m.get("inline") or []:
                    for b in row:
                        if (b.get("callback_data") or "").startswith(prefix):
                            return m["id"], b["callback_data"]
        return self.wait(cond, f"{chat} button '{prefix}'", timeout)

    def press(self, chat: str, prefix: str, after: int = 0, timeout: float = 15.0) -> str:
        mid, data = self.button(chat, prefix, after, timeout)
        self.pause()
        self._post(f"/sim/chat/{chat}/press", {"message_id": mid, "data": data})
        return data

    # ---------------- cabinet + admin
    def cab(self, k: str, action: str, grams: float | None = None) -> dict:
        self.pause()
        return self._post(f"/sim/cabinet/{k}/{action}", {"grams": grams} if grams else {})

    def clock(self, add_hours: float):
        return self._post("/sim/clock", {"add_hours": add_hours})

    def force_open(self, label: str, key: bool = True):
        r = self.s.post(self.url + f"/sim/force-open/{label}", json={"key": key}, timeout=20)
        return r.status_code

    def kiosk(self, path: str, **form):
        """The cabinet iPad's drop-off calls (screen/server.py passes them to the api; here straight to the api,
        which runs on the simulator's port + 1)."""
        self.pause()
        u = urllib.parse.urlsplit(self.url)
        r = self.s.post(f"{u.scheme}://{u.hostname}:{u.port + 1}/kiosk/drop/{path}", data=form, timeout=20)
        return r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json") else {})

    def admin(self, tg: int, action: str):
        self.pause()
        return self._post(f"/sim/admin/{tg}/{action}")


def db(st, table):
    return st.get("db", {}).get(table) or []


def res(st, rid=None):
    rows = db(st, "reservations")
    if rid is None:
        return rows[0] if rows else None
    return next((r for r in rows if r["id"] == rid), None)


def box(st, label):
    return next((b for b in db(st, "boxes") if b["label"] == label), None)


def door(st, k):
    return st["fw"]["doors"][k]


ref_counter = itertools.count(1)


def new_ref() -> str:
    return f"T{int(time.time())}{next(ref_counter):03d}"


ORDER = dict(platform="Shopee", order_id="SH24120001", shop="ร้านทดสอบ", recipient_name="สมชาย ใจดี", tracking_no="TH0001")


# ================================================================ building blocks
def register_customer(sim: Sim):
    sim.text("customer", "/start")
    a = sim.last_id("customer")
    sim.photo("customer", sim="student_id", ok=True, name="สมชาย ใจดี", code="64001")
    sim.press("customer", "regconfirm", a)
    sim.wait(lambda st: any(c["tg_user_id"] == 1001 for c in db(st, "customers")), "customer saved in the db")


def book(sim: Sim, size: str, order: dict | None = None) -> dict:
    a = sim.last_id("customer")
    sim.photo("customer", sim="order", ok=True, **(order or ORDER))
    sim.press("customer", "orderconfirm", a)
    sim.press("customer", f"boxsize_{size}", a)
    return sim.wait(lambda st: next((r for r in db(st, "reservations") if r["status"] == "AWAITING_PAYMENT"), None),
                    "reservation AWAITING_PAYMENT")


def pay(sim: Sim, r: dict, ref: str | None = None, amount=None, ok=True):
    sim.photo("customer", sim="slip", ok=ok, amount=r["amount_due_thb"] if amount is None else amount, ref=ref or new_ref())


def has_phone_button(st) -> bool:
    return any(b.get("request_contact") for row in (st["chats"]["rider"]["keyboard"] or []) for b in row)


def rider_name_and_phone(sim: Sim, strict: bool):
    """Name -> confirm -> share phone. If the bot never asks for the phone, a real rider would type /start again."""
    sim.text("rider", "/start")
    a = sim.last_id("rider")
    sim.text("rider", "ไรเดอร์ทดสอบ")
    sim.press("rider", "regconfirm", a)
    try:
        sim.wait(has_phone_button, "share-phone button", 5)
        asked = True
    except StepFail:
        asked = False
    if strict:
        check("กดยืนยันชื่อแล้ว บอทไรเดอร์ขอเบอร์โทรต่อทันที", asked,
              "บอทไม่ส่งปุ่มแชร์เบอร์ ต้องพิมพ์ /start ใหม่ (ดู courier-bot.log)")
    if not asked:
        sim.text("rider", "/start")
        sim.wait(has_phone_button, "share-phone button after /start")
    sim.contact("rider")


def register_rider(sim: Sim, approve=True, strict=False):
    rider_name_and_phone(sim, strict)
    sim.wait(lambda st: db(st, "riders") and db(st, "riders")[0]["phone"], "rider phone saved")
    a = sim.last_id("rider")
    sim.photo("rider", sim="rider_card", ok=True, name="ไรเดอร์ทดสอบ", company="Kerry Express", employee_id="K1234")
    sim.wait(lambda st: db(st, "riders")[0]["status"] == "PENDING_APPROVAL", "rider PENDING_APPROVAL")
    if approve:
        sim.admin(2001, "approve")
        sim.wait(lambda st: db(st, "riders")[0]["status"] == "APPROVED", "rider APPROVED")


def to_waiting_drop(sim: Sim, size="large") -> dict:
    register_customer(sim)
    r = book(sim, size)
    pay(sim, r)
    return sim.wait(lambda st: (x := res(st, r["id"])) and x["status"] == "WAITING_DROP" and x, "reservation WAITING_DROP")


def bot_photo(sim: Sim, chat: str, after: int, timeout: float = 15.0) -> dict:
    return sim.wait(lambda st: next((m for m in st["chats"][chat]["messages"]
                                     if m["from"] == "bot" and m["id"] > after and m.get("file_id")), None),
                    f"{chat} bot sends a photo", timeout)


def open_pickup(sim: Sim, k: str = "L") -> int:
    """/pickup -> รับของ -> "อยู่หน้าตู้แล้ว เปิดเลย" -> the door opens. Returns the last message id before."""
    a = sim.last_id("customer")
    sim.text("customer", "/pickup")
    sim.press("customer", "pickup_", a)
    sim.press("customer", "pickopen_", a)
    sim.wait(lambda st: door(st, k)["angle"] >= 85, f"door {k} open for pickup", 10)
    return a


def store_parcel(sim: Sim, size="large", grams=900) -> dict:
    r = to_waiting_drop(sim, size)
    register_rider(sim)
    k = "L" if size == "large" else "S"
    drop_until_open(sim, r, k)
    sim.cab(k, "put", grams)
    sim.cab(k, "shut")
    return sim.wait(lambda st: (x := res(st, r["id"])) and x["status"] == "STORED" and x, "STORED", 20)


def serial_has(st, line: str) -> bool:
    return any(x["dir"] == "rx" and x["line"] == line for x in st["fw"]["serial"])


def send_label(sim: Sim, **desc) -> int:
    """/drop, wait for the bot to ask for the label, send the label photo. Returns the id before /drop."""
    a = sim.last_id("rider")
    sim.text("rider", "/drop")
    sim.bot_said("rider", a, "ถ่ายรูปฉลาก", 10)
    sim.photo("rider", sim="label", **desc)
    return a


def drop_until_open(sim: Sim, r: dict, k: str):
    a = send_label(sim, ok=True, recipient_name=r["recipient_name"], tracking_no=r["tracking_no"], phone_last4="",
                   carrier="Kerry Express")
    sim.press("rider", "dropconfirm_", a, timeout=20)
    sim.wait(lambda st: door(st, k)["angle"] >= 85, f"door {k} fully open", 10)


# ================================================================ scenarios
def s_happy(sim: Sim):
    register_customer(sim)
    check("ลูกค้าลงทะเบียนด้วยบัตรนักเรียนได้", True)
    r = book(sim, "large")
    check("จองกล่องใหญ่ได้ ค่าเช่า 35 บาท", r["box_size"] == "large" and r["amount_due_thb"] == 35, str(r))
    pay(sim, r)
    st = sim.wait(lambda st: res(st, r["id"])["status"] == "WAITING_DROP" and st, "WAITING_DROP")
    check("จ่ายสลิปผ่านแล้วสถานะเป็น WAITING_DROP", True)
    register_rider(sim, strict=True)
    check("ไรเดอร์สมัคร ส่งบัตร และแอดมินอนุมัติได้", True)
    st = sim.state()
    check("ก่อนส่งของ ประตูทั้งสองล็อกอยู่", door(st, "S")["locked"] and door(st, "L")["locked"])
    drop_until_open(sim, r, "L")
    st = sim.state()
    check("ไรเดอร์ส่งรูปฉลากในบอท จับคู่กับออเดอร์ได้ แล้วเปิดประตูใหญ่ (box-1)", door(st, "L")["angle"] >= 85 and door(st, "S")["locked"])
    check("api ส่ง OPEN 1 ไปที่ STM32", any(x["dir"] == "rx" and x["line"] == "OPEN 1" for x in st["fw"]["serial"]))
    check("กล่อง box-1 เป็น OPEN_FOR_DROP", box(st, "box-1")["status"] == "OPEN_FOR_DROP", box(st, "box-1")["status"])
    a = sim.last_id("customer")
    sim.cab("L", "put", 900)
    sim.cab("L", "shut")
    sim.wait(lambda st: door(st, "L")["locked"], "door L locked again", 10)
    check("ดันประตูปิดแล้ว servo ล็อกกลับ", True)
    m = bot_photo(sim, "customer", a, 20)
    cap = m.get("caption") or ""
    check("ส่งรูปฉลากที่ไรเดอร์ถ่ายให้ลูกค้า", "รูปฉลากที่ไรเดอร์ถ่าย" in cap, cap)
    check("แจ้งลูกค้าว่าฝากฟรีถึงเมื่อไหร่ และค่าฝากต่อวัน", "ฝากฟรีถึง" in cap and "วันละ 5 บาท" in cap, cap)
    st = sim.wait(lambda st: res(st, r["id"])["status"] == "STORED" and st, "STORED", 5)
    check("น้ำหนักเปลี่ยน ระบบบันทึกว่าเก็บของแล้ว (STORED) และแจ้งลูกค้า", box(st, "box-1")["status"] == "STORED")
    sim.bot_said("rider", 0, "ฝากของเข้า", 5)
    check("แจ้งไรเดอร์ว่าฝากเรียบร้อย", True)
    b = sim.last_id("customer")
    sim.text("customer", "/pickup")
    sim.press("customer", "pickup_", b)
    sim.button("customer", "pickopen_", b)
    time.sleep(1)
    check("กดรับของแล้ว บอทถามก่อนว่าอยู่หน้าตู้ไหม ประตูยังไม่เปิด", door(sim.state(), "L")["locked"])
    sim.press("customer", "pickopen_", b)
    sim.wait(lambda st: door(st, "L")["angle"] >= 85, "door L open for pickup", 10)
    check("กดอยู่หน้าตู้แล้ว ประตูใหญ่เปิด", True)
    sim.cab("L", "take")
    sim.cab("L", "shut")
    sim.bot_said("customer", a, "รับของเรียบร้อย", 20)
    st = sim.wait(lambda st: res(st, r["id"])["status"] == "DONE" and st, "DONE", 5)
    check("หยิบของ ปิดประตู แล้วการจองเป็น DONE กล่องกลับเป็น FREE",
          box(st, "box-1")["status"] == "FREE" and door(st, "L")["locked"], box(st, "box-1")["status"])


def s_small_box(sim: Sim):
    r = to_waiting_drop(sim, "small")
    register_rider(sim)
    drop_until_open(sim, r, "S")
    st = sim.state()
    check("ออเดอร์กล่องเล็กเปิดประตูเล็ก (box-2) ไม่ใช่ประตูใหญ่", door(st, "S")["angle"] >= 85 and door(st, "L")["locked"])
    sim.cab("S", "put", 300)
    sim.cab("S", "shut")
    sim.wait(lambda st: res(st, r["id"])["status"] == "STORED", "STORED", 20)
    check("กล่องเล็กเก็บของได้", True)


def s_bad_student_id(sim: Sim):
    sim.text("customer", "/start")
    a = sim.last_id("customer")
    sim.photo("customer", sim="student_id", ok=False)
    m = sim.bot_said("customer", a, "", 10)
    time.sleep(2.5)
    st = sim.state()
    has_confirm = any((b.get("callback_data") == "regconfirm") for mm in st["chats"]["customer"]["messages"] if mm["id"] > a
                      for row in mm.get("inline") or [] for b in row)
    check("บัตรนักเรียนอ่านไม่ออก: ไม่มีปุ่มยืนยัน และไม่บันทึกลูกค้า", not has_confirm and not db(st, "customers"))
    sim.photo("customer", sim="other")
    time.sleep(2.5)
    check("ส่งรูปอื่นที่ไม่ใช่บัตร: ยังไม่บันทึกลูกค้า", not db(sim.state(), "customers"))


def s_bad_slips(sim: Sim):
    register_customer(sim)
    r = book(sim, "small")
    a = sim.last_id("customer")
    pay(sim, r, ok=False)
    sim.bot_said("customer", a, "ตรวจสอบสลิปไม่สำเร็จ", 15)
    check("สลิปไม่ผ่าน: บอทบอกให้ส่งใหม่ และยังรอจ่ายเงิน", res(sim.state(), r["id"])["status"] == "AWAITING_PAYMENT")
    a = sim.last_id("customer")
    pay(sim, r, amount=5)
    sim.bot_said("customer", a, "ตรวจสอบสลิปไม่สำเร็จ", 15)
    check("สลิปยอดเงินไม่พอ (5 บาท จาก 20): ไม่รับ", res(sim.state(), r["id"])["status"] == "AWAITING_PAYMENT")
    ref = new_ref()
    pay(sim, r, ref=ref)
    sim.wait(lambda st: res(st, r["id"])["status"] == "WAITING_DROP", "first booking paid")
    r2 = book(sim, "small", dict(ORDER, order_id="SH24120002", tracking_no="TH0002"))
    a = sim.last_id("customer")
    pay(sim, r2, ref=ref)
    sim.bot_said("customer", a, "ตรวจสอบสลิปไม่สำเร็จ", 15)
    check("ใช้สลิปใบเดิมซ้ำกับการจองใหม่: ไม่รับ", res(sim.state(), r2["id"])["status"] == "AWAITING_PAYMENT")


def s_rider_rules(sim: Sim):
    a = sim.last_id("rider")
    sim.text("rider", "/drop")
    sim.bot_said("rider", a, "", 10)
    time.sleep(1)
    st = sim.state()
    check("ไรเดอร์ที่ยังไม่สมัคร พิมพ์ /drop แล้วไม่เริ่มรอบฝากของ", not db(st, "drops"))
    register_rider(sim, approve=False)
    a = sim.last_id("rider")
    sim.text("rider", "/drop")
    sim.bot_said("rider", a, "", 10)
    time.sleep(1)
    st = sim.state()
    check("ไรเดอร์ที่ยังไม่ได้รับอนุมัติ ใช้ /drop ไม่ได้", not db(st, "drops"))


def s_rider_card_fail(sim: Sim):
    rider_name_and_phone(sim, False)
    sim.wait(lambda st: db(st, "riders") and db(st, "riders")[0]["phone"], "phone saved")
    a = sim.last_id("rider")
    sim.photo("rider", sim="rider_card", ok=False)
    sim.bot_said("rider", a, "ไม่ผ่าน", 15)
    check("บัตรพนักงานอ่านไม่ออก: ไม่ส่งให้แอดมิน", db(sim.state(), "riders")[0]["status"] != "PENDING_APPROVAL")
    a = sim.last_id("rider")
    sim.photo("rider", sim="rider_card", ok=True, name="ไรเดอร์ทดสอบ", company="บริษัทที่ไม่รู้จัก", employee_id="X1")
    sim.bot_said("rider", a, "ไม่ผ่าน", 15)
    check("บัตรของบริษัทที่ไม่อยู่ในรายชื่อ: ไม่ผ่าน", db(sim.state(), "riders")[0]["status"] != "PENDING_APPROVAL")
    a = sim.last_id("rider")
    sim.photo("rider", sim="rider_card", ok=True, name="คนอื่น ไม่ตรงเลย", company="Kerry Express", employee_id="K9")
    sim.bot_said("rider", a, "ไม่ผ่าน", 15)
    check("ชื่อบนบัตรไม่ตรงกับชื่อที่สมัคร: ไม่ผ่าน", db(sim.state(), "riders")[0]["status"] != "PENDING_APPROVAL")
    sim.photo("rider", sim="rider_card", ok=True, name="ไรเดอร์ทดสอบ", company="Kerry Express", employee_id="K1234")
    sim.wait(lambda st: db(st, "riders")[0]["status"] == "PENDING_APPROVAL", "PENDING_APPROVAL")
    sim.admin(2001, "reject")
    sim.wait(lambda st: db(st, "riders")[0]["status"] == "REJECTED", "REJECTED")
    check("แอดมินกดไม่อนุมัติได้", True)


def s_labels(sim: Sim):
    r = to_waiting_drop(sim)
    register_rider(sim)
    a = sim.last_id("rider")
    sim.photo("rider", sim="label", ok=True, recipient_name="สมชาย ใจดี", tracking_no="", phone_last4="", carrier="Kerry")
    m = sim.bot_said("rider", a, "/drop", 10)
    check("ส่งรูปฉลากก่อนพิมพ์ /drop: บอกให้ /drop ก่อน", "/drop ก่อน" in m["text"] and not db(sim.state(), "drops"), m["text"])
    a = send_label(sim, ok=True, recipient_name="ใครก็ไม่รู้", tracking_no="ZZ999", phone_last4="", carrier="Flash")
    sim.bot_said("rider", a, "ไม่พบออเดอร์", 20)
    st = sim.state()
    check("ฉลากที่ไม่มีออเดอร์ตรง: บอกไรเดอร์ และไม่เปิดประตู", door(st, "L")["locked"] and door(st, "S")["locked"])
    a = send_label(sim, ok=False)
    sim.bot_said("rider", a, "ไม่พบออเดอร์", 20)
    st = sim.state()
    check("ฉลากอ่านไม่ออก: ไม่เปิดประตู", door(st, "L")["locked"] and door(st, "S")["locked"])
    a = send_label(sim, ok=True, recipient_name="สมชาย ใจดี", tracking_no="", phone_last4="", carrier="Kerry Express")
    sim.press("rider", "dropconfirm_", a, timeout=20)
    sim.wait(lambda st: door(st, "L")["angle"] >= 85, "door L open", 10)
    check("ฉลากไม่มีเลขพัสดุ แต่ชื่อผู้รับตรง: จับคู่ได้", True)
    sim.cab("L", "put", 700)
    sim.cab("L", "shut")
    sim.wait(lambda st: res(st, r["id"])["status"] == "STORED", "STORED", 20)


def s_cabinet_safety(sim: Sim):
    r = to_waiting_drop(sim)
    register_rider(sim)
    sim.cab("L", "pull")
    sim.cab("S", "pull")
    st = sim.state()
    check("ดึงประตูที่ล็อกอยู่ ประตูไม่ขยับ", door(st, "L")["angle"] == 0 and door(st, "S")["angle"] == 0)
    put = sim.cab("L", "put", 500)
    check("ใส่ของตอนประตูปิดไม่ได้", not put["ok"])
    drop_until_open(sim, r, "L")
    sim.cab("L", "put", 800)
    sim.cab("L", "shut")
    sim.wait(lambda st: res(st, r["id"])["status"] == "STORED", "STORED", 20)
    a = sim.last_id("customer")
    sim.text("customer", "/pickup")
    sim.press("customer", "pickup_", a)
    sim.press("customer", "pickwait_", a)
    sim.bot_said("customer", a, "มาถึงตู้แล้ว", 10)
    st = sim.state()
    check("กดรับของแล้วตอบว่ายังไม่ถึง: ประตูไม่เปิด", door(st, "L")["locked"] and res(st, r["id"])["status"] == "STORED")
    open_pickup(sim)
    b = sim.last_id("customer")
    sim.text("customer", "/pickup")
    sim.bot_said("customer", b, "เปิดอยู่แล้ว", 10)
    check("ระหว่างประตูเปิดอยู่ กด /pickup อีก: บอกว่าเปิดอยู่แล้ว ไม่สั่งเปิดซ้ำ",
          sum(1 for x in sim.state()["fw"]["serial"] if x["dir"] == "rx" and x["line"] == "OPEN 1") == 2)
    sim.cab("L", "take")
    sim.cab("L", "shut")
    sim.wait(lambda st: res(st, r["id"])["status"] == "DONE", "DONE", 20)


def s_empty_drop(sim: Sim):
    r = to_waiting_drop(sim)
    register_rider(sim)
    drop_until_open(sim, r, "L")
    a = sim.last_id("rider")
    sim.cab("L", "shut")      # rider closes the door without putting the parcel in
    sim.wait(lambda st: door(st, "L")["locked"], "door L locked", 10)
    check("ปิดประตูโดยไม่ใส่ของ: ตู้ยังล็อกประตู", True)
    m = sim.bot_said("rider", a, "ไม่พบของในกล่อง", 20)
    st = sim.state()
    rr, b = res(st, r["id"]), box(st, "box-1")
    check("ไรเดอร์ปิดประตูโดยไม่ใส่ของ: ไม่บันทึกว่าเก็บของแล้ว", rr["status"] == "WAITING_DROP", rr["status"])
    check("หลังปิดประตูเปล่า กล่องกลับเป็น FREE (ไม่ค้าง OPEN_FOR_DROP)", b["status"] == "FREE", b["status"])
    check("หลังปิดประตูเปล่า บอทบอกไรเดอร์ให้ /drop ใหม่", "/drop" in m["text"], m["text"])
    drop_until_open(sim, rr, "L")
    sim.cab("L", "put", 600)
    sim.cab("L", "shut")
    sim.wait(lambda st: res(st, r["id"])["status"] == "STORED", "STORED", 20)
    check("/drop ใหม่แล้วใส่ของได้ตามปกติ", True)


def s_not_taken(sim: Sim):
    r = store_parcel(sim)
    open_pickup(sim)
    a = sim.last_id("customer")
    sim.cab("L", "shut")      # opened but did not take the parcel
    sim.wait(lambda st: door(st, "L")["locked"], "door locked", 10)
    m = sim.bot_said("customer", a, "ของยังอยู่ในกล่อง", 20)
    st = sim.state()
    check("เปิดแล้วปิดโดยไม่หยิบ: ล็อก และของยังเก็บอยู่ (STORED)",
          res(st, r["id"])["status"] == "STORED" and box(st, "box-1")["status"] == "STORED")
    check("บอกลูกค้าให้กดรับของใหม่ได้", "กดรับของอีกครั้ง" in m["text"], m["text"])
    open_pickup(sim)
    check("กดรับของอีกครั้ง เปิดได้อีกจนกว่าจะหยิบของ", True)
    sim.cab("L", "take")
    sim.cab("L", "shut")
    st = sim.wait(lambda st: res(st, r["id"])["status"] == "DONE" and st, "DONE", 20)
    check("หยิบของแล้ว: DONE และบันทึกเวลารับของ", res(st, r["id"])["picked_up_at"] is not None)
    a = sim.last_id("customer")
    sim.text("customer", "/pickup")
    sim.bot_said("customer", a, "ยังไม่พบพัสดุ", 10)
    check("รับไปแล้ว กด /pickup อีก: ไม่มีของให้รับ ประตูไม่เปิด", door(sim.state(), "L")["locked"])


def s_auto_close(sim: Sim):
    door_max = sim.state().get("door_max", 600)
    if door_max > 30:
        print(f"  SKIP  ประตูปิดเอง (simulator นี้ตั้งไว้ {door_max:.0f} วินาที; ใช้ตอนรัน test_flows.py เองเท่านั้น)")
        return
    r = to_waiting_drop(sim)
    register_rider(sim)
    drop_until_open(sim, r, "L")
    a = sim.last_id("rider")
    # rider walks away with the door open and nothing inside
    sim.wait(lambda st: door(st, "L")["locked"], "motor shuts and locks door L", door_max + 15)
    st = sim.state()
    check(f"ประตูเปิดค้างเกิน {door_max:.0f} วินาที: api สั่ง CLOSE แล้วมอเตอร์ปิดและล็อก", serial_has(st, "CLOSE 1"))
    m = sim.bot_said("rider", a, "ปิดและล็อกเอง", 20)
    check("บอกไรเดอร์ว่าตู้ปิดเองและไม่พบของ", "ไม่พบของ" in m["text"], m["text"])
    check("กล่องกลับเป็น FREE", box(sim.state(), "box-1")["status"] == "FREE")
    drop_until_open(sim, r, "L")
    sim.cab("L", "put", 800)  # put the parcel in but leave the door open
    sim.wait(lambda st: door(st, "L")["locked"], "motor shuts door L again", door_max + 15)
    sim.wait(lambda st: res(st, r["id"])["status"] == "STORED", "STORED", 20)
    check("ใส่ของแล้วไม่ปิดประตู: มอเตอร์ปิดให้ และนับว่าเก็บของแล้ว", True)


def s_fees(sim: Sim):
    r = store_parcel(sim)
    a = sim.last_id("customer")
    sim.text("customer", "/pickup")
    sim.button("customer", "pickup_", a)      # the รับของ button, pressed only after the fee is owed
    a = sim.last_id("customer")
    sim.clock(25)
    m = sim.bot_said("customer", a, "เลยเวลาฝากฟรี", 15)
    check("เลย 24 ชม.: แจ้งลูกค้าว่าค้างค่าฝาก 5 บาท", "5 บาท" in m["text"], m["text"])
    sim.press("customer", "pickup_", 0)
    sim.press("customer", "pickopen_", 0)               # the question replaces the old /pickup message in place
    sim.bot_said("customer", 0, "เปิดกล่องไม่สำเร็จ: มีค่าฝากค้าง", 10)
    st = sim.state()
    check("ค้างค่าฝากอยู่ กดรับของจากข้อความเก่า: ไม่เปิด", door(st, "L")["locked"])
    a = sim.last_id("customer")
    sim.text("customer", "/pickup")
    sim.bot_said("customer", a, "ค้างค่าฝาก", 10)
    st = sim.state()
    btns = [b["callback_data"] for mm in st["chats"]["customer"]["messages"] if mm["id"] > a
            for row in mm.get("inline") or [] for b in row]
    check("/pickup ตอนค้าง: มีแค่ปุ่มจ่าย ไม่มีปุ่มรับของ", any(x.startswith("extend_") for x in btns)
          and not any(x.startswith("pickup_") for x in btns), str(btns))
    before = res(st, r["id"])["paid_until"]
    sim.press("customer", "extend_", a)
    sim.bot_said("customer", a, "ส่งรูปสลิป", 10)
    b = sim.last_id("customer")
    sim.photo("customer", sim="slip", ok=True, amount=20, ref=new_ref())
    m = sim.bot_said("customer", b, "ได้เพิ่ม", 15)
    check("จ่าย 20 บาท ได้เพิ่ม 4 วัน", "4 วัน" in m["text"], m["text"])
    st = sim.state()
    from datetime import datetime
    gained = (datetime.fromisoformat(res(st, r["id"])["paid_until"]) - datetime.fromisoformat(before)).total_seconds() / 86400
    check("ฝากได้ถึง เลื่อนไป 4 วันพอดี", abs(gained - 4) < 0.01, f"{gained:.2f} วัน")
    open_pickup(sim)
    check("จ่ายแล้วกดรับของ เปิดได้", True)
    sim.cab("L", "take")
    sim.cab("L", "shut")
    sim.wait(lambda st: res(st, r["id"])["status"] == "DONE", "DONE", 20)


def s_abandon(sim: Sim):
    r = store_parcel(sim)
    a = sim.last_id("customer")
    sim.clock(24 + 48 + 1)
    m = sim.bot_said("customer", a, "ถูกปลดล็อก", 15)
    st = sim.wait(lambda st: res(st, r["id"])["status"] == "ABANDONED" and st, "ABANDONED", 10)
    check("ไม่จ่ายค่าฝากเกิน 2 วัน: การจองเป็น ABANDONED และแจ้งลูกค้าว่าไม่รับประกัน", "ไม่รับประกัน" in m["text"], m["text"])
    sim.wait(lambda st: serial_has(st, "UNLOCK 1"), "UNLOCK 1 sent", 5)
    check("api สั่ง UNLOCK 1 กล่องนั้นไม่ล็อกแล้ว", box(sim.state(), "box-1")["status"] == "ABANDONED")
    pulled = sim.cab("L", "pull")
    sim.wait(lambda st: door(st, "L")["angle"] >= 85, "door L pulled open by hand", 5)
    check("ดึงประตูที่ปลดล็อกแล้วเปิดได้ด้วยมือ", pulled["ok"])
    sim.cab("L", "take")
    sim.cab("L", "shut")
    sim.wait(lambda st: box(st, "box-1")["status"] == "FREE", "box-1 FREE again", 15)
    st = sim.wait(lambda st: door(st, "L")["locked"] and st, "door L locked again", 10)
    check("หยิบของออกแล้ว: กล่องกลับเป็น FREE และสั่ง LOCK 1 ล็อกกลับ", serial_has(st, "LOCK 1"))


def s_force_open(sim: Sim):
    r = store_parcel(sim)
    code = sim.force_open("box-1", key=False)
    time.sleep(1)
    check("บังคับเปิดโดยไม่มีรหัสแอดมิน: api ไม่ยอม (403)", code == 403 and door(sim.state(), "L")["locked"], str(code))
    code = sim.force_open("box-1")
    sim.wait(lambda st: door(st, "L")["angle"] >= 85, "door L forced open", 10)
    check("แอดมินบังคับเปิด box-1 ได้", code == 200)
    sim.cab("L", "shut")
    sim.wait(lambda st: door(st, "L")["locked"], "door L locked", 10)
    time.sleep(1)
    st = sim.state()
    check("ปิดกลับแล้ว ของยังเก็บอยู่ตามเดิม", res(st, r["id"])["status"] == "STORED" and box(st, "box-1")["status"] == "STORED")


def s_label_late(sim: Sim):
    ttl = sim.state().get("drop_ttl", 300)
    if ttl > 20:
        print(f"  SKIP  ส่งรูปฉลากช้าเกิน (simulator นี้ให้เวลา {ttl} วินาที; ใช้ตอนรัน test_flows.py เองเท่านั้น)")
        return
    r = to_waiting_drop(sim)
    register_rider(sim)
    a = sim.last_id("rider")
    sim.text("rider", "/drop")
    sim.bot_said("rider", a, "ถ่ายรูปฉลาก", 10)
    time.sleep(ttl + 1)
    b = sim.last_id("rider")
    sim.photo("rider", sim="label", ok=True, recipient_name=r["recipient_name"], tracking_no=r["tracking_no"],
              phone_last4="", carrier="Kerry Express")
    m = sim.bot_said("rider", b, "หมดเวลา", 10)
    st = sim.state()
    check("ส่งรูปฉลากหลังหมดเวลา: บอกให้ /drop ใหม่ และไม่เปิดประตู", "/drop" in m["text"] and door(st, "L")["locked"],
          m["text"])
    drop_until_open(sim, r, "L")
    check("/drop ใหม่แล้วส่งรูปทันเวลา: เปิดได้", True)


def s_box_sizes(sim: Sim):
    """Static check: the sizes the customer bot offers vs the cabinet's inner space (SW, LW, DIN, H in hardware/cutfiles.py)."""
    import re
    hw = (HERE.parent / "hardware" / "cutfiles.py").read_text()
    sw, lw, din, h = (int(v) for v in re.search(r"SW, LW, DIN, H = (\d+), (\d+), (\d+), (\d+)", hw).groups())
    inner = {"small": (sw, h, din), "large": (lw, h, din)}
    src = (HERE.parent / "telegram-bot" / "bot.py").read_text()
    for size in ("small", "large"):
        m = re.search(rf'"{size}": "[^"]*?([\d.]+)x([\d.]+)x([\d.]+)', src)
        if not check(f"บอทลูกค้าบอกขนาดกล่อง{'เล็ก' if size == 'small' else 'ใหญ่'}เป็นตัวเลข", m is not None):
            continue
        offered = tuple(float(v) * 10 for v in m.groups())
        fits = all(x <= y for x, y in zip(sorted(offered), sorted(inner[size])))
        check(f"กล่อง{'เล็ก' if size == 'small' else 'ใหญ่'}ที่บอทบอกลูกค้า ({'x'.join(m.groups())} ซม.) ใส่ช่องจริงได้",
              fits, f"ช่องจริงข้างในประมาณ {'x'.join(f'{v / 10:g}' for v in inner[size])} ซม.")


def s_kiosk(sim: Sim):
    r = to_waiting_drop(sim)
    st = sim.state()
    check("ไม่มีไรเดอร์ในระบบเลย (ฝากที่ iPad ไม่ต้องสมัคร)", not db(st, "riders"))
    code, j = sim.kiosk("find", name="ไม่มีใครชื่อนี้")
    check("iPad: ชื่อที่ไม่มีพัสดุรอ -> ไม่พบ", code == 200 and j.get("result") == "none", f"{code} {j}")
    code, j = sim.kiosk("find", name="สมชาย")
    check("iPad: พิมพ์แค่ชื่อจริง เจอการจองที่รอของ", code == 200 and j.get("result") == "one"
          and j.get("reservation_id") == r["id"], f"{code} {j}")
    a = sim.last_id("customer")
    code, j = sim.kiosk("open", name="สมชาย", reservation_id=r["id"])
    check("iPad: กดแล้วช่องใหญ่เปิด (box-1)", code == 200 and j.get("box_label") == "box-1", f"{code} {j}")
    sim.wait(lambda st: door(st, "L")["angle"] >= 85, "door L open for the iPad drop", 10)
    sim.cab("L", "shut")
    sim.wait(lambda st: box(st, "box-1")["status"] == "FREE", "box back to FREE after an empty shut", 20)
    check("iPad: ปิดประตูโดยไม่ใส่ของ การจองยังรอของ", res(sim.state(), r["id"])["status"] == "WAITING_DROP")
    sim.kiosk("open", name="สมชาย ใจดี", reservation_id=r["id"])
    sim.wait(lambda st: door(st, "L")["angle"] >= 85, "door L open again", 10)
    sim.cab("L", "put", 700)
    sim.cab("L", "shut")
    sim.wait(lambda st: res(st, r["id"])["status"] == "STORED", "STORED", 20)
    m = sim.bot_said("customer", a, "ของถึงแล้ว", 10)
    check("iPad: ใส่ของแล้ว STORED และแจ้งลูกค้าในบอท", "ฝากฟรีถึง" in (m.get("text") or ""), m.get("text"))
    code, j = sim.kiosk("find", name="สมชาย")
    check("iPad: ฝากแล้ว ชื่อเดิมหาไม่เจออีก", j.get("result") == "none", f"{code} {j}")


SCENARIOS = [
    ("เส้นทางปกติ: จอง จ่าย ส่งของ รับของ", s_happy),
    ("ไรเดอร์ฝากที่ iPad ด้วยชื่อผู้รับ ไม่ใช้ Telegram", s_kiosk),
    ("กล่องเล็กใช้ประตูเล็ก", s_small_box),
    ("บัตรนักเรียนไม่ผ่าน", s_bad_student_id),
    ("สลิปไม่ผ่าน ยอดไม่พอ ใช้ซ้ำ", s_bad_slips),
    ("ไรเดอร์ที่ยังไม่มีสิทธิ์", s_rider_rules),
    ("บัตรไรเดอร์ไม่ผ่าน และแอดมินไม่อนุมัติ", s_rider_card_fail),
    ("ฉลากไม่ตรง อ่านไม่ออก ไม่มีเลขพัสดุ", s_labels),
    ("ความปลอดภัยของตู้", s_cabinet_safety),
    ("ไรเดอร์ปิดประตูโดยไม่ใส่ของ", s_empty_drop),
    ("เปิดแล้วไม่หยิบของ แล้วเปิดใหม่", s_not_taken),
    ("ประตูเปิดค้าง มอเตอร์ปิดเอง", s_auto_close),
    ("ค่าฝากหลัง 24 ชม. และจ่ายต่อเวลา", s_fees),
    ("ไม่จ่ายค่าฝาก กล่องถูกปลดล็อก", s_abandon),
    ("แอดมินบังคับเปิดกล่อง", s_force_open),
    ("ส่งรูปฉลากช้าเกิน", s_label_late),
    ("ขนาดกล่องเทียบกับตู้จริง", s_box_sizes),
]


def main() -> int:
    global scenario
    proc = None
    url = args.url
    if not url:
        url = "http://127.0.0.1:4036"
        proc = subprocess.Popen([sys.executable, str(HERE / "sim.py"), "--port", "4036", "--api-port", "4037",
                                 "--run-dir", str(HERE / "run-test"), "--drop-ttl", "8", "--door-max", "8",
                                 "--weight-wait", "3"],
                                cwd=str(HERE), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    sim = Sim(url)
    try:
        end = time.time() + 60
        while time.time() < end:
            try:
                if sim.s.get(url + "/sim/ready", timeout=2).json()["ready"]:
                    break
            except requests.RequestException:
                pass
            time.sleep(0.5)
        else:
            print("simulator did not start")
            return 2
        for name, fn in SCENARIOS:
            if args.only and args.only not in name:
                continue
            scenario = name
            print(f"\n== {name}", flush=True)
            t0 = time.time()
            try:
                if fn is not s_box_sizes:
                    sim.reset()
                fn(sim)
            except StepFail as e:
                check("เดินขั้นตอนได้จนจบ", False, str(e))
            except requests.RequestException as e:
                check("ต่อ simulator ได้", False, str(e))
            print(f"  ({time.time() - t0:.0f} วินาที)", flush=True)
    finally:
        if proc:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(15)

    bad = [r for r in results if not r[2]]
    print(f"\nสรุป: ผ่าน {len(results) - len(bad)} / {len(results)} ข้อ")
    for sc, name, _, detail in bad:
        print(f"  FAIL  [{sc}] {name}" + (f": {detail}" if detail else ""))
    (HERE / "last-test.json").write_text(json.dumps(
        [dict(scenario=s, check=c, ok=o, detail=d) for s, c, o, d in results], ensure_ascii=False, indent=1))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
