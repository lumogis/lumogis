# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Comparing facts by their words (LUM-1222)."""

from __future__ import annotations

import pytest

from services import fact_words as fw

_SALT = "salt"


def test_stems_in_both_languages():
    assert fw.stems("My shoes are size 42.5") == {"shoe", "size", "42.5"}
    assert fw.stems("Ich bin gegen Nüsse allergisch") == {"gegen", "nusse", "aller"}


@pytest.mark.parametrize(
    "a,b",
    [
        ("My shoe size is 42.", "my shoe size is 42"),
        ("I don't eat meat", "I do not eat meat."),
        ("Ich habe keine Katze", "ich habe keine Katze!"),
    ],
)
def test_the_same_fact(a, b):
    assert fw.same_fact(a, b)


@pytest.mark.parametrize(
    "a,b",
    [
        ("My shoe size is 42", "My shoe size is 43"),
        ("I am allergic to nuts", "I am not allergic to nuts"),
        ("Ich mag Fisch", "Ich mag kein Fisch"),
        ("I have a dog", "I have a cat"),
        ("My T-shirt size is M", "My T-shirt size is L"),
        ("I take my pill at 8 am", "I take my pill at 8 pm"),
        ("Anna is older than Ben", "Ben is older than Anna"),
        ("I like coffee", "She likes coffee"),
    ],
)
def test_different_facts(a, b):
    assert not fw.same_fact(a, b)


def test_nearly_the_same_has_other_words_too():
    assert fw.nearly_same("My shoe size is 43 wide", "My shoe size is 42 wide")
    assert not fw.nearly_same("My shoe size is 42", "My shoe size is 42")
    assert not fw.nearly_same("I like tea", "My car is blue")


@pytest.mark.parametrize(
    "gone,other",
    [
        ("Alice is allergic to nuts.", "Alice is allergic to penicillin."),
        ("My daughter is allergic to nuts.", "The user's daughter is allergic to eggs."),
        ("Alice likes coffee", "Alice likes tea"),
        ("My sister lives in Rome", "My sister lives in Berlin"),
    ],
)
def test_a_mark_leaves_other_facts_alone(gone, other):
    assert not fw.matches(fw.make_mark(gone, None, _SALT, "Alice"), other)


def test_a_denial_does_not_lift_the_mark_of_the_claim():
    mark = fw.make_mark("I am allergic to peanuts", None, _SALT)
    assert not fw.lifts(mark, "I am not allergic to peanuts")
    assert fw.lifts(mark, "I am allergic to peanuts")
    denied = fw.make_mark("I am not allergic to peanuts", None, _SALT)
    assert fw.lifts(denied, "I'm not allergic to peanuts")


def test_the_members_name_is_no_word_of_a_mark():
    mark = fw.make_mark("Alice is allergic to nuts.", None, _SALT, "Alice")
    assert fw.matches(mark, "The user is allergic to nuts.")


def test_a_short_fact_is_used_only_with_all_its_words():
    assert fw.used_in("White vinegar works best.", "", [("a", "I work nights.")]) == []
    assert fw.used_in("As you work nights, sleep first.", "", [("a", "I work nights.")]) == ["a"]


def test_a_name_in_many_facts_does_not_show_which_was_used():
    facts = [
        ("a", "Marcus can't stand mushrooms."),
        ("b", "Marcus gave up alcohol in June."),
        ("c", "Marcus works away."),
    ]
    answer = "Marcus gave up alcohol, so not a shiraz."
    assert fw.used_in(answer, "A drink for Marcus?", facts) == ["b"]


def test_a_deleted_fact_takes_its_sentences_out():
    mark = fw.make_mark("My shoe size is 42 wide.", None, _SALT)
    assert fw.matches(mark, "They asked about boots; their shoe size is 42 wide.")
    assert not fw.matches(mark, "They asked about shoes.")
    text = "We planned dinner. Their shoe size is 42 wide. They like tea."
    assert fw.without_matching(text, [mark]) == "We planned dinner. They like tea."
    assert fw.without_matching("Nothing here.  Spaced.", [mark]) == "Nothing here.  Spaced."


def test_a_correction_leaves_the_new_value_in():
    mark = fw.make_mark("My shoe size is 42.", "My shoe size is 43.", _SALT)
    assert fw.matches(mark, "Their shoe size is 42.")
    assert not fw.matches(mark, "Their shoe size is 43.")


def test_a_correction_that_only_adds_words_leaves_no_mark():
    assert fw.make_mark("I like coffee", "I like black coffee", _SALT) is None


def test_a_correction_that_adds_not_marks_only_the_old_claim():
    mark = fw.make_mark("I am allergic to peanuts", "I am not allergic to peanuts", _SALT)
    assert fw.matches(mark, "Ben is allergic to peanuts.")
    assert not fw.matches(mark, "Ben isn't allergic to peanuts.")
    short = fw.make_mark("Ich bin Vegetarier", "Ich bin kein Vegetarier", _SALT)
    assert fw.matches(short, "Ben ist Vegetarier.")
    assert not fw.matches(short, "Ben ist kein Vegetarier.")


def test_a_mark_needs_its_numbers_and_its_not():
    size = fw.make_mark("My shoe size is 42 wide", None, _SALT)
    assert fw.matches(size, "His shoe size is 42 wide.")
    assert not fw.matches(size, "My shoe size is 43 wide")
    no_nuts = fw.make_mark("Leo is not allergic to nuts at all", None, _SALT)
    assert not fw.matches(no_nuts, "Leo is allergic to nuts")


def test_a_one_word_mark_holds_the_whole_word():
    mark = fw.make_mark("I'm vegetarian.", None, _SALT)
    assert fw.matches(mark, "They are vegetarian.")
    assert not fw.matches(mark, "A vegetable soup was discussed.")


def test_a_mark_holds_no_text():
    mark = fw.make_mark("My shoe size is 42 wide.", None, _SALT)
    assert not {"shoe", "size", "42", "wide"} & set(mark["words"])
    assert all(len(h) == 16 for h in mark["words"])


def test_used_facts_need_words_the_question_did_not_have():
    facts = [("a", "My shoe size is 42 wide."), ("b", "I am allergic to nuts.")]
    question = "Which shoe size should I order?"
    assert fw.used_in("Order a 42 wide shoe size.", question, facts) == ["a"]
    assert fw.used_in("Which shoe size do you mean?", question, facts) == []


@pytest.mark.parametrize(
    "text",
    [
        "My PIN is 1234",
        "My password is hunter2",
        "The door code is 4711",
        "DE44 5001 0517 5407 3249 31",
        "4111 1111 1111 1111",
    ],
)
def test_secrets_are_seen(text):
    assert fw.looks_secret(text)


@pytest.mark.parametrize("text", ["My zip code is 80331", "I wear size 42", "My PINK bike"])
def test_ordinary_facts_are_not_secrets(text):
    assert not fw.looks_secret(text)
