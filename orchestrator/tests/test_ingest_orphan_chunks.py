# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Regression: ingest_file must drop stale Qdrant chunks after re-ingest shrinks."""

from __future__ import annotations

import os
import tempfile
from unittest.mock import MagicMock
from unittest.mock import patch

from services.chunking import Chunk
from services.point_ids import document_chunk_point_id


def _one_chunk(elements, _count, **_kw):
    """chunk_elements stand-in: one chunk holding the extractor text (LUM-972)."""
    from services.document_elements import elements_to_text

    text = elements_to_text(elements)
    return [Chunk(text=text, embed_text=text, page_start=None, page_end=None, heading_path=())]


def _no_chunks(_elements, _count, **_kw):
    return []


def _write_tmp(text: str) -> str:
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write(text)
        return f.name


@patch("services.ingest.hooks.fire")
@patch("services.ingest.hooks.fire_background")
@patch("services.ingest._emit_document_ingested_and_entities")
def test_ingest_file_deletes_orphan_chunks_on_force_reingest(
    _emit, _fire_bg, _fire, monkeypatch
) -> None:
    from services.ingest import ingest_file

    path = _write_tmp("short")
    user_id = "alice"
    deleted: list[str] = []

    mock_vs = MagicMock()

    def _delete(*, collection: str, id: str) -> None:
        deleted.append(id)

    mock_vs.delete.side_effect = _delete

    mock_ms = MagicMock()
    mock_ms.fetch_one.return_value = {
        "file_hash": "old-hash",
        "chunk_count": 3,
    }
    mock_ms.execute.return_value = None

    mock_emb = MagicMock()
    mock_emb.embed_batch.return_value = [[0.0] * 768]

    monkeypatch.setattr("services.ingest.config.get_metadata_store", lambda: mock_ms)
    monkeypatch.setattr("services.ingest.config.get_vector_store", lambda: mock_vs)
    monkeypatch.setattr("services.ingest.config.get_embedder", lambda: mock_emb)
    monkeypatch.setattr("services.ingest.config.get_injection_scanner", lambda: MagicMock())
    monkeypatch.setattr(
        "services.ingest.config.get_extractors",
        lambda: {".txt": lambda p: open(p, encoding="utf-8").read()},
    )
    monkeypatch.setattr(
        "services.ingest.sanitise_at_ingest",
        lambda text, **kw: {
            "text": text,
            "blocked_high": False,
            "injection_flagged": False,
            "pattern_hits": [],
            "max_severity": None,
        },
    )
    monkeypatch.setattr("services.ingest.chunk_elements", _one_chunk)

    try:
        ingest_file(path, user_id=user_id, force=True)
    finally:
        os.unlink(path)

    # LUM-972: new points are written first; the prune then removes every other
    # personal point of the path (here: all but chunk 0), the non-personal copies,
    # and the legacy ids that were not rewritten.
    personal_filter, other_id_filter, shared_filter = (
        c.kwargs["filter"] for c in mock_vs.delete_where.call_args_list
    )
    base = [
        {"key": "user_id", "match": {"value": user_id}},
        {"key": "file_path", "match": {"value": path}},
    ]
    assert personal_filter == {
        "must": [*base, {"key": "scope", "match": {"value": "personal"}}],
        "must_not": [{"key": "chunk_index", "match": {"any": [0]}}],
    }
    assert other_id_filter == {
        "must": [*base, {"key": "scope", "match": {"value": "personal"}}],
        "must_not": [{"key": "id_user", "match": {"value": user_id}}],
    }
    assert shared_filter == {
        "must": base,
        "must_not": [{"key": "scope", "match": {"value": "personal"}}],
    }
    expected_legacy = {document_chunk_point_id(user_id, path, i) for i in (1, 2)}
    assert expected_legacy == set(deleted)
    assert mock_vs.upsert.call_count == 1


@patch("services.ingest.hooks.fire")
@patch("services.ingest.hooks.fire_background")
def test_ingest_file_clears_all_chunks_when_reingest_extracts_empty(
    _fire_bg, _fire, monkeypatch
) -> None:
    from services.ingest import ingest_file

    path = _write_tmp("")
    user_id = "alice"
    deleted: list[str] = []

    mock_vs = MagicMock()
    mock_vs.delete.side_effect = lambda *, collection, id: deleted.append(id)

    mock_ms = MagicMock()
    mock_ms.fetch_one.return_value = {
        "file_hash": "old-hash",
        "chunk_count": 2,
    }
    mock_ms.execute.return_value = None

    monkeypatch.setattr("services.ingest.config.get_metadata_store", lambda: mock_ms)
    monkeypatch.setattr("services.ingest.config.get_vector_store", lambda: mock_vs)
    monkeypatch.setattr(
        "services.ingest.config.get_extractors",
        lambda: {".txt": lambda p: open(p, encoding="utf-8").read()},
    )
    monkeypatch.setattr("services.ingest.chunk_elements", _no_chunks)

    try:
        result = ingest_file(path, user_id=user_id, force=True)
    finally:
        os.unlink(path)

    assert result.chunk_count == 0
    assert result.skipped is False
    assert result.no_text is False  # the document is still there
    mock_vs.delete_where.assert_called_once()
    assert deleted == [
        document_chunk_point_id(user_id, path, 0),
        document_chunk_point_id(user_id, path, 1),
    ]
    written = [c.args[0].split() for c in mock_ms.execute.call_args_list]
    # The names go before the new hash is stored, so a stop in between is repeated.
    assert [w[:3] for w in written if "unread_files" not in w] == [
        ["DELETE", "FROM", "entity_relations"],
        ["UPDATE", "file_index", "SET"],
    ]


