# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""One more try when Ollama cannot read Gemma's tool call."""

from __future__ import annotations

import logging

import openai
import pytest
from services.circuit_breaker import CircuitBreaker
from services.circuit_breaker import CircuitBreakingLLMProvider
from tests._openai_stub import Stub
from tests._openai_stub import answer_stream
from tests._openai_stub import chunk
from tests._openai_stub import fail
from tests._openai_stub import reply
from tests._openai_stub import stream

MESSAGES = [{"role": "user", "content": "hi"}]
SCHEMA = {"title": "Out", "type": "object"}
UNREADABLE = "expected 'call:' prefix"
MESSAGES_FROM_OLLAMA = [
    UNREADABLE,
    "expected '{' in tool call",
    'invalid arguments in call to tool "search_files": unexpected SECRET-TOKEN',
]


@pytest.fixture
def stub():
    s = Stub()
    yield s
    s.close()


def _wrapped(llm):
    breaker = CircuitBreaker("t", max_failures=5)
    return CircuitBreakingLLMProvider(llm, breaker), breaker


def _text(events) -> str:
    return "".join(e.content for e in events if e.type == "text")


@pytest.mark.parametrize("message", MESSAGES_FROM_OLLAMA)
def test_retried_once_and_the_breaker_sees_one_call(stub, caplog, message):
    stub.replies += [fail(message), reply("done")]
    llm, breaker = _wrapped(stub.adapter())
    with caplog.at_level(logging.WARNING):
        assert llm.chat(MESSAGES).text == "done"
    assert len(stub.bodies) == 2
    assert breaker._consecutive_failures == 0
    assert "llm_tool_call_unreadable: model=m retried=true" in caplog.text
    assert "SECRET-TOKEN" not in caplog.text


def test_twice_raises_and_counts_one_failure(stub):
    stub.replies += [fail(UNREADABLE), fail(UNREADABLE)]
    llm, breaker = _wrapped(stub.adapter())
    with pytest.raises(openai.InternalServerError):
        llm.chat(MESSAGES)
    assert len(stub.bodies) == 2
    assert breaker._consecutive_failures == 1


def test_a_schema_is_not_dropped_for_this_error(stub):
    stub.replies += [fail(UNREADABLE), reply("{}")]
    resp = stub.adapter().chat(MESSAGES, response_schema=SCHEMA)
    assert [("response_format" in b) for b in stub.bodies] == [True, True]
    assert resp.schema_rejected is False


def test_twice_with_a_schema_is_still_two_requests(stub):
    stub.replies += [fail(UNREADABLE), fail(UNREADABLE), reply("{}")]
    with pytest.raises(openai.InternalServerError):
        stub.adapter().chat(MESSAGES, response_schema=SCHEMA)
    assert len(stub.bodies) == 2


def test_after_a_rejected_schema_the_second_request_is_retried_too(stub):
    stub.replies += [fail("failed to compile grammar"), fail(UNREADABLE), reply("{}")]
    resp = stub.adapter().chat(MESSAGES, response_schema=SCHEMA)
    assert resp.schema_rejected is True
    assert [("response_format" in b) for b in stub.bodies] == [True, False, False]


def test_any_other_500_is_sent_once(stub):
    stub.replies += [fail("out of memory")]
    with pytest.raises(openai.InternalServerError):
        stub.adapter().chat(MESSAGES)
    assert len(stub.bodies) == 1


def test_not_ollama_is_not_retried(stub):
    stub.replies += [fail(UNREADABLE, status=400)]
    with pytest.raises(openai.BadRequestError):
        stub.adapter(is_ollama=False).chat(MESSAGES)
    stub.replies += [stream({"error": UNREADABLE})]
    with pytest.raises(openai.APIError):
        list(stub.adapter(is_ollama=False).chat_stream(MESSAGES))
    assert len(stub.bodies) == 2


def test_stream_error_at_creation_is_retried(stub):
    stub.replies += [fail(UNREADABLE), answer_stream("fine")]
    assert _text(stub.adapter().chat_stream(MESSAGES)) == "fine"
    assert len(stub.bodies) == 2


@pytest.mark.parametrize(
    "error", [UNREADABLE, {"message": UNREADABLE}], ids=["plain text", "object"]
)
def test_stream_error_before_the_first_event_is_retried(stub, error):
    stub.replies += [stream({"error": error}), answer_stream("fine")]
    llm, breaker = _wrapped(stub.adapter())
    assert _text(llm.chat_stream(MESSAGES)) == "fine"
    assert len(stub.bodies) == 2
    assert breaker._consecutive_failures == 0


def test_stream_fails_twice_and_stops(stub):
    stub.replies += [stream({"error": UNREADABLE}), stream({"error": UNREADABLE}), answer_stream()]
    with pytest.raises(openai.APIError):
        list(stub.adapter().chat_stream(MESSAGES))
    assert len(stub.bodies) == 2


def test_stream_after_a_text_event_nothing_is_sent_twice(stub):
    stub.replies += [stream(chunk("A first sentence. "), {"error": UNREADABLE}), answer_stream()]
    events = []
    with pytest.raises(openai.APIError):
        for event in stub.adapter().chat_stream(MESSAGES):
            events.append(event)
    assert _text(events) == "A first sentence. "
    assert len(stub.bodies) == 1


def test_stream_any_other_error_is_sent_once(stub):
    stub.replies += [stream({"error": "out of memory"})]
    with pytest.raises(openai.APIError):
        list(stub.adapter().chat_stream(MESSAGES))
    assert len(stub.bodies) == 1
