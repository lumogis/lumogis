# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-972 — the token counter against the real embedder (opt-in oracle).

Skips unless ``LUMOGIS_LIVE_OLLAMA_URL`` is set (CI has no Ollama). **Required at
/verify-plan:** run it against the dev stack's Ollama and record the output; a skip is
not acceptable there. It is the only test against the real vocabulary, and the one that
fails if llama.cpp's phantom-space vocabulary is used without conversion.

    LUMOGIS_LIVE_OLLAMA_URL=http://<ollama>:11434 \\
        pytest tests/integration/test_ollama_token_counter_live.py -v
"""

from __future__ import annotations

import os

import httpx
import pytest
from adapters.ollama_embedder import OllamaEmbedder
from tests.helpers.document_fixtures import require_module

URL = os.environ.get("LUMOGIS_LIVE_OLLAMA_URL", "").strip()
MODEL = os.environ.get("EMBEDDING_MODEL", "nomic-embed-text")

pytestmark = pytest.mark.skipif(
    not URL, reason="LUMOGIS_LIVE_OLLAMA_URL not set (live Ollama oracle is opt-in)"
)

PROBES = [
    "hello world",
    "tokenization of unbelievable internationalization",
    "invoice 4500012345 total 1,234.56 EUR",
    "Räksmörgås på fredag",
    "Größenänderung der Straße",
    "1234567890123456789012345678901234567890",
    "party time 🎉 😀",
    "東京で会議",
    "| Sports day | Friday 14 June 2026 | Field B |",
    "| Event | Date | Place |\n| --- | --- | --- |\n| Sports day | Friday | Field B |",
    "School term > Events\n\n# School term\n## Events\n\nTerm dates and events.",
]


def _prompt_eval_count(text: str) -> int:
    r = httpx.post(f"{URL}/api/embed", json={"model": MODEL, "input": text}, timeout=120)
    r.raise_for_status()
    return int(r.json()["prompt_eval_count"])


def test_counter_matches_embedder_prompt_eval_count():
    require_module("tokenizers")
    emb = OllamaEmbedder(URL, MODEL)
    counter = emb.token_counter()
    assert counter is not None, "no counter built from the live Ollama"
    assert getattr(emb, "token_counter_shape", None) == "phantom"
    for probe in PROBES:
        got = counter(probe) + 2  # CLS + SEP
        want = _prompt_eval_count(probe)  # one input per call
        assert abs(got - want) <= max(1, round(0.02 * want)), (probe, got, want)


def test_counter_matches_real_chunks_from_generated_fixtures(tmp_path):
    require_module("docx")
    from adapters import docx_extractor
    from services.chunking import chunk_elements
    from tests.helpers.document_fixtures import make_docx

    p = tmp_path / "term.docx"
    make_docx(p)
    counter = OllamaEmbedder(URL, MODEL).token_counter()
    assert counter is not None
    for chunk in chunk_elements(docx_extractor.extract_docx(str(p)), counter):
        want = _prompt_eval_count(chunk.embed_text)
        assert abs(counter(chunk.embed_text) + 2 - want) <= max(1, round(0.02 * want))
