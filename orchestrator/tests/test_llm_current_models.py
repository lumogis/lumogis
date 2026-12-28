# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What the current online models accept, read from the request on the wire.

The real SDKs run against an in-process HTTP transport, so an argument the SDK no longer
takes fails here instead of hiding behind a mock. No provider is called.
"""

from __future__ import annotations

import json
import logging
import sys

import anthropic
import httpx
import openai
import pytest
from adapters.anthropic_llm import AnthropicLLM
from adapters.openai_llm import OpenAILLM

MSGS = [{"role": "user", "content": "hi"}]
TOOLS = [{"name": "search_files", "description": "d", "parameters": {"type": "object"}}]


def _http_of(sdk):
    """The HTTP library an SDK builds its client on: ``httpx``, or ``httpx2`` in newer ones."""
    for cls in sdk.DefaultHttpxClient.__mro__:
        root = cls.__module__.split(".")[0]
        if root.startswith("httpx"):
            return sys.modules[root]
    return httpx


class _Wire:
    """An HTTP transport that records request bodies and answers from a queue."""

    def __init__(self, *replies) -> None:
        self.replies = list(replies)
        self.bodies: list[dict] = []

    def client(self, http):
        def handle(request):
            self.bodies.append(json.loads(request.content))
            reply = self.replies.pop(0)
            if isinstance(reply, tuple):
                return http.Response(reply[0], json=reply[1])
            if isinstance(reply, str):
                return http.Response(200, text=reply, headers={"content-type": "text/event-stream"})
            return http.Response(200, json=reply)

        return http.Client(transport=http.MockTransport(handle))


def _wired(llm, sdk, *replies):
    wire = _Wire(*replies)
    llm._client = llm._client.with_options(http_client=wire.client(_http_of(sdk)), max_retries=0)
    return llm, wire


# -- Claude ------------------------------------------------------------------------------


def _claude(*replies, **cfg):
    llm = AnthropicLLM(model="claude-sonnet-5-6", api_key="k", **cfg)
    return _wired(llm, anthropic, *replies)


def _message(content=None, stop="end_turn") -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-6",
        "content": content or [],
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


def _sse(text: str = "ok", stop: str = "end_turn") -> str:
    events = [{"type": "message_start", "message": {**_message(), "stop_reason": None}}]
    if text:
        events += [
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": text},
            },
            {"type": "content_block_stop", "index": 0},
        ]
    events += [
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None},
            "usage": {"output_tokens": 1},
        },
        {"type": "message_stop"},
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def test_claude_chat_with_a_temperature_sends_none():
    llm, wire = _claude(_message([{"type": "text", "text": "ok"}]))
    assert llm.chat(MSGS, temperature=0.0).text == "ok"
    assert "temperature" not in wire.bodies[0]


@pytest.mark.parametrize(
    ("cfg", "asked", "limit", "thinking"),
    [
        (
            {"thinking": "adaptive"},
            True,
            12288,
            {"type": "adaptive", "display": "summarized"},
        ),
        ({"thinking": "adaptive"}, False, 12288, None),
        ({"thinking": "off"}, True, 12288, None),  # an own entry with only the id changed
        (
            {"thinking": "budget", "thinking_budget": 2048},
            True,
            14336,
            {"type": "enabled", "budget_tokens": 2048},
        ),
        ({"thinking": "budget", "thinking_budget": 2048}, False, 12288, None),
    ],
)
def test_claude_stream_leaves_room_for_thinking(cfg, asked, limit, thinking):
    llm, wire = _claude(_sse(), **cfg)
    events = list(llm.chat_stream(MSGS, max_tokens=4096, thinking=asked))
    assert events[-1].type == "end"
    body = wire.bodies[0]
    assert body["max_tokens"] == limit
    assert body.get("thinking") == thinking
    assert "temperature" not in body


def test_claude_chat_leaves_room_and_records_the_limit_sent(caplog):
    llm, wire = _claude(_message(stop="max_tokens"), thinking="adaptive")
    with caplog.at_level(logging.WARNING):
        llm.chat(MSGS, max_tokens=160)
    assert wire.bodies[0]["max_tokens"] == 8352 and "thinking" not in wire.bodies[0]
    assert "max_tokens=8352" in caplog.text


def test_claude_stream_records_the_limit_sent(caplog):
    llm, _ = _claude(_sse(stop="max_tokens"), thinking="adaptive")
    with caplog.at_level(logging.WARNING):
        list(llm.chat_stream(MSGS, max_tokens=4096))
    assert "max_tokens=12288" in caplog.text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", ["Claude declined to answer this."]),
        ("Well", ["Well", "\n\nClaude declined to answer this."]),
    ],
)
def test_claude_refusal_is_never_an_empty_answer(text, expected):
    llm, _ = _claude(_sse(text, stop="refusal"))
    events = list(llm.chat_stream(MSGS))
    assert [e.content for e in events if e.type == "text"] == expected
    assert events[-1].type == "end" and events[-1].stop_reason == "stop"


HISTORY = [
    {"role": "user", "content": "q"},
    {
        "role": "assistant",
        "content": "Looking.",
        "tool_calls": [{"id": "t1", "name": "search_files", "arguments": {}}],
        "_provider_blocks": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": "Looking."},
            {"type": "tool_use", "id": "t1", "name": "search_files", "input": {}},
        ],
    },
    {"role": "tool", "tool_call_id": "t1", "content": "{}"},
]


def test_claude_replays_thinking_only_with_the_tools_it_was_made_with():
    llm, wire = _claude(_sse(), _sse(), thinking="adaptive")
    list(llm.chat_stream(HISTORY, tools=TOOLS, thinking=True))
    list(llm.chat_stream(HISTORY, thinking=True))
    assert wire.bodies[0]["messages"][1]["content"] == HISTORY[1]["_provider_blocks"]
    assert [b["type"] for b in wire.bodies[1]["messages"][1]["content"]] == ["text", "tool_use"]


def test_claude_budget_is_not_asked_when_the_tool_turn_loses_its_thinking():
    llm, wire = _claude(_sse(), thinking="budget", thinking_budget=2048)
    list(llm.chat_stream(HISTORY, thinking=True))
    assert "thinking" not in wire.bodies[0]


def test_claude_no_retry_when_no_thinking_was_sent():
    error = {"type": "invalid_request_error", "message": "thinking"}
    refused = (400, {"type": "error", "error": error})
    llm, wire = _claude(refused, _sse(), thinking="adaptive")
    with pytest.raises(anthropic.BadRequestError):
        list(llm.chat_stream(HISTORY))
    assert len(wire.bodies) == 1


def test_claude_retry_after_a_thinking_refusal_keeps_the_room():
    error = {"type": "invalid_request_error", "message": "thinking"}
    refused = (400, {"type": "error", "error": error})
    llm, wire = _claude(refused, _sse(), thinking="adaptive")
    events = list(llm.chat_stream(MSGS, max_tokens=4096, thinking=True))
    assert events[-1].type == "end"
    assert wire.bodies[1]["max_tokens"] == 12288 and "thinking" not in wire.bodies[1]


# -- OpenAI and the OpenAI-compatible providers ------------------------------------------


def _completion(content="ok", finish="stop") -> dict:
    return {
        "id": "c",
        "object": "chat.completion",
        "created": 1,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish,
            }
        ],
    }


def _chunks(*contents, finish="stop") -> str:
    def chunk(delta, reason=None):
        return {
            "id": "c",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "m",
            "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
        }

    rows = [chunk({"content": c}) for c in contents] + [chunk({}, finish)]
    return "".join(f"data: {json.dumps(r)}\n\n" for r in rows) + "data: [DONE]\n\n"


def _openai(base_url, *replies, **cfg):
    llm = OpenAILLM(model="m", base_url=base_url, api_key="k", **cfg)
    return _wired(llm, openai, *replies)


@pytest.mark.parametrize("base_url", ["https://api.openai.com/v1", None])
def test_openai_itself_gets_the_new_limit_and_no_temperature(monkeypatch, base_url):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    llm, wire = _openai(base_url, _completion(), _chunks("ok"))
    llm.chat(MSGS, max_tokens=100, temperature=0.2)
    list(llm.chat_stream(MSGS, max_tokens=100))
    for body in wire.bodies:
        assert body["max_completion_tokens"] == 100
        assert "max_tokens" not in body and "temperature" not in body


@pytest.mark.parametrize(
    "base_url",
    ["https://api.x.ai/v1", "http://litellm:4000", "https://api.openai.com.example.org/v1"],
)
def test_other_hosts_keep_the_old_limit_and_the_temperature(base_url):
    llm, wire = _openai(base_url, _completion())
    llm.chat(MSGS, max_tokens=100, temperature=0.2)
    body = wire.bodies[0]
    assert body["max_tokens"] == 100 and body["temperature"] == 0.2
    assert "max_completion_tokens" not in body


def test_reasoning_effort_goes_only_with_tools():
    llm, wire = _openai(
        "https://api.openai.com/v1",
        _completion(),
        _completion(),
        _chunks("ok"),
        tools_reasoning_effort="none",
    )
    llm.chat(MSGS, tools=TOOLS)
    llm.chat(MSGS)
    list(llm.chat_stream(MSGS, tools=TOOLS))
    assert [b.get("reasoning_effort") for b in wire.bodies] == ["none", None, "none"]


def test_thinking_room_is_added_and_recorded(caplog):
    llm, wire = _openai(
        "https://api.x.ai/v1",
        _completion(finish="length"),
        _chunks("a", finish="length"),
        thinking_room=8192,
    )
    with caplog.at_level(logging.WARNING):
        llm.chat(MSGS, max_tokens=160)
        list(llm.chat_stream(MSGS, max_tokens=160))
    assert [b["max_tokens"] for b in wire.bodies] == [8352, 8352]
    assert caplog.text.count("max_tokens=8352") == 2


def test_thinking_room_is_never_added_for_ollama():
    llm, wire = _openai("http://ollama:11434/v1", _completion(), thinking_room=8192)
    llm.chat(MSGS, max_tokens=160)
    assert wire.bodies[0]["max_tokens"] == 160


@pytest.mark.parametrize("bad", [-1, True, "8192", None, 1.5])
def test_a_bad_thinking_room_counts_as_none(caplog, bad):
    with caplog.at_level(logging.WARNING):
        llm, wire = _openai("https://api.x.ai/v1", _completion(), thinking_room=bad)
    llm.chat(MSGS, max_tokens=160)
    assert wire.bodies[0]["max_tokens"] == 160
    assert caplog.text.count("model_thinking_room_invalid") == 1


# -- Mistral's content parts -------------------------------------------------------------

THINKING_PART = {"type": "thinking", "thinking": [{"type": "text", "text": "hmm "}]}
MISTRAL = "https://api.mistral.ai/v1"


def test_mistral_stream_parts_then_strings():
    llm, _ = _openai(
        MISTRAL,
        _chunks(
            [THINKING_PART],
            [THINKING_PART, {"type": "text", "text": "The "}],
            [{"type": "reference", "reference_ids": [1]}],
            [],
            None,
            "answer.",
        ),
    )
    events = list(llm.chat_stream(MSGS))
    assert "".join(e.content for e in events if e.type == "thinking") == "hmm hmm "
    assert "".join(e.content for e in events if e.type == "text") == "The answer."
    kinds = [e.type for e in events]
    assert kinds.index("thinking") < kinds.index("text") and kinds[-1] == "end"


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ([THINKING_PART, {"type": "text", "text": "Answer."}, {"type": "other"}], "Answer."),
        ([THINKING_PART], ""),
        ([], ""),
        (None, ""),
    ],
)
def test_mistral_chat_returns_text_only(content, expected):
    llm, _ = _openai(MISTRAL, _completion(content))
    assert llm.chat(MSGS).text == expected
