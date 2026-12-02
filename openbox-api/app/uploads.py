"""Saving uploaded photos under MEDIA_DIR (one helper for every router)."""

import uuid

from . import config


def save_upload(upload_bytes: bytes, subdir: str, suffix: str = ".jpg") -> str:
    path = config.MEDIA_DIR / subdir / f"{uuid.uuid4().hex}{suffix}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(upload_bytes)
    return str(path)
