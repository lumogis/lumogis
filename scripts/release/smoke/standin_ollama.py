#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A stand-in for Ollama in the release smoke: it answers for Gemma, Ollama does the rest.

A CI runner can't run the standard model, so the smoke puts this between Core and the
bundled ``ollama`` service (``OLLAMA_URL``). Calls that name Gemma's tag get fixed answers;
everything else, embeddings included, goes on to the real service unchanged. It has the
right shapes and no intelligence. It is never part of a shipped compose file.

Standard library only; it runs in the orchestrator image.
"""

from __future__ import annotations

import http.client
import json
import os
import sys
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from urllib.parse import urlsplit

# config/models.yaml ``gemma-standard``; test_release_smoke holds the two equal.
GEMMA_TAG = "gemma4:12b-it-qat"
PORT = 11434
ANSWER = "ready"
# The people and places of fixtures/smoke-document.txt.
ENTITIES = [
    {"name": name, "entity_type": kind, "aliases": [], "context_tags": ["lighthouse"]}
    for name, kind in (
        ("Maren Voss", "PERSON"),
        ("Tobias Hale", "PERSON"),
        ("Priya Anand", "PERSON"),
        ("Jonas Berg", "PERSON"),
        ("Port Elowen", "PLACE"),
        ("Gull Rock", "PLACE"),
    )
]

_GEMMA_ENTRY = {
    "name": GEMMA_TAG,
    "model": GEMMA_TAG,
    "size": 7_200_000_000,
    "digest": "standin",
    "details": {"family": "gemma4", "parameter_size": "12B", "quantization_level": "QAT"},
}


def upstream() -> str:
    return os.environ.get("STANDIN_UPSTREAM", "http://ollama:11434").rstrip("/")


def _text(messages: list, role: str) -> str:
    return " ".join(
        str(m.get("content") or "")
        for m in messages
        if isinstance(m, dict) and m.get("role") == role
    )


def answer_for(body: dict) -> str:
    """The entity reply for Core's extraction call, else one fixed word."""
    system = _text(body.get("messages") or [], "system")
    if "entity extractor" not in system:
        return ANSWER
    # Core asks for an object when it sends a schema, else for a bare array.
    return json.dumps({"entities": ENTITIES} if "JSON object" in system else ENTITIES)


def completion(body: dict) -> dict:
    # Core warns of a cut prompt when far fewer tokens are counted than it sent.
    prompt = len(json.dumps(body.get("messages") or [])) // 3
    content = answer_for(body)
    return {
        "id": "standin",
        "object": "chat.completion",
        "created": 1,
        "model": GEMMA_TAG,
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": len(content) // 4 + 1,
            "total_tokens": prompt + len(content) // 4 + 1,
        },
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
    }


def chunks(body: dict) -> list[dict]:
    """The same answer as ``completion``, in the shape of a streamed reply."""
    full = completion(body)
    base = {k: full[k] for k in ("id", "created", "model")}
    base["object"] = "chat.completion.chunk"
    said = full["choices"][0]["message"]
    out = [
        {**base, "choices": [{"index": 0, "delta": said, "finish_reason": None}]},
        {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    if (body.get("stream_options") or {}).get("include_usage"):
        out.append({**base, "choices": [], "usage": full["usage"]})
    return out


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.0: a reply ends when the connection closes, so a passed-through stream needs
    # no chunked framing of its own.
    protocol_version = "HTTP/1.0"

    def log_message(self, *args: object) -> None:
        pass

    def _send(self, status: int, data: bytes, ctype: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, payload: object, status: int = 200) -> None:
        self._send(status, json.dumps(payload).encode())

    def _body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def _connect(self, body: bytes | None) -> tuple[http.client.HTTPConnection, object]:
        target = urlsplit(upstream())
        conn = http.client.HTTPConnection(target.hostname, target.port or 80, timeout=3600)
        headers = {}
        if self.headers.get("Content-Type"):
            headers["Content-Type"] = self.headers["Content-Type"]
        conn.request(self.command, self.path, body=body, headers=headers)
        return conn, conn.getresponse()

    def _pass_on(self, body: bytes | None) -> None:
        try:
            conn, resp = self._connect(body)
        except OSError as exc:
            self._json({"error": f"upstream: {type(exc).__name__}"}, 502)
            return
        try:
            self.send_response(resp.status)
            for name in ("Content-Type", "Content-Length"):
                if resp.getheader(name):
                    self.send_header(name, resp.getheader(name))
            self.end_headers()
            while True:
                piece = resp.read1(65536)
                if not piece:
                    break
                self.wfile.write(piece)
                self.wfile.flush()
        finally:
            conn.close()

    def _listing(self, extra: dict) -> None:
        """Ollama's own list with Gemma added. Ollama away stays an error."""
        try:
            conn, resp = self._connect(None)
            try:
                status, raw = resp.status, resp.read()
            finally:
                conn.close()
            data = json.loads(raw)
            models = data.get("models") or []
        except (OSError, ValueError, AttributeError) as exc:
            self._json({"error": f"upstream: {type(exc).__name__}"}, 502)
            return
        if status == 200:
            data["models"] = [m for m in models if m.get("name") != GEMMA_TAG] + [extra]
        self._json(data, status)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/api/tags":
            self._listing(_GEMMA_ENTRY)
        elif self.path == "/api/ps":
            loaded = {**_GEMMA_ENTRY, "size": 8 << 30, "size_vram": 8 << 30}
            self._listing(loaded)
        else:
            self._pass_on(None)

    def do_HEAD(self) -> None:  # noqa: N802
        self._pass_on(None)

    def do_DELETE(self) -> None:  # noqa: N802
        self._pass_on(self._body())

    def do_POST(self) -> None:  # noqa: N802
        raw = self._body()
        try:
            body = json.loads(raw)
            name = body.get("model") or body.get("name")
        except (ValueError, AttributeError):
            body, name = {}, None
        # Embeddings go on whatever model they name; so does every other model.
        if name != GEMMA_TAG:
            self._pass_on(raw)
        elif self.path == "/api/show":
            # Never passed on: a "not found" from Ollama would start the real download.
            self._json(
                {
                    "capabilities": ["completion", "tools", "vision"],
                    "details": _GEMMA_ENTRY["details"],
                    "model_info": {},
                }
            )
        elif self.path == "/api/pull":
            line = json.dumps({"status": "success"}) + "\n"
            self._send(200, line.encode(), "application/x-ndjson")
        elif self.path in ("/api/chat", "/api/generate"):  # the warm-up
            self._json(
                {
                    "model": GEMMA_TAG,
                    "done": True,
                    "response": ANSWER,
                    "message": {"role": "assistant", "content": ANSWER},
                }
            )
        elif self.path == "/v1/chat/completions":
            if not body.get("stream"):
                self._json(completion(body))
                return
            events = [f"data: {json.dumps(c)}\n\n" for c in chunks(body)]
            events.append("data: [DONE]\n\n")
            self._send(200, "".join(events).encode(), "text/event-stream")
        else:
            self._pass_on(raw)


def serve(port: int = PORT, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


if __name__ == "__main__":
    serve(int(os.environ.get("STANDIN_PORT") or PORT)).serve_forever()
    sys.exit(0)
