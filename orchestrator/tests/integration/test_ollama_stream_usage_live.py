# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-974: the Ollama /v1 usage-chunk contract, against a real Ollama.

Opt-in. Set ``LUMOGIS_INTEGRATION_OLLAMA_URL`` (e.g. ``http://127.0.0.1:11434``) and,
if wanted, ``LUMOGIS_INTEGRATION_OLLAMA_MODEL`` (default ``llama3.2:1b``). Skips when the
URL is unset or the server or model is unreachable.

The hand-built chunks in ``test_openai_llm_adapter.py`` only prove the adapter reads
what we think Ollama sends. This proves what Ollama 0.20.3 really sends (Pass 0 step 2):
a trailing chunk with ``choices == []`` and ``usage.prompt_tokens`` once
``stream_options.include_usage`` is set.
"""

from __future__ import annotations

import os

import httpx
import pytest
from adapters import openai_llm
from adapters.openai_llm import OpenAILLM

from services import llm_truncation

pytestmark = pytest.mark.integration

_URL = os.environ.get("LUMOGIS_INTEGRATION_OLLAMA_URL", "").rstrip("/")
_MODEL = os.environ.get("LUMOGIS_INTEGRATION_OLLAMA_MODEL", "llama3.2:1b")


@pytest.fixture
def ollama():
    if not _URL:
        pytest.skip("LUMOGIS_INTEGRATION_OLLAMA_URL not set")
    try:
        tags = httpx.get(f"{_URL}/api/tags", timeout=5).json()
    except Exception:
        pytest.skip("Ollama unreachable")
    if _MODEL not in {m.get("name") for m in tags.get("models", [])}:
        pytest.skip(f"model {_MODEL} not pulled")
    return OpenAILLM(model=_MODEL, base_url=f"{_URL}/v1", is_ollama=True)


def _spy(monkeypatch) -> list:
    seen: list = []
    real = llm_truncation.prompt_shortfall

    def spy(sent_estimate, prompt_tokens):
        seen.append(prompt_tokens)
        return real(sent_estimate, prompt_tokens)

    monkeypatch.setattr(llm_truncation, "prompt_shortfall", spy)
    return seen


def test_stream_event_order_and_usage_read(ollama, monkeypatch) -> None:
    seen = _spy(monkeypatch)
    events = list(ollama.chat_stream([{"role": "user", "content": "Say hi."}], max_tokens=8))
    assert any(e.type == "text" for e in events)
    assert [e.type for e in events].count("end") == 1 and events[-1].type == "end"
    assert openai_llm.SHORTFALL_CHECK_KEPT
    assert len(seen) == 1 and isinstance(seen[0], int)  # the trailing usage chunk was read


def test_chat_reads_prompt_tokens(ollama, monkeypatch) -> None:
    seen = _spy(monkeypatch)
    resp = ollama.chat([{"role": "user", "content": "Say hi."}], max_tokens=8)
    assert resp.stop_reason in ("stop", "length")
    assert len(seen) == 1 and isinstance(seen[0], int)
