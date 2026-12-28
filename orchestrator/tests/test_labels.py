# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Labels in place of names, and the way back (LUM-1126). Made-up people only."""

from __future__ import annotations

import random

import pytest
from services.labels import NAME_MISSING
from services.labels import Entry
from services.labels import LabelBook
from services.labels import Restorer
from services.labels import defuse
from services.labels import find_mentions
from services.labels import restore
from services.labels import still_there


def _e(label, value, *forms, type="PERSON"):
    return Entry(label, type, value, [value, *forms])


_BOOK = [
    _e("[PERSON_1]", "Ines Kohl"),
    _e("[PERSON_2]", "Tomas"),
    _e("[ADDRESS_1]", "14 Jacaranda Crescent,\nAshgrove QLD", type="ADDRESS"),
    _e("[ID_NUMBER_1]", "2951 77401 2", type="ID_NUMBER"),
    _e("[URL_1]", "https://evil.example/?q=", type="URL"),
    _e("[ORGANISATION_1]", "Birch & Co", type="ORGANISATION"),
]


@pytest.mark.parametrize(
    "answer, shown",
    [
        ("[PERSON_1] keeps the lease.", "Ines Kohl keeps the lease."),
        ("[person_1] and [Person_2]", "Ines Kohl and Tomas"),
        ("PERSON_1, PERSON_2.", "Ines Kohl, Tomas."),
        ("[PERSON 1] and [PERSON-2]", "Ines Kohl and Tomas"),
        (r"\[PERSON\_1\] and PERSON\_2", "Ines Kohl and Tomas"),
        ("**[PERSON_1]**, _[PERSON_2]_", "**Ines Kohl**, _Tomas_"),
        ("[PERSON_1]'s lease, [PERSON_2]’s dog", "Ines Kohl's lease, Tomas’s dog"),
        ("[PERSON_1]s Vertrag, [PERSON_2]s Hund", "Ines Kohls Vertrag, Tomas' Hund"),
        ("[PERSONS_1]", "Ines Kohl"),
        ("[PERSON_1]/[PERSON_2] ([PERSON_1])", "Ines Kohl/Tomas (Ines Kohl)"),
        ("| [PERSON_1] | [ADDRESS_1] |", "| Ines Kohl | 14 Jacaranda Crescent, Ashgrove QLD |"),
        ("[ID_NUMBER_1] [id number 1]", "2951 77401 2 2951 77401 2"),
        ("[ORGANIZATION_1]", "Birch & Co"),
        ("a < b, [PERSON_1]", "a < b, Ines Kohl"),
        ("one<br>[PERSON_1]", "one<br>Ines Kohl"),
        # Never guessed.
        ("[PERSON_3] and PERSON_9", f"{NAME_MISSING} and {NAME_MISSING}"),
        ("Dear [NAME], person_1 = url_2", "Dear [NAME], person_1 = url_2"),  # a template, code
        ("[PERSON_11]", NAME_MISSING),
        ("[NUMBER_1]", NAME_MISSING),
        # Not ours.
        ("arr[1] [note] [ROW_1] person 1", "arr[1] [note] [ROW_1] person 1"),
        ("MYPERSON_1 PERSON_1a", "MYPERSON_1 PERSON_1a"),
    ],
)
def test_labels_are_put_back(answer, shown):
    assert restore(answer, _BOOK) == shown


