"""
Fire-and-forget push messages to a customer/rider's Telegram chat, so
the api can notify someone the moment something happens server-side
(item stored, box ready for pickup) instead of the bots having to poll.

Uses the same bot tokens the bots themselves use (shared ../.env) — a
Telegram chat_id equals the user's tg_user_id for a private chat, so no
extra mapping table is needed.
"""

import logging
import os
from concurrent.futures import ThreadPoolExecutor

import requests

logger = logging.getLogger("openbox.telegram_push")

TELEGRAM_API = "https://api.telegram.org/bot{token}/{method}"

# pushes are called from async routes and the fee loop; a slow Telegram must not stall the api,
# so they go out from one worker thread (one thread keeps them in order)
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tg-push")


def _send(token: str | None, tg_user_id: int, text: str) -> None:
    if not token:
        logger.warning("no bot token configured — cannot push to %s: %s", tg_user_id, text)
        return
    try:
        resp = requests.post(
            TELEGRAM_API.format(token=token, method="sendMessage"),
            json={"chat_id": tg_user_id, "text": text},
            timeout=10,
        )
        if not resp.ok:
            logger.warning("telegram push to %s failed: %s %s", tg_user_id, resp.status_code, resp.text)
    except requests.RequestException as e:
        logger.warning("telegram push to %s failed: %s", tg_user_id, e)


def push_to_customer(tg_user_id: int, text: str) -> None:
    _worker.submit(_send, os.environ.get("TELEGRAM_BOT_TOKEN"), tg_user_id, text)


def push_to_rider(tg_user_id: int, text: str) -> None:
    _worker.submit(_send, os.environ.get("COURIER_BOT_TOKEN"), tg_user_id, text)


def _send_photo(token: str | None, tg_user_id: int, path: str, caption: str) -> None:
    if not token:
        logger.warning("no bot token configured — cannot send a photo to %s", tg_user_id)
        return
    try:
        with open(path, "rb") as f:
            resp = requests.post(
                TELEGRAM_API.format(token=token, method="sendPhoto"),
                data={"chat_id": tg_user_id, "caption": caption},
                files={"photo": ("label.jpg", f, "image/jpeg")},
                timeout=30,
            )
        if not resp.ok:
            logger.warning("telegram photo to %s failed: %s %s", tg_user_id, resp.status_code, resp.text)
            _send(token, tg_user_id, caption)        # the text still has to reach them
    except (OSError, requests.RequestException) as e:
        logger.warning("telegram photo to %s failed: %s", tg_user_id, e)
        _send(token, tg_user_id, caption)


def push_photo_to_customer(tg_user_id: int, path: str, caption: str) -> None:
    _worker.submit(_send_photo, os.environ.get("TELEGRAM_BOT_TOKEN"), tg_user_id, path, caption)
