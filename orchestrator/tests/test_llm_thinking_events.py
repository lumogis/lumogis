# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1013: both adapters emit reasoning as ``thinking`` events, never as answer text.

OpenAI/Ollama is replayed from recorded chunks through the SDK's own chunk type, so the
unknown ``reasoning`` field behaves as it does live. Anthropic uses the SDK event shape.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from adapters.anthropic_llm import AnthropicLLM
from adapters.openai_llm import OpenAILLM
from openai.types.chat import ChatCompletionChunk
from services.circuit_breaker import CircuitBreakingLLMProvider
from services.egress_guard import EgressGuardingLLMProvider

FIXTURES = Path(__file__).parent / "fixtures" / "llm_streams"
MSGS = [{"role": "user", "content": "hi"}]


# -- OpenAI / Ollama ---------------------------------------------------------------------


def _load(name: str) -> list[ChatCompletionChunk]:
    rows = [
        json.loads(line)
        for line in (FIXTURES / name).read_text().splitlines()
        if line and not line.startswith("#")
    ]
    return [ChatCompletionChunk.model_validate(r) for r in rows]


def _adapter(*, ollama: bool, chunks, usage: bool = False) -> OpenAILLM:
    llm = OpenAILLM(
        model="m",
        base_url="http://ollama:11434/v1" if ollama else "https://api.example.com/v1",
        api_key="k",
        is_ollama=ollama,
    )
    seq = list(chunks)
    if ollama:
        seq.append(
            ChatCompletionChunk.model_validate(
                {
                    "id": "x",
                    "choices": [],
                    "created": 1,
                    "model": "m",
                    "object": "chat.completion.chunk",
                    "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
                }
            )
        )
    llm._client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: iter(seq)))
    )
    return llm


def _split(events):
    thinking = "".join(e.content for e in events if e.type == "thinking")
    text = "".join(e.content for e in events if e.type == "text")
    return thinking, text


def _reasoning_in_fixture(name: str) -> str:
    out = ""
    for ch in _load(name):
        for c in ch.choices:
            r = getattr(c.delta, "reasoning", None)
            if r:
                out += r
    return out


def test_openai_stream_reasoning_field():  # B4 (recorded from live Ollama 0.20.3)
    chunks = _load("ollama_reasoning_field.jsonl")
    events = list(_adapter(ollama=True, chunks=chunks).chat_stream(MSGS))
    thinking, text = _split(events)
    assert thinking == _reasoning_in_fixture("ollama_reasoning_field.jsonl") != ""
    assert text != "" and thinking not in text
    assert [e.type for e in events].count("end") == 1 and events[-1].type == "end"


def test_openai_stream_inline_think():  # B5 (hand-built; see the fixture header)
    chunks = _load("ollama_inline_think.jsonl")
    for ollama in (True, False):  # flush happens before `end` on both exits
        events = list(_adapter(ollama=ollama, chunks=chunks).chat_stream(MSGS))
        thinking, text = _split(events)
        assert "<think>" not in text and "</think>" not in text
        assert thinking != "" and text != ""
        assert not text.startswith("\n")
        assert events[-1].type == "end"


def test_openai_stream_reasoning_and_inline_tag_together():
    def mk(**delta):
        return ChatCompletionChunk.model_validate(
            {
                "id": "x",
                "created": 1,
                "model": "m",
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": delta}],
            }
        )

    fin = ChatCompletionChunk.model_validate(
        {
            "id": "x",
            "created": 1,
            "model": "m",
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        }
    )
    chunks = [
        mk(reasoning="r1"),
        mk(content="<think>t2</think>A"),
        mk(reasoning=None, content="B"),
        fin,
    ]
    thinking, text = _split(list(_adapter(ollama=False, chunks=chunks).chat_stream(MSGS)))
    assert thinking == "r1t2" and text == "AB"


