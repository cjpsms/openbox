"""
STM32 serial link: protocol client only (the firmware is not written yet).

One background thread reads every line from the board and hands it to all current listeners, so
several door sessions (and the abandoned-box watcher) can wait for events at the same time without
stealing lines from each other.

When STM32_SERIAL_PORT is unset, or the port can't be opened, the board is SIMULATED here (clearly
logged as [simulated]): OPEN makes the door open, shut 3 s later and report a weight change that
puts an item in an empty box or takes it out of a full one.

Protocol (proposal for the firmware, from the 2026-09-04 hardware plan plus the 2026-12 additions):
    RPi -> STM32:  OPEN <n>    unlock, kick the door open (solenoid + motor)
                   CLOSE <n>   motor turns an open door shut, then it latches as usual
                   UNLOCK <n>  lock arm down and stays down: the door is free (released box)
                   LOCK <n>    back to normal: arm up once the door is shut
                   STATUS | TARE <n> | PING
    STM32 -> RPi:  OK | PONG | EV FAULT <msg>
                   EV DOOR <n> OPEN       the door left the limit switch
                   EV DOOR <n> CLOSED     the door is shut (and latched, unless UNLOCKed)
                   EV WEIGHT <n> <grams>  after the door shut: weight change since it opened,
                                          only sent when the change is big enough to matter
"""

import asyncio
import logging
import threading

from . import config

logger = logging.getLogger("openbox.stm32")

_serial = None
_simulated = True
_write_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None
_listeners: set["Listener"] = set()
_handlers: list = []                 # callables run for every line (in the event loop)
_sim_has_item: dict[int, bool] = {}


def _try_open_serial() -> None:
    global _serial, _simulated
    if not config.STM32_SERIAL_PORT:
        logger.info("STM32_SERIAL_PORT not set — running in SIMULATED mode")
        _simulated = True
        return
    try:
        import serial  # pyserial

        _serial = serial.Serial(config.STM32_SERIAL_PORT, config.STM32_BAUD, timeout=1)
        _simulated = False
        logger.info("STM32 serial link open on %s @ %s baud", config.STM32_SERIAL_PORT, config.STM32_BAUD)
    except Exception as e:
        logger.warning(
            "could not open STM32 serial port %s (%s) — falling back to SIMULATED mode",
            config.STM32_SERIAL_PORT, e,
        )
        _simulated = True


_try_open_serial()


def is_simulated() -> bool:
    return _simulated


def box_number(box_label: str) -> int:
    """'box-1' -> 1"""
    return int(box_label.rsplit("-", 1)[-1])


# ------------------------------------------------------------------ listeners
class Listener:
    """Collects every line that arrives while it is open. Open it BEFORE sending the command
    whose answer you wait for, so nothing is missed."""

    def __init__(self):
        self.queue: asyncio.Queue[str] = asyncio.Queue()

    async def wait_for(self, match, timeout: float) -> str | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            left = deadline - loop.time()
            if left <= 0:
                return None
            try:
                line = await asyncio.wait_for(self.queue.get(), left)
            except asyncio.TimeoutError:
                return None
            if match(line):
                return line

    def __enter__(self):
        _listeners.add(self)
        return self

    def __exit__(self, *exc):
        _listeners.discard(self)


def listen() -> Listener:
    return Listener()


def add_handler(fn) -> None:
    """fn(line) is called in the event loop for every line from the board."""
    _handlers.append(fn)


def _dispatch(line: str) -> None:
    for ln in list(_listeners):
        ln.queue.put_nowait(line)
    for fn in _handlers:
        try:
            fn(line)
        except Exception:
            logger.exception("serial handler failed on %r", line)


def _reader() -> None:
    global _serial
    while True:
        try:
            raw = _serial.readline()
        except Exception as e:
            # cable pulled or board reset: keep trying to open the port again instead of going deaf
            logger.error("serial read failed: %s, reopening in 2 s", e)
            import time
            time.sleep(2)
            try:
                import serial  # pyserial

                with _write_lock:
                    _serial = serial.Serial(config.STM32_SERIAL_PORT, config.STM32_BAUD, timeout=1)
                logger.info("STM32 serial port reopened")
            except Exception:
                pass
            continue
        text = raw.decode(errors="replace").strip()
        if text and _loop is not None:
            _loop.call_soon_threadsafe(_dispatch, text)


def start() -> None:
    """Call once from the app's startup, inside the running event loop."""
    global _loop
    _loop = asyncio.get_running_loop()
    if not _simulated:
        threading.Thread(target=_reader, daemon=True, name="stm32-reader").start()


# ------------------------------------------------------------------ commands
async def send(command: str) -> None:
    if _simulated:
        _simulate(command)
        return

    def _write():
        with _write_lock:
            _serial.write((command + "\n").encode())
            _serial.flush()

    await asyncio.get_running_loop().run_in_executor(None, _write)


async def open_box(box_label: str) -> None:
    await send(f"OPEN {box_number(box_label)}")


async def close_box(box_label: str) -> None:
    await send(f"CLOSE {box_number(box_label)}")


async def unlock_box(box_label: str) -> None:
    await send(f"UNLOCK {box_number(box_label)}")


async def lock_box(box_label: str) -> None:
    await send(f"LOCK {box_number(box_label)}")


def _simulate(command: str) -> None:
    logger.info("[simulated] %s (no STM32 firmware yet)", command)
    parts = command.split()
    if parts[0] != "OPEN" or _loop is None:
        return
    n = int(parts[1])
    had = _sim_has_item.get(n, False)
    _sim_has_item[n] = not had
    _loop.call_later(0.5, _dispatch, f"EV DOOR {n} OPEN")
    _loop.call_later(3.0, _dispatch, f"EV DOOR {n} CLOSED")
    _loop.call_later(3.8, _dispatch, f"EV WEIGHT {n} {-500 if had else 500}")
