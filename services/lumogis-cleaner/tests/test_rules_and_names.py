# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The patterns, the household's names, and the windows and merging around them. No models."""

from __future__ import annotations

import random
import time
from types import SimpleNamespace

import pytest
import regex
import rules
from detect import TYPES
from detect import WINDOW
from detect import Deadline
from detect import Detector
from detect import guess_language
from detect import is_opener
from detect import item_type
from detect import merge
from detect import model_spans
from detect import windows
from household import household_spans
from household import term_spans
from rules import repeats
from rules import rule_spans


def found(text: str, spans) -> set[tuple[str, str]]:
    return {(text[a:b], kind) for a, b, kind in spans}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Send it to jo.b@example.com please", ("jo.b@example.com", "EMAIL")),
        ("Pay $1,250.50 by Friday", ("$1,250.50", "MONEY")),
        ("BSB 062-000 Account 1234 5678", ("1234 5678", "NUMBER")),
        ("IBAN DE89 3704 0044 0532 0130 00", ("DE89 3704 0044 0532 0130 00", "IBAN")),
        ("Date of birth: 04/11/2016", ("04/11/2016", "DOB")),
        ("We live at 14 Wattle Street, Paddington QLD 4064", None),
        ("Mrs Halloran called", ("Halloran", "PERSON")),
    ],
)
def test_patterns_find_the_whole_value(text, expected):
    spans = rule_spans(text)
    if expected is None:
        assert any(kind == "ADDR" and "14 Wattle Street" in text[a:b] for a, b, kind in spans)
    else:
        assert expected in found(text, spans)


@pytest.mark.parametrize("text", ["In 2024 we had 3 cats.", "The bus leaves at the corner."])
def test_plain_years_and_small_numbers_stay(text):
    assert rule_spans(text) == []


def test_a_pattern_out_of_time_raises(monkeypatch):
    slow = regex.compile(r"(?:a+)+(?:a+)+(?:a+)+!")
    monkeypatch.setattr(rules, "ORG", slow)
    monkeypatch.setitem(rules.LIMIT, "timeout", 0.05)
    with pytest.raises(TimeoutError):
        rule_spans("a" * 5000)


@pytest.mark.parametrize(
    "text",
    ["a" * 20_000, "1" * 20_000, "A " * 10_000, "1 " * 10_000, "Aa'-" * 5_000, "\n" * 20_000],
)
def test_monotonous_text_ends_in_time(text):
    began = time.monotonic()
    try:
        rule_spans(text)
        household_spans(text, ["Anna Example"])
    except TimeoutError:
        pass
    assert time.monotonic() - began < 20


@pytest.mark.parametrize(
    ("names", "text", "hit"),
    [
        (["Matilda Rourke"], "matilda is home", "matilda"),
        (["Matilda Rourke"], "Mat is home", "Mat"),
        (["Matilda Rourke"], "Matlida and Matilde", "Matilde"),
        (["Matilda Rourke"], "Ask M. Rourke today", "M. Rourke"),
        (["Matilda Rourke"], "Matilda Grace Rourke signed", "Matilda Grace Rourke"),
        (["Jürgen Groß"], "Jurgen Gross kommt", "Gross"),
        (["Jürgen Groß"], "Herr Groß kommt", "Groß"),
        (["Jürgen Groß"], "Juergen kommt", "Juergen"),
        (["Łukasz Wiśniewski"], "Łukasz Wiśniewski", "Wiśniewski"),
        (["Patrick O'Brien"], "patrick o'brien", "brien"),
        (["Nugget"], "Where is Nugget?", "Nugget"),
        (["An Tran"], "An is here", "An"),
        (["田中 太郎"], "明日田中さんに会う", "田中"),
    ],
)
def test_household_names_in_any_spelling(names, text, hit):
    assert hit in {text[a:b] for a, b, _ in household_spans(text, names)}


def test_two_letter_name_needs_its_capital():
    assert household_spans("an apple", ["An Tran"]) == []


def test_surname_of_one_member_does_not_join_the_first_name_of_another():
    text = "Rourke is a surname. Then many other words follow here, and only then comes Jonas."
    spans = household_spans(text, ["Matilda Rourke", "Jonas Weber"])
    assert {text[a:b] for a, b, _ in spans} == {"Rourke", "Jonas"}


def test_terms_are_whole_words_in_any_case():
    text = "At st. mary's college, not at Colleges Crossing. Kindy Sunshine's roof."
    hits = {text[a:b] for a, b, _ in term_spans(text, ["St Mary's College", "Kindy Sunshine"])}
    assert hits == {"st. mary's college", "Kindy Sunshine"}
    assert term_spans("Sunshine", ["Kindy Sunshine"]) == []


