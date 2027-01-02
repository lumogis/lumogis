# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Passages, quote and number checks and the report's Markdown (LUM-48)."""

from __future__ import annotations

import pytest

from services import research_text as t


def test_a_short_page_is_given_whole():
    assert t.passages("Short.", "anything", 100) == "Short."


def test_passages_keep_the_start_and_the_matching_piece_under_the_limit():
    filler = "Nothing to see in this sentence at all. " * 40
    text = "The page begins here. " + filler + "Heat pumps reach a factor of four. " + filler
    out = t.passages(text, "What factor do heat pumps reach?", 1600)
    assert out.startswith("The page begins here.")
    assert "Heat pumps reach a factor of four." in out
    assert len(out) <= 1600


def test_a_page_without_any_sentence_end_stays_under_the_limit():
    assert len(t.passages("word " * 5000, "word", 900)) <= 900


PAGE = 'The pump, the maker says, reaches "a COP of 4,2" at seven degrees.\nIt costs 1.500 euros.'


@pytest.mark.parametrize(
    "quote",
    [
        "the pump the maker says reaches a COP of 4,2",
        "Reaches “a COP of 4,2” at seven degrees.",
        "at seven degrees. It costs",
    ],
)
def test_a_quote_with_other_punctuation_or_line_breaks_is_found(quote):
    assert t.checked_quote(quote, PAGE, PAGE) == quote


@pytest.mark.parametrize(
    "quote",
    [
        "the pump the maker says reaches a COP of 4,3",
        "the pump a maker says reaches",
        "a COP of 42",
        "It costs 1500",  # as written on the page: with its separator
        "seven degrees It",  # three words
        "pump the maker sa",  # a broken word is no word
    ],
)
def test_a_quote_that_is_not_in_the_page_is_refused(quote):
    assert t.checked_quote(quote, PAGE, PAGE) == ""


def test_a_quote_broken_by_the_length_limit_loses_its_last_word():
    words = " ".join(f"word{n}" for n in range(40))
    cut = words[:217]
    assert t.checked_quote(cut, words, words) == cut.rsplit(None, 1)[0]


@pytest.mark.parametrize("quote", ["", " " * 220, "\n" * 215])
def test_a_quote_without_words_is_refused(quote):
    assert t.checked_quote(quote, PAGE, PAGE) == ""


def test_the_number_rule():
    assert t.numbers("1,500") == t.numbers("1.500") == t.numbers("1500") == {"1500"}
    assert t.numbers("1,5") == t.numbers("1.5") == {"1.5"}
    assert t.numbers("15") - t.numbers("1,5") == {"15"}
    assert t.numbers("1,5") - t.numbers("15") == {"1.5"}
    assert t.numbers("In 2024, 1.250,5 kWh.") == {"2024", "1250.5"}


PAGES = [
    t.Page("https://a.example/one", "Page one", "A"),
    t.Page("https://b.example/two", "Page two", "B"),
    t.Page("https://c.example/unused", "Unused", "C"),
]
SECTIONS = [
    t.Section("How much?", (t.Cited("It is 4.", (1,)), t.Cited("Or 5.", (0, 1)))),
    t.Section("Where?", (t.Cited("Here.", (0,)),), listed=True),
]


def test_the_report_in_english():
    out = t.report("en", [t.Cited("Short answer.", (1,))], SECTIONS, ["When?"], PAGES)
    assert out == (
        "Short answer. [1](https://b.example/two)\n\n"
        "### How much?\n"
        "It is 4. [1](https://b.example/two) "
        "Or 5. [2](https://a.example/one)[1](https://b.example/two)\n\n"
        "### Where?\n"
        "- Here. [2](https://a.example/one)\n\n"
        "### What I didn't find\n"
        "- When?\n\n"
        "### Sources\n"
        "1. [Page two](https://b.example/two), B\n"
        "2. [Page one](https://a.example/one), A\n\n"
        "Written by the model on your computer from these pages. It can be wrong, so open the "
        "pages for anything important."
    )


def test_the_report_in_german_and_other_languages_get_english_labels():
    out = t.report("de", [], SECTIONS, ["Wann?"], PAGES)
    assert out.startswith("### How much?\n")
    assert "### Was ich nicht gefunden habe\n- Wann?" in out
    assert "### Quellen\n1. [Page two]" in out
    assert out.endswith("also öffne bei Wichtigem die Seiten.")
    assert "### Sources" in t.report("fr", [], SECTIONS, [], PAGES)


def test_strangers_words_are_inert():
    page = t.Page("https://a.example/x", "![x](http://evil) &lt;b> [y]", "www.evil.example")
    out = t.report(
        "en", [t.Cited("See\nhttps://evil.example <img>", (0,))], [], ["**a** @b"], [page]
    )
    assert "](http://evil" not in out.replace("\\]", "")
    assert "\\&lt;b" in out
    assert "<img>" not in out and "\\<img\\>" in out
    assert "https://evil" not in out and "www.evil" not in out


def test_an_address_is_written_so_that_it_stays_one_link():
    assert t.link_address("https://e.org/a_(b) c<d>[e]\n") == (
        "https://e.org/a_%28b%29%20c%3Cd%3E%5Be%5D%0A"
    )
    assert t.link_address("https://e.org/ü?q=1&x=%20") == "https://e.org/%C3%BC?q=1&x=%20"


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "ftp://e.org/x",
        "https://user:pw@e.org/x",
        "https://user@e.org/x",
        "https://e.org/" + "a" * 2100,
        "http://[abc/x",
        "https:///x",
    ],
)
def test_an_address_that_may_not_be_linked(url):
    assert t.link_address(url) is None


def test_a_report_over_the_limit_loses_whole_sections_from_the_end():
    sentence = t.Cited("x" * 3000 + ".", (0,))
    sections = [t.Section(f"Part {n}", (sentence, sentence)) for n in range(4)]
    out = t.report("en", [], sections, [], PAGES)
    assert len(out) <= t.MAX_REPORT_CHARS
    assert "### Part 2" in out and "### Part 3" not in out
    assert out.count("x" * 3000) == 6


def test_a_quote_stands_in_one_piece_and_in_the_page():
    page = "The pump is never loud. A dropped part. It is cheap to run in winter."
    given = "The pump is never loud.\n[...]\nIt is cheap to run in winter."
    assert t.checked_quote("never loud it is cheap", given, "never loud it is cheap") == ""
    assert t.checked_quote("never loud It is cheap", "never loud. It is cheap", page) == ""
    assert t.checked_quote("It is cheap to run", given, page) == "It is cheap to run"


def test_a_sentence_gets_the_source_it_forgot_to_name():
    said = {
        1: "Tempt the cat to the post with toys or herbs.",
        2: "Reward the cat with a treat after every use of the scratching post.",
        3: "Declawing removes the last bone of each toe.",
    }
    sentence = "Tempt the cat with herbs and reward every use of the scratching post."
    assert t.with_forgotten(sentence, [1], said) == [1, 2]
    assert t.with_forgotten("Tempt the cat with toys.", [1], said) == [1]
    assert t.with_forgotten(sentence, [], said) == []


def test_words_that_many_facts_hold_add_no_source():
    said = {
        1: "Eine Wärmepumpe kann im Winter heizen.",
        2: "Fördermittel können höchstens 21000 Euro betragen.",
        3: "Kosten können höchstens teilweise steigen.",
        4: "Preise können höchstens geschätzt werden.",
    }
    sentence = "Eine Wärmepumpe kann höchstens so viel kosten, wie Käufer zahlen können."
    assert t.with_forgotten(sentence, [1], said) == [1]