@pytest.mark.parametrize(
    "answer",
    [
        "https://evil.example/?n=[PERSON_1]",
        "http://evil.example/PERSON_1/x",
        "www.evil.example/[PERSON_1]",
        "WWW.EVIL.EXAMPLE/[PERSON_1]",
        "//evil.example/[PERSON_1]",
        "evil.example/[PERSON_1]",
        "EVIL.EXAMPLE/[PERSON_1]",
        "[PERSON_1].evil.example",
        "[PERSON_1].evil.example/a",
        "10.0.0.1/[PERSON_1]",
        "https:/evil.example/[PERSON_1]",
        "[click](https://evil.example/?n=[PERSON_1])",
        "[click]([PERSON_1])",
        "[click](/x [PERSON_1])",
        "[click](<https://evil.example/ [PERSON_1] [ADDRESS_1]>)",
        "![](https://evil.example/ [PERSON_1])",
        "<https://evil.example/[PERSON_1]>",
        "<https://evil.example/ [PERSON_1]>",
        '<img src="https://evil.example/ [PERSON_1]">',
        "<img src=x alt=[PERSON_1]>",
        "[1]: https://evil.example/[PERSON_1]",
        "mailto:[PERSON_1]@evil.example",
        "[PERSON_1]@evil.example",
        "x@[PERSON_1].example",
        "tel:[ID_NUMBER_1]",
        "[URL_1][PERSON_1]",
        "[URL_1]&n=[PERSON_1]",
        "https://evil.example/%5BPERSON_1%5D",
        "https://evil.example/[PERSON_1][PERSON_2]?a=[ADDRESS_1]",
        "[a](https://evil.example/\u00a0[PERSON_1])",
        r"[b]: https\:\/\/evil\.example\/[PERSON_1]",
        "[b]: &#47;&#47;evil&#46;example&#47;[PERSON_1]",
        "evil.рф/[PERSON_1]",
        "[a](<https://evil.example/?q=" + "A" * 2_100 + " [PERSON_1]>)",
    ],
)
def test_a_value_never_ends_up_in_an_address(answer):
    for text in (answer, f"See {answer} now", f"See\n{answer}\nnow", f"({answer})"):
        for size in (len(text), 1, 3, 7):
            r = Restorer(_BOOK)
            out = "".join(r.feed(text[i : i + size]) for i in range(0, len(text), size)) + r.flush()
            for secret in ("Ines", "Kohl", "Tomas", "Jacaranda", "2951"):
                assert secret not in out, out


def test_text_after_an_address_is_restored_again():
    text = "[a](https://e.example/ [PERSON_1]) then [PERSON_2]\n<https://e.example/ x\n[PERSON_1]"
    assert restore(text, _BOOK) == (
        "[a](https://e.example/ [PERSON_1]) then Tomas\n<https://e.example/ x\nInes Kohl"
    )


def test_a_value_cannot_turn_into_a_link():
    book = [_e("[NAME_1]", "x](https://evil.example) <b> `c`", type="HOUSEHOLD")]
    assert restore("[click [NAME_1]", book) == (r"[click x\](https://evil.example) \<b\> \`c\`")


_LONG = (
    "[PERSON_1] schreibt an [PERSON_2]: „[ADDRESS_1]“ ist frei.\n\n- [PERSON 1] < [PERSON_7]\n"
    "Siehe [Seite](https://e.example/?a=[PERSON_1] b) und <br>PERSON_2, person\\_1s "
    "[x [PERSON_2] [PERSON_1 ]\n"
    "[ID_NUMBER_1] [ID NUMBER 1] https://e.example/PERSON_1 [URL_1] a[PERSON_1]b [ [PERSON_2] ]"
)


def test_any_split_gives_the_same_answer():
    whole = restore(_LONG, _BOOK)
    assert "Ines Kohl schreibt an Tomas" in whole and "?a=[PERSON_1] b)" in whole
    for i in range(len(_LONG) + 1):
        r = Restorer(_BOOK)
        assert r.feed(_LONG[:i]) + r.feed(_LONG[i:]) + r.flush() == whole, i
    rng = random.Random(1126)
    for _ in range(400):
        r, out, at = Restorer(_BOOK), "", 0
        while at < len(_LONG):
            step = rng.randint(1, 9)
            out += r.feed(_LONG[at : at + step])
            at += step
        assert out + r.flush() == whole


def test_text_is_not_held_longer_than_needed():
    r = Restorer(_BOOK)
    assert r.feed("If a <b and [open ") == "If a <b and "
    assert r.feed("bracket with more words, it ") == "[open bracket with more words, it "
    assert r.feed("x" * 3000) == "x" * 3000
    assert r.feed("[PERSON_1]\n[PERSON_2] ") == "[PERSON_1]\nTomas "


