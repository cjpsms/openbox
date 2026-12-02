"""Storage fee rules (cj, 2026-12-02): the first FREE_STORAGE_HOURS after the parcel is stored are
free, then STORAGE_FEE_THB_PER_DAY a day, paid in advance (paying 20 baht at 5 a day adds 4 days).
A fee that is owed must be paid before the pickup QR opens the box. If the paid time runs out and
nothing is paid for ABANDON_AFTER_UNPAID_DAYS, the box is released (see main.py fee loop)."""

import math
from datetime import timedelta

from . import clock, config

DAY = timedelta(days=1)


def paid_until(res) -> "clock.datetime | None":
    t = clock.parse(res["paid_until"])
    if t is None and res["stored_at"]:
        t = clock.parse(res["stored_at"]) + timedelta(hours=config.FREE_STORAGE_HOURS)
    return t


def info(res, now=None) -> dict:
    now = now or clock.now()
    until = paid_until(res)
    if until is None:
        return {"paid_until": None, "owed_thb": 0.0, "overdue_days": 0, "abandon_at": None,
                "fee_per_day_thb": config.STORAGE_FEE_THB_PER_DAY}
    overdue_days = math.ceil((now - until) / DAY) if now > until else 0
    return {
        "paid_until": until.isoformat(),
        "owed_thb": overdue_days * config.STORAGE_FEE_THB_PER_DAY,
        "overdue_days": overdue_days,
        "abandon_at": (until + timedelta(days=config.ABANDON_AFTER_UNPAID_DAYS)).isoformat(),
        "fee_per_day_thb": config.STORAGE_FEE_THB_PER_DAY,
    }


def days_bought(amount_thb: float) -> int:
    return int(amount_thb // config.STORAGE_FEE_THB_PER_DAY)
