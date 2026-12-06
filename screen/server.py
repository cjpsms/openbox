#!/usr/bin/env python3
"""Screen for the iPad on the cabinet: one page plus /state, shared on the LAN.

The api only listens on 127.0.0.1, so this small server sits in front of it and
passes on just box number, size and status. Names, tracking numbers and
anything else in the database never leave the Pi through here.

    python3 server.py            # 0.0.0.0:8036, api at http://127.0.0.1:4002
    SCREEN_PORT=8040 OPENBOX_API_BASE=http://127.0.0.1:4035 python3 server.py
"""

import json
import os
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = os.environ.get("SCREEN_HOST", "0.0.0.0")
PORT = int(os.environ.get("SCREEN_PORT", "8036"))
API = os.environ.get("OPENBOX_API_BASE", "http://127.0.0.1:4002").rstrip("/")
PAGE = (Path(__file__).parent / "index.html").read_bytes()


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

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print(f"screen on http://{HOST}:{PORT}  (api {API})", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
