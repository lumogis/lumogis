# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-975: the optional ``response_schema`` on ``LLMProvider.chat`` reaches the request.

Mirrors ``test_llm_temperature.py``. Both wrappers have fixed ``chat()`` signatures, so a
wrapper that does not forward the keyword drops it silently. They forward it only when it is
set, so a provider written before the keyword keeps working. Only an Ollama adapter turns
it into ``response_format``; a server that rejects the grammar gets the request again
without it, and that never counts as a breaker failure.
"""

from __future__ import annotations

import inspect
import logging
import re
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import openai
import pytest
import tethered  # noqa: F401  (pinned core dependency; EgressGuardingLLMProvider.chat imports it)
from adapters.anthropic_llm import AnthropicLLM
from adapters.openai_llm import OpenAILLM
from adapters.openai_llm import _schema_name
from ports.llm_provider import LLMProvider

from services import circuit_breaker as cb
from services import egress_guard as eg

MSGS = [{"role": "user", "content": "hi"}]
SCHEMA = {"type": "object", "title": "Entity Reply!", "properties": {}}


@pytest.fixture(autouse=True)
def _clear_breakers():
    cb.reset_all()
    yield
    cb.reset_all()


class _Recording:
    def __init__(self) -> None:
        self.kwargs: list[dict] = []

    def chat(self, messages, **kw):
        self.kwargs.append(kw)
        return "ok"


class _StrictOld:
    """A provider written before LUM-975: passing ``response_schema`` is a TypeError."""

    def __init__(self) -> None:
        self.kwargs: list[dict] = []

    def chat(self, messages, tools=None, system=None, max_tokens=4096):
        self.kwargs.append({"tools": tools})
        return "ok"


def _breaker(inner):
    return cb.CircuitBreakingLLMProvider(inner, cb.CircuitBreaker("t", max_failures=3))


@pytest.fixture
def _egress(monkeypatch):
    monkeypatch.setattr(eg, "build_allowlist", lambda **kw: [])

    def make(inner):
        return eg.EgressGuardingLLMProvider(inner, user_id=None)

    return make


# -- T1, T2: circuit breaker -----------------------------------------------------------


def test_breaker_chat_forwards_response_schema_when_set():
    inner = _Recording()
    _breaker(inner).chat(MSGS, response_schema={"type": "object"})
    assert inner.kwargs[0]["response_schema"] == {"type": "object"}


def test_breaker_chat_omits_response_schema_when_none():
    inner = _StrictOld()
    assert _breaker(inner).chat(MSGS) == "ok"  # no TypeError
    inner2 = _Recording()
    _breaker(inner2).chat(MSGS)
    assert "response_schema" not in inner2.kwargs[0]


# -- T3, T4: egress guard --------------------------------------------------------------


def test_egress_chat_forwards_response_schema_when_set(_egress):
    inner = _Recording()
    _egress(inner).chat(MSGS, response_schema={"type": "object"})
    assert inner.kwargs[0]["response_schema"] == {"type": "object"}


def test_egress_chat_omits_response_schema_when_none(_egress):
    inner = _StrictOld()
    assert _egress(inner).chat(MSGS) == "ok"
    inner2 = _Recording()
    _egress(inner2).chat(MSGS)
    assert "response_schema" not in inner2.kwargs[0]


# -- T5: the port ----------------------------------------------------------------------


def test_port_declares_response_schema():
    assert inspect.signature(LLMProvider.chat).parameters["response_schema"].default is None


# -- T6–T9, T12: the OpenAI adapter ----------------------------------------------------


def _ollama() -> OpenAILLM:
    return OpenAILLM(model="m", base_url="http://ollama:11434/v1", is_ollama=True)


def test_openai_ollama_sends_response_format():
    kwargs = _ollama()._build_kwargs(MSGS, None, None, 100, response_schema=SCHEMA)
    assert kwargs["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "Entity_Reply_", "schema": SCHEMA},
    }


def test_openai_cloud_ignores_response_schema():
    llm = OpenAILLM(model="m", base_url="https://api.example.com/v1", is_ollama=False)
    assert "response_format" not in llm._build_kwargs(MSGS, None, None, 100, response_schema=SCHEMA)


def test_openai_never_sends_tool_choice_or_reasoning_effort():
    kwargs = _ollama()._build_kwargs(MSGS, None, None, 100, response_schema=SCHEMA)
    assert "tool_choice" not in kwargs
    assert "reasoning_effort" not in kwargs


def test_openai_chat_stream_unchanged():
    sent: list[dict] = []

    def create(**kw):
        sent.append(kw)
        return iter([])

    llm = _ollama()
    llm._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    list(llm.chat_stream(MSGS))
    assert "response_format" not in sent[0]


def test_schema_name_is_sanitised():
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,64}", _schema_name({"title": "Entity Reply!"}))
    assert _schema_name({}) == "reply"
    assert _schema_name({"title": "!" * 200}) == "_" * 64


# -- T11: Anthropic --------------------------------------------------------------------


def test_anthropic_accepts_and_ignores_response_schema():
    sent: list[dict] = []

    def create(**kw):
        sent.append(kw)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text="{}")], stop_reason="end_turn"
        )

    llm = AnthropicLLM(model="m", api_key="k")
    llm._client = SimpleNamespace(messages=SimpleNamespace(create=create))
    llm.chat(MSGS, response_schema=SCHEMA)
    assert "response_format" not in sent[0]
    assert "response_schema" not in sent[0]
    assert "output_config" not in sent[0]


# -- T10: the production chain ---------------------------------------------------------


def _ok_reply(text="{}"):
    msg = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")], usage=None)


@pytest.mark.parametrize("egress_flag", ["false", "true"])
def test_production_chain_delivers_response_schema_to_the_request(monkeypatch, egress_flag):
    monkeypatch.setenv("LUMOGIS_LLM_CIRCUIT_ENABLED", "true")
    monkeypatch.setenv("LUMOGIS_FF_EGRESS_GUARD", egress_flag)
    monkeypatch.setattr(eg, "build_allowlist", lambda **kw: [])
    sent: list[dict] = []

    def create(**kwargs):
        sent.append(kwargs)
        return _ok_reply()

    llm = _ollama()
    llm._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    chain = cb.wrap_llm_provider(eg.wrap_llm_provider_egress(llm, user_id=None), "u:m")
    assert isinstance(chain, cb.CircuitBreakingLLMProvider)

    chain.chat(MSGS, response_schema=SCHEMA)
    chain.chat(MSGS)
    assert sent[0]["response_format"]["json_schema"]["schema"] == SCHEMA
    assert "response_format" not in sent[1]


# -- T13, T14: a grammar the server rejects --------------------------------------------


def _status_error(cls, status):
    req = httpx.Request("POST", "http://ollama/v1/chat/completions")
    return cls("boom", response=httpx.Response(status, request=req), body=None)


_REJECTIONS = [
    (openai.BadRequestError, 400),
    (openai.UnprocessableEntityError, 422),
    (openai.InternalServerError, 500),
]


class _Scripted:
    """``create`` that raises the scripted exceptions in order, then answers."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.sent: list[dict] = []

    def __call__(self, **kwargs):
        self.sent.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _llm_with(create) -> OpenAILLM:
    llm = _ollama()
    llm._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return llm


