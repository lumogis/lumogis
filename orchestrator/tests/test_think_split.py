# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1013 B1-B3b: ``ThinkSplitter`` separates a leading <think> block from the answer."""

from __future__ import annotations

from adapters._think_split import ThinkSplitter
from adapters._think_split import strip_leading_think


def _run(chunks: list[str]) -> tuple[str, str]:
    sp = ThinkSplitter()
    parts: list = []
    for c in chunks:
        parts += sp.feed(c)
    parts += sp.flush()
    thinking = "".join(p for k, p in parts if k == "thinking")
    text = "".join(p for k, p in parts if k == "text")
    return thinking, text


def test_think_split_leading_block():
    thinking, text = _run(["<thi", "nk>abc</th", "ink>\n\nHello"])
    assert thinking == "abc"
    assert text == "Hello"


def test_think_split_one_character_per_chunk():
    chunks = list("<think>abc</think>\n\nHello")
    assert _run(chunks) == ("abc", "Hello")


def test_think_split_only_at_start():
    thinking, text = _run(["Use the <think> tag like this"])
    assert thinking == ""
    assert text == "Use the <think> tag like this"


def test_think_split_unclosed_flushes_as_thinking():
    thinking, text = _run(["<think>half"])
    assert thinking == "half"
    assert text == ""


def test_think_split_short_answer():
    assert _run(["Hi"]) == ("", "Hi")
    # A lone "<" cannot be decided until more arrives; flush gives it back as text.
    assert _run(["<"]) == ("", "<")


def test_think_split_leading_whitespace_before_tag():
    assert _run(["  \n<think>x</think>y"]) == ("x", "y")


def test_think_split_text_is_not_held_once_decided():
    sp = ThinkSplitter()
    assert sp.feed("Hello") == [("text", "Hello")]
    assert sp.feed(" world <think>") == [("text", " world <think>")]


def test_strip_leading_think_non_stream():
    assert strip_leading_think("<think>x</think>Answer") == "Answer"
    assert strip_leading_think("Plain answer") == "Plain answer"
    assert strip_leading_think("<think>never closed") == ""
    assert strip_leading_think("<think>") == ""
