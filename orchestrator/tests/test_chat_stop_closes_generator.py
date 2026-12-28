# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A chat Stop closes the chat generator chain down to the model adapter (LUM-1055).

Before this, a Stop, a closed tab or a dropped connection abandoned the worker thread and
closed nothing, so the model went on generating for the length of the answer. The pins:

* ``_AbandonableSteps`` closes the sync iterator from the worker still inside ``next()`` (as
  soon as it returns) or, with none in flight, from one short thread; never from the event
  loop while ``next()`` runs (``ValueError: generator already executing``).
* The response's ``finally`` closes the body iterator (Starlette never does), the recorder
  closes its source, and the documents-step prepend closes what it wraps.
* The ADR 281 save is unchanged: a Stop saves ``stopped`` with the partial text.

The route-level tests run with the cycle collector off, so nothing depends on ``gc``.
Every wait is ``Event.wait(timeout)``; every gate is set in a ``finally``.
"""

from __future__ import annotations

import asyncio
import contextvars
import gc
import inspect
import itertools
import logging
import random
import sys
import threading

import anyio
import loop as loop_mod
import pytest
from models.api_v1 import DocumentCitationDTO
from models.llm import LLMEvent
from models.stream import StreamEvent
from routes.api_v1 import chat as v1_chat
from routes.api_v1.chat import _AbandonableSteps
from routes.api_v1.chat import _iterate_abandonable
from routes.api_v1.chat import _prepend_events
from routes.api_v1.chat import _SavingStreamingResponse
from routes.api_v1.chat import _TurnRecorder
from routes.chat import stream_completion
from starlette.requests import ClientDisconnect
from tests.test_chat_saved_turns import _Finish
from tests.test_chat_saved_turns import _scope

from services import circuit_breaker as cb
from services import conversations as conv

_LOGGER = "routes.api_v1.chat"


@pytest.fixture
def gc_off():
    """Prove the close does not depend on garbage-collection timing."""
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


@pytest.fixture
def close_spy(monkeypatch):
    """Record the thread of every ``_AbandonableSteps._close`` (the only teardown starter)."""
    calls: list[int] = []
    real = _AbandonableSteps._close

    def spy(self):
        calls.append(threading.get_ident())
        real(self)

    monkeypatch.setattr(_AbandonableSteps, "_close", spy)
    return calls


def _warnings(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == _LOGGER and r.levelno >= logging.WARNING]


def _wait_for_close_thread(timeout: float = 3.0) -> None:
    """Block until no ``lumogis-chat-close`` thread is alive."""
    end = threading.Event()
    for _ in range(int(timeout / 0.01)):
        if not [t for t in threading.enumerate() if t.name == "lumogis-chat-close"]:
            return
        end.wait(0.01)
    raise AssertionError("the close thread did not finish")


class _Gated:
    """A source: yields ``a``, then blocks on ``gate`` before ``b``; records its close."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.gate = threading.Event()
        self.closed = threading.Event()
        self.closed_in: list[int] = []

    def gen(self):
        try:
            yield "a"
            self.entered.set()
            self.gate.wait(10)
            yield "b"
            yield "c"
        finally:
            self.closed_in.append(threading.get_ident())
            self.closed.set()


# ── _AbandonableSteps ────────────────────────────────────────────────────────


def test_steps_close_waits_for_in_flight_next(caplog):  # T1
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    src = _Gated()
    done = object()
    steps = _AbandonableSteps(src.gen())
    assert steps.step(done) == "a"
    out: list = []
    worker = threading.Thread(target=lambda: out.append(steps.step(done)))
    worker.start()
    try:
        assert src.entered.wait(2)
        steps.abandon()  # returns at once, never closes while next() runs
        assert not src.closed.is_set()
    finally:
        src.gate.set()
        worker.join(5)
    assert src.closed.wait(2)
    assert out == ["b"]
    assert src.closed_in == [worker.ident]  # closed by the thread that iterated
    assert _warnings(caplog) == []  # a cross-thread close would be logged as ValueError


