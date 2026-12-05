# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Embedder adapter for Ollama (Nomic Embed)."""

import logging
import re
import time
from collections.abc import Callable

import httpx

_log = logging.getLogger(__name__)


class OllamaEmbedder:
    def __init__(self, url: str, model: str) -> None:
        self._url = url.rstrip("/")
        self._model = model
        self._vector_size: int | None = None
        self._counter: Callable[[str], int] | None = None
        self._counter_miss_at: float | None = None

    def ping(self) -> bool:
        """Return True if Ollama is running AND the configured embedding model is present."""
        try:
            r = httpx.get(f"{self._url}/api/tags", timeout=5.0)
            if r.status_code != 200:
                return False
            r2 = httpx.post(
                f"{self._url}/api/show",
                json={"name": self._model},
                timeout=5.0,
            )
            return r2.status_code == 200
        except Exception:
            return False

    @property
    def vector_size(self) -> int:
        if self._vector_size is None:
            test = self.embed("dimension probe")
            self._vector_size = len(test)
        return self._vector_size

    def embed(self, text: str) -> list[float]:
        r = httpx.post(
            f"{self._url}/api/embed",
            json={"model": self._model, "input": text},
            timeout=30.0,
        )
        r.raise_for_status()
        data = r.json()
        return data["embeddings"][0]

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        r = httpx.post(
            f"{self._url}/api/embed",
            json={"model": self._model, "input": texts},
            timeout=60.0,
        )
        r.raise_for_status()
        data = r.json()
        return data["embeddings"]

    # ------------------------------------------------------------------
    # Optional capability (LUM-972): count tokens exactly as this model does.
    # ------------------------------------------------------------------

    _COUNTER_RETRY_S = 300.0

    def token_counter(self) -> Callable[[str], int] | None:
        """Return a counter of content tokens (no CLS/SEP) built from Ollama's own vocabulary.

        ``None`` (cached for 300 s, so an Ollama that was still starting is retried
        later) when the model is not a BERT WordPiece model, the vocabulary has an
        unknown shape, Ollama is unreachable or ``tokenizers`` is not installed.
        """
        if self._counter is not None:
            return self._counter
        now = time.monotonic()
        if (
            self._counter_miss_at is not None
            and now - self._counter_miss_at < self._COUNTER_RETRY_S
        ):
            return None
        counter = self._build_token_counter()
        if counter is None:
            self._counter_miss_at = now
        else:
            self._counter = counter
            self._counter_miss_at = None
        return counter

    def _build_token_counter(self) -> Callable[[str], int] | None:
        def miss(reason: str) -> None:
            _log.info("ollama_token_counter_unavailable reason=%s", reason)
            return None

        try:
            r = httpx.post(
                f"{self._url}/api/show",
                json={"model": self._model, "verbose": True},
                timeout=15.0,
            )
        except Exception as exc:  # noqa: BLE001 - Ollama down, DNS, timeout
            return miss(f"http_error:{type(exc).__name__}")
        if r.status_code != 200:
            return miss(f"http_status:{r.status_code}")
        try:
            info = r.json().get("model_info") or {}
            if info.get("tokenizer.ggml.model") != "bert":
                return miss(f"model_type:{info.get('tokenizer.ggml.model')}")
            tokens = info.get("tokenizer.ggml.tokens")
            unk_id = info.get("tokenizer.ggml.unknown_token_id")
        except Exception as exc:  # noqa: BLE001
            return miss(f"bad_response:{type(exc).__name__}")
        if (
            not isinstance(tokens, list)
            or not tokens
            or not all(isinstance(t, str) for t in tokens)
        ):
            return miss("no_vocabulary")
        if isinstance(unk_id, bool) or not isinstance(unk_id, int) or not 0 <= unk_id < len(tokens):
            return miss("no_unknown_token")
        try:
            from tokenizers import Tokenizer
            from tokenizers import models
            from tokenizers import normalizers
            from tokenizers import pre_tokenizers
        except ImportError:
            return miss("tokenizers_missing")

        # llama.cpp stores BERT vocabularies in "phantom space" form: word-start
        # pieces are "▁word", continuations are bare "ing", no "##" pieces. WordPiece
        # expects "word" / "##ing", so a phantom vocabulary must be converted;
        # used as is, it under-counts by up to 2x.
        n_phantom = sum(1 for t in tokens if t.startswith("\u2581"))
        n_hash = sum(1 for t in tokens if t.startswith("##"))
        threshold = max(1, min(1000, len(tokens) // 5))
        if n_phantom >= threshold and n_hash == 0:
            shape = "phantom"
        elif n_hash > 0 and n_phantom == 0:
            shape = "classic"
        else:
            return miss("vocab_shape")
        special = re.compile(r"^\[[^\]]+\]$")
        vocab: dict[str, int] = {}
        for i, tok in enumerate(tokens):
            if shape == "classic" or special.match(tok):
                key = tok
            elif tok.startswith("\u2581"):
                key = tok[1:]
            else:
                key = "##" + tok
            if key:
                vocab.setdefault(key, i)
        unk = tokens[unk_id]
        if unk not in vocab:
            return miss("no_unknown_token")
        try:
            tok = Tokenizer(
                models.WordPiece(vocab=vocab, unk_token=unk, max_input_chars_per_word=100)
            )
            tok.normalizer = normalizers.BertNormalizer(lowercase=True)
            tok.pre_tokenizer = pre_tokenizers.BertPreTokenizer()
        except Exception as exc:  # noqa: BLE001
            return miss(f"build_failed:{type(exc).__name__}")
        _log.info(
            "ollama_token_counter_ready model=%s vocab=%d shape=%s", self._model, len(vocab), shape
        )
        self.token_counter_shape = shape
        del tokens, vocab
        return lambda s: len(tok.encode(s, add_special_tokens=False).ids)
