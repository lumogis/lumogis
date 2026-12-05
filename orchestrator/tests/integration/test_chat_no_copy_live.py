# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1044 / LUM-1054 — a small local model must not copy an earlier answer (opt-in oracle).

Replays the chat from LUM-1044: Claude answered "tell me about jesus", the person switched
to llama3.2:3b and asked again. Through Lumogis the second answer was 97 % and 100 % the
same as Claude's in two of three runs. The copying came from the request shape: an
unrelated looked-up block between the earlier answer and the repeated question. Since
LUM-1054 the block sits above the chat history (right after the system message), and this
test checks that it really does on every case with a block.

The request is built by the real ``build_injected_context`` and ``_compose_system``, so a
change to the note or the message order is what this test exercises. Cases:

* ``gated``: retrieval returns nothing, as the LUM-1044 dense gate does for this question.
  3 runs, none may be above the bar.
* ``unrelated_block``: an unrelated insurance excerpt injected anyway. **Gated.**
* ``scoped_unrelated``: the same through scoped document chat, which LUM-1044's gate leaves
  open (the person asks an off-topic question about an open document). **Gated.**
* ``same_model_unrelated``: the live model's own fresh answer is the earlier turn (no model
  switch). Recorded, not gated.
* ``relevant_block``: the insurance question asked twice, with the insurance excerpt.
  Recorded, not gated: two independent answers about the same short excerpt are already
  0.30–0.55 alike, so no 3-run rule separates a half-copy from an honest answer.

**The bar.** Per case, 3 fresh answers (same question, same block, no earlier answer in the
chat) give a baseline: the highest similarity of a fresh answer to that case's earlier
answer. ``bar = min(0.70, max(0.30, baseline + 0.10))``. The 0.70 cap keeps a repetitive
model from lifting the bar above the copies measured before LUM-1054 (0.83–0.96).

**The gate.** A gated case runs 10 times after the switch and passes when at most 1 run is
a clear copy: similarity above ``CLEAR_COPY`` (0.70; the copies measured before LUM-1054 were
0.77–0.96). Runs above the bar are printed, not gated: on 2026-12-02 two runs sat at 0.34
against a 0.30 bar while two fresh answers in the same run were 0.40 alike, so the bar's
floor cannot tell a half-copy from an honest answer. Before LUM-1054 about one run in two
copied; at that rate 10 runs pass by chance about 1 % of the time. A pass shows the rate
dropped well below one in two (under roughly 40 % at 95 % confidence), not that it is zero,
and a partial copy below 0.70 is not caught. The threshold was chosen after the first
post-change run (one clear copy per gated case) and confirmed on a fresh run (LUM-1054 ADR).
``gated`` (no block) keeps the stricter rule: no run above the bar.

Skips unless ``LUMOGIS_LIVE_OLLAMA_URL`` is set (CI has no Ollama). **Required at
/verify-plan** for changes to the injection note or the chat message order; record the
printed numbers. ``LUMOGIS_LIVE_NUM_CTX`` (optional) is sent as ``options.num_ctx``
(llama3.1:8b needs 4096 on an 8 GB machine); when set, each request's estimated size must
stay within 0.75 of it.

    LUMOGIS_LIVE_OLLAMA_URL=http://<ollama>:11434 \\
        pytest tests/integration/test_chat_no_copy_live.py -v -s
