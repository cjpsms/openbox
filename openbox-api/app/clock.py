"""One place for "now", so the late-fee and abandon rules can be tested by moving time forward
(the simulator sets OFFSET_SECONDS; it is 0 everywhere else)."""

from datetime import datetime, timedelta, timezone

OFFSET_SECONDS = 0.0


def now() -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=OFFSET_SECONDS)


def parse(iso: str | None) -> datetime | None:
    if not iso:
        return None
    t = datetime.fromisoformat(iso)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
