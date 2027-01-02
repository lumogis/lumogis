# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What code lets through of the facts a model noticed (LUM-1222). No model, no database."""

from __future__ import annotations

import pytest

from services import fact_words
from services import facts_notice as fn

_MESSAGES = [
    "Which boots fit me, I'm a size 42 wide?",
    "Anna is my daughter, she is allergic to nuts",
]


def _item(sentence, quote="I'm a size 42 wide", kind="lasting"):
    return {"sentence": sentence, "quote": quote, "kind": kind}


def _accept(*items, known=(), marks=(), messages=_MESSAGES):
    return fn.accept(list(items), messages, "Tom", list(known), list(marks))


def test_a_lasting_fact_with_its_words_passes():
    assert _accept(_item("Tom wears size 42 wide.")) == ["Tom wears size 42 wide."]


@pytest.mark.parametrize(
    "item",
    [
        _item("Tom wears size 42 wide.", kind="only_now"),
        _item("Tom wears size 42 wide.", kind="considering"),
        _item("Tom wears size 42 wide.", quote="I wear a 42"),
        _item("Tom wears size 42 wide.", quote=""),
        _item("Tom wears size 43."),
        _item("x" * 301),
        _item(""),
        _item("Tom's password is 42 wide."),
        # a relative no message mentions
        _item("Tom's mother wears size 42."),
        # nothing but who is whose family
        _item("Anna is Tom's daughter.", quote="Anna is my daughter"),
        _item("Tom has a daughter named Anna.", quote="Anna is my daughter"),
    ],
)
def test_dropped(item):
    assert _accept(item) == []


def test_a_fact_about_a_relative_passes():
    item = _item("Tom's daughter Anna is allergic to nuts.", quote="she is allergic to nuts")
    assert _accept(item) == ["Tom's daughter Anna is allergic to nuts."]


def test_known_refused_and_repeated_ones_are_dropped():
    sentence = "Tom wears size 42 wide."
    assert _accept(_item(sentence), known=["I wear size 42 wide"]) == []
    mark = fact_words.make_mark(sentence, None, "salt")
    assert _accept(_item(sentence), marks=[mark]) == []
    assert _accept(_item(sentence), _item(sentence)) == [sentence]


def test_at_most_five():
    messages = ["I like apples, pears, plums, figs, dates, limes and kiwis"]
    fruit = ["apples", "pears", "plums", "figs", "dates", "limes", "kiwis"]
    items = [_item(f"Tom likes {f}.", quote="I like apples") for f in fruit]
    assert len(fn.accept(items, messages, "Tom", [], [])) == fn.MAX_PER_CHAT


def test_the_prompt_numbers_the_messages_and_names_the_member():
    system, content = fn.build_prompt("Tom", _MESSAGES)
    assert "Tom" in system and "{name}" not in system
    assert content == f"[1] {_MESSAGES[0]}\n[2] {_MESSAGES[1]}"


def test_the_prompt_keeps_the_newest_that_fit():
    long = "word " * 3000
    assert fn.fit_messages(["old " + long, long, "newest"])[-1] == "newest"
    assert fn.fit_messages(["old " + long, long, "newest"])[0] != "old " + long
    assert len(fn.fit_messages([long * 5])[0]) < len(long * 5)
