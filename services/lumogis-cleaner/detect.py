# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Runs every finder over one text and turns the finds into a sorted, non-overlapping list.

Either every finder ran over the whole text, or ``Detector.detect`` raises.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import regex as re
from household import household_spans
from household import term_spans
from rules import Span
from rules import repeats
from rules import rule_spans

# Item types and the labels they stand for. The order decides the type of a merged item: a number
# inside an address or a name matters more than the words around it.
TYPES: dict[str, tuple[str, ...]] = {
    "BANK_ACCOUNT": ("IBAN", "IBAN_CODE", "BANK_ACCOUNT", "US_BANK_NUMBER"),
    "CARD": ("CREDIT_CARD", "CARD_NUMBER"),
    "ID_NUMBER": (
        "PASSPORT_NUMBER",
        "DRIVERS_LICENSE_NUMBER",
        "GOVERNMENT_ID",
        "TAX_ID",
        "ACCOUNT_ID",
        "MEDICAL_LICENSE",
        "MRZ",
        "CODE",
    ),
    "BIRTH_DATE": ("DOB", "DATE_OF_BIRTH"),
    "EMAIL": ("EMAIL", "EMAIL_ADDRESS"),
    "PHONE": ("PHONE_NUMBER",),
    "URL": ("URL",),
    "USERNAME": ("USERNAME",),
    "ADDRESS": ("ADDR", "ADDRESS", "STREET_ADDRESS"),
    "MONEY": ("MONEY",),
    "PLATE": ("PLATE",),
    "NUMBER": ("NUMBER",),
    "PERSON": ("PERSON", "HOUSE", "REPEAT"),
    "HOUSEHOLD": ("TERM",),
    "ORGANISATION": ("ORG", "ORGANIZATION"),
    "PLACE": ("LOCATION", "CITY"),
    "OTHER": ("WORDS", "DOUBT"),
}
_TYPE_OF = {label: kind for kind, labels in TYPES.items() for label in labels}
_RANK = {kind: i for i, kind in enumerate(TYPES)}
_COUNTRY_ID = re.compile(r"[A-Z]{2}_[A-Z_]+")  # Presidio's AU_TFN, DE_TAX_ID, UK_NHS and so on

# Kinds that are made of digits; the model at times gives one of them to plain words.
_DIGITS = frozenset({"BANK_ACCOUNT", "CARD", "ID_NUMBER", "PHONE", "NUMBER"})
# The model also marks the word for a thing instead of the thing ("write an email to ...").
_FORM_WORDS = frozenset(
    "email e-mail mail phone telephone mobile address username account telefon handy adresse"
    " anschrift konto benutzername".split()
)
_ENDS = ".,;:!?"
# Words that open a request or a letter. Capitalised at the start of a sentence, "Mach" and "Dear"
# look like names. A household name spelled like one is still hidden, it is looked for by itself.
_OPENERS = frozenset(
    "mach mache schreib schreibe erstelle erstell fasse fass erkläre erklär gib nenne nenn such"
    " suche plane plan hilf sag zeig zeige übersetze übersetz liste rechne vergleiche prüfe"
    " formuliere write make give plan help tell show list explain summarise summarize translate"
    " draft find hallo hello hi hey dear".split()
)

WINDOW = 1500
OVERLAP = 200


@dataclass(frozen=True)
class Item:
    start: int
    end: int
    type: str
    unsure: bool


