# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Unit tests for LUM-308 auto-RAG retrieval and search_files dedupe."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from auth import UserContext
from models.search import SearchResult
from services.auto_rag import retrieve_document_context
from visibility import visible_qdrant_filter

from services import tools as tools_mod


def test_auto_rag_disabled_returns_empty(monkeypatch) -> None:
    import config as cfg

    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: False)
    called: dict[str, bool] = {"embed": False}

    def _no_embed(_q: str):
        called["embed"] = True
        return [0.1]

    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=_no_embed))
    monkeypatch.setattr(cfg, "get_vector_store", lambda: MagicMock())
    out = retrieve_document_context("q", "u1")
    assert out == []
    assert called["embed"] is False


def test_auto_rag_no_qdrant_hits(monkeypatch) -> None:
    import config as cfg

    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: True)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_pre", lambda: 20)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_post", lambda: 3)
    monkeypatch.setattr(cfg, "get_auto_rag_min_rerank_score", lambda: 0.0)
    monkeypatch.setattr(cfg, "get_auto_rag_min_bi_encoder_score", lambda: 0.55)
    monkeypatch.setattr(cfg, "get_auto_rag_max_tokens", lambda: 512)
    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=lambda _q: [0.0, 0.0]))
    monkeypatch.setattr(
        cfg,
        "get_vector_store",
        lambda: MagicMock(search=lambda **kw: []),
    )
    monkeypatch.setattr(cfg, "get_reranker", lambda: None)


def test_auto_rag_reranker_gate_drops_low_scores(monkeypatch) -> None:
    import config as cfg

    raw = [
        {
            "id": "a",
            "score": 0.9,
            "payload": {"text": "ta", "file_path": "/a", "scope": "personal"},
            "score_space": "cosine",
        },
        {
            "id": "b",
            "score": 0.8,
            "payload": {"text": "tb", "file_path": "/b", "scope": "personal"},
            "score_space": "cosine",
        },
    ]

    class _Rerank:
        def rerank(self, query, candidates, limit):
            for c in candidates:
                c["rerank_score"] = 0.9 if c["id"] == "a" else 0.01
            return sorted(candidates, key=lambda c: c["rerank_score"], reverse=True)[:limit]

    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: True)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_pre", lambda: 20)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_post", lambda: 3)
    monkeypatch.setattr(cfg, "get_auto_rag_min_rerank_score", lambda: 0.5)
    monkeypatch.setattr(cfg, "get_auto_rag_min_bi_encoder_score", lambda: 0.55)
    monkeypatch.setattr(cfg, "get_auto_rag_max_tokens", lambda: 512)
    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=lambda _q: [0.0]))
    monkeypatch.setattr(
        cfg,
        "get_vector_store",
        lambda: MagicMock(search=lambda **kw: list(raw)),
    )
    monkeypatch.setattr(cfg, "get_reranker", lambda: _Rerank())
    hits = retrieve_document_context("q", "u1")
    assert len(hits) == 1
    assert hits[0].point_id == "a"
    assert hits[0].score_kind == "rerank"


def test_auto_rag_no_reranker_hybrid_rrf_still_returns_hits(monkeypatch) -> None:
    import config as cfg

    raw = [
        {
            "id": "r1",
            "score": 0.04,
            "payload": {"text": "chunk", "file_path": "/x", "scope": "personal"},
            "score_space": "rrf",
        },
    ]
    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: True)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_pre", lambda: 20)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_post", lambda: 3)
    monkeypatch.setattr(cfg, "get_auto_rag_min_rerank_score", lambda: 0.0)
    monkeypatch.setattr(cfg, "get_auto_rag_min_bi_encoder_score", lambda: 0.55)
    monkeypatch.setattr(cfg, "get_auto_rag_max_tokens", lambda: 512)
    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=lambda _q: [0.0]))
    monkeypatch.setattr(
        cfg,
        "get_vector_store",
        lambda: MagicMock(
            search=lambda **kw: (
                list(raw)
                if kw.get("sparse_query")
                else [{"id": "r1", "score": 0.7, "payload": {}, "score_space": "cosine"}]
            )
        ),
    )
    monkeypatch.setattr(cfg, "get_reranker", lambda: None)
    hits = retrieve_document_context("q", "u1")
    assert len(hits) == 1
    assert hits[0].score_kind == "rrf_gated"