@pytest.mark.parametrize(("cls", "status"), _REJECTIONS)
def test_openai_retries_once_without_response_format(cls, status, caplog):
    create = _Scripted(_status_error(cls, status), _ok_reply('{"a": 1}'))
    with caplog.at_level(logging.WARNING):
        resp = _llm_with(create).chat(MSGS, response_schema=SCHEMA)
    assert "response_format" in create.sent[0]
    assert "response_format" not in create.sent[1]
    assert resp.schema_rejected is True
    assert resp.text == '{"a": 1}'
    lines = [r.getMessage() for r in caplog.records if "llm_response_format_rejected" in r.message]
    assert len(lines) == 1 and f"status={status}" in lines[0]
    assert '{"a"' not in lines[0]


def test_openai_no_retry_when_no_schema_was_sent():
    create = _Scripted(_status_error(openai.BadRequestError, 400), _ok_reply())
    with pytest.raises(openai.BadRequestError):
        _llm_with(create).chat(MSGS)
    assert len(create.sent) == 1


def test_openai_normal_reply_is_not_marked_rejected():
    resp = _llm_with(_Scripted(_ok_reply())).chat(MSGS, response_schema=SCHEMA)
    assert resp.schema_rejected is False


def test_openai_failing_retry_raises_the_retrys_exception():
    create = _Scripted(
        _status_error(openai.BadRequestError, 400), _status_error(openai.InternalServerError, 500)
    )
    with pytest.raises(openai.InternalServerError):
        _llm_with(create).chat(MSGS, response_schema=SCHEMA)
    assert len(create.sent) == 2


def test_breaker_not_tripped_by_rejected_grammar(monkeypatch):
    monkeypatch.setattr(eg, "build_allowlist", lambda **kw: [])
    create = _Scripted(_status_error(openai.BadRequestError, 400), _ok_reply())
    breaker = MagicMock(wraps=cb.CircuitBreaker("t", max_failures=3))
    chain = cb.CircuitBreakingLLMProvider(
        eg.EgressGuardingLLMProvider(_llm_with(create), user_id=None), breaker
    )
    resp = chain.chat(MSGS, response_schema=SCHEMA)
    breaker.record_failure.assert_not_called()
    breaker.record_success.assert_called_once()
    assert resp.schema_rejected is True  # the flag survives both wrappers


def test_openai_does_not_retry_other_5xx_as_a_rejected_grammar():
    # InternalServerError is every 5xx; only 500 means the grammar (an overloaded or restarting
    # server must not get an extra ungrammared request or a schema_rejected mark).
    err = _status_error(openai.InternalServerError, 503)
    create = _Scripted(err, _ok_reply())
    with pytest.raises(openai.InternalServerError):
        _llm_with(create).chat(MSGS, response_schema=SCHEMA)
    assert len(create.sent) == 1
