# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The HTTP side: refusals, one text at a time, and nothing of the text outside the answer."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
import warnings
from pathlib import Path

import httpx
import main
import pytest
from detect import Detector

SECRET = "Zebulon-4471-Quagmire"
SERVICE = Path(__file__).resolve().parents[1]


def quiet_tagger(text, language):
    return [], []


def finds(text, language):
    at = text.find("Ottilie")
    return [(at, at + 7, "PERSON")] if at >= 0 else []


class Client:
    """The app on its own event loop, so that several requests can overlap."""

    def __init__(self, app) -> None:
        self.inner = app.app
        self.app = app

    async def __aenter__(self):
        self.span = self.inner.router.lifespan_context(self.inner)
        await self.span.__aenter__()
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(self.app), base_url="http://cleaner"
        )
        return self

    async def __aexit__(self, *exc):
        await self.http.aclose()
        await self.span.__aexit__(*exc)

    async def ready(self):
        for _ in range(200):
            if self.inner.state.status != "loading":
                return
            await asyncio.sleep(0.01)
        raise AssertionError("never finished loading")

    async def ask(self, text="hello", **more):
        return await self.http.post("/v1/detect", json={"text": text, **more})


def run(test, tagger=quiet_tagger, model=finds, load=None):
    async def go():
        async with Client(main.create_app(load or (lambda: Detector(tagger, model)))) as client:
            if load is None:
                await client.ready()
            await test(client)

    asyncio.run(go())


def test_answer():
    async def check(c):
        reply = await c.ask("hi Ottilie", language="en")
        assert reply.status_code == 200
        assert reply.json() == {
            "items": [{"start": 3, "end": 10, "type": "PERSON", "unsure": False}],
            "language": "en",
            "detector": Detector.name,
        }
        health = await c.http.get("/health")
        assert (health.status_code, health.json()["status"]) == (200, "ok")

    run(check)


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        (b"not json " + SECRET.encode(), 422, "invalid"),
        ({"text": ""}, 422, "invalid"),
        ({"text": 5}, 422, "invalid"),
        ({}, 422, "invalid"),
        ({"text": SECRET, "extra": SECRET}, 422, "invalid"),
        ({"text": SECRET, "language": SECRET}, 422, "invalid"),
        ({"text": SECRET, "names": [SECRET * 10]}, 422, "invalid"),
        ({"text": SECRET, "names": [""]}, 422, "invalid"),
        ({"text": SECRET, "names": ["a"] * 5001}, 422, "invalid"),
        ({"text": SECRET, "terms": ["a"] * 5001}, 422, "invalid"),
        (b'{"text": "' + SECRET.encode() + b' \\ud800"}', 422, "invalid"),
        ({"text": SECRET + "a" * 20_000}, 413, "too_long"),
        (b" " * (8 * 1024 * 1024 + 1), 413, "too_long"),
    ],
)
def test_refusals_carry_a_code_and_nothing_else(body, status, code):
    async def check(c):
        content = body if isinstance(body, bytes) else json.dumps(body)
        reply = await c.http.post("/v1/detect", content=content)
        assert (reply.status_code, reply.json()) == (status, {"code": code})

    run(check)


def test_longest_text_and_most_names_are_taken():
    async def check(c):
        reply = await c.ask("word " * 4000, names=["Anna Berg"] * 5000, terms=["Hall"] * 5000)
        assert reply.status_code == 200

    run(check)


@pytest.mark.parametrize("broken", ["tagger", "model"])
def test_one_failing_part_fails_the_request(broken):
    def boom(text, language):
        raise RuntimeError(text)

    async def check(c):
        reply = await c.ask(f"Ottilie {SECRET}")
        assert (reply.status_code, reply.json()) == (503, {"code": "detector_failed"})
        assert (await c.ask("x")).json() == {"code": "detector_failed"}  # and the gate is free

    parts = {"tagger": quiet_tagger, "model": finds, broken: boom}
    run(check, **parts)


def test_out_of_time(monkeypatch):
    monkeypatch.setattr(main, "DEADLINE_S", 0.05)

    def slow(text, language):
        time.sleep(0.1)
        return []

    async def check(c):
        reply = await c.ask("Ottilie")
        assert (reply.status_code, reply.json()) == (503, {"code": "timeout"})

    run(check, model=slow)


def test_stuck_work_is_answered_but_keeps_the_gate(monkeypatch):
    monkeypatch.setattr(main, "HARD_LIMIT_S", 0.1)
    monkeypatch.setattr(main, "MAX_WAIT_S", 0.1)
    release = threading.Event()

    def stuck(text, language):
        release.wait(5)
        return []

    async def check(c):
        assert (await c.ask()).json() == {"code": "timeout"}
        assert (await c.ask()).json() == {"code": "busy"}
        assert (await c.http.get("/health")).status_code == 200
        release.set()
        await asyncio.sleep(0.05)
        assert (await c.ask()).status_code == 200

    run(check, model=stuck)


