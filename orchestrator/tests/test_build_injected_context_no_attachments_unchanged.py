# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017 — ``build_injected_context`` is unchanged when nothing is attached.

The golden under ``tests/fixtures/build_injected_context_golden.json`` tracks the current
shape: the messages, the ``system_note`` and the citations for a fixed retrieval fixture, in
the four shapes chat uses (plain or scoped, sanitiser on or off). It was first captured
before LUM-1017 touched ``routes/chat.py`` and has since been regenerated deliberately, for
LUM-1044 and for LUM-1054 (block above the history, the note's opening clause, the plain
block's end line). Regenerate it only for an intended shape change, with the golden test's
own inputs (``fixed_retrieval`` + ``_build`` per scenario), and check that the diff shows
nothing else.

Pass 2 added the ``attachments`` / ``image_tokens`` / ``skip_retrieval`` keywords to
``build_injected_context``; the call in ``_build`` below passes ``attachments=()`` and the
golden still matches byte for byte.

Two values are random per call and carry no meaning for the shape: the request nonce and the
"ingested" timestamp in each origin label. They are replaced by fixed tokens before the
comparison (and before the golden was written).
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from pathlib import Path

import pytest
from models.memory import ContextHit
from models.memory import DocumentContextHit
from routes import chat as chat_route
from routes.chat import build_injected_context

import config

GOLDEN = Path(__file__).parent / "fixtures" / "build_injected_context_golden.json"

HISTORY = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "Hello!"}]
BOILER_PATH = "/w/u/aaaa_boiler-invoice.pdf"
ALLOCATE = {
    "system": 400,
    "session_context": 300,
    "entities": 200,
    "plugin_context": 80,
    "history": 1400,
    "documents": 1600,
    "response": 600,
}
SCENARIOS = {
    "plain_sanitiser_on": (False, True),
    "plain_sanitiser_off": (False, False),
    "scoped_sanitiser_on": (True, True),
    "scoped_sanitiser_off": (True, False),
}

_HEX32 = re.compile(r"\b[0-9a-f]{32}\b")
_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def _normalise(text: str | None) -> str | None:
    if text is None:
        return None
    return _STAMP.sub("<STAMP>", _HEX32.sub("<NONCE>", text))


@pytest.fixture
def fixed_retrieval(monkeypatch):
    monkeypatch.setattr(chat_route, "truncate_messages", lambda h, **kw: h)
    monkeypatch.setattr(chat_route, "get_budget", lambda model: 4096)
    monkeypatch.setattr(chat_route, "allocate", lambda total, ratios: dict(ALLOCATE))
    session_hit = ContextHit(
        session_id="sess-1",
        summary="Earlier chat: heating serviced each March.",
        score=0.7,
        scope="personal",
    )
    doc_hit = DocumentContextHit(
        file_path=BOILER_PATH,
        chunk_text="Warranty valid until 14 March 2028.",
        chunk_index=0,
        score=0.8,
        score_kind="bi_encoder",
        point_id="p1",
    )
    monkeypatch.setattr("services.memory.retrieve_context", lambda *a, **k: [session_hit])
    monkeypatch.setattr("services.auto_rag.retrieve_document_context", lambda *a, **k: [doc_hit])
    monkeypatch.setattr(config, "get_graph_mode", lambda: "disabled")
    monkeypatch.setattr(config, "get_memory_hint_enabled", lambda: True)


def _build(monkeypatch, *, scoped: bool, sanitiser: bool) -> dict:
    monkeypatch.setenv("INJECTION_SANITISER_ENABLED", "true" if sanitiser else "false")
    result = build_injected_context(
        "When does the warranty run out?",
        list(HISTORY),
        "m",
        "u",
        scoped_file_path=BOILER_PATH if scoped else None,
        attachments=(),
    )
    messages = [{**m, "content": _normalise(m["content"])} for m in result.messages]
    return {
        "messages": messages,
        "system_note": _normalise(result.system_note),
        "citations": [asdict(c) for c in result.citations],
    }


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_build_injected_context_when_no_attachments_then_output_equals_pre_lum1017_golden(
    fixed_retrieval, monkeypatch, name
):
    scoped, sanitiser = SCENARIOS[name]
    got = _build(monkeypatch, scoped=scoped, sanitiser=sanitiser)
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert got == golden[name]