def test_a_found_name_is_hidden_again_in_small_letters():
    text = "Priya said yes. later priya said no."
    assert found(text, repeats(text, [(0, 5, "PERSON")])) == {
        ("Priya", "REPEAT"),
        ("priya", "REPEAT"),
    }


def test_many_names_on_a_long_text_are_quick():
    rng = random.Random(1)
    word = lambda: "".join(rng.choices("abcdefghijklmnopqrstuvwxyz", k=7)).capitalize()  # noqa: E731
    names = [f"{word()} {word()}" for _ in range(5000)]
    text = " ".join(word() for _ in range(2500))[:20_000]
    began = time.monotonic()
    household_spans(text, names)
    term_spans(text, names)
    assert time.monotonic() - began < 2


# --- merging ---------------------------------------------------------------------------------


def test_merging_keeps_every_found_character_and_never_overlaps():
    rng = random.Random(7)
    labels = [label for group in TYPES.values() for label in group]
    for _ in range(300):
        text = "".join(rng.choices("ab 1\n😀", k=60))
        spans = []
        for _ in range(rng.randrange(12)):
            a = rng.randrange(59)
            spans.append((a, rng.randrange(a + 1, 61), rng.choice(labels)))
        before = {i for a, b, _ in spans for i in range(a, b) if not text[i].isspace()}
        items = merge(text, spans)
        after = {i for x in items for i in range(x.start, x.end)}
        assert before <= after
        assert all(p.end <= q.start for p, q in zip(items, items[1:]))
        assert all(x.start < x.end and text[x.start : x.end].strip() for x in items)


def test_unsure_only_when_nothing_else_found_it():
    assert [i.unsure for i in merge("Hoa Tran", [(0, 8, "PERSON"), (0, 3, "DOUBT")])] == [False]
    (item,) = merge("Hoa Tran", [(0, 3, "DOUBT"), (0, 8, "PERSON")])
    assert (item.type, item.unsure) == ("PERSON", False)
    assert [i.unsure for i in merge("Hoa Tran", [(0, 8, "PERSON"), (4, 8, "DOUBT")])] == [False]
    assert [i.unsure for i in merge("Hoa", [(0, 3, "DOUBT")])] == [True]


@pytest.mark.parametrize(
    ("label", "kind"),
    [
        ("AU_TFN", "ID_NUMBER"),
        ("DE_PASSPORT", "ID_NUMBER"),
        ("US_BANK_NUMBER", "BANK_ACCOUNT"),
        ("CITY", "PLACE"),
        ("SOMETHING_NEW", "OTHER"),
        ("new", "OTHER"),
    ],
)
def test_every_label_gets_a_type(label, kind):
    assert item_type(label) == kind


def test_the_number_decides_the_type_of_a_mixed_item():
    assert merge("Anna 12345", [(0, 10, "PERSON"), (5, 10, "AU_TFN")])[0].type == "ID_NUMBER"


# --- windows ---------------------------------------------------------------------------------


@pytest.mark.parametrize("unit", ["word ", "Satz eins. ", "x", "line\n", "😀 "])
@pytest.mark.parametrize("length", [1, WINDOW, WINDOW + 1, 20_000])
def test_windows_cover_the_text(unit, length):
    text = (unit * length)[:length]
    parts = windows(text)
    assert parts[0][:2] == (0, 0) and parts[-1][2] == length
    assert all(p[2] == q[1] and q[0] <= q[1] < q[2] for p, q in zip(parts, parts[1:]))
    assert all(own <= start + 200 and end - own <= WINDOW for start, own, end in parts)


def _finder(name: str):
    def find(text: str, language: str):
        return [(m.start(), m.end(), "PERSON") for m in regex.finditer(name, text)]

    return find


def test_a_name_across_a_cut_is_one_item():
    name = "Ottilie Zimmerknecht"
    # The space inside the name is the last one before the window's end: the cut falls there.
    text = "x" * (WINDOW - 12) + " " + name + " " + "y" * 900
    cut = windows(text)[0][2]
    assert text.index(name) < cut < text.index(name) + len(name)
    detector = Detector(lambda t, lang: ([], []), _finder(name))
    items, _ = detector.detect(text, language="en", names=[], terms=[], deadline=Deadline(5))
    assert [text[i.start : i.end] for i in items] == [name]


