# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A stand-in Wyoming voice for the Home Assistant fixture (LUM-1218).

Home Assistant adds it through its Wyoming integration, as a household adds Piper. It answers
every sentence with a tone of its own, so a test can hear which voice spoke. Standard library
only: an event of the protocol is one JSON header line, then its data and its payload.
"""

from __future__ import annotations

import argparse
import json
import math
import socketserver
import struct
from typing import Any

TONE_HZ = 1000
RATE = 22050
ATTRIBUTION = {"name": "Lumogis tests", "url": "https://example.invalid"}
VOICES = [
    {
        "name": name,
        "description": name,
        "installed": True,
        "version": "1",
        "attribution": ATTRIBUTION,
        "languages": [language],
    }
    for name, language in (("de_DE-test", "de_DE"), ("en_US-test", "en_US"))
]
INFO = {
    "tts": [
        {
            "name": "piper",
            "description": "a tone",
            "installed": True,
            "version": "1",
            "attribution": ATTRIBUTION,
            "voices": VOICES,
        }
    ]
}


def tone() -> bytes:
    """Half a second of ``TONE_HZ``, mono, 16 bit."""
    count = RATE // 2
    samples = (int(12000 * math.sin(2 * math.pi * TONE_HZ * n / RATE)) for n in range(count))
    return struct.pack(f"<{count}h", *samples)


class Handler(socketserver.StreamRequestHandler):
    def _read(self) -> str | None:
        """The type of the next event, or ``None`` when the client is gone."""
        line = self.rfile.readline()
        if not line:
            return None
        header = json.loads(line)
        self.rfile.read((header.get("data_length") or 0) + (header.get("payload_length") or 0))
        return header.get("type")

    def _write(self, kind: str, data: dict[str, Any], payload: bytes = b"") -> None:
        header: dict[str, Any] = {"type": kind, "data": data}
        if payload:
            header["payload_length"] = len(payload)
        self.wfile.write(json.dumps(header).encode() + b"\n" + payload)

    def handle(self) -> None:
        sound = {"rate": RATE, "width": 2, "channels": 1}
        while kind := self._read():
            if kind == "describe":
                self._write("info", INFO)
            elif kind == "synthesize":
                self._write("audio-start", sound)
                self._write("audio-chunk", sound, tone())
                self._write("audio-stop", {})


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=10200)
    parser.add_argument("--host", default="0.0.0.0")  # noqa: S104 - internal test network
    args = parser.parse_args(argv)
    with Server((args.host, args.port), Handler) as server:
        print(f"[wyoming-stub] listening on {args.host}:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
