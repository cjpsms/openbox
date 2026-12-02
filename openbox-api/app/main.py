"""
openbox-api — the single standalone backend for the openbox smart locker.

Owns the DB, the HTTP API for customer-bot/rider-bot, the cameras, and
(later) the STM32 serial link — all in one process, per cj: "ไม่มี server
แยก... รันใน rpi เดี่ยวๆเลย". Runs on the dev laptop today (built-in
webcam as cam1), moves onto the RPi unchanged later (just different .env
values for camera indices / serial port).

Run: venv/bin/uvicorn app.main:app --host <config.HOST> --port <config.PORT>
(or just `venv/bin/python -m app.main`, see __main__ below)
"""

import asyncio
import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import camera, config, db, scanner, serial_link
from .routers import admin, boxes, customers, drop, reservations, riders

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger("openbox.main")

_fee_task: asyncio.Task | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _fee_task
    db.init_db()
    _recover_after_restart()
    serial_link.start()
    serial_link.add_handler(reservations.on_serial_line)
    serial_link.add_handler(_log_board_fault)
    _fee_task = asyncio.create_task(_fee_loop())
    logger.info(
        "openbox-api up — vision backend=%s, cam2=%s, stm32 simulated=%s",
        config.VISION_BACKEND, camera.cam2.enabled, serial_link.is_simulated(),
    )
    yield
    _fee_task.cancel()


app = FastAPI(title="openbox-api", lifespan=lifespan)

app.include_router(customers.router)
app.include_router(riders.router)
app.include_router(boxes.router)
app.include_router(reservations.router)
app.include_router(drop.router)
app.include_router(admin.router)


def _recover_after_restart() -> None:
    """The api was stopped in the middle of a door session (power cut, reboot). Nobody knows what
    happened at the door, so: a pickup goes back to STORED (the QR still works), a drop box is
    marked FAULT for an admin to check by hand, and unfinished drop sessions end."""
    con = db.db()
    with db.LOCK:
        picked = con.execute("SELECT id, box_id FROM reservations WHERE status='OPEN_FOR_PICKUP'").fetchall()
        for r in picked:
            con.execute("UPDATE reservations SET status='STORED' WHERE id=?", (r["id"],))
            con.execute("UPDATE boxes SET status='STORED' WHERE id=?", (r["box_id"],))
        dropped = con.execute("SELECT id, label FROM boxes WHERE status='OPEN_FOR_DROP'").fetchall()
        for b in dropped:
            # the parcel may or may not be inside: the admin opens it, takes anything out, the rider drops again
            con.execute("UPDATE boxes SET status='FAULT' WHERE id=?", (b["id"],))
            con.execute("UPDATE reservations SET box_id=NULL WHERE box_id=? AND status='WAITING_DROP'", (b["id"],))
        con.execute("UPDATE drop_sessions SET status='EXPIRED', note='api restarted' "
                    "WHERE status IN ('OPEN', 'MATCHED', 'MULTI_MATCH')")
        con.commit()
    if picked or dropped:
        db.log_event("recovered_after_restart", json.dumps(
            {"pickups_back_to_stored": [r["id"] for r in picked], "drop_boxes_fault": [b["label"] for b in dropped]}))


def _log_board_fault(line: str) -> None:
    """EV FAULT from the board (motor stalled, door forced open...) goes to the events table."""
    if line.startswith("EV FAULT"):
        logger.warning("STM32: %s", line)
        db.log_event("board_fault", json.dumps({"line": line}, ensure_ascii=False))


async def _fee_loop() -> None:
    while True:
        try:
            await reservations.fee_tick()
        except Exception:
            logger.exception("fee check failed")
        await asyncio.sleep(config.FEE_CHECK_SECONDS)


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "vision_backend": config.VISION_BACKEND,
        "cam1_enabled": camera.cam1.enabled,
        "cam2_enabled": camera.cam2.enabled,
        "stm32_simulated": serial_link.is_simulated(),
        "scanner": scanner.state(),
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, reload=False)
