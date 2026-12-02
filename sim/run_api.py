"""Run the real openbox-api inside the simulator (started by sim.py with openbox-api's own venv).

Only the edges are swapped, the routers, DB and serial code are the real ones:
  - Claude vision -> the answer the simulator wrote into the photo itself (no AI is called)
  - SlipOK -> same, from the slip photo
  - the scan point camera -> drop mode waits for a label, pickup mode for a QR held up in the simulator
    (the QR is a real PNG, read here with the api's own OpenCV decoder)
  - the clock -> can be moved forward from the simulator (POST /sim-clock) to test the storage fee rules
  - Telegram push -> the simulator's fake Telegram server
  - STM32 -> the simulator's pseudo-terminal, opened with pyserial like the real USB port
  - DB and media -> sim/run/, never the real openbox.db
"""

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, required=True)
ap.add_argument("--sim", required=True)            # http://127.0.0.1:<sim port>
ap.add_argument("--serial", required=True)         # pty path of the simulated STM32
ap.add_argument("--run-dir", required=True)
ap.add_argument("--drop-ttl", type=int, default=300)
ap.add_argument("--door-max", type=float, default=600)
ap.add_argument("--weight-wait", type=float, default=8)
ap.add_argument("--scan-window", type=float, default=600)
ap.add_argument("--fee-check", type=float, default=2)
args = ap.parse_args()

OPENBOX = Path(__file__).resolve().parent.parent
os.environ.update({
    "STM32_SERIAL_PORT": args.serial,
    "CAM1_INDEX": "-1",
    "CAM2_INDEX": "-1",
    "VISION_BACKEND": "cli",
    "TELEGRAM_BOT_TOKEN": "1111111111:SIM-customer-bot",
    "COURIER_BOT_TOKEN": "2222222222:SIM-courier-bot",
    "SLIPOK_API_KEY": "sim",
    "SLIPOK_API_URL": args.sim + "/no-slipok",
    "DROP_SESSION_TTL_SECONDS": str(args.drop_ttl),
    "DOOR_OPEN_MAX_SECONDS": str(args.door_max),
    "WEIGHT_WAIT_SECONDS": str(args.weight_wait),
    "PICKUP_SCAN_WINDOW_SECONDS": str(args.scan_window),
    "FEE_CHECK_SECONDS": str(args.fee_check),
    "ADMIN_API_KEY": "sim-admin",
})
sys.path.insert(0, str(OPENBOX / "openbox-api"))

import requests  # noqa: E402

from app import config  # noqa: E402

run = Path(args.run_dir)
config.DB_PATH = run / "openbox.db"
config.MEDIA_DIR = run / "media"

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from app import camera, clock, main, slipok, telegram_push, vision  # noqa: E402

SIM = args.sim


def read_photo(path: str) -> dict:
    """The simulator hides what the photo 'shows' in a JPEG comment segment."""
    b = Path(path).read_bytes()
    i = b.find(b"\xff\xfe")
    if i < 0:
        return {"sim": "other", "ok": False}
    n = int.from_bytes(b[i + 2:i + 4], "big")
    return json.loads(b[i + 4:i + 2 + n].decode())


# ---------------------------------------------------------------- vision (no AI)
def _vision_answer(kind: str, d: dict) -> dict:
    ok = d.get("ok", False) and d.get("sim") == {"student_id": "student_id", "card": "rider_card",
                                                  "order": "order", "label": "label"}[kind]
    no = "อ่านไม่ออก (ตัวจำลองตั้งให้ไม่ผ่าน)" if d.get("sim") != "other" else "รูปนี้ไม่ใช่สิ่งที่ต้องการ (ตัวจำลอง)"
    if kind == "student_id":
        return {"is_student_id": ok, "name": d.get("name") if ok else None,
                "student_code": d.get("code") if ok else None, "reason": None if ok else no}
    if kind == "card":
        return {"is_employee_card": ok, "confidence": 0.9 if ok else 0.2, "company": d.get("company") if ok else None,
                "name": d.get("name") if ok else None, "employee_id": d.get("employee_id") if ok else None,
                "has_photo": ok, "red_flags": [], "reason": None if ok else no}
    if kind == "order":
        keys = ("platform", "order_id", "shop", "recipient_name", "tracking_no")
        return {"is_order_screenshot": ok, **{k: (d.get(k) or None) if ok else None for k in keys},
                "reason": None if ok else no}
    keys = ("recipient_name", "phone_last4", "tracking_no", "carrier")
    return {"is_parcel_label": ok, **{k: (d.get(k) or None) if ok else None for k in keys},
            "reason": None if ok else no}


