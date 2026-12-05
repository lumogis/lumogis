# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-972 — page numbers travel hit -> citation -> DTO -> SSE -> saved ref."""

from __future__ import annotations

import dataclasses
from unittest.mock import MagicMock

import pytest
from models.api_v1 import DocumentCitationDTO
from models.context_injection import DocumentCitation
from routes import chat as legacy_chat
from routes.api_v1 import chat as v1_chat
from services.auto_rag import _parse_page
from services.auto_rag import retrieve_document_context


def _setup(monkeypatch, payload, reranker):
    import config as cfg

    raw = [{"id": "a", "score": 0.9, "payload": payload, "score_space": "cosine"}]

    class _Rerank:
        def rerank(self, query, candidates, limit):
            for c in candidates:
                c["rerank_score"] = 0.9
            return candidates[:limit]

    monkeypatch.setattr(cfg, "get_auto_rag_enabled", lambda: True)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_pre", lambda: 20)
    monkeypatch.setattr(cfg, "get_auto_rag_top_k_post", lambda: 3)
    monkeypatch.setattr(cfg, "get_auto_rag_min_rerank_score", lambda: 0.0)
    monkeypatch.setattr(cfg, "get_auto_rag_min_bi_encoder_score", lambda: 0.0)
    monkeypatch.setattr(cfg, "get_auto_rag_max_tokens", lambda: 512)
    monkeypatch.setattr(cfg, "get_embedder", lambda: MagicMock(embed=lambda _q: [0.0]))
    monkeypatch.setattr(cfg, "get_vector_store", lambda: MagicMock(search=lambda **kw: list(raw)))
    monkeypatch.setattr(cfg, "get_reranker", lambda: _Rerank() if reranker else None)


@pytest.mark.parametrize("reranker", [True, False])
def test_auto_rag_hits_carry_pages(monkeypatch, reranker):
    """Both hit builders (rerank and threshold path)."""
    pl = {"text": "t", "file_path": "/x", "scope": "personal", "page_start": 4, "page_end": 5}
    _setup(monkeypatch, pl, reranker)
    (hit,) = retrieve_document_context("q", "u1")
    assert (hit.page_start, hit.page_end) == (4, 5)


@pytest.mark.parametrize("bad", ["4", True, 0, 100_001, -1, 2.5, None])
def test_page_values_outside_the_contract_are_ignored(bad):
    assert _parse_page({"page_start": bad}, "page_start") is None
    assert _parse_page({"page_start": 100_000}, "page_start") == 100_000


def test_bad_page_payload_reaches_no_hit(monkeypatch):
    pl = {"text": "t", "file_path": "/x", "scope": "personal", "page_start": "4", "page_end": True}
    _setup(monkeypatch, pl, reranker=True)
    (hit,) = retrieve_document_context("q", "u1")
    assert hit.page_start is None and hit.page_end is None


def test_citation_dict_includes_pages_only_when_set():
    base = DocumentCitation(chunk_index=1, file_path="/a.pdf", score=0.5, score_kind="rerank")
    assert set(legacy_chat._citation_dict(base)) == {
        "chunk_index",
        "file_path",
        "score",
        "score_kind",
    }
    paged = dataclasses.replace(base, page_start=2, page_end=3)
    got = legacy_chat._citation_dict(paged)
    assert (got["page_start"], got["page_end"]) == (2, 3)


def test_api_v1_dto_and_saved_refs_carry_pages():
    cit = DocumentCitation(
        chunk_index=1, file_path="/a.pdf", score=0.5, score_kind="rerank", page_start=4, page_end=5
    )
    (dto,) = v1_chat._citations_to_dto([cit])
    assert (dto.page_start, dto.page_end) == (4, 5)
    dto = dto.model_copy(update={"document_id": 7, "snippet": "é" * 800})  # forces the retry
    (ref,) = v1_chat._source_refs_for_save([dto])
    assert "snippet" not in ref  # the no-snippet retry...
    assert (ref["page_start"], ref["page_end"]) == (4, 5)  # ...keeps the two small ints
    # unpaged citations keep today's keys
    (plain,) = v1_chat._source_refs_for_save(
        [DocumentCitationDTO(chunk_index=1, file_path="a", score=0.5, score_kind="rerank")]
    )
    assert "page_start" not in plain and "page_end" not in plain


def test_dataclasses_replace_carries_pages():
    cit = DocumentCitation(
        chunk_index=1, file_path="/a.pdf", score=0.5, score_kind="rerank", page_start=2, page_end=3
    )
    moved = dataclasses.replace(cit, document_id=9, snippet="s")
    assert (moved.page_start, moved.page_end) == (2, 3)


def test_saved_ref_pages_survive_recheck(monkeypatch):
    from auth import UserContext

    from services import conversations

    ref = {
        "file_path": "/a.pdf",
        "document_id": 99,
        "snippet": "text",
        "page_start": 4,
        "page_end": 5,
    }

    class Msg:
        role = "assistant"
        source_refs = [ref]

    monkeypatch.setattr("services.document_scope.visible_document_ids", lambda user, ids: set())
    conversations._recheck_source_documents(UserContext(user_id="u"), [Msg()])
    assert ref["document_id"] is None and "snippet" not in ref
    assert (ref["page_start"], ref["page_end"]) == (4, 5)


def test_link_citations_keeps_pages(monkeypatch):
    monkeypatch.setattr(
        v1_chat, "resolve_citation_documents", lambda user, keys: {("/a.pdf", "personal", "u"): 5}
    )
    cit = DocumentCitation(
        chunk_index=1,
        file_path="/a.pdf",
        score=0.5,
        score_kind="rerank",
        owner_user_id="u",
        page_start=2,
        page_end=2,
    )
    (out,) = v1_chat._link_citations(object(), [cit])
    assert out.document_id == 5 and (out.page_start, out.page_end) == (2, 2)
