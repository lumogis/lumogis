# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""How a chat's history sits against the model's budget (LUM-1013, B21-B23b).

Unit lane, no database. What is NOT claimed here: whether ``history_share`` is a good
estimate of the model's real token use, and what the browser makes of the numbers (the
long-chat notice is proven in Vitest and Playwright). What IS proved: the pure measurement
(B21), that every return path of both context builders carries it and measures every
branch against the same plain-turn slice (B22, B22b), and that the first SSE chunk carries
it on saved and unsaved turns (B23, B23b).
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from datetime import timezone
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from models.api_v1 import ChatMessageDTO
from models.context_injection import ContextInjectionResult
from models.memory import ContextHit
from models.memory import DocumentContextHit
from models.stream import StreamEvent
from routes import chat as chat_route
from routes.api_v1 import chat as v1_chat
from routes.chat import _HISTORY_SHARE_PLAIN
from routes.chat import build_injected_context
from services.chat_attachments import TurnAttachment
from services.context_budget import HistoryFit
from services.context_budget import estimate_tokens
from services.context_budget import measure_history_fit

import config
from services import conversations as conv

SCOPED_PATH = "/w/u/aaaa_boiler-invoice.pdf"


def _msgs(*texts: str) -> list[dict]:
    return [
        {"role": "user" if i % 2 == 0 else "assistant", "content": t} for i, t in enumerate(texts)
    ]


# ── B21 ──────────────────────────────────────────────────────────────────────


def test_measure_history_fit_no_drop_half_share():
    history = _msgs("x" * 400, "y" * 400)  # 100 + 100 tokens
    total = sum(estimate_tokens(m["content"]) for m in history)
    fit = measure_history_fit(history, history, total * 2)
    assert fit == HistoryFit(dropped=0, share=0.5)


def test_measure_history_fit_counts_dropped_messages():
    history = _msgs(*["word " * 40] * 5)
    assert measure_history_fit(history, history[3:], 10_000).dropped == 3
    # a trimmed list that is somehow longer never reports a negative drop
    assert measure_history_fit(history[:1], history, 10_000).dropped == 0


def test_measure_history_fit_zero_reference_with_content_is_ten():
    assert measure_history_fit(_msgs("hello there"), [], 0).share == 10.0
    assert measure_history_fit(_msgs("hello there"), [], -5).share == 10.0


def test_measure_history_fit_empty_history_is_zero_even_with_zero_reference():
    assert measure_history_fit([], [], 1000) == HistoryFit(dropped=0, share=0.0)
    assert measure_history_fit([], [], 0) == HistoryFit(dropped=0, share=0.0)
    # only non-text content (image parts) has no estimated tokens either
    parts = [{"role": "user", "content": [{"type": "image"}]}]
    assert measure_history_fit(parts, parts, 0).share == 0.0


def test_measure_history_fit_rounds_to_two_places_and_caps_at_ten():
    one = _msgs("x" * 4)  # 1 token
    assert estimate_tokens("x" * 4) == 1
    assert measure_history_fit(one, one, 3).share == 0.33
    assert measure_history_fit(one, one, 7).share == 0.14
    big = _msgs("x" * 4000)  # 1000 tokens
    assert measure_history_fit(big, big, 10).share == 10.0  # 100x, capped


# ── builders: real truncate_messages, retrieval stubbed ──────────────────────

BUDGET = 2048
ATTACHMENT = TurnAttachment(
    id="a1",
    filename="notes.txt",
    kind="document",
    stored_path=None,
    stored_suffix=".txt",
    mime_type="text/plain",
    text="short attached text",
    text_truncated=False,
    current=True,
    created_at=datetime.now(timezone.utc),
)


def _long_history(turns: int = 30, words: int = 80) -> list[dict]:
    h: list[dict] = []
    for i in range(turns):
        h.append({"role": "user", "content": f"question {i} " + "word " * words})
        h.append({"role": "assistant", "content": f"answer {i} " + "word " * words})
    return h


def _stub_retrieval(monkeypatch, *, hits: bool, budget: int = BUDGET):
    """Real ``allocate`` / ``truncate_messages``; only the budget and retrieval are stubbed.

    Returns the list each ``allocate`` call's ratios are appended to.
    """
    ratios_seen: list[dict] = []
    real_allocate = chat_route.allocate

    def spy_allocate(total, ratios):
        ratios_seen.append(dict(ratios))
        return real_allocate(total, ratios)

    monkeypatch.setattr(chat_route, "allocate", spy_allocate)
    monkeypatch.setattr(chat_route, "get_budget", lambda model: budget)
    monkeypatch.setattr(
        "services.memory.retrieve_context",
        lambda *a, **k: (
            [ContextHit(session_id="s", summary="Earlier chat.", score=0.7, scope="personal")]
            if hits
            else []
        ),
    )
    monkeypatch.setattr(
        "services.auto_rag.retrieve_document_context",
        lambda *a, **k: (
            [
                DocumentContextHit(
                    file_path=SCOPED_PATH,
                    chunk_text="Warranty valid until 14 March 2028.",
                    chunk_index=0,
                    score=0.8,
                    score_kind="bi_encoder",
                    point_id="p1",
                )
            ]
            if hits
            else []
        ),
    )
    monkeypatch.setattr(config, "get_graph_mode", lambda: "disabled")
    monkeypatch.setattr(config, "get_memory_hint_enabled", lambda: True)
    return ratios_seen


