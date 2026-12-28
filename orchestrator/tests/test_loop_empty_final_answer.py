# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1085: a model that wants one more search than it may have must still answer."""

from __future__ import annotations

import loop as loop_mod
import pytest
from models.llm import LLMEvent
from models.llm import LLMResponse
from models.llm import LLMToolCall

import config

SEARCH = LLMToolCall("c1", "no_such_tool", {})


class _Provider:
    """Asks for a tool whenever it is offered one; without tools it says what ``finals`` hold."""

    def __init__(self, *finals, stop="stop"):
        self.finals = list(finals)
        self.stop = stop
        self.final_systems: list[str | None] = []

    def _final(self, system):
        self.final_systems.append(system)
        return self.finals.pop(0)

    def chat(self, messages, tools=None, system=None, max_tokens=4096):
        if tools:
            return LLMResponse(text="", tool_calls=[SEARCH], stop_reason="tool_calls")
        return LLMResponse(text=self._final(system), stop_reason=self.stop)

    def chat_stream(self, messages, tools=None, system=None, max_tokens=4096, thinking=False):
        if tools:
            yield LLMEvent(type="tool_call", tool_call=SEARCH)
            yield LLMEvent(type="end", stop_reason="tool_calls")
            return
        text = self._final(system)
        if text:
            yield LLMEvent(type="text", content=text)
        yield LLMEvent(type="end", stop_reason=self.stop)


def _ask(monkeypatch, provider, stream, **kw):
    import services.privacy_mode as privacy_mode

    monkeypatch.setattr(privacy_mode, "resolve_model_for_request", lambda m, u: (m, None))
    monkeypatch.setattr(config, "get_llm_provider", lambda model, user_id=None: provider)
    if stream:
        events = list(loop_mod.ask_stream("when does the boat leave", user_id="u1", **kw))
        return "".join(e.content for e in events if e.type == "text").strip()
    return loop_mod.ask("when does the boat leave", user_id="u1", **kw)


@pytest.mark.parametrize("stream", [False, True])
def test_an_empty_final_answer_is_asked_for_once_more(monkeypatch, stream):
    p = _Provider("", "At 8:40.")
    assert _ask(monkeypatch, p, stream) == "At 8:40."
    first, second = p.final_systems
    assert loop_mod.ANSWER_NOW not in (first or "")
    assert second.endswith(loop_mod.ANSWER_NOW) and second.startswith(first or "")


@pytest.mark.parametrize("stream", [False, True])
def test_only_once(monkeypatch, stream):
    p = _Provider(" ", "", "too many")
    assert _ask(monkeypatch, p, stream).strip() == ""
    assert len(p.final_systems) == 2


@pytest.mark.parametrize("stream", [False, True])
def test_an_answer_is_not_asked_for_again(monkeypatch, stream):
    p = _Provider("At 8:40.", "again")
    assert _ask(monkeypatch, p, stream) == "At 8:40."
    assert len(p.final_systems) == 1


@pytest.mark.parametrize("stream", [False, True])
def test_a_cut_off_answer_is_not_asked_for_again(monkeypatch, stream):
    p = _Provider("", "again", stop="length")
    _ask(monkeypatch, p, stream)
    assert len(p.final_systems) == 1