def test_positions_count_characters_not_bytes():
    text = "😀😀 e\u0301t\r\n👩‍👩‍👧 Ottilie 🎉"
    detector = Detector(lambda t, lang: ([], []), _finder("Ottilie"))
    items, _ = detector.detect(text, language="en", names=[], terms=[], deadline=Deadline(5))
    assert [text[i.start : i.end] for i in items] == ["Ottilie"]


def test_a_place_outside_the_text_is_an_error():
    detector = Detector(lambda t, lang: ([], []), lambda t, lang: [(0, 99, "PERSON")])
    with pytest.raises(ValueError):
        detector.detect("short", language="en", names=[], terms=[], deadline=Deadline(5))


class _Token(SimpleNamespace):
    def nbor(self, step):
        return self.doc[self.i + step]


def _tokens(text: str, nouns=()):
    doc: list[_Token] = []
    for m in regex.finditer(r"\w+|[^\w\s]", text):
        pos = "NOUN" if m[0] in nouns else "PROPN" if m[0].istitle() else "X"
        doc.append(_Token(idx=m.start(), text=m[0], i=len(doc), pos_=pos, is_space=False, doc=doc))
    return doc


def test_leftover_words_are_marked_unsure():
    text = "we met Zorblax near gate b12"
    detector = Detector(lambda t, lang: ([], _tokens(t)), lambda t, lang: [])
    items, _ = detector.detect(text, language="en", names=[], terms=[], deadline=Deadline(5))
    assert [(text[i.start : i.end], i.type, i.unsure) for i in items] == [
        ("Zorblax", "OTHER", True),
        ("b12", "OTHER", True),
    ]


def test_german_nouns_are_not_leftovers():
    text = "ich mag den Garten"
    detector = Detector(lambda t, lang: ([], _tokens(t, {"Garten"})), lambda t, lang: [])
    assert detector.detect(text, language="de", names=[], terms=[], deadline=Deadline(5))[0] == []


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("Can you tell me when the bin day is?", "en"),
        ("Wann ist die Müllabfuhr bei uns?", "de"),
        ("12345", "en"),
    ],
)
def test_language_guess(text, language):
    assert guess_language(text) == language


def test_deadline_is_checked_between_the_parts():
    now = [0.0]

    def tagger(text, language):
        now[0] += 30
        return [], []

    detector = Detector(tagger, lambda t, lang: [])
    with pytest.raises(TimeoutError):
        detector.detect(
            "word " * 1000,
            language="en",
            names=[],
            terms=[],
            deadline=Deadline(45, clock=lambda: now[0]),
        )


# LUM-1128: a hidden value goes back into the answer, so it must not hold part of the next sentence.
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Schreib Frau Wibke Harmsen. Die Heizung ist kalt.", "Wibke Harmsen"),
        ("Ask Mr J. Tolland. The bus is late.", "J. Tolland"),
        ("Die Lindenallee 27, 24103 Kiel ist seit Montag kalt", "Lindenallee 27, 24103 Kiel"),
        ("Das Haus Fliederweg 3, 61348 Bad Homburg. Die Post", "Fliederweg 3, 61348 Bad Homburg"),
        ("Write to jo@example.com.\nKind regards", "jo@example.com"),
        ("Write to jo@example. com today", "jo@example. com"),
        ("Write to jo@example. co.uk today", "jo@example. co.uk"),
        ("Write to jo@posteo. me", "jo@posteo. me"),
        ("Write to jo@example.com. At noon we leave", "jo@example.com"),
        ("Ask Prof Chr. Weber. The bus is late.", "Chr. Weber"),
        (
            "Haus Nordweg 3, 23730 Neustadt in Holstein. Die Post",
            "Nordweg 3, 23730 Neustadt in Holstein",
        ),
        ("Write to jo @ example . org today", "jo @ example . org"),
        ("Write to tobias.winter@mail. example.com today", "tobias.winter@mail. example.com"),
        ("Write to jo@mailserver today", "jo@mailserver"),
        ("Write to jo@ example. Then call", "jo@ example"),
        ("Write to jo @example today", "jo @example"),
    ],
)
def test_a_find_ends_with_its_sentence(text, expected):
    items = merge(text, rule_spans(text))
    assert expected in [text[i.start : i.end] for i in items]


def test_an_end_mark_stays_readable():
    assert merge("Ring Jo.", [(5, 8, "PERSON")])[0].end == 7


def test_the_word_email_is_no_address_and_words_are_no_account():
    text = "Write an email to Harlow Plumbing, account 12 34"
    spans = [(9, 14, "EMAIL"), (18, 33, "BANK_ACCOUNT"), (43, 48, "BANK_ACCOUNT")]
    kept = model_spans(text, spans)
    assert kept == [(18, 33, "WORDS"), (43, 48, "BANK_ACCOUNT")]
    assert [(i.type, i.unsure) for i in merge(text, kept)] == [
        ("OTHER", False),
        ("BANK_ACCOUNT", False),
    ]