def _rrf_row(pid: str, score: float) -> dict:
    return {
        "id": pid,
        "score": score,
        "payload": {"text": f"text {pid}", "file_path": f"/{pid}.md", "scope": "personal"},
        "score_space": "rrf",
    }


def _no_reranker(monkeypatch, cfg) -> None:
    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: True)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_pre", lambda: 20)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_post", lambda: 3)
    monkeypatch.setattr(cfg, "get_auto_rag_min_rerank_score", lambda: 0.0)
    monkeypatch.setattr(cfg, "get_auto_rag_min_bi_encoder_score", lambda: 0.55)
    monkeypatch.setattr(cfg, "get_auto_rag_max_tokens", lambda: 512)
    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=lambda _q: [0.0]))
    monkeypatch.setattr(cfg, "get_reranker", lambda: None)


def test_auto_rag_no_reranker_rrf_hit_gated_on_dense_cosine(monkeypatch) -> None:
    """LUM-1044: a fused hit with a low dense cosine is dropped, a high one is kept.

    "hi" shares a word with the insurance summary, so BM25 ranks it first and RRF gives it
    0.5 whatever its relevance. Only its dense cosine says whether it is about the question.
    """
    import config as cfg

    _no_reranker(monkeypatch, cfg)
    fused = [_rrf_row("insurance", 0.5), _rrf_row("boiler", 0.33)]
    # Dense leg, as the store returns it above the floor: only "boiler" clears 0.55.
    dense = [{"id": "boiler", "score": 0.71, "payload": {}, "score_space": "cosine"}]
    calls: list[dict] = []

    def _search(**kw):
        calls.append(kw)
        return list(fused) if kw.get("sparse_query") else list(dense)

    monkeypatch.setattr(cfg, "get_vector_store", lambda: MagicMock(search=_search))
    hits = retrieve_document_context("hi", "u1")
    assert [h.point_id for h in hits] == ["boiler"]
    assert hits[0].score_kind == "rrf_gated"
    # The dense check runs before fusion, at the floor, with the same visibility filter.
    dense_call = next(c for c in calls if not c.get("sparse_query"))
    assert dense_call["threshold"] == 0.55
    assert dense_call["filter"] == calls[0]["filter"]


def test_auto_rag_no_reranker_rrf_nothing_relevant_injects_nothing(monkeypatch) -> None:
    """LUM-1044: with no dense hit above the floor, no document is looked at."""
    import config as cfg

    _no_reranker(monkeypatch, cfg)
    monkeypatch.setattr(
        cfg,
        "get_vector_store",
        lambda: MagicMock(
            search=lambda **kw: [_rrf_row("insurance", 0.5)] if kw.get("sparse_query") else []
        ),
    )
    assert retrieve_document_context("how to make acid", "u1") == []


def test_auto_rag_scoped_rrf_hits_are_not_dense_gated(monkeypatch) -> None:
    """LUM-1044 keeps scoped chat as it was: the person chose the document."""
    import config as cfg

    _no_reranker(monkeypatch, cfg)
    monkeypatch.setattr(cfg, "get_document_chat_top_k_pre", lambda: 40)
    monkeypatch.setattr(cfg, "get_document_chat_top_k_post", lambda: 8)
    calls: list[dict] = []

    def _search(**kw):
        calls.append(kw)
        return [_rrf_row("doc", 0.5)]

    monkeypatch.setattr(cfg, "get_vector_store", lambda: MagicMock(search=_search))
    hits = retrieve_document_context("summarise this", "u1", scoped=True, file_path="/doc.md")
    assert [h.point_id for h in hits] == ["doc"]
    assert len(calls) == 1