def _build(branch: str, history, *, member_tokens: int = 0):
    kwargs: dict = {}
    if branch == "scoped":
        kwargs["scoped_file_path"] = SCOPED_PATH
    elif branch == "attachment":
        kwargs["attachments"] = (ATTACHMENT,)
        kwargs["image_tokens"] = 300  # one photo
    return build_injected_context(
        "When does the warranty run out?",
        list(history),
        "m",
        "u",
        member_tokens=member_tokens,
        **kwargs,
    )


def _expected_share(history, *, member_tokens: int = 0) -> float:
    total = sum(estimate_tokens(m["content"]) for m in history)
    ref = max(0, int(_HISTORY_SHARE_PLAIN * BUDGET) - member_tokens)
    return min(10.0, round(total / ref, 2))


# (branch, retrieval hits, sanitiser): the six return paths are the three outcomes of each
# builder: no fragments, fragments through the sanitiser's bundle, fragments as plain text.
_PATHS = [
    pytest.param("plain", False, "true", id="plain-no-fragments"),
    pytest.param("plain", True, "true", id="plain-sanitiser"),
    pytest.param("plain", True, "false", id="plain-plain-block"),
    pytest.param("scoped", False, "true", id="scoped-no-fragments"),
    pytest.param("scoped", True, "true", id="scoped-sanitiser"),
    pytest.param("scoped", True, "false", id="scoped-plain-block"),
    pytest.param("attachment", True, "true", id="attachment-sanitiser"),
    pytest.param("attachment", True, "false", id="attachment-plain-block"),
]


@pytest.mark.parametrize("branch,hits,sanitiser", _PATHS)
def test_build_injected_context_sets_history_fit(monkeypatch, branch, hits, sanitiser):
    """B22: every return path of both builders carries a ``HistoryFit`` that saw the trim."""
    monkeypatch.setenv("INJECTION_SANITISER_ENABLED", sanitiser)
    _stub_retrieval(monkeypatch, hits=hits)
    history = _long_history()
    result = _build(branch, history)
    assert isinstance(result.history_fit, HistoryFit)
    # the history really was trimmed by the real truncate_messages at this small budget
    kept = len(result.messages) - (1 if hits or branch == "attachment" else 0)
    assert result.history_fit.dropped == len(history) - kept
    assert result.history_fit.dropped > 0
    assert result.history_fit.share == _expected_share(history)


@pytest.mark.parametrize("branch", ["plain", "scoped"])
def test_short_history_drops_nothing(monkeypatch, branch):
    monkeypatch.setenv("INJECTION_SANITISER_ENABLED", "true")
    _stub_retrieval(monkeypatch, hits=True)
    history = _msgs("hi", "Hello!")
    fit = _build(branch, history).history_fit
    assert fit is not None and fit.dropped == 0 and fit.share < 0.1


def test_member_block_cost_comes_off_the_reference(monkeypatch):
    """The reference is the plain slice minus the member's block, as the budget is."""
    monkeypatch.setenv("INJECTION_SANITISER_ENABLED", "true")
    _stub_retrieval(monkeypatch, hits=True)
    history = _long_history(turns=4)
    base = _build("plain", history).history_fit
    with_member = _build("plain", history, member_tokens=200).history_fit
    assert base is not None and with_member is not None
    assert base.share == _expected_share(history)
    assert with_member.share == _expected_share(history, member_tokens=200) > base.share


def test_history_share_uses_plain_reference(monkeypatch):
    """B22b: one history through the plain, attachment (one photo) and scoped builders gives
    one ``history_share``; ``dropped`` is each turn's own business."""
    monkeypatch.setenv("INJECTION_SANITISER_ENABLED", "true")
    ratios = _stub_retrieval(monkeypatch, hits=True)
    history = _long_history()
    fits = {b: _build(b, history).history_fit for b in ("plain", "attachment", "scoped")}
    assert all(f is not None for f in fits.values())
    assert len({f.share for f in fits.values() if f is not None}) == 1
    # a photo turn's own slice is smaller than the plain turn's, so it may drop more
    assert fits["attachment"].dropped >= fits["plain"].dropped  # type: ignore[union-attr]
    assert fits["scoped"].dropped >= fits["plain"].dropped  # type: ignore[union-attr]
    # the constant is the plain table's history value, not a second copy that can drift
    plain_table = next(r for r in ratios if "session_context" in r)
    assert plain_table["history"] == _HISTORY_SHARE_PLAIN


