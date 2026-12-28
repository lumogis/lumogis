# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# ruff: noqa: E501 - the fixed question table
"""Measure ``NOTE_PAGE_RECALL_THRESHOLD`` on the real embedder (LUM-1102, Pass 3 step 0).

Marked ``calibration``: run once, and on demand, where the integration stack has a real
embedder (``LUMOGIS_CALIBRATION=1``). It embeds the recall summary of three article fixtures and
scores each against a fixed table of questions, then prints every score and the constant the rule
gives: the midpoint between the lowest on-topic and the highest negative score, rounded down to
0.01. If the lowest on-topic score is below 0.45 or the gap is under 0.05, the 1 500-character
excerpt does not carry the page and the plan goes back to review.

Without an embedder in the run (a headless lane) it skips, and the constant stays at its starting
value 0.55, marked "not yet measured" (the gap is recorded by ``/verify-plan``).
"""

from __future__ import annotations

import math
import os
import pathlib

import pytest
import trafilatura
from services.link_reader import LinkReadResult
from services.outbound_signal_fetch import PageFetch

from services import link_reader
from services import memory
from services import note_links

pytestmark = [
    pytest.mark.calibration,
    pytest.mark.skipif(
        os.environ.get("LUMOGIS_CALIBRATION") != "1",
        reason="calibration: set LUMOGIS_CALIBRATION=1 on a stack with a real embedder",
    ),
]

_FIX = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "link_pages"

# on-topic: three questions per article (held-out questions are NOT in this table)
_ON_TOPIC = {
    "article": [
        "how does a heat pump work",
        "do heat pumps work in freezing weather",
        "what does a heat pump cost to run",
    ],
    "article_bread": [
        "how do I make a sourdough starter",
        "how long should sourdough dough rise",
        "how do I bake bread in a cast iron pot",
    ],
    "article_bike": [
        "how do I fix a flat bicycle tyre",
        "how do I patch an inner tube",
        "what tools do I need for a puncture",
    ],
}
_EVERYDAY = [
    "when is the dentist",
    "pasta recipe for four",
    "what did I say about the school trip",
    "remind me to call mum",
    "what's on the calendar tomorrow",
    "summarise my last chat",
]


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def _summary(name: str) -> str:
    html = (_FIX / f"{name}.html").read_bytes()
    doc = trafilatura.bare_extraction(html, with_metadata=True)
    title = link_reader.clean_label(getattr(doc, "title", None), 300)
    return note_links._link_summary_text(title, "example.org", getattr(doc, "text", "") or "")


def test_threshold_from_scores():
    # VERIFY-PLAN: the suite's autouse fixture puts a mock (all-zero) embedder in config, so
    # the measurement builds the real one from the same settings config would use.
    from adapters.ollama_embedder import OllamaEmbedder

    embedder = OllamaEmbedder(
        url=os.environ.get("OLLAMA_URL", "http://ollama:11434"),
        model=os.environ.get("EMBEDDING_MODEL", "nomic-embed-text"),
    )
    summaries = {name: embedder.embed(_summary(name)) for name in _ON_TOPIC}
    on, off = [], []
    for name, questions in _ON_TOPIC.items():
        for other in _ON_TOPIC:
            for q in questions:
                score = _cos(embedder.embed(q), summaries[other])
                (on if other == name else off).append((score, name, other, q))
    for q in _EVERYDAY:
        for name in _ON_TOPIC:
            off.append((_cos(embedder.embed(q), summaries[name]), "everyday", name, q))
    low, high = min(s for s, *_ in on), max(s for s, *_ in off)
    chosen = math.floor(((low + high) / 2) * 100) / 100
    for s, a, b, q in sorted(on + off, reverse=True):
        print(f"{s:.3f} {a:>13} -> {b:<13} {q}")
    print(
        f"LUM-1102 threshold: lowest on-topic {low:.3f}, highest negative {high:.3f}, chosen {chosen:.2f}"
    )
    assert low >= 0.45, "the excerpt does not carry the page: back to plan review"
    assert low - high >= 0.05, "on-topic and negative scores are too close: back to plan review"
    assert memory.NOTE_PAGE_RECALL_THRESHOLD <= low, (
        "the shipped constant would drop an on-topic page"
    )
    _ = (LinkReadResult, PageFetch)  # imported so a rename of either breaks this file loudly