class Deadline:
    def __init__(self, seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._end = clock() + seconds

    def check(self) -> None:
        if self._clock() > self._end:
            raise TimeoutError


def item_type(label: str) -> str:
    kind = _TYPE_OF.get(label)
    if kind is None and _COUNTRY_ID.fullmatch(label):
        kind = "ID_NUMBER"
    return kind or "OTHER"


def windows(text: str) -> list[tuple[int, int, int]]:
    """``(read_from, own_from, end)`` pieces that cover the text, cut at line or sentence ends.

    A piece is read from a little before its own part, so a name across a cut is seen whole.
    """
    out, own = [], 0
    while True:
        end = len(text)
        if end - own > WINDOW:
            limit = own + WINDOW
            cut = max(text.rfind("\n", own, limit), text.rfind(". ", own, limit) + 1)
            if cut <= own + WINDOW // 4:
                cut = text.rfind(" ", own, limit)
            end = cut if cut > own else limit
        start = max(0, own - OVERLAP)
        if start:
            space = text.find(" ", start, own)
            start = space + 1 if space >= 0 else start
        out.append((start, own, end))
        if end == len(text):
            return out
        own = end


_DE = frozenset(
    "der die das und ist nicht ich du wir ihr sie ein eine einen dem den des mit für auf von zu"
    " zum zur im bei wie was wer wann wo kann können hat haben hatte war sind wird werden bitte"
    " mein meine unser unsere auch noch oder aber dass wenn nach über uns mir mich dir euch"
    " sehr geehrte hallo liebe".split()
)
_EN = frozenset(
    "the and is not i you we they a an of with for on from to in at how what who when where can"
    " has have had was are will please my our also or but that if after about us me your dear"
    " hello this it be do does did would should".split()
)


def guess_language(text: str) -> str:
    words = re.findall(r"\p{L}+", text[:4000].lower())
    german = sum(w in _DE for w in words) + sum(any(c in "äöüß" for c in w) for w in words)
    return "de" if german > sum(w in _EN for w in words) else "en"


def is_opener(text: str, a: int, b: int) -> bool:
    """One of ``_OPENERS`` at the start of a line or sentence, with an ordinary word after it."""
    if text[a:b].lower() not in _OPENERS:
        return False
    before = text[:a].rstrip(" \t")
    after = text[b:].lstrip(" \t")
    return (not before or before[-1] in "\n.!?:>") and after[:1].islower()


def model_spans(piece: str, found: list[Span]) -> list[Span]:
    """The model's finds without form words, and with plain words not called a number."""
    out: list[Span] = []
    for a, b, label in found:
        said = piece[a:b].strip().strip(_ENDS).lower()
        if said in _FORM_WORDS:
            continue
        if item_type(label) in _DIGITS and not any(c.isdigit() for c in said):
            label = "WORDS"
        out.append((a, b, label))
    return out


def leftover_spans(
    text: str, tokens: Any, offset: int, own_from: int, covered: bytearray, language: str
):
    """Words with a digit or a capital that nothing found.

    English: an ordinary word that is only capitalised because it starts a sentence is left alone.
    German capitalises every noun, so there only words that aren't tagged as ordinary nouns count.
    """
    out: list[Span] = []
    for t in tokens:
        a, s = offset + t.idx, t.text
        b = a + len(s)
        if b <= own_from or not any(c.isalnum() for c in s) or all(covered[a:b]):
            continue
        if is_opener(text, a, b):
            continue
        digit = any(c.isdigit() for c in s)
        capital = any(c.isupper() for c in s)
        if not digit and language == "de":
            capital = capital and t.pos_ in ("PROPN", "X")
        elif not digit and capital:
            starts = t.i == 0 or t.nbor(-1).text in '.?!:\n>"“-•' or t.nbor(-1).is_space
            capital = not (starts and s[1:].islower() and t.pos_ != "PROPN") and s != "I"
        if digit or capital:
            out.append((a, b, "DOUBT"))
    return out


def cover(length: int, spans: list[Span]) -> bytearray:
    covered = bytearray(length)
    for a, b, _ in spans:
        covered[a:b] = b"\x01" * (b - a)
    return covered


def merge(text: str, spans: list[Span]) -> list[Item]:
    """Overlapping finds become one item over all of them; nothing found is ever dropped.

    A gap or the end mark of a sentence at the edge stays readable.
    """
    out: list[Item] = []
    for a, b, label in sorted(spans):
        while a < b and text[a].isspace():
            a += 1
        while b > a and (text[b - 1].isspace() or text[b - 1] in _ENDS):
            b -= 1
        if a == b:
            continue
        kind, unsure = item_type(label), label == "DOUBT"
        if out and a < out[-1].end:
            last = out[-1]
            if last.unsure == unsure:
                kind = min(kind, last.type, key=_RANK.__getitem__)
            elif unsure:
                kind = last.type
            out[-1] = Item(last.start, max(last.end, b), kind, last.unsure and unsure)
        else:
            out.append(Item(a, b, kind, unsure))
    return out


class Detector:
    """``tagger(text, language) -> (spans, tokens)`` and ``model(text, language) -> spans``."""

    name = "presidio-2.2.366+gliner2-pii-bb79244e+rules-4"

    def __init__(self, tagger: Callable, model: Callable) -> None:
        self._tagger = tagger
        self._model = model

    def detect(
        self,
        text: str,
        *,
        language: str,
        names: list[str],
        terms: list[str],
        deadline: Deadline,
    ) -> tuple[list[Item], str]:
        if language == "auto":
            language = guess_language(text)
        spans = rule_spans(text)
        deadline.check()
        spans += household_spans(text, names) + term_spans(text, terms)
        tagged = []
        for start, own, end in windows(text):
            deadline.check()
            piece = text[start:end]
            found, tokens = self._tagger(piece, language)
            tagged.append((start, own, tokens))
            deadline.check()
            found = found + model_spans(piece, self._model(piece, language))
            for a, b, label in found:
                if not 0 <= a < b <= len(piece):
                    raise ValueError("a finder returned a place outside the text")
                if is_opener(piece, a, b):
                    continue
                spans.append((start + a, start + b, label))
        deadline.check()
        spans += repeats(text, spans)
        covered = cover(len(text), spans)
        for start, own, tokens in tagged:
            spans += leftover_spans(text, tokens, start, own, covered, language)
        return merge(text, spans), language
