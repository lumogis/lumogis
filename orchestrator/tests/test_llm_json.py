# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""strip_code_fence: one place that cleans model JSON before parsing."""

import json

import pytest
from services.llm_json import parse_json_list
from services.llm_json import salvage_json_array_items
from services.llm_json import strip_code_fence


@pytest.mark.parametrize(
    "text, expected",
    [
        ('{"a": 1}', '{"a": 1}'),
        ('  {"a": 1}\n', '{"a": 1}'),
        ('```json\n{"a": 1}\n```', '{"a": 1}'),
        ("```\n[1, 2]\n```", "[1, 2]"),
        ('\n\n```json\n{"a": 1}\n```\n', '{"a": 1}'),
        ("", ""),
        (None, ""),
        # No leading fence: inner backticks are left alone.
        ('{"code": "```x```"}', '{"code": "```x```"}'),
    ],
)
def test_strip_code_fence(text, expected):
    assert strip_code_fence(text) == expected


def test_fenced_json_parses():
    assert json.loads(strip_code_fence('```json\n{"summary": "ok"}\n```')) == {"summary": "ok"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('[{"a": 1}]', [{"a": 1}]),
        ('```json\n[{"a": 1}]\n```', [{"a": 1}]),
        ('Here you go: [{"a": 1}] Done.', [{"a": 1}]),
        ('[{"a": 1,}, {"b": [2,],},]', [{"a": 1}, {"b": [2]}]),
        ("[]", []),
    ],
)
def test_parse_json_list_forgives_small_slips(text, expected):
    assert parse_json_list(text) == expected


@pytest.mark.parametrize("text", ["", "sorry", '{"a": 1}', '[{"a": "b\']', None])
def test_parse_json_list_returns_none_when_there_is_no_array(text):
    assert parse_json_list(text) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # One broken object between good ones: the good ones survive.
        ('[{"a": 1}, {"b": "x\']}, {"c": 3}]', [{"a": 1}, {"c": 3}]),
        ('[{"a": 1}, {"b", "c": 2}, {"d": 4}]', [{"a": 1}, {"d": 4}]),
        # Trailing commas and a stray closing bracket.
        ('[{"a": 1, }, {"b": [2]]}\n]', [{"a": 1}]),
        # Python words and a comment do not take the neighbours with them.
        ('[{"a": None}, // note\n {"b": 2}]', [{"b": 2}]),
        # Nested objects come back whole, not as their inner parts.
        ('[{"a": {"b": 1}}]', [{"a": {"b": 1}}]),
        ("", []),
        (None, []),
        ("sorry", []),
        ("[1, 2]", []),
        # No array, nothing salvaged: a bare object was never an entity list.
        ('{"a": 1}', []),
    ],
)
def test_salvage_json_array_items_keeps_each_well_formed_object(text, expected):
    assert salvage_json_array_items(text) == expected


# -- LUM-975: json_values (S23, S29, S30) ------------------------------------------------

from services.llm_json import json_values  # noqa: E402


def test_json_values_returns_top_level_values_in_text_order():
    text = 'Sure! {"a": 1} then [2, 3] and finally {"b": {"c": 4}} done'
    assert json_values(text) == [{"a": 1}, [2, 3], {"b": {"c": 4}}]


def test_json_values_forgives_trailing_commas_and_resumes_after_the_value():
    assert json_values('{"a": [1, 2,], "b": 3,} {"c": 1}') == [{"a": [1, 2], "b": 3}, {"c": 1}]


def test_json_values_never_yields_a_nested_value_on_its_own():
    assert json_values('{"entities":[{"name":"Ada","aliases":["A"]}]}') == [
        {"entities": [{"name": "Ada", "aliases": ["A"]}]}
    ]


def test_json_values_does_not_raise_on_a_very_deep_nest():
    assert json_values("[" * 10_000) == []
    assert json_values("{" * 10_000) == []


def test_json_values_stops_after_max_starts_on_unmatched_openers():
    import time

    t0 = time.monotonic()
    assert json_values("{" * 10_000 + ' {"ok": 1}') == []  # the value is past the 256th opener
    assert time.monotonic() - t0 < 2


def test_json_values_reads_only_the_tail_of_a_huge_reply():
    text = '{"early": 1} ' + "x" * 70_000 + ' {"late": 2}'
    assert json_values(text) == [{"late": 2}]


def test_json_values_handles_quotes_and_an_odd_quote_in_prose():
    assert json_values('He said "hi {"a": "x\\"y"} ok') == [{"a": 'x"y'}]
    assert json_values('Note: it\'s a 5" board. {"a": 1}') == [{"a": 1}]