def test_auto_rag_no_reranker_dense_uses_bi_floor(monkeypatch) -> None:
    import config as cfg

    raw_low = [
        {
            "id": "l",
            "score": 0.2,
            "payload": {"text": "low", "file_path": "/l", "scope": "personal"},
            "score_space": "cosine",
        },
    ]
    raw_high = [
        {
            "id": "h",
            "score": 0.9,
            "payload": {"text": "high", "file_path": "/h", "scope": "personal"},
            "score_space": "cosine",
        },
    ]

    def _vs(low: bool):
        class _VS:
            def search(self, **kw):
                return list(raw_low if low else raw_high)

        return _VS()

    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: True)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_pre", lambda: 20)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_post", lambda: 3)
    monkeypatch.setattr(cfg, "get_auto_rag_min_rerank_score", lambda: 0.0)
    monkeypatch.setattr(cfg, "get_auto_rag_min_bi_encoder_score", lambda: 0.55)
    monkeypatch.setattr(cfg, "get_auto_rag_max_tokens", lambda: 512)
    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=lambda _q: [0.0]))
    monkeypatch.setattr(cfg, "get_reranker", lambda: None)

    monkeypatch.setattr(cfg, "get_vector_store", lambda: _vs(True))
    assert retrieve_document_context("q", "u1") == []

    monkeypatch.setattr(cfg, "get_vector_store", lambda: _vs(False))
    hits = retrieve_document_context("q", "u1")
    assert len(hits) == 1
    assert hits[0].point_id == "h"


def test_auto_rag_respects_max_tokens(monkeypatch) -> None:
    import config as cfg

    raw = [
        {
            "id": str(i),
            "score": 1.0 - i * 0.001,
            "payload": {
                "text": "wordword " * 15,
                "file_path": f"/f{i}",
                "scope": "personal",
            },
            "score_space": "rrf",
        }
        for i in range(12)
    ]
    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: True)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_pre", lambda: 20)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_post", lambda: 20)
    monkeypatch.setattr(cfg, "get_auto_rag_min_rerank_score", lambda: 0.0)
    monkeypatch.setattr(cfg, "get_auto_rag_min_bi_encoder_score", lambda: 0.55)
    monkeypatch.setattr(cfg, "get_auto_rag_max_tokens", lambda: 512)
    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=lambda _q: [0.0]))
    dense = [{"id": r["id"], "score": 0.8, "payload": {}, "score_space": "cosine"} for r in raw]
    monkeypatch.setattr(
        cfg,
        "get_vector_store",
        lambda: MagicMock(search=lambda **kw: list(raw) if kw.get("sparse_query") else dense),
    )
    monkeypatch.setattr(cfg, "get_reranker", lambda: None)
    hits = retrieve_document_context("q", "u1", max_tokens=40)
    from services.context_budget import estimate_tokens

    assert hits
    assert sum(estimate_tokens(h.chunk_text) for h in hits) <= 40
    assert len(hits) < len(raw)


def test_search_files_skips_point_ids_in_shared_set(monkeypatch) -> None:
    def fake_semantic_search(_q, limit=5, user_id="default", scope_filter=None, **_kw):
        del scope_filter
        return [
            SearchResult(
                file_path="/a",
                score=0.9,
                chunk_text="dup",
                point_id="p1",
            ),
            SearchResult(
                file_path="/b",
                score=0.8,
                chunk_text="keep",
                point_id=None,
            ),
        ]

    monkeypatch.setattr(
        "services.search.semantic_search",
        fake_semantic_search,
    )
    payload = tools_mod._search_files(
        {"query": "x"},
        user_id="u",
        auto_rag_point_ids={"p1"},
    )
    data = json.loads(payload)
    assert data["count"] == 1
    assert data["results"][0]["path"] == "/b"


def test_auto_rag_uses_visible_qdrant_filter(monkeypatch) -> None:
    import config as cfg

    captured: list[dict] = []

    class _VS:
        def search(self, **kwargs):
            captured.append(kwargs.get("filter") or {})
            return []

    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: True)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_pre", lambda: 5)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_post", lambda: 3)
    monkeypatch.setattr(cfg, "get_auto_rag_min_rerank_score", lambda: 0.0)
    monkeypatch.setattr(cfg, "get_auto_rag_min_bi_encoder_score", lambda: 0.55)
    monkeypatch.setattr(cfg, "get_auto_rag_max_tokens", lambda: 512)
    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=lambda _q: [0.0]))
    monkeypatch.setattr(cfg, "get_vector_store", _VS)
    monkeypatch.setattr(cfg, "get_reranker", lambda: None)

    retrieve_document_context("q", "alice")
    retrieve_document_context("q", "bob")
    assert captured[0] == visible_qdrant_filter(UserContext(user_id="alice"))
    assert captured[1] == visible_qdrant_filter(UserContext(user_id="bob"))


