# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-972 — OllamaEmbedder.token_counter(): phantom-space conversion, caching, misses."""

from __future__ import annotations

import json
import pathlib
import sys

import adapters.ollama_embedder as oe
import httpx
import pytest
from tests.helpers.document_fixtures import require_module

FIXTURE = json.loads(
    (pathlib.Path(__file__).parent / "fixtures" / "ollama_bert_vocab_excerpt.json").read_text(
        encoding="utf-8"
    )
)


class _Resp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body


@pytest.fixture()
def show(monkeypatch):
    require_module("tokenizers")
    state = {"calls": [], "resp": _Resp(200, {"model_info": FIXTURE["model_info"]})}

    def fake_post(url, **kw):
        state["calls"].append((url, kw))
        r = state["resp"]
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(oe.httpx, "post", fake_post)
    return state


def _emb():
    return oe.OllamaEmbedder("http://ollama:11434", "nomic-embed-text")


def test_builds_wordpiece_from_phantom_vocab(show):
    counter = _emb().token_counter()
    live = FIXTURE["live_counts"]  # measured on the dev stack against the full vocabulary
    assert counter("hello world") == live["hello world"] == 2
    assert counter("tokenization of unbelievable internationalization") == 6
    assert counter("invoice 4500012345 total") == live["invoice 4500012345 total"]
    url, kw = show["calls"][0]
    assert url.endswith("/api/show")
    assert kw["json"] == {"model": "nomic-embed-text", "verbose": True}


def test_phantom_conversion_is_what_makes_the_count_right(show):
    """The literal vocabulary (no conversion) under-counts multi-piece words: this is
    the test that fails against the plain recipe."""
    from tokenizers import Tokenizer
    from tokenizers import models
    from tokenizers import normalizers
    from tokenizers import pre_tokenizers

    info = FIXTURE["model_info"]
    toks = info["tokenizer.ggml.tokens"]
    literal = Tokenizer(
        models.WordPiece(
            vocab={t: i for i, t in enumerate(toks)},
            unk_token=toks[info["tokenizer.ggml.unknown_token_id"]],
        )
    )
    literal.normalizer = normalizers.BertNormalizer(lowercase=True)
    literal.pre_tokenizer = pre_tokenizers.BertPreTokenizer()
    probe = "tokenization of unbelievable internationalization"
    literal_count = len(literal.encode(probe, add_special_tokens=False).ids)
    assert literal_count != 6
    assert _emb().token_counter()(probe) == 6


def test_classic_wordpiece_vocab_used_unchanged(show):
    show["resp"] = _Resp(
        200,
        {
            "model_info": {
                "tokenizer.ggml.model": "bert",
                "tokenizer.ggml.tokens": ["[UNK]", "hello", "world", "##s"],
                "tokenizer.ggml.unknown_token_id": 0,
            }
        },
    )
    assert _emb().token_counter()("hello worlds") == 3


def test_unknown_vocab_shape_returns_none(show):
    show["resp"] = _Resp(
        200,
        {
            "model_info": {
                "tokenizer.ggml.model": "bert",
                "tokenizer.ggml.tokens": ["[UNK]", "hello", "world"],
                "tokenizer.ggml.unknown_token_id": 0,
            }
        },
    )
    assert _emb().token_counter() is None


def test_non_bert_model_returns_none_and_caches(show, monkeypatch):
    show["resp"] = _Resp(200, {"model_info": {"tokenizer.ggml.model": "gpt2"}})
    clock = {"now": 1000.0}
    monkeypatch.setattr(oe.time, "monotonic", lambda: clock["now"])
    e = _emb()
    assert e.token_counter() is None
    assert e.token_counter() is None
    assert len(show["calls"]) == 1  # the miss is cached
    clock["now"] += 301
    assert e.token_counter() is None
    assert len(show["calls"]) == 2  # retried after 300 s


@pytest.mark.parametrize(
    "resp",
    [_Resp(500, {}), _Resp(404, {}), httpx.ConnectTimeout("slow"), _Resp(200, {"model_info": {}})],
)
def test_http_error_returns_none(show, resp):
    show["resp"] = resp
    assert _emb().token_counter() is None


def test_missing_unknown_token_id_returns_none(show):
    info = dict(FIXTURE["model_info"])
    info["tokenizer.ggml.unknown_token_id"] = 10**9
    show["resp"] = _Resp(200, {"model_info": info})
    assert _emb().token_counter() is None


def test_tokenizers_missing_returns_none(show, monkeypatch):
    monkeypatch.setitem(sys.modules, "tokenizers", None)
    assert _emb().token_counter() is None


def test_counter_cached_after_success(show):
    e = _emb()
    assert e.token_counter() is e.token_counter()
    assert len(show["calls"]) == 1
