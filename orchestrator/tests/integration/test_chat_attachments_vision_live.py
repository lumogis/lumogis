# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A vision model reads a photo attached in a chat, on a real Ollama (LUM-1017, opt-in).

The proof that the picture itself reaches the model: the letter is rendered to a PNG that
says "Please reply by 12 March", photo reading (OCR) is switched off so no text can be read
from it, and the question is asked of a pulled model that reports the ``vision`` capability.
The only way to answer "12 March" is to have looked at the image.

Skips, with the reason in the report, unless every one of these holds:

* ``LUMOGIS_INTEGRATION_OLLAMA_URL`` names an Ollama (the dev host's live stack; CI's
  ``lint-and-test`` services have none, ADR 257, so it always skips there);
* that Ollama answers;
* a pulled model reports ``vision`` among its capabilities (``LUMOGIS_INTEGRATION_VISION_MODEL``
  names one; otherwise the first pulled model that does is used);
* the live Postgres and Qdrant are reachable, like the rest of this lane.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterator

import httpx
import pytest
from tests.integration.test_chat_attachments_live import Live
from tests.integration.test_chat_attachments_live import letter_png
from tests.integration.test_chat_attachments_live import open_live
from tests.integration.test_chat_attachments_live import squash

import config

_URL = os.environ.get("LUMOGIS_INTEGRATION_OLLAMA_URL", "").rstrip("/")
_WANTED = os.environ.get("LUMOGIS_INTEGRATION_VISION_MODEL", "").strip()
_ALIAS = "attach-live-vision"


def _has_vision(name: str) -> bool:
    try:
        shown = httpx.post(f"{_URL}/api/show", json={"model": name}, timeout=15).json()
    except Exception:  # noqa: BLE001 - an unreadable model is not a vision model
        return False
    return "vision" in (shown.get("capabilities") or [])


@pytest.fixture
def vision_model() -> str:
    """The pulled model that accepts images, or a skip that says which condition failed."""
    if not _URL:
        pytest.skip("LUMOGIS_INTEGRATION_OLLAMA_URL not set - no Ollama in this lane")
    try:
        tags = httpx.get(f"{_URL}/api/tags", timeout=5).json()
    except Exception:  # noqa: BLE001
        pytest.skip("Ollama unreachable")
    pulled = [m.get("name") for m in tags.get("models", []) if m.get("name")]
    if _WANTED:
        if _WANTED not in pulled:
            pytest.skip(f"model {_WANTED} not pulled")
        if not _has_vision(_WANTED):
            pytest.skip(f"model {_WANTED} does not report the vision capability")
        return _WANTED
    for name in pulled:
        if _has_vision(name):
            return name
    pytest.skip("no pulled Ollama model reports the vision capability (accepts_images)")


@pytest.fixture
def live(vision_model, live_stores, monkeypatch, tmp_path) -> Iterator[Live]:
    models_yaml = f"""
models:
  {_ALIAS}:
    adapter: openai
    model: {vision_model}
    base_url: {_URL}/v1
    tools: false
    vision: true
    dynamic_ollama: true
    context_budget: 8192
"""
    # The model is local by construction (the Ollama above), whatever its host is called:
    # the privacy gate decides "local" by the word "ollama" in the base URL.
    real_is_local = config.is_local_model
    monkeypatch.setattr(
        config, "is_local_model", lambda name: name == _ALIAS or real_is_local(name)
    )
    # No photo reading: the model gets the pixels and nothing else.
    monkeypatch.setenv("EXTRACTOR_OCR_ENABLED", "false")
    yield from open_live(live_stores, monkeypatch, tmp_path, provider=None, models_yaml=models_yaml)


def test_vision_model_reads_the_date_off_the_attached_photo(live):
    att = live.upload(live.a, "letter.png", letter_png(), "image/png")
    polled = live.wait_read(live.a, att)
    assert polled["status"] == "ready" and polled["has_text"] is False, polled

    r = live.turn(
        live.a,
        str(uuid.uuid4()),
        "By what date do I have to reply to this letter? Answer with the date.",
        [att],
        model=_ALIAS,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["lumogis"]["attachments"] == [
        {"attachment_id": att, "image_sent": True, "text": "none"}
    ]
    answer = squash(body["message"]["content"])
    assert re.search(r"\b12(st|th)?\s*(of\s+)?march\b|\bmarch\s*12\b", answer), answer