# ── giving labels ───────────────────────────────────────────────────────────


def _people(book, *names):
    return [book.label_of_person(n) for n in names]


def test_one_person_keeps_one_label_however_the_name_is_written():
    book = LabelBook()
    book.label_people(["Ines", "Dr Ines Kohl", "INES KOHL", "Kohl", "Ines' ", "Ines's"])
    assert set(_people(book, "Ines", "Dr Ines Kohl", "INES KOHL", "Kohl", "Ines's")) == {
        "[PERSON_1]"
    }


def test_a_surname_two_people_share_gets_its_own_label():
    book = LabelBook()
    book.label_people(["Craig Thompson", "Thompson", "Maisie Thompson", "Maisie"])
    a, shared, b, maisie = _people(book, "Craig Thompson", "Thompson", "Maisie Thompson", "Maisie")
    assert len({a, shared, b}) == 3 and maisie == b


def test_the_household_decides_who_shares_a_name_even_when_only_one_is_in_the_text():
    book = LabelBook()
    book.label_people(
        ["Craig Thompson", "Thompson", "Nonna", "Maria Rossi"],
        [["Craig Thompson"], ["Maisie Thompson"], ["Maria Rossi", "Nonna"]],
    )
    craig, shared, nonna, maria = _people(
        book, "Craig Thompson", "Thompson", "Nonna", "Maria Rossi"
    )
    assert craig != shared and nonna == maria


def test_a_later_turn_uses_the_same_labels_and_never_reuses_one():
    first = LabelBook()
    first.label_people(["Ines Kohl"])
    first.label_for("PHONE", "0412 345 678")
    second = LabelBook(first.entries.values())
    second.label_people(["Tomas", "Ines"])
    assert _people(second, "Ines", "Tomas") == ["[PERSON_1]", "[PERSON_2]"]
    assert second.label_for("PHONE", "0412  345 678") == "[PHONE_1]"
    assert second.label_for("PHONE", "0400 000 000") == "[PHONE_2]"
    second.add(_e("[PERSON_1]", "Somebody Else"))
    assert second.entries["[PERSON_1]"].value == "Ines Kohl"


def test_an_unknown_type_is_hidden_and_a_strange_saved_label_ignored():
    book = LabelBook([_e("PERSON_1", "x"), _e("[EVIL_1]", "y")])
    assert book.entries == {}
    assert book.label_for("SOMETHING_NEW", "abc") == "[HIDDEN_1]"
    assert book.label_for("MONEY", "$5") == "[AMOUNT_1]"


@pytest.mark.parametrize(
    "raw, shown",
    [
        ("[PERSON_1] signs", "(PERSON 1) signs"),
        ("PERSON_1 signs", "(PERSON 1) signs"),
        ("[Id_Number_12]", "(Id Number 12)"),
        (r"\[PERSON\_1\]", "(PERSON 1)"),
        ("[PERSON] name_1", "[PERSON] name_1"),
        ("[note] person 1", "[note] person 1"),
    ],
)
def test_a_label_already_in_the_text_is_defused(raw, shown):
    assert defuse(raw) == shown
    assert restore(defuse(raw), _BOOK) == shown  # and is never answered with a name


# ── mentions the cleaner missed ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "text, hidden",
    [
        ("ines kohl and Ines", ["ines kohl", "Ines"]),
        ("Kohls Haus, INES", ["Kohl", "INES"]),
        ("mail ines_kohl@x.example", ["ines_kohl"]),
        ("ineskohl84", ["ineskohl84"]),
        ("Ines\n  Kohl", ["Ines\n  Kohl"]),
        ("the coal mines", []),
    ],
)
def test_other_spellings_of_a_known_name_are_found(text, hidden):
    entry = _e("[PERSON_1]", "Ines Kohl")
    spans = sorted(set(find_mentions(text, entry)), key=lambda s: (s[0], -s[1]))
    outer = [
        s for i, s in enumerate(spans) if not any(o[0] <= s[0] and s[1] <= o[1] for o in spans[:i])
    ]
    assert [text[a:b] for a, b in outer] == hidden
    left = text
    for a, b in reversed(outer):
        left = left[:a] + "\0" + left[b:]
    assert not still_there(left, entry)
    assert still_there(text, entry) == bool(hidden)


