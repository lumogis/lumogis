# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``services.query_words`` — the content words of a question (LUM-1082)."""

from __future__ import annotations

from services.query_words import STOP_WORDS
from services.query_words import question_words


def test_punctuation_never_joins_a_word():
    assert question_words("boiler warranty?") == ["boiler", "warranty"]
    assert question_words("Boiler's warranty,") == ["boiler", "warranty"]


def test_stop_words_and_short_words_are_dropped():
    assert question_words("what is the boiler warranty on my house") == [
        "boiler",
        "warranty",
        "house",
    ]


def test_no_content_word_gives_nothing():
    assert question_words("a") == []
    assert question_words("is it?") == []
    assert question_words("2400") == []


def test_duplicates_keep_first_seen_order():
    assert question_words("Roof roof ROOF garage") == ["roof", "garage"]


def test_limit_keeps_the_longest():
    q = "tell about boiler invoice garden harbour juniper forest cedar eagle ledger"
    assert question_words(q, limit=8) == [
        "boiler",
        "invoice",
        "garden",
        "harbour",
        "juniper",
        "forest",
        "cedar",
        "ledger",
    ]


def test_stop_word_list_is_the_one_chat_attachments_used():
    from services import chat_attachments

    assert "the" in STOP_WORDS and "which" in STOP_WORDS
    assert len(STOP_WORDS) == 60  # pinned: chat attachments share this list
    assert chat_attachments._question_words("What is the roof?") == {"roof"}
