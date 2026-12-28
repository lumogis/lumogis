# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A model the provider no longer offers: recognised, said clearly, not counted by the breaker.

The errors are the SDK's own classes built from each provider's response shape, so
``str(exc)`` reads as it does live. No provider was called to record them.
"""

from __future__ import annotations

import anthropic
import httpx
import loop
import openai
import pytest
from services.model_errors import is_model_gone

import config
from services import circuit_breaker as cb

MSGS = [{"role": "user", "content": "hi"}]

GONE_TEXT = (
    "The AI provider no longer offers this model, or your key can't use it. "
    "Pick another model for now. Updating Lumogis usually brings the newer one."
)
LOCAL_TEXT = (
    "This model is no longer on this computer. Pick another one, or ask an admin "
    "to download it again under Settings → AI models."
)


def _error(status: int, body, sdk=openai) -> Exception:
    """What the SDK raises for this response, made by the SDK itself."""
    req = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
    if isinstance(body, str):
        resp = httpx.Response(status, request=req, text=body)
    else:
        resp = httpx.Response(status, request=req, json=body)
    client = (openai.OpenAI if sdk is openai else anthropic.Anthropic)(api_key="k")
    return client._make_status_error_from_response(resp)


GONE = {
    "anthropic": lambda: _error(
        404,
        {
            "type": "error",
            "error": {"type": "not_found_error", "message": "model: claude-sonnet-4-20250514"},
        },
        anthropic,
    ),
    "openai": lambda: _error(
        404,
        {
            "error": {
                "message": "The model `gpt-4o` does not exist or you do not have access to it.",
                "code": "model_not_found",
            }
        },
    ),
    "xai": lambda: _error(
        404, {"code": "not-found", "error": "The model grok-2-latest does not exist."}
    ),
    "gemini": lambda: _error(
        404, [{"error": {"code": 404, "message": "models/gemini-2.0-flash is not found"}}]
    ),
    "mistral": lambda: _error(400, {"message": "Invalid model: x", "type": "invalid_model"}),
    "code_only": lambda: _error(400, {"error": {"message": "no", "code": "model_not_found"}}),
    "perplexity": lambda: _error(400, {"error": {"message": "Invalid model 'x'."}}),
    "ollama": lambda: _error(
        404, {"error": {"message": "model 'x' not found, try pulling it first"}}
    ),
    "gone_410": lambda: _error(410, {"error": {"message": "this model was retired"}}),
    "no_access": lambda: _error(
        403, {"error": {"message": "Your team does not have access to the model x"}}
    ),
    "forbidden": lambda: _error(403, {"error": {"message": "model x has been deprecated"}}),
}


class _BrokenStr(Exception):
    status_code = 404

    def __str__(self) -> str:
        raise RuntimeError("no text")


NOT_GONE = {
    "wrong_address": lambda: _error(404, "404 page not found"),
    "bad_parameter": lambda: _error(
        400, {"error": {"message": "max_tokens is not supported with this model"}}
    ),
    "bad_key": lambda: _error(401, {"error": {"message": "invalid model key"}}),
    "rate_limit": lambda: _error(429, {"error": {"message": "model is busy"}}),
    "plain": lambda: ValueError("model not found"),
    "broken_str": _BrokenStr,
}


@pytest.mark.parametrize("name", GONE)
def test_a_missing_model_is_recognised(name):
    assert is_model_gone(GONE[name]()) is True


@pytest.mark.parametrize("name", NOT_GONE)
def test_other_errors_are_not(name):
    assert is_model_gone(NOT_GONE[name]()) is False


# -- the message ---------------------------------------------------------------------------


def test_friendly_error_for_a_missing_online_model():
    said = loop._friendly_error(GONE["anthropic"]())
    assert said == GONE_TEXT and "claude" not in said  # provider text never reaches the person


def test_friendly_error_for_a_missing_local_model():
    assert loop._friendly_error(GONE["ollama"]()) == LOCAL_TEXT
    assert loop._friendly_error(GONE["openai"](), local=True) == LOCAL_TEXT


def test_friendly_error_refused_key_and_older_cases():
    refused = _error(401, {"error": {"message": "Incorrect API key"}})
    assert loop._friendly_error(refused) == (
        "The AI provider did not accept the key. Check it under Settings → AI models."
    )
    assert "rate limit" in loop._friendly_error(NOT_GONE["rate_limit"]())
    assert "timed out" in loop._friendly_error(TimeoutError("timeout"))
    assert "something went wrong" in loop._friendly_error(NOT_GONE["wrong_address"]())


@pytest.mark.parametrize(("local", "expected"), [(False, GONE_TEXT), (True, LOCAL_TEXT)])
def test_ask_stream_says_it(monkeypatch, local, expected):
    def gone(*a, **kw):
        raise GONE["openai"]()

    monkeypatch.setattr(
        "services.privacy_mode.resolve_model_for_request", lambda model, user_id: (model, None)
    )
    monkeypatch.setattr(config, "get_llm_provider", gone)
    monkeypatch.setattr(config, "is_local_model", lambda name: local)
    events = list(loop.ask_stream("q", [], model="m", use_tools=False, user_id="u"))
    assert [(e.type, e.content) for e in events] == [("error", expected)]


# -- the breaker ---------------------------------------------------------------------------


class _Failing:
    def __init__(self, exc):
        self.exc = exc

    def chat(self, messages, **kw):
        raise self.exc

    def chat_stream(self, messages, **kw):
        raise self.exc
        yield


def _call(provider, stream: bool):
    if stream:
        list(provider.chat_stream(MSGS))
    else:
        provider.chat(MSGS)


@pytest.mark.parametrize("stream", [False, True])
def test_a_missing_model_never_opens_the_circuit(stream):
    breaker = cb.CircuitBreaker("t", max_failures=3)
    exc = GONE["anthropic"]()
    provider = cb.CircuitBreakingLLMProvider(_Failing(exc), breaker)
    for _ in range(5):
        with pytest.raises(anthropic.NotFoundError) as raised:
            _call(provider, stream)
        assert raised.value is exc
    assert breaker.state == "closed"


@pytest.mark.parametrize("stream", [False, True])
def test_a_missing_model_neither_counts_nor_resets(stream):
    breaker = cb.CircuitBreaker("t", max_failures=3)
    server = _Failing(_error(500, {"error": {"message": "model crashed"}}))
    gone = _Failing(GONE["openai"]())
    for inner in (server, server, gone, server):
        with pytest.raises(openai.APIStatusError):
            _call(cb.CircuitBreakingLLMProvider(inner, breaker), stream)
    assert breaker.state == "open"


@pytest.mark.parametrize("stream", [False, True])
def test_a_half_open_circuit_stays_usable(stream):
    now = [0.0]
    breaker = cb.CircuitBreaker("t", max_failures=1, cooldown_s=10, now_fn=lambda: now[0])
    breaker.record_failure()
    now[0] = 11.0
    provider = cb.CircuitBreakingLLMProvider(_Failing(GONE["openai"]()), breaker)
    for _ in range(2):
        with pytest.raises(openai.NotFoundError):
            _call(provider, stream)
    assert breaker.state == "half_open"