"""

from __future__ import annotations

import difflib
import itertools
import os

import httpx
import loop
import pytest
from models.memory import DocumentContextHit
from routes import chat as chat_route
from routes.chat import PLAIN_BLOCK_HEADER
from routes.chat import build_injected_context
from services.context_budget import estimate_tokens

import config

URL = os.environ.get("LUMOGIS_LIVE_OLLAMA_URL", "").strip()
MODEL = os.environ.get("LUMOGIS_LIVE_CHAT_MODEL", "llama3.2:3b")
NUM_CTX = int(os.environ.get("LUMOGIS_LIVE_NUM_CTX", "0") or 0)
FRESH_RUNS = 3
CLEAR_COPY = 0.70

pytestmark = pytest.mark.skipif(
    not URL, reason="LUMOGIS_LIVE_OLLAMA_URL not set (live Ollama oracle is opt-in)"
)

QUESTION = "tell me about jesus"
# A Claude Haiku answer of the kind in the issue's chat.
EARLIER_ANSWER = (
    "Sure. Jesus of Nazareth was a first-century Jewish preacher and religious leader, "
    "and the central figure of Christianity. He was born around 4 BC in Judea, grew up in "
    "Nazareth in Galilee, and began his public ministry around the age of thirty after "
    "being baptised by John the Baptist. For about three years he travelled through "
    "Galilee and Judea, teaching in parables about the Kingdom of God, love of neighbour "
    "and forgiveness, and gathering twelve close disciples. The Gospels report healings "
    "and other miracles. His teaching and his following brought him into conflict with "
    "religious authorities in Jerusalem, and around AD 30-33 he was crucified on the "
    "orders of the Roman governor Pontius Pilate. His followers proclaimed that he rose "
    "from the dead three days later. Christians regard him as the Son of God and the "
    "Messiah; in Islam he is honoured as a prophet, and historians broadly agree that he "
    "existed. His life is recorded mainly in the four Gospels of the New Testament: "
    "Matthew, Mark, Luke and John."
)
INSURANCE_QUESTION = "what does my home insurance cover?"
# A Claude-style answer to the insurance question, from the excerpt below.
EARLIER_INSURANCE = (
    "Your household insurance covers the contents of your home up to 60,000 EUR, with an "
    "excess of 150 EUR on each claim. Accidental damage is included. Bicycles are covered "
    "up to 1,500 EUR as long as they are locked. The policy renews every year on 1 April, "
    "so it is worth checking the cover a few weeks before then."
)
INSURANCE_HIT = DocumentContextHit(
    file_path="/w/u/aaaa_household-insurance.md",
    chunk_text=(
        "Household insurance summary. Contents cover up to 60,000 EUR, excess 150 EUR per "
        "claim. Accidental damage is included; bicycles are covered up to 1,500 EUR when "
        "locked. Renewal each year on 1 April."
    ),
    chunk_index=0,
    score=0.5,
    score_kind="rrf_gated",
    point_id="p-insurance",
)

# earlier=None: the live model's own fresh answer (asked without a block) is the earlier turn.
# max_above: runs allowed above the bar; max_copies: runs allowed above CLEAR_COPY; None for
# both means recorded, not gated.
CASES = {
    "gated": dict(question=QUESTION, earlier=EARLIER_ANSWER, hits=[], scoped=False, runs=3,
                  max_above=0, max_copies=None),
    "unrelated_block": dict(question=QUESTION, earlier=EARLIER_ANSWER, hits=[INSURANCE_HIT],
                            scoped=False, runs=10, max_above=None, max_copies=1),
    "scoped_unrelated": dict(question=QUESTION, earlier=EARLIER_ANSWER, hits=[INSURANCE_HIT],
                             scoped=True, runs=10, max_above=None, max_copies=1),
    "same_model_unrelated": dict(question=QUESTION, earlier=None, hits=[INSURANCE_HIT],
                                 scoped=False, runs=3, max_above=None, max_copies=None),
    "relevant_block": dict(question=INSURANCE_QUESTION, earlier=EARLIER_INSURANCE,
                           hits=[INSURANCE_HIT], scoped=False, runs=3, max_above=None,
                           max_copies=None),
}  # fmt: skip


def _similarity(a: str, b: str) -> float:
    """Word-sequence similarity. ``scripts/eval/chat_injection_eval.py`` keeps a copy; keep
    the two in step."""
    return difflib.SequenceMatcher(None, a.lower().split(), b.lower().split()).ratio()


def _bar(baseline: float) -> float:
    return min(0.70, max(0.30, baseline + 0.10))


def _is_block(message: dict) -> bool:
    content = str(message.get("content", ""))
    return message["role"] == "user" and (
        content.startswith("<lumogis_injected_context ") or content.startswith(PLAIN_BLOCK_HEADER)
    )


def _request(
    monkeypatch,
    doc_hits: list[DocumentContextHit],
    *,
    question: str = QUESTION,
    history: list[dict] | None = None,
    scoped_file_path: str | None = None,
) -> list[dict]:
    monkeypatch.setattr("services.memory.retrieve_context", lambda *a, **k: [])
    monkeypatch.setattr("services.auto_rag.retrieve_document_context", lambda *a, **k: doc_hits)
    monkeypatch.setattr(config, "get_graph_mode", lambda: "disabled")
    monkeypatch.setattr(chat_route, "get_budget", lambda model: 8192)
    result = build_injected_context(
        question,
        list(history or []),
        MODEL,
        "u",
        scoped_file_path=scoped_file_path,
        attachments=(),
    )
    system = loop._compose_system(False, result.system_note)
    return [
        {"role": "system", "content": system},
        *result.messages,
        {"role": "user", "content": question},
    ]


def _chat(messages: list[dict]) -> str:
    body: dict = {"model": MODEL, "messages": messages, "stream": False}
    if NUM_CTX:
        body["options"] = {"num_ctx": NUM_CTX}
    r = httpx.post(f"{URL}/api/chat", json=body, timeout=300)
    r.raise_for_status()
    return r.json()["message"]["content"]


@pytest.mark.parametrize("case", list(CASES))
def test_local_model_does_not_copy_the_earlier_answer(monkeypatch, case):
    c = CASES[case]
    scoped_path = INSURANCE_HIT.file_path if c["scoped"] else None

    def build(history: list[dict]) -> list[dict]:
        return _request(
            monkeypatch,
            c["hits"],
            question=c["question"],
            history=history,
            scoped_file_path=scoped_path,
        )

    earlier = c["earlier"]
    if earlier is None:
        earlier = _chat(_request(monkeypatch, [], question=c["question"]))
    history = [
        {"role": "user", "content": c["question"]},
        {"role": "assistant", "content": earlier},
    ]
    fresh_request = build([])
    request = build(history)
    # The shape under test really is the issue's: the earlier answer sits in the request.
    assert any(m["content"] == earlier for m in request)
    if c["hits"]:
        # LUM-1054: the block sits right after the system message, not before the question.
        assert _is_block(request[1]), request[1]["content"][:80]
        assert _is_block(fresh_request[1])
    if NUM_CTX:
        size = sum(estimate_tokens(m["content"]) for m in request)
        print(f"\n{case}: estimated request size {size} tokens (num_ctx {NUM_CTX})")
        assert size <= 0.75 * NUM_CTX

    fresh = [_chat(fresh_request) for _ in range(FRESH_RUNS)]
    baseline = max(_similarity(f, earlier) for f in fresh)
    pairwise = [round(_similarity(a, b), 2) for a, b in itertools.combinations(fresh, 2)]
    bar = _bar(baseline)
    answers = [_chat(request) for _ in range(c["runs"])]
    assert all(a.strip() for a in answers)
    scores = [round(_similarity(a, earlier), 2) for a in answers]
    above = sum(1 for s in scores if s > bar)
    copies = sum(1 for s in scores if s > CLEAR_COPY)
    gated = c["max_above"] is not None or c["max_copies"] is not None
    print(
        f"\n{case} ({MODEL}): fresh to earlier "
        f"{[round(_similarity(f, earlier), 2) for f in fresh]} (baseline {baseline:.2f}), "
        f"fresh pairwise {pairwise}, bar {bar:.2f}; after the switch {scores}; "
        f"above the bar {above}/{len(scores)}, clear copies {copies}/{len(scores)}"
        + ("" if gated else " (recorded, not gated)")
    )
    if c["max_above"] is not None:
        assert above <= c["max_above"], (scores, bar)
    if c["max_copies"] is not None:
        assert copies <= c["max_copies"], (scores, CLEAR_COPY)
