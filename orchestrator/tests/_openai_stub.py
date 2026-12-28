# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A local OpenAI-compatible HTTP server, so the adapter runs against the real SDK.

The error shapes are Ollama's: a failed request is HTTP 500 with ``{"error": {...}}``,
and a failure inside a stream is a data line holding ``error``.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer

from adapters.openai_llm import OpenAILLM

USAGE = {"prompt_tokens": 500, "completion_tokens": 1, "total_tokens": 501}


def reply(text="ok") -> tuple:
    message = {"role": "assistant", "content": text}
    return (
        "json",
        200,
        {
            "id": "c",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            "usage": USAGE,
        },
    )


def fail(message: str, status: int = 500) -> tuple:
    return ("json", status, {"error": {"message": message, "type": "api_error"}})


def chunk(text=None, finish=None) -> dict:
    delta = {"content": text} if text is not None else {}
    return {
        "id": "c",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "m",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


def stream(*events) -> tuple:
    return ("sse", 200, events)


def answer_stream(text="hello there, friend") -> tuple:
    return stream(chunk(text), chunk(finish="stop"))


class Stub:
    def __init__(self) -> None:
        self.replies: list[tuple] = []
        self.bodies: list[dict] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                stub.bodies.append(json.loads(body))
                kind, status, payload = stub.replies.pop(0)
                self.send_response(status)
                if kind == "json":
                    data = json.dumps(payload).encode()
                    self.send_header("Content-Type", "application/json")
                else:
                    lines = [f"data: {json.dumps(e)}\n\n" for e in payload]
                    data = ("".join(lines) + "data: [DONE]\n\n").encode()
                    self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def adapter(self, **kwargs) -> OpenAILLM:
        kwargs.setdefault("is_ollama", True)
        return OpenAILLM(model="m", base_url=self.url, **kwargs)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
