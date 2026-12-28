# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The project memory boundary on chat-summary recall (LUM-1040).

``retrieve_context(boundary=)`` composes the Qdrant filter; the real ``QdrantStore._build_filter``
must accept every shape, because a dialect it refuses would fail only on the live store.
"""

from __future__ import annotations

import pytest
from adapters.qdrant_store import QdrantStore
from auth import UserContext
from services.projects import RecallBoundary
from visibility import visible_qdrant_filter

import config
from services import memory
from services import projects

ANNA = "anna"


class _Embedder:
    def __init__(self):
        self.calls = 0

    def embed(self, text):
        self.calls += 1
        return [0.0, 1.0]


class _Vs:
    def __init__(self):
        self.filters = []

    def search(self, **kw):
        self.filters.append(kw["filter"])
        return []


@pytest.fixture
def stores(monkeypatch):
    emb, vs = _Embedder(), _Vs()
    monkeypatch.setitem(config._instances, "embedder", emb)
    monkeypatch.setitem(config._instances, "vector_store", vs)
    monkeypatch.setattr(UserContext, "allows_shared", True, raising=False)
    return emb, vs


def _visible():
    return visible_qdrant_filter(UserContext(user_id=ANNA, allows_shared=True))


_NO_PAGES = [{"key": "kind", "match": {"value": "note_link"}}]


def _searched(vs, i=0):
    """The filter a search ran with, minus the always-on page exclusion (LUM-1102)."""
    outer = vs.filters[i]
    assert outer["must_not"] == _NO_PAGES
    assert len(outer["must"]) == 1
    return outer["must"][0]


def test_project_boundary_filter_shape(stores):
    _, vs = stores
    memory.retrieve_context("q", user_id=ANNA, boundary=RecallBoundary("project", ("c1", "c2")))
    flt = _searched(vs)
    assert flt == {
        "must": [
            flt["must"][0],
            {
                "should": [
                    {"key": "session_id", "match": {"any": ["c1", "c2"]}},
                    {"key": "published_from", "match": {"any": ["c1", "c2"]}},
                ]
            },
        ]
    }
    assert set(flt["must"][0]) == {"should"}  # the visibility filter, untouched
    built = QdrantStore._build_filter(flt)
    assert len(built.must) == 2
    inner = built.must[1]
    assert len(inner.should) == 2
    keys = [b.must[0].key for b in inner.should]
    assert keys == ["session_id", "published_from"]


def test_outside_boundary_filter_shape(stores):
    _, vs = stores
    memory.retrieve_context("q", user_id=ANNA, boundary=RecallBoundary("outside", ("c1",)))
    flt = _searched(vs)
    assert set(flt) == {"must", "must_not"}
    assert [c["key"] for c in flt["must_not"]] == ["session_id", "published_from"]
    built = QdrantStore._build_filter(flt)
    assert len(built.must_not) == 2


def test_outside_boundary_empty_ids_is_todays_filter(stores):
    _, vs = stores
    memory.retrieve_context("q", user_id=ANNA, boundary=RecallBoundary("outside"))
    assert _searched(vs) == visible_qdrant_filter(UserContext(user_id=ANNA))


def test_project_boundary_no_chats_returns_empty_without_search(stores):
    emb, vs = stores
    assert memory.retrieve_context("q", user_id=ANNA, boundary=RecallBoundary("project")) == []
    assert emb.calls == 0 and vs.filters == []


def test_closed_boundary_returns_empty_without_search(stores):
    emb, vs = stores
    assert memory.retrieve_context("q", user_id=ANNA, boundary=RecallBoundary("closed")) == []
    assert emb.calls == 0 and vs.filters == []


def test_none_and_unbounded_boundary_are_todays_filter(stores):
    _, vs = stores
    memory.retrieve_context("q", user_id=ANNA)  # MCP: project-blind on purpose
    memory.retrieve_context("q", user_id=ANNA, boundary=RecallBoundary("unbounded"))
    assert _searched(vs, 0) == _searched(vs, 1) == visible_qdrant_filter(UserContext(user_id=ANNA))


def test_outside_boundary_5000_ids_builds_filter():
    ids = tuple(f"00000000-0000-4000-8000-{i:012d}" for i in range(5000))
    flt = memory._boundary_filter(_visible(), RecallBoundary("outside", ids))
    built = QdrantStore._build_filter(flt)
    assert len(built.must_not) == 2


class _Ms:
    def __init__(self, rows=None, exc=None):
        self.rows, self.exc = rows or [], exc

    def fetch_all(self, *a, **k):
        if self.exc:
            raise self.exc
        return self.rows

    def fetch_one(self, *a, **k):  # users.allows_shared lookup
        return {"allows_shared": True}


def test_recall_boundary_db_error_is_closed(monkeypatch):
    monkeypatch.setitem(config._instances, "metadata_store", _Ms(exc=RuntimeError("down")))
    user = UserContext(user_id=ANNA, allows_shared=True)
    assert projects.recall_boundary(user, None).mode == "closed"
    assert projects.recall_boundary(user, "00000000-0000-4000-8000-000000000001").mode == "closed"


def test_recall_boundary_skips_malformed_rows(monkeypatch):
    rows = [{"x": 1}, {"conversation_id": "not-a-uuid"}, {"conversation_id": None}]
    monkeypatch.setitem(config._instances, "metadata_store", _Ms(rows=rows))
    user = UserContext(user_id=ANNA, allows_shared=True)
    assert projects.recall_boundary(user, None) == RecallBoundary("outside", ())
    assert projects.recall_boundary(user, "00000000-0000-4000-8000-000000000001") == (
        RecallBoundary("project", ())
    )


def test_boundary_ids_are_lowercase_text(monkeypatch):
    import uuid

    cid = uuid.uuid4()
    monkeypatch.setitem(
        config._instances,
        "metadata_store",
        _Ms(rows=[{"conversation_id": str(cid).upper()}, {"conversation_id": cid}]),
    )
    got = projects.recall_boundary(UserContext(user_id=ANNA, allows_shared=True), None)
    assert got.ids == (str(cid),)
    assert all(isinstance(i, str) for i in got.ids)


def test_legacy_callers_get_outside_boundary(monkeypatch):
    """``build_injected_context`` without a boundary bounds recall too; a failed read is closed."""
    from routes import chat as chat_route

    seen = []

    def fake_retrieve(q, limit=3, user_id="x", *, boundary=None, **k):
        seen.append(boundary)
        return []

    import services.auto_rag as auto_rag

    monkeypatch.setattr(memory, "retrieve_context", fake_retrieve)
    monkeypatch.setattr(auto_rag, "retrieve_document_context", lambda *a, **k: [])
    monkeypatch.setitem(config._instances, "metadata_store", _Ms(rows=[]))
    monkeypatch.setattr(chat_route, "get_budget", lambda m: 8192, raising=False)
    try:
        chat_route.build_injected_context("hi", [], "llama", ANNA)
    except Exception:
        pass  # the rest of the builder needs more stores; only the boundary matters here
    assert seen and seen[0].mode == "outside"
    seen.clear()
    monkeypatch.setitem(config._instances, "metadata_store", _Ms(exc=RuntimeError("down")))
    try:
        chat_route.build_injected_context("hi", [], "llama", ANNA)
    except Exception:
        pass
    assert seen and seen[0].mode == "closed"
    seen.clear()
    monkeypatch.setitem(config._instances, "metadata_store", _Ms(exc=RuntimeError("down")))
    try:
        chat_route.build_injected_context("hi", [], "llama", ANNA, skip_retrieval=True)
    except Exception:
        pass
    assert seen == []  # no boundary query and no search on the retry path