def test_metadata_allowlist_drops_user_id(monkeypatch) -> None:
    import config as cfg

    raw = [
        {
            "id": "z",
            "score": 0.9,
            "payload": {
                "text": "body",
                "file_path": "/z",
                "scope": "personal",
                "user_id": "secret-user",
                "ingested": "2020-01-01T00:00:00Z",
            },
            "score_space": "cosine",
        },
    ]
    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: True)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_pre", lambda: 20)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_post", lambda: 3)
    monkeypatch.setattr(cfg, "get_auto_rag_min_rerank_score", lambda: 0.0)
    monkeypatch.setattr(cfg, "get_auto_rag_min_bi_encoder_score", lambda: 0.1)
    monkeypatch.setattr(cfg, "get_auto_rag_max_tokens", lambda: 512)
    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=lambda _q: [0.0]))
    monkeypatch.setattr(
        cfg,
        "get_vector_store",
        lambda: MagicMock(search=lambda **kw: list(raw)),
    )
    monkeypatch.setattr(cfg, "get_reranker", lambda: None)
    hits = retrieve_document_context("q", "u1")
    assert hits[0].metadata.get("user_id") is None
    assert "secret-user" not in str(hits[0].metadata)


def test_auto_rag_never_raises(monkeypatch) -> None:
    import config as cfg

    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: True)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_pre", lambda: 20)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_post", lambda: 3)
    monkeypatch.setattr(cfg, "get_auto_rag_min_rerank_score", lambda: 0.0)
    monkeypatch.setattr(cfg, "get_auto_rag_min_bi_encoder_score", lambda: 0.55)
    monkeypatch.setattr(cfg, "get_auto_rag_max_tokens", lambda: 512)

    def _boom(_q):
        raise RuntimeError("embedder down")

    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=_boom))
    assert retrieve_document_context("q", "u1") == []


def test_auto_rag_scoped_bypasses_global_disabled(monkeypatch) -> None:
    import config as cfg

    called = {"search": False}

    def _search(**kw):
        called["search"] = True
        return []

    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: False)
    monkeypatch.setattr(cfg, "get_document_chat_top_k_pre", lambda: 40)
    monkeypatch.setattr(cfg, "get_document_chat_top_k_post", lambda: 12)
    monkeypatch.setattr(cfg, "get_auto_rag_min_rerank_score", lambda: 0.0)
    monkeypatch.setattr(cfg, "get_auto_rag_min_bi_encoder_score", lambda: 0.55)
    monkeypatch.setattr(cfg, "get_auto_rag_max_tokens", lambda: 512)
    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=lambda _q: [0.0]))
    monkeypatch.setattr(cfg, "get_vector_store", lambda: MagicMock(search=_search))
    monkeypatch.setattr(cfg, "get_reranker", lambda: None)

    retrieve_document_context("q", "u1", file_path="/doc.pdf", scoped=True)
    assert called["search"] is True


def test_auto_rag_file_path_filter_merged(monkeypatch) -> None:
    import config as cfg

    captured: dict = {}

    def _search(**kw):
        captured["filter"] = kw.get("filter")
        return []

    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: True)
    monkeypatch.setattr(cfg, "get_document_chat_top_k_pre", lambda: 40)
    monkeypatch.setattr(cfg, "get_document_chat_top_k_post", lambda: 12)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_pre", lambda: 20)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_post", lambda: 3)
    monkeypatch.setattr(cfg, "get_auto_rag_min_rerank_score", lambda: 0.0)
    monkeypatch.setattr(cfg, "get_auto_rag_min_bi_encoder_score", lambda: 0.55)
    monkeypatch.setattr(cfg, "get_auto_rag_max_tokens", lambda: 512)
    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=lambda _q: [0.0]))
    monkeypatch.setattr(cfg, "get_vector_store", lambda: MagicMock(search=_search))
    monkeypatch.setattr(cfg, "get_reranker", lambda: None)

    retrieve_document_context("q", "u1", file_path="/pinned.pdf", scoped=True)

    filt = captured["filter"]
    assert "must" in filt
    assert len(filt["must"]) == 2
    base = filt["must"][0]
    assert "should" in base
    path_clause = filt["must"][1]
    assert path_clause == {"key": "file_path", "match": {"value": "/pinned.pdf"}}


