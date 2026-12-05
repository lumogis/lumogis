# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017: the OpenAI/Ollama adapter translates a canonical ``images`` key on a user message.

The request shape is read from ``_build_kwargs`` (the one place the translation and the
merge run, and the shape the existing LUM-1006 tests pin). The token estimate is read
through ``chat`` on an Ollama adapter, from the shortfall record a real Ollama reply
triggers, as ``test_openai_llm_adapter`` does.
"""

from __future__ import annotations

import logging

import pytest
from adapters.openai_llm import _sent_estimate
from services.image_constants import IMAGE_TOKENS
from tests.test_openai_llm_adapter import CLOUD
from tests.test_openai_llm_adapter import OLLAMA
from tests.test_openai_llm_adapter import _adapter
from tests.test_openai_llm_adapter import _install
from tests.test_openai_llm_adapter import _records
from tests.test_openai_llm_adapter import _response

IMG_A = {"mime_type": "image/jpeg", "data_b64": "QUFB"}
IMG_B = {"mime_type": "image/png", "data_b64": "QkJC"}
URL_A = "data:image/jpeg;base64,QUFB"
URL_B = "data:image/png;base64,QkJC"


def _msgs(llm, messages):
    return llm._build_kwargs(messages, None, "SYS", 100)["messages"]


def test_user_message_with_images_when_translated_then_text_part_first_then_image_urls():
    out = _msgs(
        _adapter(OLLAMA),
        [{"role": "user", "content": "what is this?", "images": [IMG_A, IMG_B]}],
    )
    assert out[1] == {
        "role": "user",
        "content": [
            {"type": "text", "text": "what is this?"},
            {"type": "image_url", "image_url": {"url": URL_A}},
            {"type": "image_url", "image_url": {"url": URL_B}},
        ],
    }


def test_user_message_with_images_and_no_text_when_translated_then_no_empty_text_part():
    out = _msgs(_adapter(OLLAMA), [{"role": "user", "content": "", "images": [IMG_A]}])
    assert out[1]["content"] == [{"type": "image_url", "image_url": {"url": URL_A}}]


# What the adapter sent for these messages before LUM-1017 (taken from the unchanged code).
_NO_IMAGES = [
    {"role": "user", "content": "earlier"},
    {"role": "assistant", "content": "ok"},
    {"role": "user", "content": "BLOCK"},
    {"role": "user", "content": "Q?"},
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "t1", "name": "search_files", "arguments": {"query": "x"}}],
    },
    {"role": "tool", "tool_call_id": "t1", "content": "{}"},
]
_TOOL_TAIL = [
    {
        "role": "assistant",
        "tool_calls": [
            {
                "id": "t1",
                "type": "function",
                "function": {"name": "search_files", "arguments": '{"query": "x"}'},
            }
        ],
    },
    {"role": "tool", "tool_call_id": "t1", "content": "{}"},
]


def test_messages_without_images_when_translated_then_identical_to_before_for_cloud():
    out = _msgs(_adapter(CLOUD), _NO_IMAGES)
    assert out == [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "earlier"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "BLOCK\n\nQ?"},
        *_TOOL_TAIL,
    ]


def test_messages_without_images_when_translated_then_identical_to_before_for_ollama():
    out = _msgs(_adapter(OLLAMA), _NO_IMAGES)
    assert out == [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "earlier"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "BLOCK"},
        {"role": "user", "content": "Q?"},
        *_TOOL_TAIL,
    ]


_TURN = [
    {"role": "user", "content": "earlier"},
    {"role": "assistant", "content": "ok"},
    {"role": "user", "content": "CONTEXT BLOCK"},
    {"role": "user", "content": "What is this?", "images": [IMG_A, IMG_B]},
]


def test_turn_with_images_when_cloud_then_context_and_question_are_one_user_message():
    out = _msgs(_adapter(CLOUD), _TURN)
    assert [m["role"] for m in out] == ["system", "user", "assistant", "user"]
    assert out[-1]["content"] == [
        {"type": "text", "text": "CONTEXT BLOCK\n\nWhat is this?"},
        {"type": "image_url", "image_url": {"url": URL_A}},
        {"type": "image_url", "image_url": {"url": URL_B}},
    ]


def test_turn_with_images_when_ollama_then_two_user_messages_and_only_the_question_has_images():
    out = _msgs(_adapter(OLLAMA), _TURN)
    assert [m["role"] for m in out] == ["system", "user", "assistant", "user", "user"]
    assert out[3] == {"role": "user", "content": "CONTEXT BLOCK"}
    assert out[4]["content"][1:] == [
        {"type": "image_url", "image_url": {"url": URL_A}},
        {"type": "image_url", "image_url": {"url": URL_B}},
    ]


def test_turn_when_both_adjacent_user_messages_carry_images_then_cloud_keeps_all_in_order():
    turn = [
        {"role": "user", "content": "one", "images": [IMG_A]},
        {"role": "user", "content": "two", "images": [IMG_B]},
    ]
    out = _msgs(_adapter(CLOUD), turn)
    assert [m["role"] for m in out] == ["system", "user"]
    assert out[1]["content"] == [
        {"type": "text", "text": "one\n\ntwo"},
        {"type": "image_url", "image_url": {"url": URL_A}},
        {"type": "image_url", "image_url": {"url": URL_B}},
    ]


def test_turn_with_images_when_built_then_the_callers_messages_are_not_changed():
    before = [dict(m) for m in _TURN]
    _msgs(_adapter(CLOUD), _TURN)
    assert _TURN == before


# -- token estimate ------------------------------------------------------------------------

_TEXT_PART = "word " * 4000  # about 5,000 estimated tokens


@pytest.mark.parametrize("kind", ["cloud", "ollama"])
def test_sent_estimate_when_content_is_a_list_then_counts_text_parts_and_images(kind):
    plain = _sent_estimate([{"role": "user", "content": "hello world"}], kind)
    with_images = _sent_estimate(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "hello world"},
                    {"type": "image_url", "image_url": {"url": URL_A}},
                    {"type": "image_url", "image_url": {"url": URL_B}},
                ],
            }
        ],
        kind,
    )
    assert with_images - plain == 2 * IMAGE_TOKENS[kind]
    assert plain > 0


def test_ollama_prompt_shortfall_when_images_sent_then_image_tokens_count_toward_the_estimate(
    caplog,
):
    # Text alone estimates ~5,000 tokens; two photos add 2 x 1,300. A shortfall is a reply
    # under half the estimate: 3,000 is one only if the photos are counted (7,600 -> 3,800).
    question = {"role": "user", "content": _TEXT_PART, "images": [IMG_A, IMG_B]}
    llm = _adapter(OLLAMA)
    _install(llm, _response("x", prompt_tokens=3000))
    with caplog.at_level(logging.WARNING):
        llm.chat([question])
    assert len(_records(caplog, "llm_prompt_truncated")) == 1

    caplog.clear()
    _install(llm, _response("x", prompt_tokens=4000))
    with caplog.at_level(logging.WARNING):
        llm.chat([question])
    assert _records(caplog, "llm_prompt_truncated") == []