# ── B23 / B23b: the first SSE chunk ──────────────────────────────────────────


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def chat_env(monkeypatch):
    """The route with the real ``_resolve_scoped_injection`` and the real context builder."""
    import services.privacy_mode as privacy_mode

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("INJECTION_SANITISER_ENABLED", "true")
    monkeypatch.setattr(privacy_mode, "blocks_remote_models", lambda user_id: False)
    monkeypatch.setattr(
        privacy_mode, "resolve_model_for_request", lambda model, user_id: (model, None)
    )
    monkeypatch.setattr(config, "get_model_config", lambda m: {"tools": False})
    monkeypatch.setattr(
        config, "is_model_enabled", lambda m, *, user_id=None, _privacy_blocks_remote=False: True
    )
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **kw: MagicMock())
    _stub_retrieval(monkeypatch, hits=False)
    calls: dict = {"finish": []}

    def begin(**kw):
        return conv.TurnIds(
            user_message_id=kw["user_message_id"], assistant_message_id=str(uuid.uuid4())
        )

    def ask_stream(question, **kw):
        yield StreamEvent(type="text", content="Hello")

    monkeypatch.setattr(v1_chat, "begin_turn", begin)
    monkeypatch.setattr(v1_chat, "finish_turn", lambda **kw: calls["finish"].append(kw))
    monkeypatch.setattr(v1_chat, "ask_stream", ask_stream)
    return calls


def _sse(resp):
    return [
        json.loads(line.removeprefix("data: "))
        for line in resp.text.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]


def _body(messages, *, saved: bool):
    body = {"model": "claude", "stream": True, "messages": messages}
    if saved:
        body.update(
            conversation_id=str(uuid.uuid4()),
            user_message_id=str(uuid.uuid4()),
            after_message_id=str(uuid.uuid4()),
        )
    return body


@pytest.mark.parametrize("saved", [True, False], ids=["saved-turn", "unsaved-turn"])
def test_api_v1_first_chunk_carries_context(client, chat_env, saved):
    """B23: the first chunk's ``lumogis.context`` is the real builder's measurement."""
    history = _long_history()
    messages = history + [{"role": "user", "content": "And now?"}]
    resp = client.post("/api/v1/chat/completions", json=_body(messages, saved=saved))
    assert resp.status_code == 200
    first = _sse(resp)[0]["lumogis"]
    question, route_history = v1_chat._split_messages(
        [ChatMessageDTO(**m) for m in messages]
    )  # what the route really passes
    fit = build_injected_context(question, route_history, "claude", "default").history_fit
    assert fit is not None and fit.dropped > 0
    assert first["context"] == {"history_dropped": fit.dropped, "history_share": fit.share}
    # the saved-turn ids ride in the same object, unchanged
    assert ("conversation" in first) is saved
    # and it is the first chunk only
    assert all("context" not in (c.get("lumogis") or {}) for c in _sse(resp)[1:])


@pytest.mark.parametrize("saved", [True, False], ids=["saved-turn", "unsaved-turn"])
def test_first_chunk_context_on_empty_history(client, chat_env, saved):
    """B23b: the first turn of a new chat reports no drop and no share, not a missing key."""
    resp = client.post(
        "/api/v1/chat/completions",
        json=_body([{"role": "user", "content": "Hello"}], saved=saved),
    )
    assert resp.status_code == 200
    assert _sse(resp)[0]["lumogis"]["context"] == {"history_dropped": 0, "history_share": 0.0}


@pytest.mark.parametrize("saved", [True, False], ids=["saved-turn", "unsaved-turn"])
def test_faked_resolver_without_the_out_param_adds_no_context(client, chat_env, monkeypatch, saved):
    """B23: a test double that never fills ``history_fit_out`` leaves the key out, no error."""
    monkeypatch.setattr(
        v1_chat,
        "_resolve_scoped_injection",
        lambda body, request, **kw: ("hi", [], set(), [], False, None),
    )
    resp = client.post(
        "/api/v1/chat/completions",
        json=_body([{"role": "user", "content": "hi"}], saved=saved),
    )
    assert resp.status_code == 200
    chunks = _sse(resp)
    assert "context" not in (chunks[0].get("lumogis") or {})
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


def test_failed_injection_returns_no_fit(client, chat_env, monkeypatch):
    """An injection that raised answers without context, and says nothing about history."""

    def boom(*a, **k):
        raise RuntimeError("retrieval down")

    monkeypatch.setattr(v1_chat, "build_injected_context", boom)
    resp = client.post(
        "/api/v1/chat/completions", json=_body([{"role": "user", "content": "hi"}], saved=False)
    )
    assert resp.status_code == 200
    assert "context" not in (_sse(resp)[0].get("lumogis") or {})


def test_context_injection_result_defaults_to_no_fit():
    assert (
        ContextInjectionResult(messages=[], citations=[], auto_rag_point_ids=set()).history_fit
        is None
    )
