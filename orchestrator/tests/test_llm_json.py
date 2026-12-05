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