@patch("services.ingest.hooks.fire")
@patch("services.ingest.hooks.fire_background")
@patch("services.ingest._emit_document_ingested_and_entities")
def test_ingest_file_reingest_uses_delete_where_for_sparse_indices(
    _emit, _fire_bg, _fire, monkeypatch
) -> None:
    """block_ingest can leave chunk_count=1 while the only vector sits at index 2."""
    from services.ingest import ingest_file

    path = _write_tmp("replacement")
    user_id = "alice"

    mock_vs = MagicMock()
    mock_ms = MagicMock()
    mock_ms.fetch_one.return_value = {
        "file_hash": "old-hash",
        "chunk_count": 1,
    }
    mock_ms.execute.return_value = None

    mock_emb = MagicMock()
    mock_emb.embed_batch.return_value = [[0.0] * 768]

    monkeypatch.setattr("services.ingest.config.get_metadata_store", lambda: mock_ms)
    monkeypatch.setattr("services.ingest.config.get_vector_store", lambda: mock_vs)
    monkeypatch.setattr("services.ingest.config.get_embedder", lambda: mock_emb)
    monkeypatch.setattr("services.ingest.config.get_injection_scanner", lambda: MagicMock())
    monkeypatch.setattr(
        "services.ingest.config.get_extractors",
        lambda: {".txt": lambda p: open(p, encoding="utf-8").read()},
    )
    monkeypatch.setattr(
        "services.ingest.sanitise_at_ingest",
        lambda text, **kw: {
            "text": text,
            "blocked_high": False,
            "injection_flagged": False,
            "pattern_hits": [],
            "max_severity": None,
        },
    )
    monkeypatch.setattr("services.ingest.chunk_elements", _one_chunk)

    try:
        ingest_file(path, user_id=user_id, force=True)
    finally:
        os.unlink(path)

    # LUM-972: upsert first, then the prune (personal points not written + the
    # non-personal copies); the ``must`` of both carries user_id + file_path.
    assert mock_vs.upsert.call_count == 1
    assert [c.kwargs["filter"]["must"][:2] for c in mock_vs.delete_where.call_args_list] == [
        [
            {"key": "user_id", "match": {"value": user_id}},
            {"key": "file_path", "match": {"value": path}},
        ]
    ] * 3


@patch("services.ingest.hooks.fire")
@patch("services.ingest.hooks.fire_background")
@patch("services.ingest._emit_document_ingested_and_entities")
def test_ingest_file_clears_vectors_on_first_write_without_index_row(
    _emit, _fire_bg, _fire, monkeypatch
) -> None:
    """block_ingest partial first ingest can write vectors with no file_index row."""
    from services.ingest import ingest_file

    path = _write_tmp("retry-after-partial")
    user_id = "alice"

    mock_vs = MagicMock()
    mock_ms = MagicMock()
    mock_ms.fetch_one.return_value = None

    mock_emb = MagicMock()
    mock_emb.embed_batch.return_value = [[0.0] * 768]

    monkeypatch.setattr("services.ingest.config.get_metadata_store", lambda: mock_ms)
    monkeypatch.setattr("services.ingest.config.get_vector_store", lambda: mock_vs)
    monkeypatch.setattr("services.ingest.config.get_embedder", lambda: mock_emb)
    monkeypatch.setattr("services.ingest.config.get_injection_scanner", lambda: MagicMock())
    monkeypatch.setattr(
        "services.ingest.config.get_extractors",
        lambda: {".txt": lambda p: open(p, encoding="utf-8").read()},
    )
    monkeypatch.setattr(
        "services.ingest.sanitise_at_ingest",
        lambda text, **kw: {
            "text": text,
            "blocked_high": False,
            "injection_flagged": False,
            "pattern_hits": [],
            "max_severity": None,
        },
    )
    monkeypatch.setattr("services.ingest.chunk_elements", _one_chunk)

    try:
        ingest_file(path, user_id=user_id)
    finally:
        os.unlink(path)

    # LUM-972: upsert first, then the prune (personal points not written + the
    # non-personal copies); the ``must`` of both carries user_id + file_path.
    assert mock_vs.upsert.call_count == 1
    assert [c.kwargs["filter"]["must"][:2] for c in mock_vs.delete_where.call_args_list] == [
        [
            {"key": "user_id", "match": {"value": user_id}},
            {"key": "file_path", "match": {"value": path}},
        ]
    ] * 3