def test_openai_stream_unclosed_think_is_thinking_and_logs_length_only(caplog):  # B28
    def mk(content, fin=None):
        c = {"index": 0, "delta": {"content": content}}
        if fin:
            c["finish_reason"] = fin
        return ChatCompletionChunk.model_validate(
            {
                "id": "x",
                "created": 1,
                "model": "m",
                "object": "chat.completion.chunk",
                "choices": [c],
            }
        )

    caplog.set_level(logging.DEBUG)
    events = list(
        _adapter(ollama=False, chunks=[mk("<think>SECRET plan"), mk("", "stop")]).chat_stream(MSGS)
    )
    thinking, text = _split(events)
    assert thinking == "SECRET plan" and text == ""
    assert "SECRET" not in caplog.text and "think block not closed" in caplog.text


def _response(text):
    msg = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")], usage=None)


def test_openai_parse_response_strips_think():  # B5b
    llm = OpenAILLM(model="m", base_url="https://api.example.com/v1", api_key="k")
    llm._client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **kw: _response("<think>x</think>Answer"))
        )
    )
    assert llm.chat(MSGS).text == "Answer"


@pytest.mark.parametrize(
    "raw,expected",
    [("<think>", ""), ("<think>never closed", ""), ("Plain answer", "Plain answer")],
)
def test_openai_parse_response_think_only_or_unclosed(raw, expected):  # B5c
    # An empty text is what makes a strict chat summary raise ChatSummaryUnavailable
    # (test_chat_summary_trigger: empty summary keeps the stored one) instead of saving
    # the reasoning as the summary.
    assert OpenAILLM._parse_response(_response(raw)).text == expected


def test_openai_chat_stream_accepts_thinking_keyword():
    chunks = _load("ollama_reasoning_field.jsonl")
    events = list(_adapter(ollama=True, chunks=chunks).chat_stream(MSGS, thinking=True))
    assert events[-1].type == "end"


# -- Anthropic ----------------------------------------------------------------------------


class _Stream:
    def __init__(self, events, final):
        self._events, self._final = events, final

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        return iter(self._events)

    def get_final_message(self):
        return self._final


def _final(blocks, stop="end_turn"):
    return SimpleNamespace(content=blocks, stop_reason=stop)


def _llm(*streams, **cfg) -> tuple[AnthropicLLM, list[dict]]:
    llm = AnthropicLLM(model="claude-x", api_key="k", **cfg)
    seen: list[dict] = []
    queue = list(streams)

    def stream(**kw):
        seen.append(kw)
        nxt = queue.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    llm._client = SimpleNamespace(messages=SimpleNamespace(stream=stream, create=stream))
    return llm, seen


def _empty():
    return _Stream([], _final([SimpleNamespace(type="text", text="ok")]))


