# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A stand-in for Lumogis Core's speaker route, for the Home Assistant fixture (LUM-907).

The component test needs Home Assistant to decide which sentences reach the agent
and what it sends. This stub is the agent: it records the body of each
``POST /api/v1/house/conversation`` and answers a fixed sentence. It runs on the
fixture's internal network, next to Home Assistant, with no host port.

Test-only routes (outside Lumogis's API):

* ``GET  /api/stub/requests``  the recorded request bodies, oldest first
* ``GET  /api/stub/authorization``  the conversation route's last ``Authorization`` value
* ``POST /api/stub/reset``     forget them and answer again
* ``POST /api/stub/down``      answer 503 on the Lumogis routes until reset
"""

from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from typing import Any

CONVERSE = "/api/v1/house/conversation"
CHECK = "/api/v1/house/speaker/check"
CONTRACT = 1
MAX_BODY = 64 * 1024


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self.authorization: str | None = None
        self.down = False

    def reset(self) -> None:
        with self.lock:
            self.requests.clear()
            self.authorization = None
            self.down = False


def make_handler(state: State) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args: object) -> None:  # quiet
            return

        def _send(self, status: int, body: Any) -> None:
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _authorised(self) -> bool:
            return self.headers.get("Authorization", "").startswith("Bearer lspk_")

        def _body(self) -> bytes:
            n = min(int(self.headers.get("Content-Length") or 0), MAX_BODY)
            return self.rfile.read(n) if n else b""

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/api/stub/requests":
                with state.lock:
                    return self._send(200, list(state.requests))
            if self.path == "/api/stub/authorization":
                with state.lock:
                    return self._send(200, {"authorization": state.authorization})
            if self.path == CHECK:
                if state.down:
                    return self._send(503, {"error": "unavailable"})
                if not self._authorised():
                    return self._send(401, {"error": "speaker_token_required"})
                return self._send(200, {"contract": CONTRACT})
            self._send(404, {"error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            raw = self._body()
            if self.path == "/api/stub/reset":
                state.reset()
                return self._send(200, {"ok": True})
            if self.path == "/api/stub/down":
                state.down = True
                return self._send(200, {"ok": True})
            if self.path == CONVERSE:
                if state.down:
                    return self._send(503, {"error": "unavailable"})
                if not self._authorised():
                    return self._send(401, {"error": "speaker_token_required"})
                try:
                    body = json.loads(raw)
                except ValueError:
                    return self._send(422, {"error": "bad_json"})
                with state.lock:
                    state.requests.append(body if isinstance(body, dict) else {"_": body})
                    state.authorization = self.headers.get("Authorization")
                cid = body.get("conversation_id") if isinstance(body, dict) else None
                return self._send(
                    200,
                    {
                        "speech": "stub answer",
                        "continue_conversation": False,
                        "conversation_id": cid,
                    },
                )
            self._send(404, {"error": "not_found"})

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=5100)
    parser.add_argument("--host", default="0.0.0.0")  # noqa: S104 - internal test network
    args = parser.parse_args(argv)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(State()))
    print(f"[lumogis-stub] listening on {args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