def test_one_at_a_time_and_only_four_wait():
    release, running, most = threading.Event(), [], []

    def counted(text, language):
        running.append(1)
        most.append(len(running))
        release.wait(5)
        running.pop()
        return []

    async def check(c):
        calls = [asyncio.create_task(c.ask()) for _ in range(5)]
        await asyncio.sleep(0.1)
        late = await c.ask()
        assert (late.status_code, late.json()) == (503, {"code": "busy"})
        release.set()
        assert [r.status_code for r in await asyncio.gather(*calls)] == [200] * 5
        assert max(most) == 1

    run(check, model=counted)


def test_a_caller_who_leaves_does_not_block_the_next():
    async def check(c):
        call = asyncio.create_task(c.ask())
        await asyncio.sleep(0.02)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert (await c.ask()).status_code == 200

    run(check, model=lambda t, lang: time.sleep(0.1) or [])


def test_before_and_after_a_failed_load():
    go = threading.Event()

    def load():
        go.wait(5)
        raise OSError(SECRET)

    async def check(c):
        health = await c.http.get("/health")
        assert (health.status_code, health.json()) == (503, {"status": "loading"})
        assert (await c.ask()).json() == {"code": "loading"}
        go.set()
        await c.ready()
        health = await c.http.get("/health")
        assert (health.status_code, health.json()) == (503, {"status": "failed"})
        assert (await c.ask()).json() == {"code": "detector_failed"}

    run(check, load=load)


def test_nothing_is_kept_between_requests():
    async def check(c):
        text = "then Quagmire laughed"
        assert (await c.ask(text, names=["Zebulon Quagmire"])).json()["items"]
        assert (await c.ask(text)).json()["items"] == []

    run(check)


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/"])
def test_no_other_pages(path):
    async def check(c):
        assert (await c.http.get(path)).status_code == 404

    run(check)


def test_unexpected_error_is_a_plain_code():
    async def broken(scope, receive, send):
        raise RuntimeError(SECRET)

    async def go():
        transport = httpx.ASGITransport(main.Quiet(broken))
        async with httpx.AsyncClient(transport=transport, base_url="http://cleaner") as http:
            reply = await http.get("/")
            assert (reply.status_code, reply.json()) == (503, {"code": "detector_failed"})

    asyncio.run(go())


_NOISY = """
import logging, sys, time, warnings
sys.path.insert(0, {service!r})
import main
from detect import Detector

def load():
    logging.getLogger("late.library").addHandler(logging.StreamHandler(sys.stdout))
    return Detector(lambda t, l: ([], []), model)

def model(text, language):
    logging.getLogger("late.library").error(text)
    logging.getLogger("presidio-analyzer").error("saw %s", text)
    logging.getLogger("gliner2").debug(text)
    logging.getLogger("never.seen.before").critical(text)
    warnings.warn(text)
    if "fail" in text:
        raise RuntimeError(text)
    if "slow" in text:
        time.sleep(0.3)
    return []

main.DEADLINE_S = 0.2
logging.getLogger().setLevel(logging.DEBUG)
for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "asyncio", "presidio-analyzer"):
    logging.getLogger(name).setLevel(logging.DEBUG)
main.serve(main.create_app(load))
"""


def test_a_real_server_writes_no_text_anywhere(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    script = tmp_path / "noisy.py"
    script.write_text(textwrap.dedent(_NOISY).format(service=str(SERVICE)))
    server = subprocess.Popen(
        [sys.executable, str(script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env={**os.environ, "CLEANER_PORT": str(port), "PYTHONUNBUFFERED": "1"},
    )
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as http:
            for _ in range(200):
                try:
                    if http.get("/health").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.05)
            codes = []
            for body in (
                {"text": SECRET, "names": [SECRET]},
                {"text": f"fail {SECRET}"},
                {"text": f"slow {SECRET}"},
                {"text": SECRET, "names": SECRET},
            ):
                codes.append(http.post("/v1/detect", json=body).status_code)
            http.post(f"/v1/detect?text={SECRET}", content=SECRET)
        # A caller that hangs up in the middle of its body.
        with socket.create_connection(("127.0.0.1", port)) as raw:
            raw.sendall(b"POST /v1/detect HTTP/1.1\r\nHost: x\r\nContent-Length: 999\r\n\r\n")
            raw.sendall(SECRET.encode())
        time.sleep(0.2)
    finally:
        server.send_signal(signal.SIGTERM)
        output = server.communicate(timeout=10)[0].decode()
    assert codes == [200, 503, 503, 422]
    assert "detector_failed RuntimeError" in output and "refused timeout" in output
    assert "unexpected" not in output
    assert "Zebulon" not in output and "Traceback" not in output


@pytest.fixture(autouse=True)
def _restore_logging():
    root, own = logging.getLogger(), main.log
    before = root.handlers[:], own.handlers[:], own.propagate, logging.lastResort
    with warnings.catch_warnings():
        yield
    root.handlers, own.handlers, own.propagate, logging.lastResort = before
