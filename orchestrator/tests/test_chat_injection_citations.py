# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Citations and the CONTEXT_BUILDING hook of the plain ``build_injected_context`` (LUM-175, 308).

The pinned-document branch these tests once shared a file with was removed by LUM-1030."""

from __future__ import annotations

import pytest
from events import Event
from models.memory import DocumentContextHit
from routes import chat as chat_route

import config


@pytest.fixture
def stub_injection_deps(monkeypatch):
    monkeypatch.setattr(chat_route, "truncate_messages", lambda h, **kw: h)
    monkeypatch.setattr(chat_route, "get_budget", lambda model: 4096)
    monkeypatch.setattr(
        chat_route,
        "allocate",
        lambda total, ratios: {
            "system": 400,
            "session_context": 0,
            "entities": 0,
            "plugin_context": 0,
            "history": 1400,
            "documents": 1600,
            "response": 600,
        },
    )


def test_build_injected_context_context_building_hook_unchanged(stub_injection_deps, monkeypatch):
    monkeypatch.setattr("services.memory.retrieve_context", lambda *a, **kw: [])
    monkeypatch.setattr(config, "get_graph_mode", lambda: "inprocess")
    hit = DocumentContextHit(
        point_id="p1",
        file_path="/doc.pdf",
        chunk_text="chunk body",
        score=0.9,
        score_kind="rerank",
        chunk_index=7,
    )
    monkeypatch.setattr(
        "services.auto_rag.retrieve_document_context",
        lambda *a, **kw: [hit],
    )
    monkeypatch.setattr(config, "is_injection_sanitiser_enabled", lambda: False)
    monkeypatch.setattr(config, "get_memory_hint_enabled", lambda: False)

    captured: dict = {}

    def _subscriber(query, context_fragments, user_id):
        captured["ok"] = True

    import hooks

    hooks.register(Event.CONTEXT_BUILDING, _subscriber)
    try:
        chat_route.build_injected_context("hello", [], "m", "u1")
        assert captured.get("ok") is True
    finally:
        hooks._listeners[Event.CONTEXT_BUILDING].remove(_subscriber)


@pytest.mark.parametrize("sanitiser", [False, True])
def test_build_injected_context_unscoped_names_its_documents(
    stub_injection_deps, monkeypatch, sanitiser
):
    """Unscoped chat returns citations for the document chunks it injected (LUM-308)."""
    monkeypatch.setattr("services.memory.retrieve_context", lambda *a, **kw: [])
    monkeypatch.setattr(config, "get_graph_mode", lambda: "inprocess")
    hits = [
        DocumentContextHit(
            point_id="p1",
            file_path="/w/uploads/u/aaaa_boiler-invoice.pdf",
            chunk_text="Warranty valid until 14 March 2028.",
            score=0.8,
            score_kind="bi_encoder",
            chunk_index=0,
        ),
        DocumentContextHit(
            point_id="p2",
            file_path="/w/uploads/u/bbbb_roof.pdf",
            chunk_text="   ",
            score=0.7,
            score_kind="bi_encoder",
        ),
    ]
    monkeypatch.setattr(
        "services.auto_rag.retrieve_document_context",
        lambda *a, **kw: [] if kw.get("scoped") else hits,
    )
    monkeypatch.setattr(config, "is_injection_sanitiser_enabled", lambda: sanitiser)
    monkeypatch.setattr(config, "get_memory_hint_enabled", lambda: False)

    result = chat_route.build_injected_context("When does the warranty run out?", [], "m", "u")

    # The empty chunk is not injected, so it is not a source either.
    assert [c.file_path for c in result.citations] == ["/w/uploads/u/aaaa_boiler-invoice.pdf"]
    assert result.citations[0].chunk_index == 0


def test_build_injected_context_unscoped_without_documents_has_no_citations(
    stub_injection_deps, monkeypatch
):
    monkeypatch.setattr("services.memory.retrieve_context", lambda *a, **kw: [])
    monkeypatch.setattr(config, "get_graph_mode", lambda: "inprocess")
    monkeypatch.setattr("services.auto_rag.retrieve_document_context", lambda *a, **kw: [])
    monkeypatch.setattr(config, "is_injection_sanitiser_enabled", lambda: False)
    monkeypatch.setattr(config, "get_memory_hint_enabled", lambda: False)
    result = chat_route.build_injected_context("hi", [], "m", "u")
    assert result.citations == []
