# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Unit tests for the visible-document lookups (LUM-175, LUM-1015, LUM-1030)."""

from __future__ import annotations

from auth import UserContext


class _RowsStore:
    """A metadata store holding ``file_index`` rows; records each query it is asked."""

    def __init__(self, rows):
        self.rows = rows
        self.queries: list[tuple[str, tuple]] = []

    def fetch_one(self, query, params=None):
        return {"allows_shared": True}

    def fetch_all(self, query, params=None):
        self.queries.append((query, params))
        wanted = set(params[0])
        return [r for r in self.rows if r["id"] in wanted]


def test_V1_visible_documents_returns_the_fields_for_the_ids_asked(monkeypatch) -> None:
    from services.document_scope import visible_document_ids
    from services.document_scope import visible_documents

    import config as cfg

    row = {
        "id": 7,
        "file_path": "/u/alice/lease.pdf",
        "scope": "shared",
        "user_id": "bob",
        "chunk_count": 4,
        "display_name": None,
        "file_type": ".pdf",
    }
    store = _RowsStore([row, {**row, "id": 8}])
    monkeypatch.setattr(cfg, "get_metadata_store", lambda: store)
    alice = UserContext(user_id="alice")

    docs = visible_documents(alice, [7, 7, 0, -1, 99])
    assert list(docs) == [7]
    doc = docs[7]
    assert (doc.file_path, doc.scope, doc.owner_user_id, doc.chunk_count) == (
        "/u/alice/lease.pdf",
        "shared",
        "bob",
        4,
    )
    assert doc.display_name is None and doc.file_type == ".pdf"
    assert len(store.queries) == 1 and store.queries[0][1][0] == [7, 99]
    assert visible_document_ids(alice, [7, 8]) == {7, 8}


def test_V1_visible_documents_with_no_ids_makes_no_query(monkeypatch) -> None:
    from services.document_scope import visible_documents

    import config as cfg

    store = _RowsStore([])
    monkeypatch.setattr(cfg, "get_metadata_store", lambda: store)
    assert visible_documents(UserContext(user_id="alice"), []) == {}
    assert visible_documents(UserContext(user_id="alice"), [0, -3]) == {}
    assert store.queries == []
