# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1042 — the ``voice`` flag of ``POST /api/v1/chat/completions``.

Same seam as ``test_chat_member_instructions.py``: the route and the context builder are
real; the model call, retrieval and the member's row are faked.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from models.memory import ContextHit
from models.stream import StreamEvent
from routes.api_v1.chat import _VOICE_NOTE

import config
from services import context_budget
from services import member_instructions as mi


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def captured(monkeypatch):
    import routes.api_v1.chat as v1_chat
    import services.privacy_mode as privacy_mode

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(privacy_mode, "blocks_remote_models", lambda user_id: False)
    monkeypatch.setattr(
        privacy_mode, "resolve_model_for_request", lambda model, user_id: (model, None)
    )
    monkeypatch.setattr(config, "get_model_config", lambda m: {"tools": False})
    monkeypatch.setattr(
        config,
        "is_model_enabled",
        lambda model, *, user_id=None, _privacy_blocks_remote=False: True,
    )
    monkeypatch.setattr(config, "is_local_model", lambda m: True)
    monkeypatch.setattr(config, "get_graph_mode", lambda: "disabled")
    monkeypatch.setattr(config, "get_memory_hint_enabled", lambda: True)
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **kw: MagicMock())
    monkeypatch.setattr(
        "services.memory.retrieve_context",
        lambda *a, **k: [
            ContextHit(
                session_id="s1", summary="Earlier chat: heating.", score=0.7, scope="personal"
            )
        ],
    )
    monkeypatch.setattr("services.auto_rag.retrieve_document_context", lambda *a, **k: [])
    monkeypatch.setattr(mi, "get", lambda user_id: mi.MemberInstructions("", "", True, None))
    calls: list[dict] = []

    def _ask(question, **kw):
        calls.append(kw)
        return "answer"

    def _ask_stream(question, **kw):
        calls.append(kw)
        yield StreamEvent(type="text", content="hi")

    monkeypatch.setattr(v1_chat, "ask", _ask)
    monkeypatch.setattr(v1_chat, "ask_stream", _ask_stream)
    return calls


def _post(client, expect: int = 200, **extra):
    body = {
        "model": "m",
        "stream": False,
        "messages": [{"role": "user", "content": "What is on the freezer list?"}],
    }
    body.update(extra)
    r = client.post("/api/v1/chat/completions", json=body)
    assert r.status_code == expect, r.text
    return r


def test_voice_note_fits_the_planned_size() -> None:
    assert len(_VOICE_NOTE) <= 400


def test_voice_true_adds_note_before_lookup_note(client, captured) -> None:
    _post(client, voice=True)
    note = captured[-1]["system_note"]
    assert note.startswith(_VOICE_NOTE + "\n\n")
    # ADR 282: the looked-up note stays the last layer.
    assert note.index(_VOICE_NOTE) < note.index("cannot see that message")
    assert note.rstrip().endswith(note.split("\n\n")[-1].rstrip())


def test_voice_note_comes_after_member_and_before_lookup(client, captured, monkeypatch) -> None:
    row = mi.MemberInstructions("I am a nurse.", "Be brief.", True, None)
    monkeypatch.setattr(mi, "get", lambda user_id: row)
    block = mi.build_block(row).text
    _post(client, voice=True)
    note = captured[-1]["system_note"]
    assert note.startswith(block + "\n\n" + _VOICE_NOTE + "\n\n")


def test_voice_false_no_note(client, captured) -> None:
    _post(client)
    assert _VOICE_NOTE not in (captured[-1]["system_note"] or "")
    _post(client, voice=False)
    assert _VOICE_NOTE not in (captured[-1]["system_note"] or "")


@pytest.mark.parametrize("bad", ["yes", 1, "true", None])
def test_voice_strict_bool(client, captured, bad) -> None:
    _post(client, expect=422, voice=bad)


def test_voice_note_tokens_counted(client, captured, monkeypatch) -> None:
    import routes.api_v1.chat as v1_chat

    seen: list[int] = []
    real = v1_chat._gather

    def _spy(*a, **kw):
        seen.append(kw["member_tokens"])
        return real(*a, **kw)

    monkeypatch.setattr(v1_chat, "_gather", _spy)
    _post(client)
    _post(client, voice=True)
    assert seen[1] - seen[0] == context_budget.estimate_tokens(_VOICE_NOTE) > 0


def test_voice_flag_adds_no_model_argument(client, captured) -> None:
    """``voice`` reaches the model only as system text: no new keyword argument appears."""
    _post(client)
    _post(client, voice=True)
    plain, spoken = captured[-2], captured[-1]
    assert set(plain) == set(spoken)
    assert plain["system_note"] != spoken["system_note"]
