# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""An invented web push service for the browser tests (LUM-933). Test stacks only.

Core sends to it instead of to a browser maker's push service:

    POST   /<address>   a notification: 201, or 410 when that address is gone (RFC 8030)
    DELETE /<address>   the browser gave up its subscription: the address is gone from now on
    GET    /            every POST so far, as [{"address": "...", "status": 201}, ...]

It keeps everything in memory and never looks at the encrypted message.
"""

import json
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer

received: list[dict] = []
gone: set[str] = set()


class Handler(BaseHTTPRequestHandler):
    def _answer(self, status: int, body: bytes = b"") -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        address = self.path.lstrip("/")
        status = 410 if address in gone else 201
        received.append({"address": address, "status": status})
        self._answer(status)

    def do_DELETE(self) -> None:
        gone.add(self.path.lstrip("/"))
        self._answer(204)

    def do_GET(self) -> None:
        self._answer(200, json.dumps(received).encode())

    def log_message(self, *args) -> None:
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
