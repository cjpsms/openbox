"""
Camera control — runs standalone, in-process (no separate kiosk service;
per cj: "ไม่มี server แยก... รันใน rpi เดี่ยวๆเลย" — one app owns the
API, the DB, and the cameras).

cam1 (overhead, CCTV-style): frame-diff motion detection, is_present().
Not started or used since 2026-12-02.

There is no scan point camera (cam2) since 2026-12-04 (cj: "เอาออกเลย"): the rider sends the
label photo from the phone in the rider bot, and the customer opens the box from the customer bot.
"""

import logging
import threading
import time

import cv2

from . import config

logger = logging.getLogger("openbox.camera")

PRESENCE_WINDOW_SECONDS = 3.0


class Camera:
    def __init__(self, index: int, name: str):
        self.index = index
        self.name = name
        self.enabled = index >= 0
        self._cap: cv2.VideoCapture | None = None
        self._lock = threading.Lock()

    def _ensure_open(self) -> bool:
        if self._cap is not None and self._cap.isOpened():
            return True
        self._cap = cv2.VideoCapture(self.index)
        if not self._cap.isOpened():
            logger.warning("%s: could not open camera index %s", self.name, self.index)
            return False
        return True

    def read_frame(self):
        if not self.enabled:
            return None
        with self._lock:
            if not self._ensure_open():
                return None
            ok, frame = self._cap.read()
        return frame if ok else None

    def release(self) -> None:
        with self._lock:
            if self._cap is not None:
                self._cap.release()
                self._cap = None


cam1 = Camera(config.CAM1_INDEX, "cam1-overhead")

_cam1_thread: threading.Thread | None = None
_cam1_stop = threading.Event()
_presence_lock = threading.Lock()
_last_motion_ts = 0.0


def _mean_abs_diff(a, b) -> float:
    ga = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
    gb = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY)
    if ga.shape != gb.shape:
        return 0.0
    return float(cv2.absdiff(ga, gb).mean())


# ------------------------------------------------------------- cam1: motion

def start_cam1_motion_loop() -> None:
    global _cam1_thread
    if not cam1.enabled or not config.CAM1_MOTION_ENABLED:
        logger.info(
            "cam1 motion loop not started (index=%s, CAM1_MOTION_ENABLED=%s)",
            cam1.index, config.CAM1_MOTION_ENABLED,
        )
        return
    _cam1_stop.clear()
    _cam1_thread = threading.Thread(target=_cam1_loop, daemon=True, name="cam1-motion")
    _cam1_thread.start()
    logger.info("cam1 motion loop started on index %s", cam1.index)


def stop_cam1_motion_loop() -> None:
    _cam1_stop.set()
    cam1.release()


def _cam1_loop() -> None:
    global _last_motion_ts
    prev = cam1.read_frame()
    while not _cam1_stop.is_set():
        time.sleep(0.2)
        frame = cam1.read_frame()
        if frame is None or prev is None:
            prev = frame
            continue
        diff = _mean_abs_diff(prev, frame)
        prev = frame
        if diff > config.CAM1_MOTION_THRESHOLD:
            with _presence_lock:
                already_present = (time.time() - _last_motion_ts) < PRESENCE_WINDOW_SECONDS
                _last_motion_ts = time.time()
            if not already_present:
                from . import db
                db.log_event("cam1_motion_start")
                logger.info("cam1: motion detected (diff=%.1f)", diff)


def is_present() -> bool:
    """True if cam1 has seen motion in the last few seconds."""
    if not cam1.enabled:
        # No overhead camera configured (e.g. mid-dev) — don't block the
        # flow on a check we can't perform.
        return True
    with _presence_lock:
        return (time.time() - _last_motion_ts) < PRESENCE_WINDOW_SECONDS