def test_steps_close_thread_runs_in_a_context_copy():  # T1b
    var: contextvars.ContextVar[str] = contextvars.ContextVar("lum1055_var")
    var.set("request-context")
    seen: list = []
    names: list[str] = []
    closed = threading.Event()

    def source():
        try:
            yield "a"
            yield "b"
        finally:
            seen.append(var.get(None))
            names.append(threading.current_thread().name)
            closed.set()

    done = object()
    steps = _AbandonableSteps(source())
    steps.step(done)
    steps.abandon()
    assert closed.wait(2)
    assert seen == ["request-context"]
    assert names == ["lumogis-chat-close"]


def test_steps_abandon_when_idle_closes_off_the_caller_thread():  # T2
    src = _Gated()
    done = object()
    steps = _AbandonableSteps(src.gen())
    assert steps.step(done) == "a"
    steps.abandon()
    assert src.closed.wait(2)
    assert src.closed_in[0] != threading.get_ident()


def test_steps_abandon_after_end_starts_no_thread(close_spy):  # T3
    done = object()
    steps = _AbandonableSteps(iter(["a"]))
    assert steps.step(done) == "a"
    assert steps.step(done) is done
    steps.abandon()

    def boom():
        yield "a"
        raise RuntimeError("source failed")

    raising = _AbandonableSteps(boom())
    assert raising.step(done) == "a"
    with pytest.raises(RuntimeError):
        raising.step(done)
    raising.abandon()
    assert close_spy == []


def test_steps_step_after_abandon_does_not_advance(monkeypatch):  # T4
    # The close is held back, so only the early return in ``step`` keeps a worker that was
    # queued before the Stop from advancing the model (a closed generator would end anyway).
    monkeypatch.setattr(_AbandonableSteps, "_spawn_close", lambda self: None)
    advanced: list[int] = []

    def counter():
        for i in itertools.count():
            advanced.append(i)
            yield i

    done = object()
    steps = _AbandonableSteps(counter())
    steps.abandon()
    assert steps.step(done) is done
    assert advanced == []


def test_steps_close_failure_is_logged_not_raised(caplog):  # T5
    caplog.set_level(logging.DEBUG, logger=_LOGGER)

    def source():
        try:
            yield "a"
            yield "b"
        finally:
            raise RuntimeError("boom secret")

    done = object()
    steps = _AbandonableSteps(source())
    steps.step(done)
    steps.abandon()
    _wait_for_close_thread()
    warns = _warnings(caplog)
    assert len(warns) == 1
    text = warns[0].getMessage()
    assert "RuntimeError" in text and "boom secret" not in text


