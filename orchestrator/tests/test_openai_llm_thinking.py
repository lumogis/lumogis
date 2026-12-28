# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Switching thinking off, as it goes over the wire."""

from __future__ import annotations

import pytest
from services.circuit_breaker import CircuitBreaker
from services.circuit_breaker import CircuitBreakingLLMProvider
from services.egress_guard import EgressGuardingLLMProvider
from services.online_call_lock import OnlineCallLock
from tests._openai_stub import Stub
from tests._openai_stub import answer_stream
from tests._openai_stub import reply

MESSAGES = [{"role": "user", "content": "hi"}]
TOOL = {"name": "search_files", "description": "d", "parameters": {"type": "object"}}
SCHEMA = {"title": "Out", "type": "object"}


@pytest.fixture
def stub():
    s = Stub()
    yield s
    s.close()


def _chat(stub, llm, **kwargs) -> dict:
    stub.replies.append(reply())
    llm.chat(MESSAGES, **kwargs)
    return stub.bodies[-1]


def _stream(stub, llm, **kwargs) -> dict:
    stub.replies.append(answer_stream())
    list(llm.chat_stream(MESSAGES, **kwargs))
    return stub.bodies[-1]


def test_none_sends_nothing_new(stub):
    assert _chat(stub, stub.adapter()) == {"model": "m", "max_tokens": 4096, "messages": MESSAGES}
    assert "reasoning_effort" not in _stream(stub, stub.adapter())


@pytest.mark.parametrize(
    "extra", [{}, {"tools": [TOOL]}, {"response_schema": SCHEMA}], ids=["alone", "tools", "schema"]
)
def test_false_sends_reasoning_effort_none(stub, extra):
    body = _chat(stub, stub.adapter(), thinking=False, **extra)
    assert body["reasoning_effort"] == "none"
    assert ("tools" in body) == ("tools" in extra)
    assert ("response_format" in body) == ("response_schema" in extra)


def test_entry_off_is_standing_default_for_chat_and_stream(stub):
    llm = stub.adapter(thinking_off=True)
    assert _chat(stub, llm)["reasoning_effort"] == "none"
    assert _stream(stub, llm)["reasoning_effort"] == "none"


def test_true_on_chat_overrides_entry(stub):
    assert "reasoning_effort" not in _chat(stub, stub.adapter(thinking_off=True), thinking=True)


def test_stream_true_keeps_entry_off(stub):
    """Lumogis Web always asks for thinking; the entry wins."""
    body = _stream(stub, stub.adapter(thinking_off=True), thinking=True)
    assert body["reasoning_effort"] == "none"


def test_never_sent_to_non_ollama(stub):
    llm = stub.adapter(is_ollama=False, thinking_off=True)
    assert "reasoning_effort" not in _chat(stub, llm, thinking=False)
    assert "reasoning_effort" not in _stream(stub, llm)


def _breaker(inner):
    return CircuitBreakingLLMProvider(inner, CircuitBreaker("t", max_failures=3))


def _egress(inner):
    return EgressGuardingLLMProvider(inner, user_id=None, online=False)


def _lock(inner):
    llm = OnlineCallLock(inner, model_name="m", user_id=None, approval=None)
    llm._check = lambda *a, **k: None
    return llm


@pytest.mark.parametrize("wrap", [_breaker, _egress, _lock])
def test_wrappers_forward_thinking_only_when_set(wrap):
    seen: list[dict] = []

    class Inner:
        def chat(self, messages, **kwargs):
            seen.append(kwargs)

    wrapped = wrap(Inner())
    wrapped.chat(MESSAGES)
    wrapped.chat(MESSAGES, thinking=False)
    assert "thinking" not in seen[0]
    assert seen[1]["thinking"] is False


def test_structured_call_forwards_thinking_only_when_set():
    from models.llm import LLMResponse
    from pydantic import BaseModel

    from services import structured_output

    class Out(BaseModel):
        a: int = 0

    seen: list[dict] = []

    class Provider:
        def chat(self, messages, **kwargs):
            seen.append(kwargs)
            return LLMResponse(text='{"a": 1}', tool_calls=[], stop_reason="stop")

    original = structured_output._check_registered
    structured_output._check_registered = lambda *a: None
    try:
        for thinking in (None, False):
            structured_output.structured_call(
                "web_query",
                Out,
                provider=Provider(),
                model="m",
                messages=MESSAGES,
                system=None,
                max_tokens=10,
                thinking=thinking,
            )
    finally:
        structured_output._check_registered = original
    assert "thinking" not in seen[0]
    assert seen[1]["thinking"] is False
