# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-878 — the context builders report how many pieces of each label went in.

The chat router decides on these counts, so a trimmed fragment must not be counted and a
plugin's fragment must keep its own label through the trimming. Retrieval is faked at
its source modules; the labels come from the real ``classify_paths`` over a fake store.
"""

from __future__ import annotations

import hooks
import pytest
from events import Event
from models.memory import ContextHit
from models.memory import DocumentContextHit
from routes import chat as chat_route
from routes.chat import build_injected_context

import config

EMAIL_PATH = "email-attachment://acct/1/statement.pdf"
LIB_PATH = "/data/u/boiler.pdf"
BUDGET = {
    "system": 400,
    "session_context": 300,
    "entities": 200,
    "plugin_context": 80,
    "history": 1400,
    "documents": 1600,
    "response": 600,
}


class _EmptyStore:
    def fetch_all(self, query, params=None):
        return []


def _doc(path: str, text: str, idx: int = 0) -> DocumentContextHit:
    return DocumentContextHit(
        file_path=path,
        chunk_text=text,
        chunk_index=idx,
        score=0.8,
        score_kind="bi_encoder",
        point_id=f"p-{path}-{idx}",
    )


@pytest.fixture
def sources(monkeypatch):
    """One session hit, an email-filed and a Library document hit, one graph fragment."""
    monkeypatch.setenv("INJECTION_SANITISER_ENABLED", "false")
    monkeypatch.setattr(chat_route, "truncate_messages", lambda h, **kw: h)
    monkeypatch.setattr(chat_route, "get_budget", lambda model: 4096)
    budget = dict(BUDGET)
    monkeypatch.setattr(chat_route, "allocate", lambda total, ratios: dict(budget))
    monkeypatch.setattr(config, "get_metadata_store", lambda: _EmptyStore())
    session = ContextHit(session_id="s1", summary="Heating serviced in March.", score=0.7)
    docs = [_doc(EMAIL_PATH, "Balance 1,200."), _doc(LIB_PATH, "Warranty until 2028.")]
    monkeypatch.setattr("services.memory.retrieve_context", lambda *a, **k: [session])
    monkeypatch.setattr("services.auto_rag.retrieve_document_context", lambda *a, **k: list(docs))
    monkeypatch.setattr(config, "get_graph_mode", lambda: "service")
    monkeypatch.setattr(
        "services.graph_webhook_dispatcher.get_context_sync",
        lambda **kw: ["[Graph] Boiler — serviced by Ace Heating."],
    )
    monkeypatch.setattr(config, "get_memory_hint_enabled", lambda: False)
    return budget


@pytest.fixture
def listener():
    added = []

    def register(cb):
        hooks.register(Event.CONTEXT_BUILDING, cb)
        added.append(cb)

    yield register
    for cb in added:
        hooks._listeners[Event.CONTEXT_BUILDING].remove(cb)


def _append_plugin_fragment(query, context_fragments, user_id):
    context_fragments.append("[Plugin] Calendar: boiler service booked.")


def test_every_source_is_counted_with_its_label(sources, listener):
    listener(_append_plugin_fragment)
    r = build_injected_context("When was the boiler serviced?", [], "m", "u1")
    assert r.piece_counts == {"memory": 2, "email": 1, "library": 1, "unlabelled": 1}


def test_trimmed_fragments_are_not_counted(sources, listener):
    listener(_append_plugin_fragment)
    # Room for one document fragment only: the tail (the Library hit) is dropped.
    sources["documents"] = 4
    r = build_injected_context("q", [], "m", "u1")
    assert r.piece_counts.get("library", 0) == 0 and r.piece_counts["email"] == 1
    # Room in the graph bundle for the plugin fragment only: the graph fragment goes first.
    sources["documents"] = 1600
    sources["entities"] = 12
    r = build_injected_context("q", [], "m", "u1")
    assert r.piece_counts["unlabelled"] == 1
    assert r.piece_counts["memory"] == 1  # the session hit only


def test_a_listener_that_inserts_at_the_front_makes_every_fragment_unlabelled(sources, listener):
    def front(query, context_fragments, user_id):
        context_fragments.insert(0, "[Plugin] first")

    listener(front)
    r = build_injected_context("q", [], "m", "u1")
    # Every fragment that went through the hook is unlabelled (the session hit, both
    # documents and the plugin's own); the graph fragment comes after the hook.
    assert r.piece_counts == {"unlabelled": 4, "memory": 1}


def test_attachment_only_fallback_counts_no_pieces(sources):
    r = build_injected_context("q", [], "m", "u1", skip_retrieval=True)
    assert r.piece_counts == {}


def _library_attachment(path: str):
    from datetime import datetime
    from datetime import timezone

    from services.chat_attachments import TurnAttachment

    return TurnAttachment(
        id="a1",
        filename="statement.pdf",
        kind="document",
        stored_path=None,
        stored_suffix=".pdf",
        mime_type="application/pdf",
        text="Balance 1,200.",
        text_truncated=False,
        current=True,
        created_at=datetime.now(timezone.utc),
        source="library",
        document_id=5,
        doc_file_path=path,
        doc_scope="personal",
        doc_owner="u1",
        doc_chunk_count=2,
    )


@pytest.mark.parametrize(
    "path,label",
    [(EMAIL_PATH, "email"), (LIB_PATH, "library")],
    ids=["filed-email", "library-file"],
)
def test_C3_a_library_attachment_is_labelled_from_its_path(monkeypatch, path, label):
    """LUM-1030: Library text is labelled like a looked-up document, so a filed email stays
    local under Auto; it is never counted as ``attachment_text``."""
    from types import SimpleNamespace

    from routes.api_v1.chat import _route_counts

    from services import routing

    monkeypatch.setattr(config, "get_metadata_store", lambda: _EmptyStore())
    g = SimpleNamespace(ctx_attachments=[_library_attachment(path)], piece_counts={})
    counts = _route_counts(
        g, history=[], history_class=routing.DataClass.typed, has_member_block=False, user_id="u1"
    )
    assert counts.get(label) == 1
    assert "attachment_text" not in counts and "photo" not in counts
