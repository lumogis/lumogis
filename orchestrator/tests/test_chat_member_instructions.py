# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1018 — a member's personal instructions in the system string of a Lumogis Web chat.

The route is real (``POST /api/v1/chat/completions`` through ``TestClient``), as is the
context builder and its looked-up note. Faked: the model call (``ask`` / ``ask_stream``
record the ``system_note`` they get), retrieval, and the member's row (``get``). C11 / C12,
which run the real loop with a fake provider, sit in ``test_member_instructions_answer.py``.
"""

from __future__ import annotations

import re
from datetime import datetime
from datetime import timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from models.memory import ContextHit
from models.memory import DocumentContextHit
from models.stream import StreamEvent

import config
from services import chat_attachments as attachments_svc
from services import member_instructions as mi

_ALICE = mi.MemberInstructions("I am a nurse working shifts.", "Always answer briefly.", True, None)
_BLOCK = mi.build_block(_ALICE).text


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def captured(monkeypatch):
    """Models, retrieval and the model call faked; returns what the model call was given."""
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
    monkeypatch.setattr(
        "services.auto_rag.retrieve_document_context",
        lambda *a, **k: [
            DocumentContextHit(
                file_path="/w/u/aaaa_boiler.pdf",
                chunk_text="Warranty valid until 14 March 2028.",
                chunk_index=0,
                score=0.8,
                score_kind="bi_encoder",
                point_id="p1",
            )
        ],
    )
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


def _rows(monkeypatch, rows: dict[str, mi.MemberInstructions]):
    """Per-user rows for the service's ``get`` (the test's only access to storage)."""
    monkeypatch.setattr(
        mi, "get", lambda user_id: rows.get(user_id, mi.MemberInstructions("", "", True, None))
    )


def _norm(note: str | None) -> str | None:
    """The looked-up note names a fresh envelope nonce on every request."""
    return re.sub(r"request_nonce='[^']*'", "request_nonce='N'", note) if note else note


def _post(client, **extra):
    body = {
        "model": "m",
        "stream": False,
        "messages": [{"role": "user", "content": "When does the warranty run out?"}],
    }
    body.update(extra)
    r = client.post("/api/v1/chat/completions", json=body)
    assert r.status_code == 200, r.text
    return r


@pytest.fixture
def as_default(monkeypatch):
    # AUTH_ENABLED=false: every request is the synthetic "default" member.
    return "default"


def test_c1_block_on_plain_turn_with_nothing_found(client, captured, monkeypatch, as_default):
    monkeypatch.setattr("services.memory.retrieve_context", lambda *a, **k: [])
    monkeypatch.setattr("services.auto_rag.retrieve_document_context", lambda *a, **k: [])
    _rows(monkeypatch, {"default": _ALICE})
    _post(client)
    assert captured[0]["system_note"] == _BLOCK


@pytest.mark.parametrize("sanitiser", ["true", "false"])
def test_c2_block_before_note_on_plain_turn_with_hits(client, captured, monkeypatch, sanitiser):
    monkeypatch.setenv("INJECTION_SANITISER_ENABLED", sanitiser)
    _rows(monkeypatch, {})
    _post(client)
    note = captured[-1]["system_note"]
    assert note and "cannot see that message" in note
    _rows(monkeypatch, {"default": _ALICE})
    _post(client)
    assert _norm(captured[-1]["system_note"]) == _norm(_BLOCK + "\n\n" + note)


def test_c3_block_on_scoped_document_turn(client, captured, monkeypatch):
    import routes.api_v1.chat as v1_chat

    monkeypatch.setattr(v1_chat, "resolve_document_file_path", lambda u, i: "/w/u/aaaa_boiler.pdf")
    _rows(monkeypatch, {})
    _post(client, document_id=3)
    note = captured[-1]["system_note"]
    _rows(monkeypatch, {"default": _ALICE})
    _post(client, document_id=3)
    assert _norm(captured[-1]["system_note"]) == _norm(_BLOCK + "\n\n" + note)


def test_c4_block_on_attachment_turn(client, captured, monkeypatch):
    import routes.api_v1.chat as v1_chat

    att = attachments_svc.TurnAttachment(
        id="a1",
        filename="letter.txt",
        kind="document",
        stored_path=None,
        stored_suffix=".txt",
        mime_type="text/plain",
        text="The warranty runs until 14 March 2028.",
        text_truncated=False,
        current=True,
        created_at=datetime.now(timezone.utc),
    )
    monkeypatch.setattr(
        v1_chat,
        "_load_attachment_context",
        lambda **kw: ([att], [att], attachments_svc.ImageSelection([], 0, [])),
    )
    _rows(monkeypatch, {})
    _post(client)
    note = captured[-1]["system_note"]
    assert "attached files first" in note  # both placements (LUM-1054) say so
    _rows(monkeypatch, {"default": _ALICE})
    _post(client)
    assert _norm(captured[-1]["system_note"]) == _norm(_BLOCK + "\n\n" + note)


def test_c5_block_on_stream_and_non_stream(client, captured, monkeypatch):
    _rows(monkeypatch, {"default": _ALICE})
    _post(client, stream=False)
    r = _post(client, stream=True)
    assert "data:" in r.text
    plain, streamed = captured[-2]["system_note"], captured[-1]["system_note"]
    assert _norm(plain) == _norm(streamed) and plain.startswith(_BLOCK + "\n\n")


def test_c6_other_member_never_gets_my_block(client, captured, monkeypatch):
    # Alice has text; the chat runs as ``default`` (auth off), who has none.
    _rows(monkeypatch, {"alice": _ALICE})
    monkeypatch.setattr("services.memory.retrieve_context", lambda *a, **k: [])
    monkeypatch.setattr("services.auto_rag.retrieve_document_context", lambda *a, **k: [])
    _post(client)
    assert captured[-1]["system_note"] is None


@pytest.mark.parametrize(
    "row",
    [
        mi.MemberInstructions("text", "text", False, None),
        mi.MemberInstructions("  ", "\n", True, None),
    ],
    ids=["disabled", "blank"],
)
def test_c7_no_block_when_disabled_or_empty(client, captured, monkeypatch, row):
    _rows(monkeypatch, {})
    _post(client)
    baseline = captured[-1]["system_note"]
    _rows(monkeypatch, {"default": row})
    _post(client)
    assert _norm(captured[-1]["system_note"]) == _norm(baseline)
    monkeypatch.setattr("services.memory.retrieve_context", lambda *a, **k: [])
    monkeypatch.setattr("services.auto_rag.retrieve_document_context", lambda *a, **k: [])
    _post(client)
    assert captured[-1]["system_note"] is None


def test_c8_injection_failure_still_sends_block(client, captured, monkeypatch):
    import routes.api_v1.chat as v1_chat

    def _boom(*a, **k):
        raise RuntimeError("retrieval down")

    monkeypatch.setattr(v1_chat, "build_injected_context", _boom)
    _rows(monkeypatch, {"default": _ALICE})
    _post(client)
    assert captured[-1]["system_note"] == _BLOCK


def test_member_tokens_reach_the_context_builder(client, captured, monkeypatch):
    """The cost passed down is the block's own (C9 proves what the builder does with it)."""
    import routes.api_v1.chat as v1_chat
    from models.context_injection import ContextInjectionResult

    seen: list[int] = []

    def _inject(*a, **kw):
        seen.append(kw.get("member_tokens"))
        return ContextInjectionResult(messages=[], citations=[], auto_rag_point_ids=set())

    monkeypatch.setattr(v1_chat, "build_injected_context", _inject)
    _rows(monkeypatch, {"default": _ALICE})
    _post(client)
    _rows(monkeypatch, {})
    _post(client)
    assert seen == [mi.build_block(_ALICE).tokens, 0]


def test_c10_nothing_else_reads_member_instructions():
    """No tool, MCP route, capability, plugin or hook reads or writes the row.

    An intentional new reader (e.g. LUM-148, a speaker route) adds itself to ``ALLOWED``
    together with an ADR note.
    """
    root = Path(__file__).resolve().parent.parent
    allowed = {
        "services/member_instructions.py",
        "models/member_instructions.py",
        "routes/api_v1/member_instructions.py",
        "routes/api_v1/__init__.py",
        "routes/api_v1/chat.py",
        "services/user_export.py",
        "db_default_user_remap.py",
        "services/users.py",
    }
    found = set()
    for path in root.rglob("*.py"):
        rel = path.relative_to(root).as_posix()
        if rel.startswith(("tests/", ".venv/", "venv/")) or "/site-packages/" in rel:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "member_instructions" in text or "member_preferences" in text:
            found.add(rel)
    assert found - allowed == set(), (
        f"new reader(s) of member_instructions: {sorted(found - allowed)}"
    )
    assert allowed - found == set(), f"stale allowlist entries: {sorted(allowed - found)}"