KIND = {vision.STUDENT_ID_PROMPT: "student_id", vision.EMPLOYEE_CARD_PROMPT: "card",
        vision.ORDER_SCREENSHOT_PROMPT: "order", vision.PARCEL_LABEL_PROMPT: "label"}


async def sim_extract_json(image_path: str, prompt_template: str) -> dict:
    kind = KIND[prompt_template]
    await asyncio.sleep(1.0)                                  # the real call takes a few seconds
    result = _vision_answer(kind, read_photo(image_path))
    _note("vision", {"kind": kind, "result": result})
    return result


vision.extract_json = sim_extract_json


# ---------------------------------------------------------------- SlipOK (no network)
def sim_check_slip(image_path: str, expected_amount: float | None = None) -> tuple[int, dict]:
    d = read_photo(image_path)
    if d.get("sim") == "slip" and d.get("ok"):
        body = {"success": True, "data": {"amount": d.get("amount"), "transRef": d.get("ref")}}
        code = 200
    else:
        body = {"success": False, "message": "สลิปไม่ผ่าน (ตัวจำลองตั้งให้ไม่ผ่าน)"}
        code = 400
    _note("slipok", {"status": code, "body": body})
    return code, body


slipok.check_slip = sim_check_slip


# ---------------------------------------------------------------- the scan point camera
def _wait_label(save_path: Path, timeout_seconds: int) -> Path:
    r = requests.post(SIM + "/sim/scanner/arm", json={"mode": "drop", "timeout": timeout_seconds},
                      timeout=timeout_seconds + 30).json()
    if r.get("timeout"):
        raise camera.ScannerTimeout("no parcel label detected within timeout")
    save_path.parent.mkdir(parents=True, exist_ok=True)
    save_path.write_bytes(bytes.fromhex(r["jpeg_hex"]))
    return save_path


async def sim_capture_label_photo(save_path: Path, timeout_seconds: int = 60) -> Path:
    return await asyncio.to_thread(_wait_label, save_path, timeout_seconds)


def _wait_qr(timeout_seconds: float, accept) -> str:
    deadline = time.time() + timeout_seconds
    while True:
        left = deadline - time.time()
        if left <= 0.2:
            raise camera.ScannerTimeout("no valid pickup QR within timeout")
        r = requests.post(SIM + "/sim/scanner/arm", json={"mode": "pickup", "timeout": left},
                          timeout=left + 30).json()
        if r.get("timeout"):
            raise camera.ScannerTimeout("no valid pickup QR within timeout")
        img = cv2.imdecode(np.frombuffer(bytes.fromhex(r["png_hex"]), np.uint8), cv2.IMREAD_COLOR)
        text = camera.decode_qr(img)                      # the api's real decoder
        ok = bool(text) and accept(text)
        _note("qr", {"read": bool(text), "ok": ok})
        if ok:
            return text


async def sim_wait_for_qr(timeout_seconds: float, accept) -> str:
    return await asyncio.to_thread(_wait_qr, timeout_seconds, accept)


camera.capture_label_photo = sim_capture_label_photo
camera.wait_for_qr = sim_wait_for_qr


# ---------------------------------------------------------------- moving the clock (fee tests)
@main.app.post("/sim-clock")
async def sim_clock(body: dict):
    clock.OFFSET_SECONDS = float(body.get("offset", 0))
    return {"offset": clock.OFFSET_SECONDS, "now": clock.now().isoformat()}


@main.app.get("/sim-clock")
async def sim_clock_get():
    return {"offset": clock.OFFSET_SECONDS, "now": clock.now().isoformat()}


# ---------------------------------------------------------------- Telegram push -> fake Telegram
telegram_push.TELEGRAM_API = SIM + "/bot{token}/sendMessage"


def _note(kind: str, data: dict) -> None:
    try:
        requests.post(SIM + "/sim/note", json={"kind": kind, "data": data, "t": time.time()}, timeout=2)
    except requests.RequestException:
        pass


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(main.app, host="127.0.0.1", port=args.port, log_level="info")
