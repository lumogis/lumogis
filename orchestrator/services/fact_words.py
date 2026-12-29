# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Comparing facts by their words, English and German (LUM-1222). Pure.

Used to tell whether two facts are the same, which facts an answer used, and to keep a
deleted or corrected fact from coming back: a *mark* holds salted hashes of the fact's
words, never its text. A hash can be guessed by someone who already has the database; it
only keeps a deleted fact from lying there readable.
"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections import Counter
from typing import Any
from typing import Iterable
from typing import Sequence

# Words that say nothing about a fact. A negation is never one of them.
# ``services.query_words`` is not reused: it drops "not" and knows no stems.
_STOP = frozenset(
    """
    the and for with that this these those are was were has have had his her its our your
    their them they you she him but from been being will would can could should does did done
    also very just than then there here into onto over about some any all too who what when
    where which how why because am
    ich bin ist sind war waren der das den dem des die ein eine einen einem einer eines und
    oder aber mit von fur auf aus bei nach zum zur hat habe haben hast wir uns unser unsere
    unseren unserem mein meine meinen meiner meinem meines dein deine ihr ihre sie auch sehr
    dass wenn weil wie was wer mich mir dir dich werde wird seid
    """.split()
)

NEGATIONS = frozenset({"not", "no", "never", "without", "nicht", "kein", "nie", "ohne"})

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")
_WORD = re.compile(r"\d+(?:[.,]\d+)*|[^\W\d_]+")
_CONTRACTED_NOT = re.compile(r"n['’]t\b")
_CONTRACTED = (
    (re.compile(r"\bcan['’]?t\b|\bcannot\b"), "can not"),
    (_CONTRACTED_NOT, " not"),
    (re.compile(r"['’]m\b"), " am"),
    (re.compile(r"['’]re\b"), " are"),
    (re.compile(r"['’]ve\b"), " have"),
)

# Two facts are nearly the same from this share of their words on.
_MATCH_SHARE = 0.6
# A sentence needs all of a mark's words, or this share of them when there are more than
# four: fewer would let "allergic to nuts" hide "allergic to eggs".
_ALL_WORDS_UP_TO = 4
_MARK_SHARE = 0.8
_STEM_CHARS = 5
# A word in this many of a member's facts, mostly a name, doesn't show which one was used.
_COMMON_FROM = 3


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", (text or "").casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _words(text: str) -> list[str]:
    """The words of ``text`` that count: negations, numbers and words of 3+ letters."""
    out: list[str] = []
    for word in _WORD.findall(_CONTRACTED_NOT.sub(" not", _fold(text))):
        if word[0].isdigit():
            out.append(word.replace(",", "."))
        elif word.startswith("kein") or word in NEGATIONS:
            out.append("not")  # every negation compares as the same word
        elif len(word) >= 3 and word not in _STOP:
            out.append(word)
    return out


def _stem(word: str) -> str:
    if word[0].isdigit():
        return word
    if len(word) > 3 and word.endswith("s"):
        word = word[:-1]
    return word[:_STEM_CHARS]


def stems(text: str) -> set[str]:
    return {_stem(w) for w in _words(text)}


def numbers(text: str) -> set[str]:
    return {w for w in _words(text) if w[0].isdigit()}


def _every_word(text: str) -> list[str]:
    text = _fold(text)
    for pattern, full in _CONTRACTED:
        text = pattern.sub(full, text)
    return re.findall(r"\w+", text)


def same_fact(a: str, b: str) -> bool:
    """The same words in the same order; capitals, accents and punctuation don't count.
    Anything looser takes "size M" and "size L", or "Anna is older than Ben" and the other
    way round, for the same."""
    return _every_word(a) == _every_word(b)


def nearly_same(a: str, b: str) -> bool:
    """At least 60% the same words, but not the same fact."""
    left, right = stems(a), stems(b)
    if not left or same_fact(a, b):
        return False
    return len(left & right) >= _MATCH_SHARE * max(len(left), len(right))


# ── marks ───────────────────────────────────────────────────────────────


def _hash(salt: str, value: str) -> str:
    return hashlib.sha256((salt + value).encode("utf-8", "replace")).hexdigest()[:16]


def sentence_hashes(sentence: str, salt: str) -> set[str]:
    """What a mark is compared with: the stems, and the whole words for one-word marks."""
    words = _words(sentence)
    return {_hash(salt, _stem(w)) for w in words} | {_hash(salt, "=" + w) for w in words}