@pytest.mark.parametrize(
    ("text", "word", "plain"),
    [
        ("Ferien im April. Mach eine Liste", "Mach", True),
        ("Dear parents of class 3", "Dear", True),
        ("Frag bitte Mach eine Sache", "Mach", False),  # in the middle of a sentence
        ("Mach Ottens kommt", "Mach", False),  # a surname after it
        ("Lotte wird sieben", "Lotte", False),
        ("Best kommt morgen", "Best", False),  # also a surname
    ],
)
def test_the_first_word_of_a_request_is_no_name(text, word, plain):
    at = text.index(word)
    assert is_opener(text, at, at + len(word)) is plain


def test_a_household_name_spelled_like_a_request_is_hidden():
    detector = Detector(lambda t, lang: ([], []), lambda t, lang: [(0, 4, "PERSON")])
    ask = {"language": "de", "terms": [], "deadline": Deadline(5)}
    assert detector.detect("Mach eine Liste", names=[], **ask)[0] == []
    assert detector.detect("Mach eine Liste", names=["Mach"], **ask)[0] != []


def test_an_at_sign_alone_is_no_address():
    assert merge("Lunch @ Rosa", rule_spans("Lunch @ Rosa")) == []


def test_a_long_run_before_an_at_sign_is_read_in_time():
    assert merge("a" * 9000 + "@ b", rule_spans("a" * 9000 + "@ b"))[0].start == 0


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("Can you tell Anna I will be late? Anna is waiting.", ["Anna"]),
        ("Anna I'm late, sorry. Anna I\u2019ll call.", ["Anna"]),
        ("If I Anna ask, I Anna get it.", ["Anna"]),
    ],
)
def test_the_word_i_is_no_initial(text, names):
    assert {text[a:b] for a, b, _ in household_spans(text, names)} == {"Anna"}


@pytest.mark.parametrize(
    ("text", "whole"),
    [("Ask J. Smith today", "J. Smith"), ("Ask Anna I. Smith today", "Anna I. Smith")],
)
def test_initials_stay_part_of_the_name(text, whole):
    spans = merge(text, household_spans(text, ["Anna Smith"]))
    assert [text[i.start : i.end] for i in spans] == [whole]


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Hi Anna I'm late", "Anna"),
        ("Hi Anna I\u2019ve left", "Anna"),
        ("Hi I'm late", None),
        ("Tell Mrs Berg I will be late", "Berg"),
        ("Mr John I. Berg called", "John I. Berg"),
    ],
)
def test_a_greeting_or_title_does_not_take_the_word_i(text, name):
    people = {text[a:b] for a, b, kind in rule_spans(text) if kind == "PERSON"}
    assert people == ({name} if name else set())


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ("Mail jo@x.com. E.g. tomorrow", "jo@x.com"),
        ("Mail jo@x.com. Z.B. morgen", "jo@x.com"),
        ("Mail jo@mail. example.com today", "jo@mail. example.com"),
    ],
)
def test_the_next_sentence_is_not_part_of_an_address(text, hidden):
    emails = {text[a:b] for a, b, kind in rule_spans(text) if kind == "EMAIL"}
    assert max(emails, key=len) == hidden


def test_a_line_that_starts_with_an_at_sign_takes_nothing_from_above():
    text = "Dinner\n@home tonight"
    assert [(text[a:b], kind) for a, b, kind in rule_spans(text)] == [("@home", "USERNAME")]


@pytest.mark.parametrize("greeting", ["Hi I-Ling, are you in?", "Ask Mrs I-Ling today"])
def test_a_name_that_starts_with_i_and_a_hyphen_is_found(greeting):
    people = [greeting[a:b] for a, b, kind in rule_spans(greeting) if kind == "PERSON"]
    assert people == ["I-Ling"]


@pytest.mark.parametrize("word", "am and or than as do did can will should may but Than".split())
def test_the_i_that_ends_a_sentence_is_no_initial(word):
    text = f"so {word} I. Anna is waiting"
    assert [text[a:b] for a, b, _ in household_spans(text, ["Anna"])] == ["Anna"]


def test_an_address_with_digits_after_a_gap_is_whole():
    text = "Mail jo@mail. example.k12.us today"
    emails = [text[a:b] for a, b, kind in rule_spans(text) if kind == "EMAIL"]
    assert max(emails, key=len) == "jo@mail. example.k12.us"
