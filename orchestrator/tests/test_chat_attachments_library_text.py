# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``library_text``: a Library document's text, in chunk order, one copy, bounded (LUM-1030).

No database: the vector store is a fake whose ``scroll_collection`` answers the way the real
adapter does (``scope``, ``user_id``, ``file_path`` and ``chunk_index_range`` are filters).
"""

from __future__ import annotations

import logging

import pytest
from services.document_scope import VisibleDocument

import config
from services import chat_attachments as svc


def _doc(**kw) -> VisibleDocument:
    base = dict(
        id=1,
        file_path="/u/alice/lease.pdf",
        scope="personal",
        owner_user_id="alice",
        chunk_count=3,
        display_name=None,
        file_type=".pdf",
    )
    base.update(kw)
    return VisibleDocument(**base)


def _point(idx, text, *, scope="personal", owner="alice", path="/u/alice/lease.pdf") -> dict:
    return {
        "id": f"p{idx}-{scope}",
        "payload": {
            "chunk_index": idx,
            "text": text,
            "scope": scope,
            "user_id": owner,
            "file_path": path,
        },
        "vector": None,
    }


class _Store:
    """``scroll_collection`` over a list of points; ``honour_scope=False`` ignores the filter."""

    def __init__(self, points, *, honour_scope=True):
        self.points = points
        self.honour_scope = honour_scope
        self.calls: list[dict] = []

    def scroll_collection(
        self,
        name,
        user_id=None,
        with_vectors=False,
        batch_size=100,
        file_path=None,
        scope=None,
        chunk_index_range=None,
    ):
        self.calls.append(
            {"scope": scope, "range": chunk_index_range, "user_id": user_id, "path": file_path}
        )
        out = []
        for p in self.points:
            pl = p["payload"]
            if user_id is not None and pl["user_id"] != user_id:
                continue
            if file_path is not None and pl["file_path"] != file_path:
                continue
            if self.honour_scope and scope is not None and pl["scope"] != scope:
                continue
            if chunk_index_range is not None:
                lo, hi = chunk_index_range
                idx = pl["chunk_index"]
                if not (isinstance(idx, int) and lo <= idx < hi):
                    continue
            out.append(p)
        return out


@pytest.fixture
def store(monkeypatch):
    def _install(points, **kw):
        s = _Store(points, **kw)
        monkeypatch.setattr(config, "get_vector_store", lambda: s)
        return s

    return _install


def test_U1_library_text_orders_and_caps(store):
    store([_point(2, "c2"), _point(0, "c0\x00"), _point(1, "c1")])
    text, truncated = svc.library_text(_doc(), max_chars=1000)
    assert (text, truncated) == ("c0\n\nc1\n\nc2", False)

    text, truncated = svc.library_text(_doc(), max_chars=5)
    assert text == "c0\n\nc" and truncated is True


def test_U1_a_chunk_index_that_is_not_an_integer_is_skipped(store):
    points = [_point(0, "c0"), _point("1", "skipped"), _point(2, "c2")]
    store(points)
    # ``chunk_count`` of 3 stays unmet with two readable points: the stale-count guard ends it.
    text, _ = svc.library_text(_doc(), max_chars=1000)
    assert text == "c0\n\nc2"


def test_U2_the_owner_of_a_shared_document_reads_one_copy(store):
    """An adapter that ignores ``scope`` returns the personal and the shared copy of every
    chunk; ``library_text`` keeps only the copy the row stands for."""
    points = [
        _point(0, "same", scope="personal"),
        _point(0, "same", scope="shared"),
        _point(1, "next", scope="personal"),
        _point(1, "next", scope="shared"),
    ]
    store(points, honour_scope=False)
    text, _ = svc.library_text(_doc(scope="shared", chunk_count=2), max_chars=1000)
    assert text == "same\n\nnext"


def test_U2_a_readers_scroll_names_the_owner_and_scope_of_the_row(store):
    s = store([_point(0, "t", scope="shared", owner="bob", path="/u/bob/x.md")])
    doc = _doc(file_path="/u/bob/x.md", scope="shared", owner_user_id="bob", chunk_count=1)
    assert svc.library_text(doc, max_chars=100) == ("t", False)
    assert s.calls[0]["scope"] == "shared" and s.calls[0]["user_id"] == "bob"


def test_U3_a_vector_store_without_scroll_returns_none(monkeypatch, caplog):
    monkeypatch.setattr(config, "get_vector_store", lambda: object())
    with caplog.at_level(logging.WARNING, logger="services.chat_attachments"):
        assert svc.library_text(_doc(), max_chars=100) == (None, False)
    assert any("chat_attachment_library_no_scroll" in r.getMessage() for r in caplog.records)


def test_U4_a_document_of_blank_chunks_returns_none(store):
    store([_point(0, "   "), _point(1, ""), _point(2, "\n")])
    assert svc.library_text(_doc(), max_chars=100) == (None, False)


def test_U5_it_reads_only_the_windows_it_needs(store):
    long_text = "x" * 3000
    s = store([_point(i, long_text) for i in range(350)])
    big = _doc(chunk_count=350)

    text, truncated = svc.library_text(big, max_chars=5_000)
    assert truncated is True and len(text) == 5_000
    assert [c["range"] for c in s.calls] == [(0, 100)]

    s.calls.clear()
    text, truncated = svc.library_text(big, max_chars=svc.TEXT_MAX_CHARS)
    assert truncated is True and len(text) == svc.TEXT_MAX_CHARS
    assert [c["range"] for c in s.calls] == [(0, 100)]  # one window already passes the cap
    assert (300, 400) not in [c["range"] for c in s.calls]


def test_U5_a_short_document_is_one_call_and_not_truncated(store):
    s = store([_point(i, f"t{i}") for i in range(5)])
    text, truncated = svc.library_text(_doc(chunk_count=5), max_chars=1000)
    assert truncated is False and text.split("\n\n") == [f"t{i}" for i in range(5)]
    assert [c["range"] for c in s.calls] == [(0, 100)]


def test_U5_sparse_indexes_after_blocked_chunks_are_still_read(store):
    """A blocked chunk keeps its gap, so indexes run past ``chunk_count``."""
    s = store([_point(0, "a"), _point(1, "b"), _point(150, "c")])
    text, _ = svc.library_text(_doc(chunk_count=3), max_chars=1000)
    assert text == "a\n\nb\n\nc"
    assert [c["range"] for c in s.calls] == [(0, 100), (100, 200)]


def test_U5_a_stale_chunk_count_cannot_loop(store):
    s = store([_point(0, "a"), _point(1, "b")])
    text, _ = svc.library_text(_doc(chunk_count=5), max_chars=1000)
    assert text == "a\n\nb"
    # The first window finds two of five; the next, past ``chunk_count``, is empty and ends it.
    # VERIFY-PLAN: exact count, so a loop that stopped early or never stopped both fail.
    assert [c["range"] for c in s.calls] == [(0, 100), (100, 200)]