def make_mark(old: str, new: str | None, salt: str, name: str = "") -> dict[str, Any] | None:
    """The mark for deleting ``old`` (``new`` is ``None``) or correcting it to ``new``.

    Numbers and a negation must be in a sentence for the mark to match, so "42 wide" says
    nothing about "43 wide". A correction that only adds "not" marks the sentences without
    one (``"!"`` before a hash: must be absent). ``None`` when there is nothing to mark: no
    words, or a correction that only adds other words.
    A fact of one word is marked by the whole word, so deleting "I'm vegetarian" leaves
    "vegetable soup" alone. The member's own ``name`` is left out: a summary says "the user".
    """
    own_name = stems(name)
    words = [w for w in _words(old) if _stem(w) not in own_name]
    old_stems = {_stem(w) for w in words}
    taken_out = old_stems - stems(new) if new is not None else set()
    now_denied = new is not None and "not" in stems(new) - old_stems
    if not old_stems or (new is not None and not taken_out and not now_denied):
        return None
    absent = ["!" + _hash(salt, "not")] if now_denied and not taken_out else []
    if len(old_stems) == 1:
        marked = [_hash(salt, "=" + words[0])]
        return {"salt": salt, "words": marked, "must": marked + absent}
    exact = {s for s in old_stems if s == "not" or s[0].isdigit()}
    return {
        "salt": salt,
        "words": sorted(_hash(salt, s) for s in old_stems),
        "must": sorted(_hash(salt, s) for s in taken_out | exact) + absent,
    }


def _hit(mark: dict[str, Any], hashes: set[str]) -> bool:
    words = mark.get("words") or []
    must = mark.get("must") or []
    absent = {m[1:] for m in must if m.startswith("!")}
    if not words or absent & hashes or not hashes.issuperset(m for m in must if m[0] != "!"):
        return False
    need = len(words) if len(words) <= _ALL_WORDS_UP_TO else math.ceil(_MARK_SHARE * len(words))
    return len(hashes.intersection(words)) >= need


def matches(mark: dict[str, Any], sentence: str) -> bool:
    return _hit(mark, sentence_hashes(sentence, mark["salt"]))


def lifts(mark: dict[str, Any], stated: str) -> bool:
    """The member states again what the mark forgot. "I am not allergic" does not lift the
    mark of a deleted "I am allergic"."""
    denied = _hash(mark["salt"], "not") in (mark.get("words") or [])
    return matches(mark, stated) and denied == ("not" in stems(stated))


def without_matching(text: str, marks: Sequence[dict[str, Any]]) -> str:
    """``text`` without the sentences a mark matches; unchanged when none does."""
    if not text or not marks:
        return text
    parts = _SENTENCE_END.split(text)
    kept = []
    for part in parts:
        hashed: dict[str, set[str]] = {}
        for mark in marks:
            salt = mark["salt"]
            if salt not in hashed:
                hashed[salt] = sentence_hashes(part, salt)
            if _hit(mark, hashed[salt]):
                break
        else:
            kept.append(part)
    if len(kept) == len(parts):
        return text
    return " ".join(p.strip() for p in kept if p.strip())


def used_in(answer: str, question: str, facts: Iterable[tuple[str, str]]) -> list[str]:
    """The ids of the ``(id, text)`` facts an answer drew on, judged by their words: at least
    half of a fact's words (both of two) are in the answer, and one was not in the question.
    Both must also hold for the fact's own words, those that fewer than ``_COMMON_FROM`` of
    the facts share: a name that is in many of them says nothing. A paraphrase can be missed."""
    said, asked = stems(answer), stems(question)
    split = [(fact_id, stems(text) - {"not"}) for fact_id, text in facts]
    count = Counter(word for _, words in split for word in words)
    out = []
    for fact_id, words in split:
        own = {w for w in words if count[w] < _COMMON_FROM} or words
        enough = len(words) if len(words) <= 2 else len(words) / 2
        if (
            words
            and len(words & said) >= enough
            and len(own & said) >= len(own) / 2
            and (own & said) - asked
        ):
            out.append(fact_id)
    return out


# ── secrets ─────────────────────────────────────────────────────────────

_SECRET = re.compile(
    r"\b(?:password|passwort|kennwort|passcode|passphrase|pin|iban|cvc|cvv|puk|tan)\b"
    r"|\b(?:credit|debit) ?card\b|\bkreditkarte|\bcard number\b|\bkartennummer\b"
    r"|\baccount number\b|\bkontonummer\b"
    r"|(?:code|kode)\b(?=[^.!?]*\d{3})"
    r"|\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,}"
    r"|(?<!\d)(?:\d[ -]?){13,19}(?!\d)",
    re.IGNORECASE,
)
_NOT_SECRET_CODE = re.compile(r"\b(?:post ?code|zip ?code|dress ?code)\b", re.IGNORECASE)


def looks_secret(text: str) -> bool:
    """A password, PIN, code, card or account number, as far as its words say so."""
    return bool(_SECRET.search(_NOT_SECRET_CODE.sub(" ", text or "")))