def test_anthropic_thinking_kwargs(caplog):  # B6
    llm, seen = _llm(
        _empty(), _empty(), _empty(), _empty(), thinking="budget", thinking_budget=2048
    )
    list(llm.chat_stream(MSGS, max_tokens=4096, thinking=True))
    assert seen[0]["thinking"] == {"type": "enabled", "budget_tokens": 2048}
    assert seen[0]["max_tokens"] == 14336
    list(llm.chat_stream(MSGS, max_tokens=4096))
    assert "thinking" not in seen[1] and seen[1]["max_tokens"] == 12288

    llm, seen = _llm(_empty(), thinking="adaptive")
    list(llm.chat_stream(MSGS, max_tokens=4096, thinking=True))
    assert seen[0]["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert seen[0]["max_tokens"] == 12288

    llm, seen = _llm(_empty(), thinking="off")
    list(llm.chat_stream(MSGS, max_tokens=4096, thinking=True))
    assert "thinking" not in seen[0] and seen[0]["max_tokens"] == 12288

    # chat() never thinks.
    llm, seen = _llm(
        SimpleNamespace(content=[SimpleNamespace(type="text", text="ok")], stop_reason="end_turn"),
        thinking="budget",
    )
    llm.chat(MSGS)
    assert "thinking" not in seen[0]

    with caplog.at_level(logging.WARNING):
        llm, seen = _llm(_empty(), thinking="loud")
    assert "model_thinking_invalid" in caplog.text
    list(llm.chat_stream(MSGS, thinking=True))
    assert "thinking" not in seen[0]

    llm, seen = _llm(_empty(), thinking="budget", thinking_budget=500)
    list(llm.chat_stream(MSGS, max_tokens=100, thinking=True))
    assert seen[0]["thinking"]["budget_tokens"] == 1024 and seen[0]["max_tokens"] == 9316


def _tool_turn_stream():
    tool_block = SimpleNamespace(
        type="tool_use", id="t1", name="search_files", input={"query": "x"}
    )
    events = [
        SimpleNamespace(type="thinking", thinking="let me think"),
        SimpleNamespace(type="thinking", thinking=""),
        SimpleNamespace(type="text", text="Looking."),
        SimpleNamespace(type="content_block_stop", content_block=tool_block),
    ]
    blocks = [
        SimpleNamespace(type="thinking", thinking="let me think", signature="sig", extra="drop"),
        SimpleNamespace(type="redacted_thinking", data="enc"),
        SimpleNamespace(type="text", text="Looking."),
        tool_block,
        SimpleNamespace(type="server_tool_use", id="s"),
    ]
    return _Stream(events, _final(blocks, "tool_use"))


def test_anthropic_stream_thinking_and_provider_blocks():  # B7
    llm, _ = _llm(_tool_turn_stream(), thinking="budget")
    events = list(llm.chat_stream(MSGS, thinking=True))
    assert [e.type for e in events] == ["thinking", "text", "tool_call", "end"]
    assert events[0].content == "let me think"
    assert events[-1].stop_reason == "tool_calls"
    assert events[-1].provider_blocks == [
        {"type": "thinking", "thinking": "let me think", "signature": "sig"},
        {"type": "redacted_thinking", "data": "enc"},
        {"type": "text", "text": "Looking."},
        {"type": "tool_use", "id": "t1", "name": "search_files", "input": {"query": "x"}},
    ]


def test_anthropic_provider_blocks_when_not_requested():  # B7c
    llm, _ = _llm(_tool_turn_stream(), _empty(), thinking="off")
    events = list(llm.chat_stream(MSGS, thinking=False))
    assert (
        events[-1].provider_blocks is not None
        and events[-1].provider_blocks[0]["signature"] == "sig"
    )
    assert list(llm.chat_stream(MSGS))[-1].provider_blocks is None


def test_anthropic_translate_replays_provider_blocks():  # B7b
    blocks = [
        {"type": "thinking", "thinking": "t", "signature": "s"},
        {"type": "text", "text": "x"},
    ]
    msg = {
        "role": "assistant",
        "content": "x",
        "tool_calls": [{"id": "t1", "name": "n", "arguments": {"a": 1}}],
        "_provider_blocks": blocks,
    }
    assert AnthropicLLM._translate_message(msg) == {"role": "assistant", "content": blocks}
    plain = {k: v for k, v in msg.items() if k != "_provider_blocks"}
    today = AnthropicLLM._translate_message(plain)
    assert [b["type"] for b in today["content"]] == ["text", "tool_use"]
    assert AnthropicLLM._translate_message(msg, replay=False) == today


def _bad_request(text: str) -> anthropic.BadRequestError:
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.BadRequestError(
        text, response=httpx.Response(400, request=req), body={"error": {"message": text}}
    )


_TOOLS = [{"name": "n", "parameters": {"type": "object"}}]


def test_anthropic_thinking_rejected_retries_without(caplog):  # B29
    history = [
        {"role": "user", "content": "q"},
        {
            "role": "assistant",
            "content": "x",
            "tool_calls": [{"id": "t1", "name": "n", "arguments": {}}],
            "_provider_blocks": [{"type": "thinking", "thinking": "t", "signature": "s"}],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "{}"},
    ]
    llm, seen = _llm(
        _bad_request("thinking.budget_tokens: Input should be less than max_tokens SECRET-BODY"),
        _empty(),
        _empty(),
        thinking="budget",
    )
    with caplog.at_level(logging.WARNING):
        events = list(llm.chat_stream(history, tools=_TOOLS, max_tokens=4096, thinking=True))
    assert [e.type for e in events] == ["end"]
    assert len(seen) == 2
    assert "thinking" not in seen[1] and seen[1]["max_tokens"] == 12288
    assert all(b["type"] != "thinking" for b in seen[1]["messages"][1]["content"])
    assert caplog.text.count("model_thinking_rejected") == 1 and "SECRET-BODY" not in caplog.text
    list(llm.chat_stream(MSGS, thinking=True))
    assert "thinking" not in seen[2]


def test_anthropic_other_400_is_not_retried():  # B29
    llm, seen = _llm(_bad_request("messages: bad shape"), thinking="budget")
    with pytest.raises(anthropic.BadRequestError):
        list(llm.chat_stream(MSGS, thinking=True))
    assert len(seen) == 1


def test_anthropic_400_on_retry_raises():  # B29
    llm, seen = _llm(
        _bad_request("thinking not allowed"), _bad_request("thinking again"), thinking="budget"
    )
    with pytest.raises(anthropic.BadRequestError):
        list(llm.chat_stream(MSGS, thinking=True))
    assert len(seen) == 2


def test_anthropic_thinking_400_after_first_event_is_not_retried():  # B29
    class _Late(_Stream):
        def __iter__(self):
            yield SimpleNamespace(type="text", text="hi")
            raise _bad_request("thinking late")

    llm, seen = _llm(_Late([], None), thinking="budget")
    with pytest.raises(anthropic.BadRequestError):
        list(llm.chat_stream(MSGS, thinking=True))
    assert len(seen) == 1


# -- Wrappers -----------------------------------------------------------------------------


class _Spy:
    def __init__(self):
        self.calls: list[dict] = []

    def chat_stream(self, messages, tools=None, system=None, max_tokens=4096, **kw):
        self.calls.append(kw)
        yield SimpleNamespace(type="end", content="", stop_reason="stop")


class _OldSignature:
    def chat_stream(self, messages, tools=None, system=None, max_tokens=4096):
        yield SimpleNamespace(type="end", content="", stop_reason="stop")


def test_wrappers_forward_thinking(monkeypatch):  # B11
    import tethered

    monkeypatch.setattr(
        tethered, "scope", lambda **kw: __import__("contextlib").nullcontext(), raising=False
    )
    for make in (
        lambda inner: EgressGuardingLLMProvider(inner, user_id="u"),
        lambda inner: CircuitBreakingLLMProvider(inner, breaker=_NoBreaker()),
    ):
        spy = _Spy()
        list(make(spy).chat_stream(MSGS, thinking=True))
        list(make(spy).chat_stream(MSGS))
        assert spy.calls == [{"thinking": True}, {}]
        list(make(_OldSignature()).chat_stream(MSGS))  # an old-signature inner still works


class _NoBreaker:
    def allow(self):
        pass

    def record_success(self):
        pass

    def record_failure(self):
        pass


def test_yaml_bare_off_is_off_without_a_warning(caplog):
    """YAML 1.1 reads ``thinking: off`` as False; that is the documented value, not a typo."""
    import yaml
    from adapters.anthropic_llm import AnthropicLLM

    value = yaml.safe_load("thinking: off")["thinking"]
    assert value is False
    with caplog.at_level("WARNING"):
        llm = AnthropicLLM(model="m", api_key="k", thinking=value)
    assert llm._thinking_mode == "off"
    assert "model_thinking_invalid" not in caplog.text
