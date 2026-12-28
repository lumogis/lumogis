# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A closed browser tab saves the answer — through the real HTTP stack (LUM-994).

The finaliser of ``_SavingStreamingResponse`` has to run when the client goes away,
including while the model is between tokens (the body iterator is then blocked in a
worker thread and Starlette never closes it). httpx's ``ASGITransport`` buffers the whole
body, so this drives a real ``uvicorn.Server`` on an ephemeral port in a thread with a
raw socket that closes after the first chunk. No database: ``main.app`` is not started
(its lifespan needs the full stack).

The app carries the two ``@app.middleware("http")`` layers ``main.py`` registers
(``correlation_middleware`` and ``auth_middleware``, the real functions — both are
``BaseHTTPMiddleware`` wrappers that call ``call_next`` and touch neither ``receive`` nor
``send`` themselves; ``auth_middleware`` is a pass-through with ``AUTH_ENABLED=false``,
which this test sets).

LUM-1055: both tests also prove the model's own stream is closed after the client goes away
(the model generator's ``finally`` runs once it is released), through the heartbeat path with
no middleware and through both ``@app.middleware("http")`` layers.

Versions the design was proved on (record them at ``/verify-plan``): starlette 1.10,
uvicorn 0.54 (ASGI ``spec_version`` 2.3), anyio 4.16. The test runs whatever the
environment installs; the docker image installs ``fastapi`` / ``uvicorn[standard]``
unpinned.
"""

from __future__ import annotations

import socket
import threading
import time

import pytest

uvicorn = pytest.importorskip("uvicorn")


def _serve(app):
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 5
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    assert server.started, "uvicorn did not start"
    return server, thread, server.servers[0].sockets[0].getsockname()[1]


def test_disconnect_through_http_middleware_real_socket(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    from auth import auth_middleware
    from correlation import correlation_middleware
    from fastapi import FastAPI
    from routes.api_v1.chat import _SavingStreamingResponse

    release = threading.Event()
    closed = threading.Event()
    model_closed = threading.Event()
    calls: list[str] = []

    def body():
        try:
            yield "data: Hi\n\n"
            release.wait(30)  # the model is between tokens: the worker thread is blocked here
            yield "data: late\n\n"
        finally:
            model_closed.set()  # LUM-1055: the model's stream is closed after the Stop

    app = FastAPI()
    app.middleware("http")(correlation_middleware)
    app.middleware("http")(auth_middleware)

    @app.post("/chat")
    def chat():
        def on_close():
            calls.append("closed")
            closed.set()

        return _SavingStreamingResponse(body(), on_close=on_close, media_type="text/event-stream")

    server, thread, port = _serve(app)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(b"POST /chat HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n")
            buf = b""
            while b"Hi" not in buf:
                chunk = sock.recv(4096)
                assert chunk, "server closed before the first chunk"
                buf += chunk
        # the client is gone while the body is still blocked: the answer must be saved now
        assert closed.wait(2), "finaliser did not run within 2 s of the disconnect"
        assert calls == ["closed"]
        release.set()
        assert model_closed.wait(3), "the abandoned model stream was not closed"
    finally:
        release.set()
        server.should_exit = True
        thread.join(timeout=5)


def test_heartbeat_pings_reach_a_silent_stream_and_a_dead_client_is_noticed(monkeypatch):
    """LUM-1015: a model that says nothing still sends ``: ping`` lines over a real socket;
    when the client closes, the ping write fails and the turn is saved (``on_close`` runs),
    with the worker thread abandoned (the model's ``next()`` is still blocked)."""
    monkeypatch.setenv("AUTH_ENABLED", "false")
    from fastapi import FastAPI
    from routes.api_v1 import chat as v1_chat
    from routes.api_v1.chat import _iterate_abandonable
    from routes.api_v1.chat import _SavingStreamingResponse

    monkeypatch.setattr(v1_chat, "_HEARTBEAT_S", 0.05)
    release = threading.Event()  # never set before the end: the model stays silent
    closed = threading.Event()
    model_closed = threading.Event()

    def silent_model():
        try:
            release.wait(30)
            yield "data: late\n\n"
        finally:
            model_closed.set()  # LUM-1055

    app = FastAPI()

    @app.post("/chat")
    def chat():
        return _SavingStreamingResponse(
            _iterate_abandonable(silent_model(), heartbeat_s=v1_chat._HEARTBEAT_S),
            on_close=closed.set,
            media_type="text/event-stream",
        )

    server, thread, port = _serve(app)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(b"POST /chat HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n")
            buf = b""
            while buf.count(b": ping") < 2:
                chunk = sock.recv(4096)
                assert chunk, "server closed before two pings"
                buf += chunk
        assert closed.wait(3), "the turn was not saved after the client went away"
        assert not release.is_set()  # the model's next() was abandoned, not waited for
        release.set()
        assert model_closed.wait(3), "the abandoned model stream was not closed"
    finally:
        release.set()
        server.should_exit = True
        thread.join(timeout=5)
