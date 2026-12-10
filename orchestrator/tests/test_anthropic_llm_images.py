# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017: the Anthropic adapter translates a canonical ``images`` key on a user message.

Read through ``chat``, with the SDK's ``messages.create`` replaced by a recorder that
returns the SDK's response shape (``content`` blocks and a ``stop_reason``).
"""

from __future__ import annotations

from types import SimpleNamespace

from adapters.anthropic_llm import AnthropicLLM

IMG_A = {"mime_type": "image/jpeg", "data_b64": "QUFB"}
IMG_B = {"mime_type": "image/png", "data_b64": "QkJC"}


def _sent(messages: list[dict]) -> list[dict]:
    """The ``messages`` the SDK receives for a ``chat`` call."""
    return _sent_kwargs(messages, system="SYS")["messages"]


def _sent_kwargs(messages: list[dict], **chat_kw) -> dict:
    """Every kwarg the SDK's ``messages.create`` receives for a ``chat`` call."""
    seen: list[dict] = []

    def create(**kwargs):
        seen.append(kwargs)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text="ok")], stop_reason="end_turn"
        )

    llm = AnthropicLLM(model="claude-x", api_key="k")
    llm._client = SimpleNamespace(messages=SimpleNamespace(create=create))
    llm.chat(messages, **chat_kw)
    return seen[0]


def test_user_message_with_images_when_translated_then_image_blocks_come_before_the_text():
    out = _sent([{"role": "user", "content": "what is this?", "images": [IMG_A, IMG_B]}])
    assert out == [
        {
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUFB"},
                },
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/png", "data": "QkJC"},
                },
                {"type": "text", "text": "what is this?"},
            ],
        }
    ]


def test_user_message_with_images_and_no_text_when_translated_then_no_empty_text_block():
    out = _sent([{"role": "user", "content": "", "images": [IMG_A]}])
    assert [b["type"] for b in out[0]["content"]] == ["image"]


def test_messages_without_images_when_translated_then_identical_to_before():
    history = [
        {"role": "user", "content": "earlier"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "now"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "t1", "name": "search_files", "arguments": {"query": "x"}}],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "{}"},
    ]
    assert _sent(history) == [
        {"role": "user", "content": "earlier"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "now"},
        {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": "t1", "name": "search_files", "input": {"query": "x"}}
            ],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "{}"}],
        },
    ]


def test_images_on_an_earlier_user_message_when_translated_then_only_that_message_has_blocks():
    out = _sent(
        [
            {"role": "user", "content": "first", "images": [IMG_A]},
            {"role": "assistant", "content": "a photo"},
            {"role": "user", "content": "second"},
        ]
    )
    assert out[0]["content"][0]["type"] == "image"
    assert out[2] == {"role": "user", "content": "second"}


def test_chat_sends_temperature_only_when_given():
    # LUM-1063: the port keyword reaches the request when set, and nothing is sent otherwise.
    # chat_stream calls _build_kwargs without it, so its default (None) adds nothing there.
    msgs = [{"role": "user", "content": "hi"}]
    assert _sent_kwargs(msgs, temperature=0.2)["temperature"] == 0.2
    assert "temperature" not in _sent_kwargs(msgs)
