# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Saving a chat turn on the server — the unit lane, no database (LUM-994).

``begin_turn`` / ``finish_turn`` / ``ask_stream`` are monkeypatched here; everything
that depends on the order trigger, row locks, the list SQL or job queries is proved on
real Postgres in ``tests/integration/test_chat_saved_live.py``. The real-socket
disconnect test is ``test_chat_disconnect_socket.py``.

The two direct-ASGI disconnect tests drive the response's ASGI callable themselves:
httpx's ``ASGITransport`` buffers the whole body, so "cancel after the first chunk" cannot
go through it. They are parameterised by the ASGI ``spec_version`` Starlette branches on
(uvicorn 0.54 reports 2.3; a server on 2.4+ has no disconnect listener and a failing
``send`` becomes ``ClientDisconnect``).
"""

from __future__ import annotations

import asyncio
import gc
import json
import threading
import uuid
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from models.api_v1 import ChatMessageDTO
from models.stream import StreamEvent
from routes.api_v1 import chat as v1_chat
from routes.api_v1.chat import _EMPTY_ANSWER_TEXT
from routes.api_v1.chat import _final_status
from routes.api_v1.chat import _SavingStreamingResponse
from routes.api_v1.chat import _TurnRecorder
from starlette.requests import ClientDisconnect

from services import conversations as conv

# ── pure helpers ─────────────────────────────────────────────────────────────


def test_final_status_rule():
    assert _final_status("Hello", False, True) == ("complete", "Hello")
    assert _final_status("", False, True) == ("error", _EMPTY_ANSWER_TEXT)
    assert _final_status("  \n", False, True) == ("error", _EMPTY_ANSWER_TEXT)
    assert _final_status("Hi…", True, True) == ("error", "Hi…")
    assert _final_status("Hi", True, False) == ("error", "Hi")  # the source raised
    assert _final_status("", False, False) == ("stopped", "")
    assert _final_status("par", False, False) == ("stopped", "par")


@pytest.mark.parametrize(
    "text,expected",
    [
        ("", "New chat"),
        ("   \n\t ", "New chat"),
        ("  hello   world \n there ", "hello world there"),
        ("x" * 80, "x" * 80),
        ("x" * 81, "x" * 79 + "…"),
        ("a" * 78 + "😀" + "tail", "a" * 78 + "😀…"),  # 79 code points: the emoji is whole
    ],
)
def test_derive_chat_title_rule(text, expected):
    assert conv.derive_chat_title(text) == expected


def test_seed_to_save_only_for_a_chat_without_messages():
    seed = [ChatMessageDTO(role="user", content="[Prior conversation context]\nSummary: x")]
    assert conv._seed_to_save(0, seed) == seed
    assert conv._seed_to_save(2, seed) == []


def test_auto_title_rules():
    seed_text = "[Prior conversation context]\nSummary: s"
    # the question titles a new chat, never the seed
    assert conv._auto_title("", False, None, "What is a heron?") == "What is a heron?"
    assert conv._auto_title("New chat", False, None, seed_text) == seed_text[:80].replace("\n", " ")
    # a member's own title and a real title are left alone
    assert conv._auto_title("Trip", True, None, "q") is None
    assert conv._auto_title("Trip", False, None, "q") is None
    # a legacy chat continued in place keeps the title it has in the list
    assert conv._auto_title("", False, "First line\nsecond", "q") == "First line"


# ── the recorder ─────────────────────────────────────────────────────────────


def _events(*items):
    for kind, content in items:
        yield StreamEvent(type=kind, content=content)


class _Finish:
    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, **kw):
        self.calls.append(kw)


def test_recorder_saves_what_the_browser_was_sent():
    fin = _Finish()
    rec = _TurnRecorder(
        _events(("text", "Hel"), ("tool_status", "..."), ("text", "lo"), ("error", " boom")), fin
    )
    assert [e.type for e in rec] == ["text", "tool_status", "text", "error"]
    rec.finalize()
    assert fin.calls == [{"content": "Hello boom", "status": "error", "cut_off": False}]


def test_recorder_complete_and_empty_answers():
    fin = _Finish()
    rec = _TurnRecorder(_events(("text", "Hello")), fin)
    list(rec)
    rec.finalize()
    assert fin.calls[-1] == {"content": "Hello", "status": "complete", "cut_off": False}

    for items in ((), (("tool_status", "x"),)):  # stream ends with no text at all
        fin = _Finish()
        rec = _TurnRecorder(_events(*items), fin)
        list(rec)
        rec.finalize()
        assert fin.calls == [{"content": _EMPTY_ANSWER_TEXT, "status": "error", "cut_off": False}]


def test_recorder_saves_an_answer_of_zero_characters_as_no_content():
    fin = _Finish()
    rec = _TurnRecorder(_events(("text", "\x00"), ("text", "\x00")), fin)
    list(rec)
    rec.finalize()
    assert fin.calls == [{"content": _EMPTY_ANSWER_TEXT, "status": "error", "cut_off": False}]


def test_recorder_joins_an_emoji_streamed_in_two_halves():
    fin = _Finish()
    rec = _TurnRecorder(_events(("text", "hi \ud83d"), ("text", "\ude00")), fin)
    list(rec)
    rec.finalize()
    assert fin.calls[-1]["content"] == "hi \U0001f600"


def test_source_raises_saves_error_status():
    def source():
        yield StreamEvent(type="text", content="Hi")
        raise RuntimeError("provider fell over")

    fin = _Finish()
    rec = _TurnRecorder(source(), fin)
    with pytest.raises(RuntimeError):  # the exception still propagates out of the body
        list(rec)
    rec.finalize()
    assert fin.calls == [{"content": "Hi", "status": "error", "cut_off": False}]


def test_finalize_twice_is_noop_and_late_chunks_are_dropped():
    fin = _Finish()
    gate = threading.Event()

    def source():
        yield StreamEvent(type="text", content="Hi")
        gate.wait(5)
        yield StreamEvent(type="text", content=" late")

    rec = _TurnRecorder(source(), fin)
    it = iter(rec)
    next(it)
    rec.finalize()  # the client went away; the source is still blocked in another thread
    rec.finalize()
    gate.set()
    next(it)  # a late chunk after finalize is dropped, not recorded
    assert fin.calls == [{"content": "Hi", "status": "stopped", "cut_off": False}]


# ── direct ASGI: the finaliser runs however the request ends ─────────────────


@pytest.fixture
def gc_off():
    """Prove the save does not depend on garbage-collection timing."""
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


def _saving_response(items, fin, *, block_after_first=None):
    def source():
        for kind, content in items:
            yield StreamEvent(type=kind, content=content)
            if block_after_first is not None:
                block_after_first.wait(10)

    from routes.chat import stream_completion

    rec = _TurnRecorder(source(), fin)
    return _SavingStreamingResponse(
        stream_completion(rec, "claude"), on_close=rec.finalize, media_type="text/event-stream"
    )


def _scope(spec: str) -> dict:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec},
        "method": "POST",
        "path": "/x",
        "headers": [],
    }


def test_disconnect_spec_2_3_runs_finaliser(gc_off):
    """uvicorn's ``spec_version`` 2.3: a task group listens for ``http.disconnect`` and
    cancels the stream while the body is blocked between tokens."""
    fin = _Finish()
    release = threading.Event()
    response = _saving_response(
        [("text", "Hi"), ("text", " there")], fin, block_after_first=release
    )

    async def run():
        first_body = asyncio.Event()
        sent: list[dict] = []

        async def send(message):
            sent.append(message)
            if message["type"] == "http.response.body" and b"Hi" in message.get("body", b""):
                first_body.set()

        async def receive():
            await first_body.wait()
            return {"type": "http.disconnect"}

        await asyncio.wait_for(response(_scope("2.3"), receive, send), timeout=5)

    asyncio.run(run())
    # the row is saved as soon as the call returns, with the text so far
    assert fin.calls == [{"content": "Hi", "status": "stopped", "cut_off": False}]
    release.set()


def test_disconnect_spec_2_4_runs_finaliser(gc_off):
    """``spec_version`` 2.4+: no listener; a failing ``send`` becomes ``ClientDisconnect``."""
    fin = _Finish()
    response = _saving_response([("text", "Hi"), ("text", " there")], fin)

    async def run():
        body_messages = 0

        async def send(message):
            nonlocal body_messages
            if message["type"] == "http.response.body":
                body_messages += 1
                if body_messages == 2:  # the chunk carrying "Hi"
                    raise OSError("client went away")

        async def receive():
            await asyncio.sleep(30)

        with pytest.raises(ClientDisconnect):
            await asyncio.wait_for(response(_scope("2.4"), receive, send), timeout=5)

    asyncio.run(run())
    assert fin.calls == [{"content": "Hi", "status": "stopped", "cut_off": False}]


# ── the route ────────────────────────────────────────────────────────────────


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def chat_env(monkeypatch):
    import services.privacy_mode as privacy_mode

    import config as _config

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(privacy_mode, "blocks_remote_models", lambda user_id: False)
    monkeypatch.setattr(
        privacy_mode, "resolve_model_for_request", lambda model, user_id: (model, None)
    )
    monkeypatch.setattr(_config, "get_model_config", lambda m: {"tools": False})
    monkeypatch.setattr(
        _config, "is_model_enabled", lambda m, *, user_id=None, _privacy_blocks_remote=False: True
    )
    monkeypatch.setattr(_config, "get_llm_provider", lambda *a, **kw: MagicMock())
    monkeypatch.setattr(v1_chat, "build_injected_context", _no_injection)
    calls = {"begin": [], "finish": [], "ask_stream": 0}

    def begin(**kw):
        calls["begin"].append(kw)
        return conv.TurnIds(
            user_message_id=kw["user_message_id"], assistant_message_id=str(uuid.uuid4())
        )

    def finish(**kw):
        calls["finish"].append(kw)

    def ask_stream(question, **kw):
        calls["ask_stream"] += 1
        yield StreamEvent(type="text", content="Hello")

    monkeypatch.setattr(v1_chat, "begin_turn", begin)
    monkeypatch.setattr(v1_chat, "finish_turn", finish)
    monkeypatch.setattr(v1_chat, "ask_stream", ask_stream)
    return calls


def _no_injection(question, history, model, user_id, *, auto_rag_point_ids=None, **kw):
    from models.context_injection import ContextInjectionResult

    return ContextInjectionResult(
        messages=history, citations=[], auto_rag_point_ids=auto_rag_point_ids or set()
    )


def _body(**extra):
    return {
        "model": "claude",
        "stream": True,
        "messages": [{"role": "user", "content": "hi"}],
        **extra,
    }


def _sse(resp):
    return [
        json.loads(line.removeprefix("data: "))
        for line in resp.text.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]


def test_route_saves_a_turn_and_tells_the_browser_the_ids(client, chat_env):
    cid, mid, after = (str(uuid.uuid4()) for _ in range(3))
    resp = client.post(
        "/api/v1/chat/completions",
        json=_body(conversation_id=cid, user_message_id=mid, after_message_id=after),
    )
    assert resp.status_code == 200
    first = _sse(resp)[0]["lumogis"]["conversation"]
    assert first["conversation_id"] == cid and first["user_message_id"] == mid
    (begin,) = chat_env["begin"]
    assert begin["after_message_id"] == after and begin["question"] == "hi"
    (fin,) = chat_env["finish"]
    assert fin["content"] == "Hello" and fin["status"] == "complete"
    assert fin["assistant_message_id"] == first["assistant_message_id"]


def test_route_returns_saving_response(client, chat_env, monkeypatch):
    seen: list[type] = []
    real = v1_chat._stream_response

    def spy(**kw):
        resp = real(**kw)
        seen.append(type(resp))
        return resp

    monkeypatch.setattr(v1_chat, "_stream_response", spy)
    client.post(
        "/api/v1/chat/completions",
        json=_body(conversation_id=str(uuid.uuid4()), user_message_id=str(uuid.uuid4())),
    )
    client.post("/api/v1/chat/completions", json=_body())
    assert seen[0] is _SavingStreamingResponse
    # no conversation_id: nothing saved, still closed
    assert seen[1] is v1_chat._ClosingStreamingResponse
    assert len(chat_env["begin"]) == 1  # nothing saved without a conversation_id


@pytest.mark.parametrize(
    "extra,code",
    [
        (
            {"conversation_id": "nope", "user_message_id": str(uuid.uuid4())},
            "invalid_conversation_id",
        ),
        ({"conversation_id": str(uuid.uuid4())}, "user_message_id_required"),
        ({"conversation_id": str(uuid.uuid4()), "user_message_id": "nope"}, "invalid_message_id"),
        (
            {
                "conversation_id": str(uuid.uuid4()),
                "user_message_id": str(uuid.uuid4()),
                "after_message_id": "nope",
            },
            "invalid_message_id",
        ),
        (
            {
                "conversation_id": str(uuid.uuid4()),
                "user_message_id": str(uuid.uuid4()),
                "document_id": 3,
            },
            "document_chat_removed",
        ),
        # LUM-1030: refused with or without a saved chat, before anything is saved.
        ({"document_id": 3}, "document_chat_removed"),
        ({"user_message_id": str(uuid.uuid4())}, "invalid_conversation_id"),
    ],
)
def test_route_rejects_bad_turn_ids(client, chat_env, extra, code):
    resp = client.post("/api/v1/chat/completions", json=_body(**extra))
    assert resp.status_code == 422
    assert resp.json()["detail"]["error"] == code
    assert chat_env["begin"] == [] and chat_env["ask_stream"] == 0


def test_C5_a_null_document_id_is_a_plain_turn(client, chat_env):
    # VERIFY-PLAN: LUM-1030 C5 — `document_id: null` reads as absent, so the turn is saved.
    cid, mid = (str(uuid.uuid4()) for _ in range(2))
    resp = client.post(
        "/api/v1/chat/completions",
        json=_body(conversation_id=cid, user_message_id=mid, document_id=None),
    )
    assert resp.status_code == 200
    (begin,) = chat_env["begin"]
    assert begin["question"] == "hi"


@pytest.mark.parametrize(
    "exc,status_code,code",
    [
        (conv.ConversationNotFoundError("x"), 404, "conversation_not_found"),
        (conv.DuplicateMessageError("x"), 409, "duplicate_message_id"),
        (conv.StaleHistoryError("x"), 409, "stale_history"),
        (RuntimeError("db down"), 503, "conversation_store_unavailable"),
    ],
)
def test_begin_turn_failures_map_to_the_contract_and_the_model_is_not_called(
    client, chat_env, monkeypatch, exc, status_code, code
):
    def boom(**kw):
        raise exc

    monkeypatch.setattr(v1_chat, "begin_turn", boom)
    resp = client.post(
        "/api/v1/chat/completions",
        json=_body(conversation_id=str(uuid.uuid4()), user_message_id=str(uuid.uuid4())),
    )
    assert resp.status_code == status_code
    assert resp.json()["detail"] == {"error": code}
    assert chat_env["ask_stream"] == 0 and chat_env["finish"] == []


def test_preflight_failure_saves_nothing(client, chat_env, monkeypatch):
    from services.connector_credentials import ConnectorNotConfigured

    import config as _config

    def no_key(*a, **kw):
        raise ConnectorNotConfigured("llm_anthropic")

    monkeypatch.setattr(_config, "get_llm_provider", no_key)
    resp = client.post(
        "/api/v1/chat/completions",
        json=_body(conversation_id=str(uuid.uuid4()), user_message_id=str(uuid.uuid4())),
    )
    assert resp.status_code == 503
    assert chat_env["begin"] == []  # begin_turn runs only after the pre-flight


def test_exception_before_response_finishes_turn(client, chat_env, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("stream setup failed")

    monkeypatch.setattr(v1_chat, "stream_completion", boom)
    with pytest.raises(RuntimeError):
        client.post(
            "/api/v1/chat/completions",
            json=_body(conversation_id=str(uuid.uuid4()), user_message_id=str(uuid.uuid4())),
        )
    # the reserved row is finished as an error, not left `streaming` for 15 minutes
    (fin,) = chat_env["finish"]
    assert fin["status"] == "error" and fin["content"] == ""


def test_non_stream_saves_the_answer_and_names_the_ids(client, chat_env, monkeypatch):
    monkeypatch.setattr(v1_chat, "ask", lambda *a, **kw: "a full answer")
    cid, mid = str(uuid.uuid4()), str(uuid.uuid4())
    resp = client.post(
        "/api/v1/chat/completions",
        json=_body(stream=False, conversation_id=cid, user_message_id=mid),
    )
    assert resp.status_code == 200
    assert resp.json()["lumogis"]["conversation"]["user_message_id"] == mid
    (fin,) = chat_env["finish"]
    assert fin["content"] == "a full answer" and fin["status"] == "complete"


def test_non_stream_empty_answer_is_an_error(client, chat_env, monkeypatch):
    monkeypatch.setattr(v1_chat, "ask", lambda *a, **kw: "   ")
    client.post(
        "/api/v1/chat/completions",
        json=_body(
            stream=False, conversation_id=str(uuid.uuid4()), user_message_id=str(uuid.uuid4())
        ),
    )
    (fin,) = chat_env["finish"]
    assert fin["status"] == "error" and fin["content"] == _EMPTY_ANSWER_TEXT


def test_non_stream_answer_of_zero_characters_is_an_error(client, chat_env, monkeypatch):
    monkeypatch.setattr(v1_chat, "ask", lambda *a, **kw: "\x00\x00")
    client.post(
        "/api/v1/chat/completions",
        json=_body(
            stream=False, conversation_id=str(uuid.uuid4()), user_message_id=str(uuid.uuid4())
        ),
    )
    (fin,) = chat_env["finish"]
    assert fin["status"] == "error" and fin["content"] == _EMPTY_ANSWER_TEXT


def test_non_stream_failure_keeps_the_question_with_an_error_answer(client, chat_env, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("model failed")

    monkeypatch.setattr(v1_chat, "ask", boom)
    resp = client.post(
        "/api/v1/chat/completions",
        json=_body(
            stream=False, conversation_id=str(uuid.uuid4()), user_message_id=str(uuid.uuid4())
        ),
    )
    assert resp.status_code == 503
    (fin,) = chat_env["finish"]
    assert fin["status"] == "error" and fin["content"] == ""


@pytest.mark.parametrize("stream", [True, False])
def test_source_refs_failure_reserves_no_answer(client, chat_env, monkeypatch, stream):
    """LUM-1050: a reserved answer that never reaches ``finish_turn`` stays live."""

    def boom(*a, **kw):
        raise TypeError("bad citation")

    monkeypatch.setattr(v1_chat, "_source_refs_for_save", boom)
    with pytest.raises(TypeError, match="bad citation"):
        client.post(
            "/api/v1/chat/completions",
            json=_body(
                stream=stream, conversation_id=str(uuid.uuid4()), user_message_id=str(uuid.uuid4())
            ),
        )
    assert chat_env["begin"] == []


def test_non_stream_saves_the_answer_before_building_the_response(client, chat_env, monkeypatch):
    """LUM-1050: nothing that can raise after ``ask()`` may leave the answer unsaved (live)."""

    def boom(*a, **kw):
        raise RuntimeError("response build failed")

    monkeypatch.setattr(v1_chat, "ask", lambda *a, **kw: "a full answer")
    monkeypatch.setattr(v1_chat, "LumogisChatExtensions", boom)
    with pytest.raises(RuntimeError, match="response build failed"):
        client.post(
            "/api/v1/chat/completions",
            json=_body(
                stream=False, conversation_id=str(uuid.uuid4()), user_message_id=str(uuid.uuid4())
            ),
        )
    (fin,) = chat_env["finish"]
    assert fin["content"] == "a full answer" and fin["status"] == "complete"


# ── LUM-1015: replace, cut-off, heartbeat, citations ─────────────────────────


def _saved_ids(**extra):
    return {
        "conversation_id": str(uuid.uuid4()),
        "user_message_id": str(uuid.uuid4()),
        "after_message_id": str(uuid.uuid4()),
        **extra,
    }


def test_validate_turn_ids_replaces_requires_conversation(client, chat_env):
    resp = client.post(
        "/api/v1/chat/completions",
        json=_body(user_message_id=str(uuid.uuid4()), replaces_message_id=str(uuid.uuid4())),
    )
    assert resp.status_code == 422 and resp.json()["detail"]["error"] == "invalid_conversation_id"
    resp = client.post(
        "/api/v1/chat/completions", json=_body(replaces_message_id=str(uuid.uuid4()))
    )
    assert resp.status_code == 422 and resp.json()["detail"]["error"] == "invalid_conversation_id"


def test_validate_turn_ids_replaces_requires_after(client, chat_env):
    ids = _saved_ids(replaces_message_id=str(uuid.uuid4()))
    del ids["after_message_id"]
    resp = client.post("/api/v1/chat/completions", json=_body(**ids))
    assert resp.status_code == 422 and resp.json()["detail"]["error"] == "after_message_id_required"
    assert chat_env["begin"] == []


def test_validate_turn_ids_replaces_bad_uuid(client, chat_env):
    resp = client.post(
        "/api/v1/chat/completions", json=_body(**_saved_ids(replaces_message_id="nope"))
    )
    assert resp.status_code == 422 and resp.json()["detail"]["error"] == "invalid_message_id"


def test_replace_with_stream_false_422(client, chat_env):
    resp = client.post(
        "/api/v1/chat/completions",
        json=_body(stream=False, **_saved_ids(replaces_message_id=str(uuid.uuid4()))),
    )
    assert resp.status_code == 422 and resp.json()["detail"]["error"] == "replace_needs_stream"
    assert chat_env["begin"] == [] and chat_env["ask_stream"] == 0


@pytest.mark.parametrize(
    "exc,status_code,code",
    [
        (conv.ReplaceTargetNotFoundError("x"), 404, "message_not_found"),
        (conv.AnswerInProgressError("x"), 409, "answer_in_progress"),
    ],
)
def test_begin_turn_replace_errors_map(client, chat_env, monkeypatch, exc, status_code, code):
    def boom(**kw):
        raise exc

    monkeypatch.setattr(v1_chat, "begin_turn", boom)
    resp = client.post(
        "/api/v1/chat/completions",
        json=_body(**_saved_ids(replaces_message_id=str(uuid.uuid4()))),
    )
    assert resp.status_code == status_code and resp.json()["detail"] == {"error": code}
    assert chat_env["ask_stream"] == 0 and chat_env["finish"] == []


def test_route_passes_replaces_to_begin_turn(client, chat_env):
    target = str(uuid.uuid4())
    resp = client.post(
        "/api/v1/chat/completions", json=_body(**_saved_ids(replaces_message_id=target))
    )
    assert resp.status_code == 200
    assert chat_env["begin"][0]["replaces_message_id"] == target
    # a normal turn passes None
    client.post("/api/v1/chat/completions", json=_body(**_saved_ids()))
    assert chat_env["begin"][1]["replaces_message_id"] is None


def test_replace_turn_uses_same_tools_flag(client, chat_env, monkeypatch):
    import config as _config

    monkeypatch.setattr(_config, "get_model_config", lambda m: {"tools": True})
    seen: list[bool] = []

    def ask_stream(question, **kw):
        seen.append(kw["use_tools"])
        yield StreamEvent(type="text", content="x")

    monkeypatch.setattr(v1_chat, "ask_stream", ask_stream)
    client.post("/api/v1/chat/completions", json=_body(**_saved_ids()))
    client.post(
        "/api/v1/chat/completions",
        json=_body(**_saved_ids(replaces_message_id=str(uuid.uuid4()))),
    )
    assert seen == [True, True]


# cut-off ---------------------------------------------------------------------


def test_recorder_cut_off_saves_complete_with_flag():
    fin = _Finish()
    rec = _TurnRecorder(_events(("text", "x"), ("cut_off", "")), fin)
    list(rec)
    rec.finalize()
    assert fin.calls == [{"content": "x", "status": "complete", "cut_off": True}]


def test_recorder_cut_off_then_error_is_not_cut_off():
    fin = _Finish()
    rec = _TurnRecorder(_events(("text", "x"), ("cut_off", ""), ("error", " boom")), fin)
    list(rec)
    rec.finalize()
    assert fin.calls[0]["status"] == "error" and fin.calls[0]["cut_off"] is False


def test_recorder_stopped_has_no_cut_off():
    fin = _Finish()
    rec = _TurnRecorder(iter([StreamEvent(type="text", content="par")]), fin)
    next(iter(rec))
    rec.finalize()  # Stop before the end event
    assert fin.calls == [{"content": "par", "status": "stopped", "cut_off": False}]


def test_cut_off_with_empty_text_is_error():
    fin = _Finish()
    rec = _TurnRecorder(_events(("cut_off", "")), fin)
    list(rec)
    rec.finalize()
    assert fin.calls == [{"content": _EMPTY_ANSWER_TEXT, "status": "error", "cut_off": False}]


def test_stream_completion_length_finish_reason():
    from routes.chat import stream_completion

    def last_finish(items):
        chunks = [
            json.loads(c.removeprefix("data: "))
            for c in stream_completion(_events(*items), "m")
            if c.startswith("data: ") and "[DONE]" not in c
        ]
        assert not any("cut_off" in json.dumps(c) for c in chunks)
        return chunks[-1]["choices"][0]["finish_reason"]

    assert last_finish([("text", "a"), ("cut_off", "")]) == "length"
    assert last_finish([("text", "a")]) == "stop"


def test_stream_completion_marks_a_model_error():
    """LUM-1188: the sentence stays in ``content`` for other OpenAI-compatible clients."""
    from routes.chat import stream_completion

    chunks = [
        json.loads(c.removeprefix("data: "))
        for c in stream_completion(_events(("text", "a"), ("error", "It failed.")), "m")
        if "[DONE]" not in c
    ]
    text, error = [c for c in chunks if c["choices"][0]["delta"].get("content")]
    assert "lumogis" not in text
    assert error["choices"][0]["delta"] == {"content": "It failed."}
    assert error["choices"][0]["finish_reason"] is None
    assert error["lumogis"] == {"error": True}
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


def test_cut_off_end_to_end_stub_provider(client, chat_env, monkeypatch):
    """A stub provider ends at its length limit: SSE says "length", the turn is saved cut off."""
    import loop as loop_mod
    from models.llm import LLMEvent

    class Provider:
        def chat_stream(self, messages, tools=None, system=None, max_tokens=None, thinking=False):
            yield LLMEvent(type="text", content="abc")
            yield LLMEvent(type="end", stop_reason="length")

    monkeypatch.undo  # the real ask_stream, not chat_env's stub
    monkeypatch.setattr(v1_chat, "ask_stream", loop_mod.ask_stream)
    monkeypatch.setattr(loop_mod.config, "get_llm_provider", lambda *a, **kw: Provider())
    resp = client.post("/api/v1/chat/completions", json=_body(**_saved_ids()))
    assert resp.status_code == 200
    chunks = _sse(resp)
    assert chunks[-1]["choices"][0]["finish_reason"] == "length"
    (fin,) = chat_env["finish"]
    assert (fin["content"], fin["status"], fin["cut_off"]) == ("abc", "complete", True)


def test_conversation_message_cut_off_default_false():
    row = {
        "message_id": uuid.uuid4(),
        "seq": 1,
        "role": "assistant",
        "content": "a",
        "created_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
    }
    assert conv._message_from_row(row).cut_off is False
    assert conv._message_from_row({**row, "cut_off": True}).cut_off is True


# heartbeat -------------------------------------------------------------------


def _run(coro):
    return asyncio.run(coro)


def test_heartbeat_emitted_while_waiting():
    gate = threading.Event()

    def source():
        gate.wait(10)
        yield "item"

    async def go():
        agen = v1_chat._iterate_abandonable(source(), heartbeat_s=0.01)
        first, second = await agen.__anext__(), await agen.__anext__()
        gate.set()
        third = await agen.__anext__()
        await agen.aclose()
        return first, second, third

    assert _run(go()) == (": ping\n\n", ": ping\n\n", "item")


def test_heartbeat_none_unchanged():
    async def go():
        return [i async for i in v1_chat._iterate_abandonable(iter(["a", "b"]))]

    assert _run(go()) == ["a", "b"]
    assert _run(_collect(v1_chat._iterate_abandonable(iter(["a", "b"]), heartbeat_s=5.0))) == [
        "a",
        "b",
    ]


async def _collect(agen):
    return [i async for i in agen]


def test_heartbeat_cancel_abandons_thread(recwarn):
    gate = threading.Event()

    def source():
        gate.wait(30)
        raise RuntimeError("late failure of an abandoned next()")
        yield  # pragma: no cover

    async def go():
        agen = v1_chat._iterate_abandonable(source(), heartbeat_s=0.01)
        assert await agen.__anext__() == ": ping\n\n"
        await asyncio.wait_for(agen.aclose(), 5)  # returns although next() is still blocked
        gate.set()
        await asyncio.sleep(0.2)  # the abandoned thread finishes with its exception
        gc.collect()

    _run(go())
    assert not [w for w in recwarn if "never retrieved" in str(w.message)]


def test_heartbeat_constant_is_wired(monkeypatch):
    assert v1_chat._HEARTBEAT_S == 15.0
    seen: list[float | None] = []
    real = v1_chat._iterate_abandonable

    def spy(iterable, *, heartbeat_s=None):
        seen.append(heartbeat_s)
        return real(iterable, heartbeat_s=heartbeat_s)

    monkeypatch.setattr(v1_chat, "_iterate_abandonable", spy)
    turn = conv.TurnIds(user_message_id="u", assistant_message_id="a")
    kw = dict(
        question="q", history=[], effective_model="m", use_tools=False, user_id="u",
        auto_rag_point_ids=set(), system_note=None, citation_dtos=[], privacy_meta=None,
    )  # fmt: skip
    monkeypatch.setattr(v1_chat, "ask_stream", lambda *a, **k: iter(()))
    v1_chat._stream_response(turn=None, turn_ids=None, finish=None, **kw)
    ids = v1_chat.TurnIdsIn("c", "u", None)
    v1_chat._stream_response(turn=turn, turn_ids=ids, finish=lambda **k: None, **kw)
    assert seen == [15.0, 15.0]


# citations -------------------------------------------------------------------


def test_snippet_rule():
    from routes.chat import _snippet

    assert _snippet("  a \n\t b ") == "a b"
    assert _snippet("") is None and _snippet("   ") is None and _snippet(None) is None
    long = " ".join(["word"] * 100)
    cut = _snippet(long)
    assert cut is not None and cut.endswith("…") and len(cut) <= 201
    assert cut[:-1].split(" ")[-1] == "word"  # cut on a word boundary
    assert _snippet("x" * 300) == "x" * 200 + "…"  # no space to cut at


def _citation(path="a.pdf", owner="u1", scope="personal", snippet="text"):
    from models.context_injection import DocumentCitation

    return DocumentCitation(
        chunk_index=0, file_path=path, score=0.5, score_kind="rerank",
        snippet=snippet, owner_user_id=owner, scope=scope,
    )  # fmt: skip


def test_citation_dto_carries_snippet_and_document_id(monkeypatch):
    from auth import UserContext

    keys: list = []

    def fake(user, k):
        keys.extend(k)
        return {("a.pdf", "personal", "u1"): 7}

    monkeypatch.setattr(v1_chat, "resolve_citation_documents", fake)
    linked = v1_chat._link_citations(UserContext(user_id="u1"), [_citation(), _citation("b.pdf")])
    dtos = v1_chat._citations_to_dto(linked)
    assert keys == [("a.pdf", "personal", "u1"), ("b.pdf", "personal", "u1")]
    assert (dtos[0].document_id, dtos[0].snippet) == (7, "text")
    assert (dtos[1].document_id, dtos[1].snippet) == (None, None)  # unresolved: no snippet
    assert "owner_user_id" not in dtos[0].model_dump()


def test_citation_lookup_failure_keeps_stream(monkeypatch, caplog):
    from auth import UserContext

    def boom(user, keys):
        raise RuntimeError("db down for secret/path.pdf")

    monkeypatch.setattr(v1_chat, "resolve_citation_documents", boom)
    with caplog.at_level("WARNING"):
        linked = v1_chat._link_citations(UserContext(user_id="u1"), [_citation()])
    assert linked[0].document_id is None and linked[0].snippet is None
    assert "citation lookup failed (RuntimeError)" in caplog.text
    assert "secret/path.pdf" not in caplog.text


def test_stream_response_keeps_snippet_and_document_id(monkeypatch):
    from models.api_v1 import DocumentCitationDTO

    dto = DocumentCitationDTO(
        chunk_index=1, file_path="a.pdf", score=0.5, score_kind="rerank", document_id=7, snippet="s"
    )
    monkeypatch.setattr(v1_chat, "ask_stream", lambda *a, **k: iter(()))
    resp = v1_chat._stream_response(
        question="q", history=[], effective_model="m", use_tools=False, user_id="u",
        auto_rag_point_ids=set(), system_note=None, citation_dtos=[dto], privacy_meta=None,
        turn=None, turn_ids=None, finish=None,
    )  # fmt: skip

    async def first_chunk():
        async for chunk in resp.body_iterator:
            return chunk

    first = json.loads(_run(first_chunk()).removeprefix("data: "))
    cit = first["lumogis"]["context_citations"][0]
    assert cit["snippet"] == "s" and cit["document_id"] == 7


def test_stream_completion_citation_shape_unchanged_without_extras():
    from models.context_injection import DocumentCitation
    from routes.chat import stream_completion

    c = DocumentCitation(chunk_index=2, file_path="a", score=1.0, score_kind="rerank")
    first = next(iter(stream_completion(iter(()), "m", context_citations=[c])))
    got = json.loads(first.removeprefix("data: "))["lumogis"]["context_citations"][0]
    assert set(got) == {"chunk_index", "file_path", "score", "score_kind"}


def test_source_refs_for_save_includes_snippet_and_no_owner():
    from models.api_v1 import DocumentCitationDTO

    dto = DocumentCitationDTO(
        chunk_index=1, file_path="a.pdf", score=0.5, score_kind="rerank", document_id=7, snippet="s"
    )
    (ref,) = v1_chat._source_refs_for_save([dto])
    assert ref["snippet"] == "s" and ref["document_id"] == 7 and "owner_user_id" not in ref


def test_source_refs_for_save_falls_back_without_snippets():
    from models.api_v1 import DocumentCitationDTO

    dto = DocumentCitationDTO(
        chunk_index=1, file_path="a.pdf", score=0.5, score_kind="rerank",
        document_id=7, snippet="é" * 800,  # JSON-escaped to 6 bytes a character: over 4096 B
    )  # fmt: skip
    (ref,) = v1_chat._source_refs_for_save([dto])
    assert "snippet" not in ref and ref["document_id"] == 7


def test_enrichment_drops_snippet_when_unresolved(monkeypatch):
    from auth import UserContext
    from routes.chat import stream_completion

    monkeypatch.setattr(
        v1_chat, "resolve_citation_documents", lambda u, k: {("a.pdf", "personal", "u1"): 3}
    )
    linked = v1_chat._link_citations(
        UserContext(user_id="u1"), [_citation("a.pdf"), _citation("gone.pdf")]
    )
    first = next(iter(stream_completion(iter(()), "m", context_citations=linked)))
    cits = json.loads(first.removeprefix("data: "))["lumogis"]["context_citations"]
    assert cits[0]["document_id"] == 3 and cits[0]["snippet"] == "text"
    assert "document_id" not in cits[1] and "snippet" not in cits[1]


def test_message_from_row_legacy_append_has_cut_off():
    import datetime as dt

    row = {
        "message_id": uuid.uuid4(), "seq": 3, "status": "complete", "role": "user",
        "content": "x", "created_at": dt.datetime.now(dt.timezone.utc),
        "model": None, "source_refs": None, "action_proposal_id": None,
    }  # fmt: skip
    assert conv._message_from_row(row).cut_off is False