def test_A1_auto_rag_owner_filter_joins_the_file_path_under_one_must(monkeypatch) -> None:
    """LUM-1030: a shared document and its source share ``file_path`` and ``user_id``; the
    scope filter picks the copy and ``owner_user_id`` the member whose copy it is."""
    import config as cfg

    captured: list = []

    def _search(**kw):
        captured.append(kw.get("filter"))
        return []

    monkeypatch.setattr(cfg, "get_document_chat_top_k_pre", lambda: 40)
    monkeypatch.setattr(cfg, "get_document_chat_top_k_post", lambda: 12)
    monkeypatch.setattr(cfg, "get_auto_rag_min_rerank_score", lambda: 0.0)
    monkeypatch.setattr(cfg, "get_auto_rag_min_bi_encoder_score", lambda: 0.55)
    monkeypatch.setattr(cfg, "get_auto_rag_max_tokens", lambda: 512)
    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=lambda _q: [0.0]))
    monkeypatch.setattr(cfg, "get_vector_store", lambda: MagicMock(search=_search))
    monkeypatch.setattr(cfg, "get_reranker", lambda: None)

    retrieve_document_context(
        "q", "alice", file_path="p", scoped=True, scope_filter="shared", owner_user_id="bob"
    )
    retrieve_document_context("q", "alice", file_path="p", scoped=True, scope_filter="shared")

    with_owner, without_owner = captured
    assert with_owner["must"][1] == {"key": "file_path", "match": {"value": "p"}}
    assert with_owner["must"][2] == {"key": "user_id", "match": {"value": "bob"}}
    assert len(with_owner["must"]) == 3
    # The scope condition sits in the visibility part of the same ``must``.
    assert "shared" in str(with_owner["must"][0])
    assert len(without_owner["must"]) == 2  # the old shape


def test_auto_rag_scoped_raises_on_infra_failure(monkeypatch) -> None:
    import config as cfg

    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: False)
    monkeypatch.setattr(cfg, "get_document_chat_top_k_pre", lambda: 40)
    monkeypatch.setattr(cfg, "get_document_chat_top_k_post", lambda: 12)
    monkeypatch.setattr(
        cfg,
        "get_embedder",
        lambda: MagicMock(embed=lambda _q: (_ for _ in ()).throw(RuntimeError("down"))),
    )

    with pytest.raises(RuntimeError, match="down"):
        retrieve_document_context("q", "u1", scoped=True, file_path="/x.pdf")


def test_auto_rag_scoped_uses_elevated_top_k(monkeypatch) -> None:
    import config as cfg

    raw = [
        {
            "id": str(i),
            "score": 0.9 - i * 0.01,
            "payload": {"text": f"t{i}", "file_path": "/doc.pdf", "scope": "personal"},
            "score_space": "cosine",
        }
        for i in range(10)
    ]
    captured: dict = {}

    def _search(**kw):
        captured["limit"] = kw.get("limit")
        return raw

    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: True)
    monkeypatch.setattr(cfg, "get_document_chat_top_k_pre", lambda: 40)
    monkeypatch.setattr(cfg, "get_document_chat_top_k_post", lambda: 8)
    monkeypatch.setattr(cfg, "get_auto_rag_min_rerank_score", lambda: 0.0)
    monkeypatch.setattr(cfg, "get_auto_rag_min_bi_encoder_score", lambda: 0.1)
    monkeypatch.setattr(cfg, "get_auto_rag_max_tokens", lambda: 4096)
    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=lambda _q: [0.0]))
    monkeypatch.setattr(cfg, "get_vector_store", lambda: MagicMock(search=_search))
    monkeypatch.setattr(cfg, "get_reranker", lambda: None)

    hits = retrieve_document_context("q", "u1", scoped=True, file_path="/doc.pdf")
    assert captured["limit"] == 40
    assert len(hits) > 3
