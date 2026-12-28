# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The name rule of the duplicate search, on plain lists of names. Nothing is patched."""

import random
from itertools import combinations

import pytest
from services.deduplication import _lookup_keys
from services.deduplication import find_duplicates
from services.deduplication import same_name_reason
from tests.duplicate_names import DIFFERENT
from tests.duplicate_names import SAME


@pytest.mark.parametrize("a, b, kind_a, kind_b", SAME)
def test_same_names_are_asked(a, b, kind_a, kind_b):
    assert same_name_reason(a, b, kind_a, kind_b)
    assert same_name_reason(b, a, kind_b, kind_a)


@pytest.mark.parametrize("a, b, kind_a, kind_b", DIFFERENT)
def test_different_names_are_not(a, b, kind_a, kind_b):
    assert same_name_reason(a, b, kind_a, kind_b) is None
    assert same_name_reason(b, a, kind_b, kind_a) is None


@pytest.mark.parametrize(
    "a, b, kind, reason",
    [
        ("Hale Plumbing", "Hale Plumbing Ltd", "ORG", "same_name"),
        ("Sara Lind", "Sarah Lind", "PERSON", "sounds_alike"),
        ("Northside Insurance", "Northside Insurnace", "ORG", "typo"),
        ("Meier", "Meier", "GADGET", "same_name"),
        ("x" * 200, "x" * 200, "CONCEPT", "same_name"),
    ],
)
def test_the_reason_says_why(a, b, kind, reason):
    assert same_name_reason(a, b, kind, kind) == reason


@pytest.mark.parametrize("name", ["", None, "...", "Dr.", "12"])
def test_odd_names_do_not_break_the_search(name):
    entities = [_entry("1", name), _entry("2", "Tom Hale", aliases=None)]
    assert find_duplicates(entities) == []
    assert find_duplicates([]) == []
    assert find_duplicates(entities[:1]) == []


def _entry(eid, name, kind="PERSON", aliases=()):
    return {
        "entity_id": eid,
        "name": name,
        "entity_type": kind,
        "aliases": None if aliases is None else list(aliases),
    }


def test_other_name_is_asked():
    entities = [_entry("2", "Ruth Berger"), _entry("1", "Oma Ruth", aliases=["ruth berger"])]
    assert find_duplicates(entities) == [("1", "2", "other_name")]


def test_other_name_of_another_kind_is_not_asked():
    entities = [_entry("1", "Oma Ruth", aliases=["Sunny"]), _entry("2", "Sunny", "ORG")]
    assert find_duplicates(entities) == []


def test_same_name_other_kind_is_asked():
    entities = [_entry("2", "Meier Pharmacy"), _entry("1", "Meier Pharmacy", "ORG")]
    assert find_duplicates(entities) == [("1", "2", "same_name")]


@pytest.mark.parametrize("a, b, kind_a, kind_b", SAME)
def test_keys_find_what_the_rule_accepts(a, b, kind_a, kind_b):
    assert _lookup_keys(a, kind_a) & _lookup_keys(b, kind_b)


def test_keys_give_what_comparing_every_pair_gives():
    rng = random.Random(1181)
    words = [
        "Anna", "Anne", "Sara", "Sarah", "Meier", "Meyer", "Hale", "Hall", "Plumbing",
        "Plumbin", "Insurance", "Insurnace", "Dr.", "Ltd", "A.", "2025", "Müller",
        "Muller", "Christian", "Christina", "Kitchen", "Kitchens",
    ]  # fmt: skip
    entities = [
        _entry(
            f"{i:04d}",
            " ".join(rng.sample(words, rng.choice((1, 2, 2, 3)))),
            rng.choice(("PERSON", "ORG", "CONCEPT")),
        )
        for i in range(400)
    ]

    every_pair = [
        (a["entity_id"], b["entity_id"], reason)
        for a, b in combinations(entities, 2)
        if (reason := same_name_reason(a["name"], b["name"], a["entity_type"], b["entity_type"]))
    ]

    assert {reason for *_, reason in every_pair} == {"same_name", "sounds_alike", "typo"}
    assert find_duplicates(entities) == sorted(every_pair)


def test_a_very_long_name_gives_only_a_few_lookup_keys():
    name = "abcdefghij" * 1100
    assert len(_lookup_keys(name, "PERSON")) <= 4
    assert len(_lookup_keys("Sara " + name, "PERSON")) <= 4
