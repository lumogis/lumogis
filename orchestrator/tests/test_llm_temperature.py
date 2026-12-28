# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1063: the optional ``temperature`` on ``LLMProvider.chat`` reaches the request.

Every caller gets ``CircuitBreakingLLMProvider(EgressGuardingLLMProvider(adapter))`` from
``config.get_llm_provider``. Both wrappers have fixed ``chat()`` signatures, so a wrapper
that doesn't forward the keyword drops it silently. They forward it only when it is set,
so a provider written before the keyword keeps working.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest
import tethered  # noqa: F401  (pinned core dependency; EgressGuardingLLMProvider.chat imports it)
from adapters.openai_llm import OpenAILLM
from ports.llm_provider import LLMProvider

from services import circuit_breaker as cb
from services import egress_guard as eg
from services import task_models

MSGS = [{"role": "user", "content": "hi"}]


@pytest.fixture(autouse=True)
def _clear_breakers():
    cb.reset_all()
    yield
    cb.reset_all()


class _Recording:
    """Accepts the new keyword and records what it was given."""

    def __init__(self) -> None:
        self.kwargs: list[dict] = []

    def chat(self, messages, **kw):
        self.kwargs.append(kw)
        return "ok"


class _StrictOld:
    """A provider written before LUM-1063: passing ``temperature`` is a TypeError."""

    def __init__(self) -> None:
        self.kwargs: list[dict] = []

    def chat(self, messages, tools=None, system=None, max_tokens=4096):
        self.kwargs.append({"tools": tools, "system": system, "max_tokens": max_tokens})
        return "ok"


def _breaker(inner):
    return cb.CircuitBreakingLLMProvider(inner, cb.CircuitBreaker("t", max_failures=3))


@pytest.fixture
def _egress(monkeypatch):
    # The fake inner does no network I/O, so an empty allowlist never blocks.
    monkeypatch.setattr(eg, "build_allowlist", lambda **kw: [])

    def make(inner):
        return eg.EgressGuardingLLMProvider(inner, user_id=None)

    return make


# -- T1–T3: circuit breaker ------------------------------------------------------------


def test_breaker_chat_forwards_temperature_when_set():
    inner = _Recording()
    _breaker(inner).chat(MSGS, temperature=0.2)
    assert inner.kwargs[0]["temperature"] == 0.2


def test_breaker_chat_omits_temperature_when_none():
    inner = _StrictOld()
    assert _breaker(inner).chat(MSGS) == "ok"  # no TypeError
    assert "temperature" not in inner.kwargs[0]


def test_breaker_chat_forwards_zero():
    inner = _Recording()
    _breaker(inner).chat(MSGS, temperature=0.0)
    assert inner.kwargs[0]["temperature"] == 0.0


# -- T4–T6: egress guard ---------------------------------------------------------------


def test_egress_chat_forwards_temperature_when_set(_egress):
    inner = _Recording()
    _egress(inner).chat(MSGS, temperature=0.2)
    assert inner.kwargs[0]["temperature"] == 0.2


def test_egress_chat_omits_temperature_when_none(_egress):
    inner = _StrictOld()
    assert _egress(inner).chat(MSGS) == "ok"  # no TypeError
    assert "temperature" not in inner.kwargs[0]


def test_egress_chat_forwards_zero(_egress):
    inner = _Recording()
    _egress(inner).chat(MSGS, temperature=0.0)
    assert inner.kwargs[0]["temperature"] == 0.0


# -- T12: the port ---------------------------------------------------------------------


def test_port_declares_temperature():
    assert inspect.signature(LLMProvider.chat).parameters["temperature"].default is None


# -- T17: the production chain ---------------------------------------------------------


@pytest.mark.parametrize("egress_flag", ["false", "true"])
def test_production_chain_delivers_temperature_to_the_request(monkeypatch, egress_flag):
    """Built the way config.get_llm_provider builds it; a wrapper that drops the keyword fails."""
    monkeypatch.setenv("LUMOGIS_LLM_CIRCUIT_ENABLED", "true")
    monkeypatch.setenv("LUMOGIS_FF_EGRESS_GUARD", egress_flag)
    monkeypatch.setattr(eg, "build_allowlist", lambda **kw: [])

    sent: list[dict] = []

    def create(**kwargs):
        sent.append(kwargs)
        msg = SimpleNamespace(content="[]", tool_calls=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=msg, finish_reason="stop")], usage=None
        )

    llm = OpenAILLM(model="m", base_url="http://ollama:11434/v1")
    llm._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    chain = cb.wrap_llm_provider(eg.wrap_llm_provider_egress(llm, user_id=None), "u:m")
    assert isinstance(chain, cb.CircuitBreakingLLMProvider)
    assert isinstance(chain._inner, eg.EgressGuardingLLMProvider) is (egress_flag == "true")

    chain.chat(MSGS, temperature=0.2)
    chain.chat(MSGS)
    assert sent[0]["temperature"] == 0.2
    assert "temperature" not in sent[1]


# -- T18: why sending it is safe -------------------------------------------------------


def test_entity_extraction_stays_local_only():
    assert task_models.TASKS["entity_extraction"].local_only is True, (
        "LUM-1063: entity extraction sends a temperature some cloud models reject; "
        "see services/entities.py"
    )


def test_every_task_that_may_send_a_temperature_stays_local_only():
    # LUM-975: these tasks may be given a temperature by their measured ship check
    # (`_SUMMARY_TEMPERATURE`, `_VALID_AT_TEMPERATURE`, `_EMAIL_TEMPERATURE`). It is safe to
    # send only while a cloud reasoning model can never serve the task.
    for name in ("session_summary", "temporal_extract", "email_classify"):
        assert task_models.TASKS[name].local_only is True, name
