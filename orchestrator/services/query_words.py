# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The content words of a question: letters only, three or more, stop words out.

Two users: memory search (which words to mark in a result, ``routes/api_v1/memory.py``
through ``chat_search.passage_excerpt``) and chat attachments (which paragraphs of an
unindexed text best match the question, ``chat_attachments.select_passages``). A change
to ``STOP_WORDS`` changes both; ``tests/test_query_words.py`` pins the list (LUM-1082).

The list is English, like the app. Other languages lose no words; they just keep their
own short function words when those are three letters or longer.
"""

from __future__ import annotations

import re

STOP_WORDS = frozenset(
    "the and for are but not you your with this that have has had was were what when where "
    "which who how why can could would should will about from into than then them they their "
    "there here its our out any all one two does did been being also just more most some such "
    "only over under again very".split()
)

# Letters only: punctuation, digits and "'s" never join a word.
WORD = re.compile(r"[^\W\d_]{3,}", re.UNICODE)


def question_words(q: str, *, limit: int | None = None) -> list[str]:
    """Lowercased content words of ``q``, de-duplicated in first-seen order.

    When ``limit`` is set and there are more words, the ``limit`` longest are kept (ties:
    first seen), still in first-seen order. Never raises on a ``str``.
    """
    seen: dict[str, None] = {}
    for m in WORD.findall(q):
        w = m.lower()
        if w not in STOP_WORDS:
            seen.setdefault(w, None)
    words = list(seen)
    if limit is not None and len(words) > limit:
        # sorted() is stable, so equal lengths keep first-seen order.
        keep = set(sorted(words, key=len, reverse=True)[:limit])
        words = [w for w in words if w in keep]
    return words
