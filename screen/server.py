#!/usr/bin/env python3
"""Screen for the iPad on the cabinet: one page, /state, and the rider's drop-off, shared on the LAN.

The api only listens on 127.0.0.1, so this small server sits in front of it.
/state passes on just box number, size and status. /kiosk/find and /kiosk/open
(the rider types the recipient name, see openbox-api/app/routers/kiosk.py) need
SCREEN_KEY from ../.env, which only the cabinet iPad has in its address
(http://<pi>:8036/?k=<key>); without a key set the drop-off is switched off.

    python3 server.py            # 0.0.0.0:8036, api at http://127.0.0.1:4002
    SCREEN_PORT=8040 OPENBOX_API_BASE=http://127.0.0.1:4035 python3 server.py
"""

import hmac
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = os.environ.get("SCREEN_HOST", "0.0.0.0")
PORT = int(os.environ.get("SCREEN_PORT", "8036"))
API = os.environ.get("OPENBOX_API_BASE", "http://127.0.0.1:4002").rstrip("/")
PAGE = (Path(__file__).parent / "index.html").read_bytes()


def _env_file() -> dict:
    """KEY=VALUE lines of ../.env (the file every openbox part shares); environment wins."""
    out = {}
    f = Path(__file__).resolve().parent.parent / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


KEY = os.environ.get("SCREEN_KEY", _env_file().get("SCREEN_KEY", ""))


def state():
    with urllib.request.urlopen(API + "/boxes", timeout=3) as r:
        boxes = json.load(r)
    out = []
    for b in boxes:
        # labels are "box-1", "box-2": the door plates say ช่องที่ 1 / ช่องที่ 2
        n = str(b.get("label", "")).removeprefix("box-") or str(b.get("id"))
        out.append({"n": n, "size": b.get("size"), "status": b.get("status")})
    return {"boxes": out}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send(200, PAGE, "text/html; charset=utf-8")
        elif path == "/state":
            try:
                body, code = json.dumps(state()).encode(), 200
            except Exception as e:  # api down or restarting: the page shows it is offline
                body, code = json.dumps({"error": type(e).__name__}).encode(), 502
            self._send(code, body, "application/json")
        else:
            self._send(404, b"not found", "text/plain")

    do_HEAD = do_GET

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        target = {"/kiosk/find": "/kiosk/drop/find", "/kiosk/open": "/kiosk/drop/open"}.get(path)
        if target is None:
            return self._send(404, b"not found", "text/plain")
        given = self.headers.get("X-Screen-Key", "")
        if not KEY or not hmac.compare_digest(given.encode(), KEY.encode()):
            return self._send(403, json.dumps({"detail": "เครื่องนี้ไม่ได้รับอนุญาตให้เปิดช่อง"}).encode(),
                              "application/json")
        n = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(min(n, 4096)).decode("utf-8", "replace"))
        fields = {k: form[k][0] for k in ("name", "phone_last4", "reservation_id") if k in form}
        req = urllib.request.Request(API + target, data=urllib.parse.urlencode(fields).encode(), method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                code, body = r.status, r.read()
        except urllib.error.HTTPError as e:
            code, body = e.code, e.read()
        except Exception as e:
            code, body = 502, json.dumps({"detail": "ต่อระบบตู้ไม่ได้ ลองใหม่อีกครั้ง"}).encode()
        self._send(code, body, "application/json")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print(f"screen on http://{HOST}:{PORT}  (api {API}, drop-off {'on' if KEY else 'off: no SCREEN_KEY'})", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
