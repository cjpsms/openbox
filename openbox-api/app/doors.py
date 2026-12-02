"""One door session, used by drop, pickup and the admin force-open.

Open the door, wait for it to be shut. If it is still open after DOOR_OPEN_MAX_SECONDS the motor
shuts it (CLOSE). Once shut and latched, read the weight change the board reports; no report means
the weight did not change. The result says what happened; the caller decides what it means.
"""

import logging
from dataclasses import dataclass

from . import config, serial_link

logger = logging.getLogger("openbox.doors")


@dataclass
class DoorResult:
    closed: bool          # shut (and latched) in the end
    auto_closed: bool     # the motor had to shut it after the time limit
    grams: float          # weight change while it was open (+ put in, - taken out)

    @property
    def put_in(self) -> bool:
        return self.grams >= config.WEIGHT_MIN_G

    @property
    def taken_out(self) -> bool:
        return self.grams <= -config.WEIGHT_MIN_G


async def run(box_label: str, send_open: bool = True) -> DoorResult:
    """Never raises: a serial error counts as "the door did not shut", so callers mark the box FAULT."""
    try:
        return await _run(box_label, send_open)
    except Exception:
        logger.exception("door session for %s failed", box_label)
        return DoorResult(closed=False, auto_closed=False, grams=0.0)


async def _run(box_label: str, send_open: bool) -> DoorResult:
    n = serial_link.box_number(box_label)
    is_closed = lambda line: line == f"EV DOOR {n} CLOSED"
    with serial_link.listen() as ln:
        if send_open:
            await serial_link.open_box(box_label)
        closed = await ln.wait_for(is_closed, config.DOOR_OPEN_MAX_SECONDS) is not None
        auto = False
        if not closed:
            auto = True
            logger.info("%s still open after %ss, motor shuts it", box_label, config.DOOR_OPEN_MAX_SECONDS)
            await serial_link.close_box(box_label)
            closed = await ln.wait_for(is_closed, config.DOOR_CLOSE_TIMEOUT_SECONDS) is not None
        grams = 0.0
        if closed:
            line = await ln.wait_for(lambda l: l.startswith(f"EV WEIGHT {n} "), config.WEIGHT_WAIT_SECONDS)
            if line:
                try:
                    grams = float(line.split()[3])
                except (IndexError, ValueError):
                    logger.warning("bad weight line %r", line)
    return DoorResult(closed=closed, auto_closed=auto, grams=grams)
