"""Internal JSON endpoint for the optional StreamFlow Docker helper."""

from concurrent.futures import ThreadPoolExecutor
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import socket
import time

from actions import Controller, Receipts, WORKERS, parse, targets
from engine import Engine


CONFIG = Path("/etc/streamflow-helper")
DATABASE = Path("/var/lib/streamflow-helper/receipts.sqlite3")
MAX_REQUEST = 2048


def _read(name, limit):
    with (CONFIG / name).open("rb") as source:
        value = source.read(limit + 1)
    if len(value) > limit:
        raise ValueError()
    return value


def read_targets():
    return targets(_read("targets.json", 65536))


def read_token():
    token = _read("token", 4098).rstrip(b"\r\n")
    if not re.fullmatch(rb"[!-~]{32,4096}", token):
        raise ValueError()
    return token


def _header(headers, field):
    values = headers.get_all(field, [])
    return values[0] if len(values) == 1 else ""


def action(path, headers, body, controller):
    if path != "/v1/action":
        return 404, "failed"
    try:
        secret = read_token()
    except Exception:
        return 503, "failed"
    supplied = _header(headers, "Authorization").encode("latin-1")
    if not hmac.compare_digest(b"Bearer " + secret, supplied):
        return 401, "failed"
    length = _header(headers, "Content-Length")
    content_type = _header(headers, "Content-Type")
    if ("Transfer-Encoding" in headers or "Content-Encoding" in headers or "Origin" in headers
            or not re.fullmatch(r"application/json(?:\s*;\s*charset=utf-8)?", content_type, re.I)
            or not re.fullmatch(r"[1-9][0-9]{0,3}", length) or int(length) > MAX_REQUEST):
        return 400, "failed"
    try:
        raw = body.read(int(length))
        if len(raw) != int(length):
            raise ValueError()
        data = parse(raw, time.time())
    except (ValueError, RecursionError, OSError):
        return 400, "failed"
    return 200, controller.handle(data)


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *_):
        # Never log requests, URLs, credentials or Docker replies.
        pass

    def send_error(self, code, message=None, explain=None):
        self._reply(code, "failed")

    def _reply(self, status, state):
        self.close_connection = True
        payload = json.dumps({"state": state}).encode()
        self.send_response_only(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def do_POST(self):
        # BaseHTTPRequestHandler normalizes leading slashes in self.path.
        status, state = action(self.requestline.split()[1], self.headers, self.rfile, self.server.controller)
        self._reply(status, state)


class Server(HTTPServer):
    def handle_error(self, request, client_address):
        # Even malformed requests and disconnected clients stay out of logs.
        pass


def main():
    os.umask(0o077)
    read_token()
    read_targets()
    engine = Engine(socket.gethostname())
    with Server(("0.0.0.0", 8787), Handler) as server, ThreadPoolExecutor(max_workers=WORKERS) as pool:
        server.controller = Controller(engine, Receipts(DATABASE), read_targets, pool.submit)
        server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Helper unavailable. Check mounted configuration, volume and Docker access.") from None
