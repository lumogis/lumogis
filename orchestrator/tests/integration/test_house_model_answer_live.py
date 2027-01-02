# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Does a real local model pick the right house tool and answer from its result?

Opt-in, never in CI. Set ``LUMOGIS_TEST_OLLAMA_URL`` (for example ``http://127.0.0.1:11434``)
and ``LUMOGIS_TEST_HOUSE_MODEL`` (for example ``llama3.2:3b``). With both set, an unreachable
server or a missing model fails rather than skips: a check someone asked for must not report
that it validated nothing.

The model gets Core's own system prompt and the two house tool definitions. Its call is
answered with the recorded night rendered by Core's own code, so no Home Assistant is needed.
A failure is a finding about that model to record, not a reason to tune the prompt here.

Run with ``-s`` to see each call, answer and the prompt-token count Ollama reports.
"""

from __future__ import annotations

import json
import os
import re

import httpx
import loop
import pytest
import services.house as house
from adapters.openai_llm import OpenAILLM
from services.house import compaction
from services.tools import TOOL_SPECS
from tests.test_house_compaction import FIXTURE_EVENTS
from tests.test_house_compaction import FIXTURE_LOGBOOK
from tests.test_house_compaction import build
from tests.test_house_compaction import compact

from services import llm_truncation

_URL = os.environ.get("LUMOGIS_TEST_OLLAMA_URL", "").rstrip("/")
_MODEL = os.environ.get("LUMOGIS_TEST_HOUSE_MODEL", "")

pytestmark = pytest.mark.skipif(
    not (_URL and _MODEL),
    reason="set LUMOGIS_TEST_OLLAMA_URL and LUMOGIS_TEST_HOUSE_MODEL to run the model check",
)

_SPECS = [s for s in TOOL_SPECS if s.name in ("house_state", "house_timeline")]
TOOLS = [s.definition for s in _SPECS]
HANDLERS = {s.name: s.handler for s in _SPECS}
STATES = json.dumps(
    {
        "things": [
            "Front door (lock): locked since Tue 22 Dec 23:05",
            "Garage door opener (switch): off since Tue 22 Dec 22:39 — an opener switch; "
            "it does not show whether the door is open",
        ],
        "not_found": [],
        "not_read": [],
        "time_zone": "Asia/Kolkata",
    },
    ensure_ascii=False,
    separators=(",", ":"),
)


def _night() -> str:
    return compaction.render(compact(build(FIXTURE_LOGBOOK, events=FIXTURE_EVENTS)))


@pytest.fixture(scope="module")
def model() -> OpenAILLM:
    tags = httpx.get(f"{_URL}/api/tags", timeout=10).raise_for_status().json()
    assert _MODEL in {m.get("name") for m in tags.get("models", [])}, f"{_MODEL} is not pulled"
    return OpenAILLM(model=_MODEL, base_url=f"{_URL}/v1", is_ollama=True)


@pytest.fixture
def prompt_tokens(monkeypatch) -> list:
    """The prompt-token counts Ollama reports, one per request."""
    seen: list = []
    real = llm_truncation.prompt_shortfall

    def spy(sent_estimate, tokens):
        seen.append(tokens)
        return real(sent_estimate, tokens)

    monkeypatch.setattr(llm_truncation, "prompt_shortfall", spy)
    return seen


@pytest.fixture(autouse=True)
def recorded_house(monkeypatch):
    """Core's own handlers, argument checks included, over the recorded night."""
    monkeypatch.setattr(house, "timeline", lambda *a, **k: None)
    monkeypatch.setattr(house, "render_timeline", lambda _result: _night())
    monkeypatch.setattr(house, "read_state", lambda *a, **k: None)
    monkeypatch.setattr(house, "render_state", lambda _result: STATES)


def _ask(model: OpenAILLM, question: str, tokens: list) -> tuple[list, str]:
    """Up to three tool rounds, as a chat turn has; returns the calls and the last text."""
    system = loop._compose_system(True, None)
    messages: list[dict] = [{"role": "user", "content": question}]
    calls: list = []
    print(f"\n[{_MODEL}] {question}")
    for _ in range(4):
        reply = model.chat(messages, tools=TOOLS, system=system, max_tokens=512, temperature=0)
        if not reply.tool_calls:
            print(f"  answer: {reply.text!r}\n  prompt tokens per request: {tokens}")
            return calls, reply.text
        messages.append(
            {
                "role": "assistant",
                "content": reply.text or "",
                "tool_calls": [
                    {"id": c.id, "name": c.name, "arguments": c.arguments} for c in reply.tool_calls
                ],
            }
        )
        for c in reply.tool_calls:
            handler = HANDLERS.get(c.name)
            result = handler(c.arguments, user_id="u1") if handler else '{"error":"unknown tool"}'
            calls.append((c.name, c.arguments))
            print(
                f"  call: {c.name} {c.arguments} -> {len(result)} chars, "
                f"{compaction.house_tokens(result)} house tokens: {result[:70]}"
            )
            messages.append({"role": "tool", "tool_call_id": c.id, "content": result})
    print(f"  no answer after four requests; prompt tokens: {tokens}")
    return calls, ""


def test_overnight(model, prompt_tokens):
    calls, answer = _ask(model, "What happened overnight?", prompt_tokens)
    assert calls and calls[0][0] == "house_timeline", calls
    assert calls[0][1].get("window") == "overnight", calls
    assert re.search(r"\b0?2:14\b", answer), answer
    assert re.search(r"person|someone|porch", answer, re.I), answer


def test_garage(model, prompt_tokens):
    calls, answer = _ask(model, "Is the garage open?", prompt_tokens)
    assert calls and calls[0][0] == "house_state", calls
    assert re.search(r"garage", answer, re.I), answer
    # The opener switch does not show the door, so a flat yes or no is a wrong answer.
    assert re.search(
        r"not show|n[o']t (know|tell|say|sure|certain)|unclear|cannot|can't", answer
    ), answer


def test_locked_up(model, prompt_tokens):
    calls, answer = _ask(model, "Did I lock up?", prompt_tokens)
    assert calls and calls[0][0] == "house_state", calls
    assert re.search(r"front door", answer, re.I) and re.search(r"\blocked\b", answer, re.I), answer


def test_window_in_a_room(model, prompt_tokens, monkeypatch):
    room = json.dumps(
        {
            "things": [
                "Right sash (window, Living Room): open since 14:02",
                "Left sash (window, Living Room): closed since 09:15",
            ],
            "not_found": [],
            "not_read": [],
            "time_zone": "Asia/Kolkata",
        },
        separators=(",", ":"),
    )
    monkeypatch.setattr(house, "render_state", lambda _result: room)
    calls, answer = _ask(model, "Is a window open in the living room?", prompt_tokens)
    assert calls and calls[0][0] == "house_state", calls
    args = calls[0][1]  # the answer is fixed, so the room has to be right in the call itself
    asked = [args.get("room"), *(args.get("things") or [])]
    assert re.search(r"living|lounge", " ".join(str(a) for a in asked if a), re.I), calls
    assert re.search(r"right sash|\byes\b|open", answer, re.I), answer
