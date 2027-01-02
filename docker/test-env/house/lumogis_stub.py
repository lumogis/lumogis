# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A stand-in for Lumogis Core's speaker routes, for the Home Assistant fixture (LUM-907).

The component test needs Home Assistant to decide which sentences reach the agent
and what it sends. This stub is the agent: it records the body of each
``POST /api/v1/house/conversation`` and answers a fixed sentence. It is also the
voice: ``POST /api/v1/house/speak`` answers a tone and records the piece. It runs on
the fixture's internal network, next to Home Assistant, with no host port.
``POST /api/v1/house/automation`` (ADR 454) gives out a planted automation once.

Test-only routes (outside Lumogis's API):

* ``GET  /api/stub/requests``  the recorded request bodies, oldest first
* ``GET  /api/stub/authorization``  the conversation route's last ``Authorization`` value
* ``POST /api/stub/reset``     forget them and answer again
* ``POST /api/stub/down``      answer 503 on the Lumogis routes until reset
* ``GET  /api/stub/spoken``    the recorded ``speak`` bodies, oldest first
* ``POST /api/stub/mute``      answer ``speak`` with 503 ``tts_busy`` until reset
* ``POST /api/stub/automation``  ``{"ticket", "payload"}``: what a one-time number gives out
"""

from __future__ import annotations

import argparse
import io
import json
import math
import struct
import threading
import wave
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from typing import Any

CONVERSE = "/api/v1/house/conversation"
CHECK = "/api/v1/house/speaker/check"
SPEAK = "/api/v1/house/speak"
AUTOMATION = "/api/v1/house/automation"
# What the tests know the Lumogis voice by.
TONE_HZ = 440
TONE_RATE = 24000
CONTRACT = 1
MAX_BODY = 64 * 1024


def tone() -> bytes:
    """Half a second of ``TONE_HZ``, as Core would answer: mono, 16 bit."""
    samples = [
        int(12000 * math.sin(2 * math.pi * TONE_HZ * n / TONE_RATE)) for n in range(TONE_RATE // 2)
    ]
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(TONE_RATE)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self.authorization: str | None = None
        self.down = False
        self.spoken: list[dict[str, Any]] = []
        self.mute = False
        self.automations: dict[str, Any] = {}

    def reset(self) -> None:
        with self.lock:
            self.requests.clear()
            self.authorization = None
            self.down = False
            self.spoken.clear()
            self.mute = False
            self.automations.clear()


def make_handler(state: State) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args: object) -> None:  # quiet
            return

        def _send(self, status: int, body: Any) -> None:
            self._send_raw(status, "application/json", json.dumps(body).encode())

        def _send_raw(self, status: int, content_type: str, raw: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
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
            if self.path == "/api/stub/spoken":
                with state.lock:
                    return self._send(200, list(state.spoken))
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
            if self.path == "/api/stub/automation":
                body = json.loads(raw)
                with state.lock:
                    state.automations[body["ticket"]] = body["payload"]
                return self._send(200, {"ok": True})
            if self.path == AUTOMATION:
                if not self._authorised():
                    return self._send(401, {"error": "speaker_token_required"})
                try:
                    ticket = json.loads(raw)["ticket"]
                except (ValueError, KeyError, TypeError):
                    return self._send(422, {"error": "invalid_request"})
                with state.lock:
                    payload = state.automations.pop(ticket, None)
                if payload is None:
                    return self._send(404, {"error": "unknown_ticket"})
                return self._send(200, payload)
            if self.path == "/api/stub/down":
                state.down = True
                return self._send(200, {"ok": True})
            if self.path == "/api/stub/mute":
                state.mute = True
                return self._send(200, {"ok": True})
            if self.path == SPEAK:
                if state.down:
                    return self._send(503, {"error": "unavailable"})
                if not self._authorised():
                    return self._send(401, {"error": "speaker_token_required"})
                if state.mute:
                    return self._send(503, {"error": "tts_busy"})
                try:
                    body = json.loads(raw)
                except ValueError:
                    return self._send(422, {"error": "invalid_request"})
                # As Core does with its English voice.
                if str(body.get("language", "en")).split("-")[0] != "en":
                    return self._send(422, {"error": "voice_language"})
                with state.lock:
                    state.spoken.append(body)
                return self._send_raw(200, "audio/wav", tone())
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
