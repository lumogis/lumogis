# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The name rule (LUM-173): query words and marks. The SQL half is in
``tests/integration/test_document_search_live.py``, which holds the two together."""

from __future__ import annotations

import unicodedata

import pytest
from services.document_names import NAME_SQL
from services.document_names import name_spans
from services.document_names import name_words


@pytest.mark.parametrize(
    ("q", "words"),
    [
        ("find my CV", ["cv"]),
        ("files", ["files"]),
        ("Thomas_CV.pdf", ["thomas", "cv"]),
        ("cv pdf", ["cv"]),
        ("pdf", ["pdf"]),
        ("invoice 2", ["invoice", "2"]),
        ("‘CV’ “job” „rent“", ["cv", "job", "rent"]),
        (unicodedata.normalize("NFD", "Müller"), ["müller"]),
        ("cv cv CV", ["cv"]),
        ("plan b", ["plan"]),
        ("b", ["b"]),
        ("R&D.pdf", ["r", "d"]),
        ("c\x00v", ["cv"]),
        ('-_.()"', []),
    ],
)
def test_name_words(q, words):
    assert name_words(q) == words


def test_a_long_question_keeps_the_eight_longest_words_in_order():
    words = [f"word{'x' * i}" for i in range(40)]
    assert name_words(" ".join(words)) == words[-8:]


@pytest.mark.parametrize(
    ("name", "marked"),
    [
        ("CV.pdf", ["CV"]),
        ("Thomas_CV_2026.pdf", ["CV"]),
        ("ThomasCV.pdf", ["CV"]),
        ("cv2026.docx", ["cv"]),
        ("McVeigh.pdf", []),
        ("ThomasCV2026.pdf", ["CV"]),
        ("x’cv’y.pdf", ["cv"]),
        ("x„cv“y.pdf", ["cv"]),
    ],
)
def test_a_short_word_marks_only_at_a_word_edge(name, marked):
    assert [name[s:e] for s, e in name_spans(name, ["cv"])] == marked


def test_marks_are_merged_and_count_code_points():
    name = "📄 banana report.pdf"
    spans = name_spans(name, ["ana", "nan", "report"])
    assert [name[s:e] for s, e in spans] == ["anana", "report"]


def test_an_alias_that_is_not_a_plain_identifier_is_refused():
    with pytest.raises(ValueError):
        NAME_SQL("fi; DROP TABLE file_index")