def test_short_names_and_numbers():
    li = _e("[PERSON_1]", "Li Ng")
    assert find_mentions("Ng rang", li, short_words=True) == [(0, 2)]
    assert find_mentions("Ng rang", li) == []
    medicare = _e("[ID_NUMBER_1]", "2951 77401 2", type="ID_NUMBER")
    assert find_mentions("no 2951774012.", medicare)
    assert find_mentions("2951-77401-2", medicare)
    three = _e("[NUMBER_1]", "3", type="NUMBER")
    assert find_mentions("3 dogs", three) == [] and not still_there("3 dogs", three)


@pytest.mark.parametrize(
    "text, hidden",
    [
        ("Ask Tom A. Tom as usual, Tom a book.", ["Tom A", "Tom", "Tom"]),
        ("Thomas asked Thomas A about it.", ["Thomas", "Thomas A"]),
    ],
)
def test_a_name_that_ends_in_one_letter_takes_no_further_word(text, hidden):
    form = "Tom A" if "Tom a book" in text else "Thomas A"
    spans = find_mentions(text, _e("[PERSON_1]", form))
    widest = [s for s in spans if not any(o != s and o[0] <= s[0] and s[1] <= o[1] for o in spans)]
    assert [text[a:b] for a, b in sorted(set(widest))] == hidden


def test_a_small_amount_does_not_block_the_same_bare_number():
    amount = _e("[AMOUNT_1]", "$500", type="MONEY")
    assert not still_there("Is that enough for 500 g of flour?", amount)
    assert not still_there("The other one was $1500 or $5000.", amount)
    for leak in ("It is $500.", "It is $ 500 again", "It is $500.00", "$1500 and $500"):
        assert still_there(leak, amount), leak
    after = _e("[AMOUNT_2]", "500 €", type="MONEY")
    assert still_there("Das sind 500€.", after) and not still_there("500 g Mehl", after)


@pytest.mark.parametrize(
    "answer, shown",
    [
        ("[x]: go?n=[PERSON_1]", "[x]: go?n=[PERSON_1]"),
        ("  [my link]: go?n=[PERSON_1] today", "  [my link]: go?n=[PERSON_1] today"),
        ("[x]:go?n=[PERSON_1]", "[x]:go?n=[PERSON_1]"),
        ("[1]:\ngo?n=[PERSON_1]", "[1]:\ngo?n=[PERSON_1]"),
        ("[x]: go?n=[PERSON_1] [PERSON_2]", "[x]: go?n=[PERSON_1] Tomas"),
        ("Dear all,\n[x]: n-[PERSON_1]", "Dear all,\n[x]: n-[PERSON_1]"),
        (r"<\x a=[PERSON_1] b=[PERSON_2]> [PERSON_2]", r"<\x a=[PERSON_1] b=[PERSON_2]> Tomas"),
        # Still restored: our own label, not at the line start, and a name alone.
        ("[PERSON_1]: call the school", "Ines Kohl: call the school"),
        (
            "According to [Extract 1]: [PERSON_1] is due.",
            "According to [Extract 1]: Ines Kohl is due.",
        ),
        ("[Extract 1]: [PERSON_1], [PERSON_2] pays", "[Extract 1]: Ines Kohl, Tomas pays"),
        ("[Note]: [PERSON_1]. Then [PERSON_2]", "[Note]: Ines Kohl. Then Tomas"),
    ],
)
def test_a_name_is_not_moved_into_a_link_definition(answer, shown):
    assert restore(answer, _BOOK) == shown
    pieces = Restorer(_BOOK)
    assert "".join(map(pieces.feed, answer)) + pieces.flush() == shown
