#!/usr/bin/env python3
"""Reference proxy-mode backend for the ndj SDK.

Run:
    NDJ_TEST_PK=pk_xxx NDJ_TEST_SK=sk_xxx python3 forwarder.py

Optional env:
    NDJ_UPSTREAM     (default http://127.0.0.1:8080)
    NDJ_HANDLE_KEY   (base64url of 32 bytes; auto-generated if missing)
    NDJ_LISTEN_PORT  (default 9000)
    NDJ_USER         (hard-coded label attached to every session)

What this does:
    GET  /ndj.js          → pipes ndj.js from the upstream server
    GET  /                → tiny demo page that loads /ndj.js
    POST /session_start   → injects X-NDJ-Site-Key + X-NDJ-Attrs, wraps the
                            returned ndj_token into an opaque AEAD handle
    POST /chunk           → AEAD-decrypts handle from Authorization, swaps in
                            the real ndj_token, forwards body verbatim
    POST /session_end     → same as /chunk

Stateless: one master key + the upstream's pk/sk in env. No session storage,
no Redis, restart-safe.

Requires:  pip install cryptography
"""

import base64
import http.client
import http.server
import json
import os
import secrets
import sys
from urllib.parse import urlparse

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


# ---- Config ----

UPSTREAM = urlparse(os.environ.get("NDJ_UPSTREAM", "http://127.0.0.1:8080"))
PK   = os.environ.get("NDJ_TEST_PK") or sys.exit("NDJ_TEST_PK is required")
SK   = os.environ.get("NDJ_TEST_SK") or sys.exit("NDJ_TEST_SK is required")
USER = os.environ.get("NDJ_USER", "")
PORT = int(os.environ.get("NDJ_LISTEN_PORT", "9000"))

if "NDJ_HANDLE_KEY" in os.environ:
    KEY = base64.urlsafe_b64decode(os.environ["NDJ_HANDLE_KEY"])
else:
    KEY = secrets.token_bytes(32)
    print("[forwarder] NDJ_HANDLE_KEY not set; using ephemeral key "
          "(handles invalid after restart)", file=sys.stderr)

assert len(KEY) == 32, "NDJ_HANDLE_KEY must decode to 32 bytes"
AEAD = AESGCM(KEY)


# ---- Handle wrap / unwrap ----

def wrap(token: str) -> str:
    nonce = secrets.token_bytes(12)
    ct = AEAD.encrypt(nonce, token.encode(), None)
    return base64.urlsafe_b64encode(nonce + ct).rstrip(b"=").decode()

def unwrap(handle: str) -> str:
    raw = base64.urlsafe_b64decode(handle + "=" * (-len(handle) % 4))
    return AEAD.decrypt(raw[:12], raw[12:], None).decode()


# ---- Upstream call ----

def upstream(method: str, path: str, headers: dict, body: bytes = b"") -> tuple:
    cls = http.client.HTTPSConnection if UPSTREAM.scheme == "https" else http.client.HTTPConnection
    conn = cls(UPSTREAM.hostname, UPSTREAM.port)
    try:
        conn.request(method, path, body=body, headers=headers)
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


# ---- Demo page ----

STATIC_DIR = os.path.dirname(os.path.abspath(__file__))

with open(os.path.join(STATIC_DIR, "commerce.html"), "rb") as _f:
    DEMO_PAGE = _f.read()


# ---- HTTP handler ----

class Forwarder(http.server.BaseHTTPRequestHandler):

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (self.address_string(), fmt % args))

    def _send(self, status: int, content_type: str, body: bytes = b""):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_json(self, status: int, obj):
        self._send(status, "application/json", json.dumps(obj).encode())

    def _read_body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _bearer(self) -> str:
        auth = self.headers.get("Authorization", "")
        return auth[7:] if auth.startswith("Bearer ") else ""

    # ---- Routes ----

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            return self._send(200, "text/html", DEMO_PAGE)
        if path == "/ndj.js":
            status, body = upstream("GET", "/ndj.js", {})
            return self._send(status, "application/javascript", body)
        return self._send_json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/ndj/session_start": return self._session_start()
        if path == "/ndj/chunk":         return self._proxied("/ndj/chunk")
        if path == "/ndj/session_end":   return self._proxied("/ndj/session_end")
        return self._send_json(404, {"error": "not found"})

    def _session_start(self):
        body = self._read_body()
        headers = {
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(body)),
            "X-NDJ-Site-Key": PK,
        }
        if USER:
            headers["X-NDJ-Attrs"] = json.dumps({"user": USER})
        status, raw = upstream("POST", "/ndj/session_start", headers, body)
        if status != 200:
            return self._send(status, "application/json", raw)
        ndj_token = json.loads(raw)["token"]
        self._send_json(200, {"token": wrap(ndj_token)})

    def _proxied(self, path: str):
        try:
            ndj_token = unwrap(self._bearer())
        except Exception:
            return self._send_json(401, {"error": "invalid handle"})
        body = self._read_body()
        status, raw = upstream("POST", path, {
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(body)),
            "Authorization": f"Bearer {ndj_token}",
        }, body)
        self._send(status, "application/json", raw)


# ---- Run ----

if __name__ == "__main__":
    print(f"[forwarder] listening on http://127.0.0.1:{PORT}")
    print(f"[forwarder] upstream={UPSTREAM.geturl()} pk={PK[:12]}... user={USER or '(none)'}")
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Forwarder).serve_forever()
