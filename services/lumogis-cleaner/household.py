# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The household's own names, sent with each request and forgotten after it.

``household_spans`` finds people however they are written (any case, without accents, with initials,
shortened, one letter wrong). ``term_spans`` finds places and organisations as whole words.
"""

from __future__ import annotations

import regex as re
from rules import _L
from rules import LIMIT
from rules import NOT_NAMES
from rules import Span
from rules import fold

WORD = re.compile(rf"[{_L}]+")
TOKEN = re.compile(rf"[{_L}\p{{N}}]+")
# Scripts written without spaces: a name there is part of a longer run of letters.
NO_SPACES = re.compile(r"[\p{Han}\p{Hiragana}\p{Katakana}\p{Hangul}\p{Thai}\p{Lao}\p{Khmer}]")
_MAX_GAP = 3  # characters allowed between two words of a term ("Smith & Sons", "St. Mary's")
# A capital letter beside a name. "I" only with its full stop or a hyphen: "tell Anna I will" is
# no initial, nor is the "I." that ends "so am I."
_INITIAL = (
    r"(?!I(?![.\-]))(?!(?<=\b(?i:am|and|or|than|as|do|did|can|will|should|may|but) )I\.)[A-Z]"
)


def _key(word: str) -> str:
    return fold(word).replace("ß", "ss")


def one_edit(a: str, b: str) -> bool:
    if abs(len(a) - len(b)) > 1 or a == b:
        return a == b
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    return a[i + 1 :] == b[i + 1 :] or a[i + 1 :] == b[i:] or a[i:] == b[i + 1 :]


def _less_one(word: str) -> set[str]:
    return {word, *(word[:i] + word[i + 1 :] for i in range(len(word)))}


class _Names:
    """Look-ups that don't grow with the number of names."""

    def __init__(self, names: list[str]) -> None:
        parts = {fold(p) for n in names for p in re.split(r"[\s\-]+", n) if len(p) > 1}
        parts |= {p.replace("ue", "u").replace("oe", "o").replace("ae", "a") for p in parts}
        parts |= {p.replace("ß", "ss") for p in parts}
        # "O'Brien" is written as two words in the text.
        parts |= {w for p in parts for w in WORD.findall(p) if len(w) > 1}
        self.parts = parts
        self.starts = {p[:n] for p in parts for n in range(3, len(p) + 1)}
        self.near: dict[str, list[str]] = {}
        for p in parts:
            if len(p) >= 5:
                for v in _less_one(p):
                    self.near.setdefault(v, []).append(p)

    def match(self, word: str) -> bool:
        w = _key(word)
        capital = word[0].isupper()
        base = w[:-1] if w.endswith("s") and w[:-1] in self.parts else w
        if base in self.parts:
            # "an apple" is not the member called An.
            return capital or len(base) > 2 or not word.isascii()
        if not capital:
            return False
        if w in self.starts and w not in NOT_NAMES:
            return True
        return len(w) >= 5 and any(
            one_edit(w, p) for v in _less_one(w) for p in self.near.get(v, ())
        )


def _inside_runs(text: str, names: list[str], label: str) -> list[Span]:
    spans: list[Span] = []
    for name in names:
        if not NO_SPACES.search(name):
            continue
        for part in {name, *re.split(r"[\s・·]+", name)}:
            at = text.find(part) if len(part) > 1 else -1
            while at >= 0:
                spans.append((at, at + len(part), label))
                at = text.find(part, at + len(part))
    return spans


def household_spans(text: str, names: list[str]) -> list[Span]:
    """Every spelling of a household name: any case, no accents, initials, and one letter wrong."""
    if not names:
        return []
    known = _Names(names)
    spans: list[Span] = []
    for m in WORD.finditer(text, **LIMIT):
        if known.match(m[0]):
            a, b = m.span()
            lead = re.search(rf"((?:\b{_INITIAL}\.?[ ]?){{1,3}})$", text[max(0, a - 20) : a])
            trail = re.match(rf"(?:,?[ ]{_INITIAL}\b\.?){{1,2}}", text[b : b + 8])
            spans.append(
                (a - (len(lead[1]) if lead else 0), b + (trail.end() if trail else 0), "HOUSE")
            )
    # A middle name: one or two capitalised words between two words of a household name.
    middle = [
        (a, d, "HOUSE")
        for (a, b, _), (c, d, _) in zip(spans, spans[1:])
        if c - b < 80 and re.fullmatch(rf"[ ](?:[\p{{Lu}}][{_L}'’\-]*[ ]){{1,2}}", text[b:c])
    ]
    return spans + middle + _inside_runs(text, names, "HOUSE")


def term_spans(text: str, terms: list[str]) -> list[Span]:
    """Whole-word finds of places and organisations, any case, accents ignored."""
    index: dict[str, list[list[str]]] = {}
    for term in terms:
        words = [_key(w) for w in TOKEN.findall(term)]
        if words and sum(map(len, words)) > 1:
            index.setdefault(words[0], []).append(words)
    if not index:
        return []
    tokens = [(m.start(), m.end(), _key(m[0])) for m in TOKEN.finditer(text, **LIMIT)]
    spans: list[Span] = []
    for i, (start, _, first) in enumerate(tokens):
        best = 0
        for key in {first, first.removesuffix("s")}:
            for words in index.get(key, ()):
                if key != first and len(words) > 1:
                    continue
                n = len(words)
                run = tokens[i : i + n]
                if len(run) < n or n <= best:
                    continue
                same = all(
                    t[2] == w or (k == n - 1 and t[2] == w + "s")
                    for k, (t, w) in enumerate(zip(run, words))
                )
                close = all(q[0] - p[1] <= _MAX_GAP for p, q in zip(run, run[1:]))
                if same and close:
                    best = n
        if best:
            spans.append((start, tokens[i + best - 1][1], "TERM"))
    return spans + _inside_runs(text, terms, "TERM")