def test_steps_close_thread_start_failure_closes_inline(monkeypatch, caplog):  # T17
    caplog.set_level(logging.DEBUG, logger=_LOGGER)

    def raising(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(_AbandonableSteps, "_spawn_close", raising)
    src = _Gated()
    done = object()
    steps = _AbandonableSteps(src.gen())
    steps.step(done)
    steps.abandon()  # must not raise
    assert src.closed.is_set()  # inline, no waiting
    assert src.closed_in == [threading.get_ident()]
    warns = _warnings(caplog)
    assert len(warns) == 1 and "RuntimeError" in warns[0].getMessage()


def test_steps_handshake_stress(caplog):  # T15
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    rng = random.Random(1055)
    for i in range(100):
        closed: list[int] = []
        gate = threading.Event()

        def source():
            try:
                yield "a"
                gate.wait(0.002)
                threading.Event().wait(rng.uniform(0, 0.002))
                yield "b"
                yield "c"
            finally:
                closed.append(1)

        done = object()
        steps = _AbandonableSteps(source())
        steps.step(done)
        worker = threading.Thread(target=lambda: steps.step(done))
        worker.start()
        threading.Event().wait(rng.uniform(0, 0.002))
        steps.abandon()
        worker.join(5)
        for _ in range(300):
            if closed:
                break
            threading.Event().wait(0.01)
        assert closed == [1], f"iteration {i}: source closed {len(closed)} times"
    _wait_for_close_thread()
    assert _warnings(caplog) == [], "a close raced a running next()"


# ── _iterate_abandonable ─────────────────────────────────────────────────────


@pytest.mark.parametrize("hb", [None, 0.01])
def test_iterate_abandonable_cancel_in_flight_closes_source(hb, caplog):  # T6a
    src = _Gated()
    loop_ident = threading.get_ident()

    async def run():
        agen = _iterate_abandonable(src.gen(), heartbeat_s=hb)
        first = await agen.__anext__()
        assert first == "a"
        if hb is None:
            t = asyncio.ensure_future(agen.__anext__())
            await anyio.to_thread.run_sync(src.entered.wait, 2)
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(t, 5)
        else:
            assert await agen.__anext__() == ": ping\n\n"  # the step is in flight
            await anyio.to_thread.run_sync(src.entered.wait, 2)
            await asyncio.wait_for(agen.aclose(), 5)

    try:
        asyncio.run(run())
    finally:
        src.gate.set()
    assert src.closed.wait(2)
    assert src.closed_in[0] not in (loop_ident, threading.get_ident())
    assert not [r for r in caplog.records if "never retrieved" in r.getMessage()]


@pytest.mark.parametrize("hb", [None, 0.01])
def test_iterate_abandonable_aclose_at_yield_closes_source(hb):  # T6b
    closed = threading.Event()

    def source():
        try:
            yield "a"
            yield "b"
        finally:
            closed.set()

    async def run():
        agen = _iterate_abandonable(source(), heartbeat_s=hb)
        assert await agen.__anext__() == "a"
        await agen.aclose()  # suspended at ``yield``, nothing in flight

    asyncio.run(run())
    assert closed.wait(2)


@pytest.mark.parametrize("hb", [None, 0.5])
def test_iterate_abandonable_normal_end_unchanged(hb, close_spy):  # T6c
    async def run():
        return [i async for i in _iterate_abandonable(iter(["a", "b"]), heartbeat_s=hb)]

    assert asyncio.run(run()) == ["a", "b"]
    assert close_spy == []


# ── the wrappers ─────────────────────────────────────────────────────────────


def _text_source(closed: threading.Event, *chunks: str):
    try:
        for c in chunks:
            yield StreamEvent(type="text", content=c)
    finally:
        closed.set()


def test_recorder_close_closes_source_and_saves_stopped():  # T7
    closed = threading.Event()
    fin = _Finish()
    rec = _TurnRecorder(_text_source(closed, "par", "more"), fin)
    it = iter(rec)
    next(it)
    it.close()
    assert closed.is_set()
    rec.finalize()
    assert fin.calls == [{"content": "par", "status": "stopped", "cut_off": False}]


def test_recorder_source_without_close_is_fine():  # T8
    fin = _Finish()
    rec = _TurnRecorder(iter([StreamEvent(type="text", content="x")]), fin)
    it = iter(rec)
    next(it)
    it.close()
    rec.finalize()
    assert fin.calls == [{"content": "x", "status": "stopped", "cut_off": False}]

    fin = _Finish()
    rec = _TurnRecorder(iter([StreamEvent(type="text", content="x")]), fin)
    list(rec)
    rec.finalize()
    assert fin.calls == [{"content": "x", "status": "complete", "cut_off": False}]


def test_prepend_events_closes_wrapped():  # T9
    closed = threading.Event()
    step = StreamEvent(type="step", content="", data={"kind": "documents"})
    p = _prepend_events([step], _text_source(closed, "t1", "t2"))
    assert next(p) is step
    assert next(p).content == "t1"
    p.close()
    assert closed.is_set()

    events = _text_source(threading.Event(), "t1")
    p = _prepend_events([step], events)
    next(p)  # still in the prefix: the wrapped generator never started
    p.close()
    assert inspect.getgeneratorstate(events) == inspect.GEN_CLOSED

    p = _prepend_events([step], _text_source(threading.Event(), "t1", "t2"))
    assert [e.content for e in p] == ["", "t1", "t2"]


def _failing_source(started: threading.Event):
    try:
        yield StreamEvent(type="text", content="a")
        yield StreamEvent(type="text", content="b")
    finally:
        started.set()
        raise RuntimeError("boom secret")


def _one_unraisable_free_close(build, caplog):
    seen: list = []
    old_hook = sys.unraisablehook
    sys.unraisablehook = lambda args: seen.append(args)
    try:
        fin = _Finish()
        wrapped, finalize = build(fin)
        sc = stream_completion(wrapped, "claude")
        next(sc)  # the role chunk
        next(sc)  # the first event: the wrapper generator is running
        sc.close()
        del sc, wrapped
    finally:
        sys.unraisablehook = old_hook
    assert seen == []
    warns = _warnings(caplog)
    assert warns and all("boom secret" not in w.getMessage() for w in warns)
    assert all("RuntimeError" in w.getMessage() for w in warns)
    finalize()
    return fin


def test_wrapper_close_failure_is_logged_not_raised_recorder(caplog, gc_off):  # T16
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    fin = _Finish()
    rec = _TurnRecorder(_failing_source(threading.Event()), fin)
    it = iter(rec)
    next(it)
    it.close()  # no exception
    rec.finalize()
    assert fin.calls == [{"content": "a", "status": "stopped", "cut_off": False}]
    assert [w for w in _warnings(caplog) if "RuntimeError" in w.getMessage()]
    assert all("boom secret" not in w.getMessage() for w in _warnings(caplog))

    caplog.clear()

    def build(fin2):
        r = _TurnRecorder(_failing_source(threading.Event()), fin2)
        return r, r.finalize

    fin2 = _one_unraisable_free_close(build, caplog)
    assert fin2.calls == [{"content": "a", "status": "stopped", "cut_off": False}]


def test_wrapper_close_failure_is_logged_not_raised_prepend(caplog, gc_off):  # T16
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    p = _prepend_events([], _failing_source(threading.Event()))
    next(p)
    p.close()  # no exception
    assert [w for w in _warnings(caplog) if "RuntimeError" in w.getMessage()]
    assert all("boom secret" not in w.getMessage() for w in _warnings(caplog))

    caplog.clear()

    def build(_fin):
        return _prepend_events([], _failing_source(threading.Event())), lambda: None

    _one_unraisable_free_close(build, caplog)


# ── route level: Stop reaches the adapter ────────────────────────────────────


class _ClosingProvider:
    def __init__(self, release: threading.Event) -> None:
        self.release = release
        self.entered = threading.Event()
        self.closed = threading.Event()
        self.closed_in: list[int] = []
        self.started = False

    def chat_stream(self, messages, tools=None, system=None, max_tokens=4096, **kw):
        self.started = True
        try:
            yield LLMEvent("text", "Hi")
            self.entered.set()
            self.release.wait(10)
            yield LLMEvent("text", " there")
            yield LLMEvent("end", stop_reason="stop")
        finally:
            self.closed_in.append(threading.get_ident())
            self.closed.set()


@pytest.fixture
def stop_env(monkeypatch, request, caplog):
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    release = threading.Event()
    provider = _ClosingProvider(release)
    key = f"u:lum1055:{request.node.name}"
    cb.reset_all()
    monkeypatch.setattr("services.privacy_mode.resolve_model_for_request", lambda m, u: (m, None))
    monkeypatch.setattr(loop_mod.config, "get_tool_chain_cap", lambda: 0)
    monkeypatch.setenv("LUMOGIS_LLM_CIRCUIT_ENABLED", "true")
    monkeypatch.setattr(
        loop_mod.config,
        "get_llm_provider",
        lambda *a, **k: cb.wrap_llm_provider(provider, key),
    )
    monkeypatch.setattr(v1_chat, "_HEARTBEAT_S", 5.0)
    gc.collect()
    gc.disable()
    try:
        yield provider
    finally:
        release.set()
        gc.enable()
        cb.reset_all()


def _build(saved: bool):
    fin = _Finish() if saved else None
    kwargs = dict(
        question="q",
        history=[],
        effective_model="claude",
        use_tools=False,
        user_id="u1",
        auto_rag_point_ids=set(),
        system_note=None,
        citation_dtos=[
            DocumentCitationDTO(
                file_path="/lib/a.pdf", score=0.9, score_kind="dense", document_id=1
            )
        ],
        privacy_meta=None,
        turn=conv.TurnIds(user_message_id="u", assistant_message_id="a") if saved else None,
        turn_ids=v1_chat.TurnIdsIn("c", "u", None) if saved else None,
        finish=fin,
    )
    return v1_chat._stream_response(**kwargs), fin


def test_stop_mid_token_reaches_adapter_close_spec_2_3(stop_env, caplog):  # T10a
    provider = stop_env
    response, fin = _build(saved=True)

    async def run():
        hi_sent = asyncio.Event()

        async def send(message):
            if message["type"] == "http.response.body" and b"Hi" in message.get("body", b""):
                hi_sent.set()

        async def receive():
            await hi_sent.wait()
            # the worker is provably inside ``next()`` when the Stop lands
            await anyio.to_thread.run_sync(provider.entered.wait, 5)
            return {"type": "http.disconnect"}

        await asyncio.wait_for(response(_scope("2.3"), receive, send), timeout=5)

    asyncio.run(run())
    (call,) = fin.calls
    assert (call["content"], call["status"], call["cut_off"]) == ("Hi", "stopped", False)
    assert call["steps"][0]["kind"] == "documents"
    assert not provider.closed.is_set()  # the close waits for the in-flight next()
    provider.release.set()
    assert provider.closed.wait(2)
    assert provider.closed_in[0] != threading.get_ident()
    assert _warnings(caplog) == []  # a cross-thread close would be logged as ValueError


def _drive_disconnect_2_4(response, *, fail_on: str, closed: threading.Event | None = None):
    """Drive the 2.4 branch. With ``closed``, wait for it *inside* the loop: ``asyncio.run``'s
    shutdown closes every leftover async generator itself, which would hide a response that
    never closed its body."""

    async def run():
        async def send(message):
            if fail_on == "start" and message["type"] == "http.response.start":
                raise OSError("client went away")
            if (
                fail_on == "hi"
                and message["type"] == "http.response.body"
                and b"Hi" in message.get("body", b"")
            ):
                raise OSError("client went away")

        async def receive():
            await asyncio.sleep(30)

        with pytest.raises(ClientDisconnect):
            await asyncio.wait_for(response(_scope("2.4"), receive, send), timeout=5)
        if closed is not None:
            assert await anyio.to_thread.run_sync(closed.wait, 2), "the model stream stayed open"

    asyncio.run(run())


def test_stop_between_tokens_reaches_adapter_close_spec_2_4(stop_env):  # T10b
    provider = stop_env
    response, fin = _build(saved=True)
    _drive_disconnect_2_4(response, fail_on="hi", closed=provider.closed)
    # the chain is suspended between tokens (no ``next()`` in flight) and the model is not
    # released: only the response's ``_close_body`` can close it
    assert provider.closed.is_set()
    assert not provider.release.is_set()
    assert provider.closed_in[0] != threading.get_ident()
    (call,) = fin.calls
    assert (call["content"], call["status"]) == ("Hi", "stopped")


def test_complete_answer_unchanged(stop_env, close_spy):  # T10c
    provider = stop_env
    provider.release.set()
    response, fin = _build(saved=True)

    async def run():
        async def send(message):
            pass

        async def receive():
            await asyncio.sleep(30)

        await asyncio.wait_for(response(_scope("2.4"), receive, send), timeout=5)

    asyncio.run(run())
    (call,) = fin.calls
    assert (call["content"], call["status"]) == ("Hi there", "complete")
    assert provider.closed.is_set()  # the normal end
    assert close_spy == []


def test_unsaved_stream_stop_reaches_adapter_close(stop_env):  # T11
    provider = stop_env
    response, _ = _build(saved=False)
    assert type(response) is v1_chat._ClosingStreamingResponse
    _drive_disconnect_2_4(response, fail_on="hi", closed=provider.closed)
    assert not provider.release.is_set()


def test_stop_before_first_step_starts_no_model(stop_env):  # T14
    provider = stop_env
    response, fin = _build(saved=True)
    _drive_disconnect_2_4(response, fail_on="start")
    assert provider.started is False
    (call,) = fin.calls
    assert (call["content"], call["status"]) == ("", "stopped")


def test_close_body_failure_still_saves(caplog):  # T13
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    saved: list[str] = []

    class _Body:
        def __aiter__(self):
            return self

        async def __anext__(self):
            return b"data: Hi\n\n"

        async def aclose(self):
            raise RuntimeError("boom secret")

    response = _SavingStreamingResponse(
        _Body(), on_close=lambda: saved.append("saved"), media_type="text/event-stream"
    )
    _drive_disconnect_2_4(response, fail_on="hi")
    assert saved == ["saved"]
    warns = _warnings(caplog)
    assert len(warns) == 1
    assert "RuntimeError" in warns[0].getMessage() and "boom secret" not in warns[0].getMessage()
