"""Admin-only actions. Every call needs the X-Admin-Key header to match ADMIN_API_KEY
(empty key = these endpoints are off)."""

import asyncio
import json

from fastapi import APIRouter, Header, HTTPException

from .. import config, db, doors

router = APIRouter(prefix="/admin", tags=["admin"])


def _check(key: str | None) -> None:
    if not config.ADMIN_API_KEY or key != config.ADMIN_API_KEY:
        raise HTTPException(403, "admin key missing or wrong")


@router.post("/boxes/{label}/open")
async def force_open(label: str, x_admin_key: str | None = Header(default=None)):
    """Force a box open (stuck parcel, wrong item, repair). The box keeps its status;
    the door session still auto-closes after the limit and logs the weight change."""
    _check(x_admin_key)
    box = db.db().execute("SELECT * FROM boxes WHERE label = ?", (label,)).fetchone()
    if box is None:
        raise HTTPException(404, "no such box")
    db.log_event("admin_force_open", json.dumps({"box": label, "status": box["status"]}))

    async def _session():
        result = await doors.run(label)
        if box["status"] == "FAULT" and result.closed:
            with db.LOCK:
                db.db().execute("UPDATE boxes SET status=? WHERE id=?",
                                ("STORED" if _has_stored(box["id"]) else "FREE", box["id"]))
                db.db().commit()
        db.log_event("admin_force_open_done", json.dumps(
            {"box": label, "closed": result.closed, "auto_closed": result.auto_closed, "grams": result.grams}))

    asyncio.create_task(_session())
    return {"box": label, "status": "OPENING"}


def _has_stored(box_id: int) -> bool:
    return db.db().execute(
        "SELECT 1 FROM reservations WHERE box_id=? AND status='STORED'", (box_id,)).fetchone() is not None
