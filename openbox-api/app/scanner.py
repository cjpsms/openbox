"""The scan point (cam2) has two modes, set by what someone asked for in a bot (cj, 2026-12-02):

    drop    a rider sent /drop: wait for a parcel label, its photo goes to Claude vision
    pickup  a customer pressed "รับของ": wait for a pickup QR, read here with OpenCV (no AI)

There is one camera, so only one mode at a time; asking while the other mode is running is refused
with Busy. Pickup mode stays on for PICKUP_SCAN_WINDOW_SECONDS or until a valid QR opens a box.
"""

import asyncio
import logging
import time

from . import camera, config, db

logger = logging.getLogger("openbox.scanner")


class Busy(Exception):
    pass


_mode: str | None = None
_until = 0.0
_task: asyncio.Task | None = None


def state() -> dict:
    return {"mode": _mode, "seconds_left": max(0, round(_until - time.time())) if _mode else 0}


def begin_drop(seconds: float) -> None:
    global _mode, _until
    if _mode is not None:
        raise Busy(_mode)
    _mode, _until = "drop", time.time() + seconds


def end_drop() -> None:
    global _mode
    if _mode == "drop":
        _mode = None


def start_pickup_window() -> None:
    """Turn on pickup mode (or keep it on longer if it already is)."""
    global _mode, _until, _task
    if _mode == "drop":
        raise Busy("drop")
    _until = time.time() + config.PICKUP_SCAN_WINDOW_SECONDS
    if _mode == "pickup" and _task and not _task.done():
        return
    _mode = "pickup"
    _task = asyncio.create_task(_pickup_loop())


def _check_code(text: str) -> bool:
    """Called for every QR the camera reads. True only for a code that may open a box now."""
    from .routers import reservations
    ok, why = reservations.pickup_code_ok(text)
    if not ok:
        db.log_event("pickup_qr_refused", '{"reason": "%s"}' % why)
        logger.info("pickup QR refused: %s", why)
    return ok


async def _pickup_loop() -> None:
    global _mode
    from .routers import reservations
    try:
        while _mode == "pickup":
            left = _until - time.time()
            if left <= 0:
                break
            try:
                code = await camera.wait_for_qr(left, _check_code)
            except camera.ScannerTimeout:
                continue                     # the window may have been extended meanwhile
            except RuntimeError as e:
                logger.error("pickup scan failed: %s", e)
                db.log_event("pickup_scan_error", '{"error": "%s"}' % str(e).replace('"', "'"))
                break
            _mode = None                     # free the scan point before the door session
            await reservations.open_for_pickup(code)
            return
    finally:
        if _mode == "pickup":
            _mode = None
