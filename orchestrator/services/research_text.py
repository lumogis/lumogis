# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The text work of deep research (LUM-48): no model, no network.

Which pieces of a long page the model gets, whether a quote and its numbers stand in that
text, and the report's Markdown. Everything from a model or a page is a stranger's words.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from urllib.parse import quote
from urllib.parse import urlsplit

from services.market_chat import AUTOLINK
from services.market_chat import shown

MAX_REPORT_CHARS = 20_000
MAX_ADDRESS_CHARS = 2048
MIN_QUOTE_WORDS = 4
# A quote this long was probably broken off by the length limit: its last word is dropped.
_CUT_QUOTE_CHARS = 215
_PIECE_CHARS = 500
_GAP = "\n[...]\n"
_STOP = frozenset(
    "a an and the of for in on to is are what which how do does with it vs or be best most from "
    "by at as i my".split()
)
# Words and numbers; a separator inside a number belongs to it.
_TOKEN = re.compile(r"(?:\w|(?<=\d)[.,](?=\d))+|[%$€£]")
_GROUPING = re.compile(r"[.,](?=\d{3}(?!\d))")

_LABELS = {
    "en": (
        "What I didn't find",
        "Sources",
        "Written by the model on your computer from these pages. It can be wrong, so open the "
        "pages for anything important.",
    ),
    "de": (
        "Was ich nicht gefunden habe",
        "Quellen",
        "Geschrieben vom Modell auf deinem Computer aus diesen Seiten. Es kann falsch sein, "
        "also öffne bei Wichtigem die Seiten.",
    ),
}


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"\w+", text.lower()) if len(w) > 1 and w not in _STOP]


def passages(text: str, about: str, limit: int) -> str:
    """At most ``limit`` characters: the start and the pieces that share most words with
    ``about``, in the page's order."""
    if len(text) <= limit:
        return text
    pieces, current = [], ""
    for line in re.split(r"(?<=[.!?])\s+|\n", text):
        current += line + " "
        while len(current) > _PIECE_CHARS:
            pieces.append(current[: 2 * _PIECE_CHARS])
            current = current[2 * _PIECE_CHARS :]
    pieces.append(current)
    wanted = set(_words(about))
    score = [len(wanted & set(_words(piece))) for piece in pieces]
    keep, used = {0}, len(pieces[0])
    for i in sorted(range(1, len(pieces)), key=lambda i: -score[i]):
        if used + len(_GAP) + len(pieces[i]) <= limit:
            keep.add(i)
            used += len(_GAP) + len(pieces[i])
    return _GAP.join(pieces[i] for i in sorted(keep))[:limit]


def numbers(text: str) -> set[str]:
    """``1,500`` = ``1.500`` = ``1500`` and ``1,5`` = ``1.5``: a separator before exactly
    three digits groups thousands, any other is the decimal mark."""
    return {
        _GROUPING.sub("", found.strip(".,")).replace(",", ".")
        for found in re.findall(r"\d[\d.,]*", text)
    }


def with_forgotten(sentence: str, named: list[int], said: dict[int, str]) -> list[int]:
    """The facts a sentence names, and those it uses without naming them: a fact that holds at
    least two of its words that no named fact holds. Words of many facts say nothing."""
    stems = {n: {w[:6] for w in _words(text) if len(w) > 4} for n, text in said.items()}
    often = {w for w, count in Counter(w for s in stems.values() for w in s).items() if count > 2}
    open_words = {w[:6] for w in _words(sentence) if len(w) > 4 and w.isalpha()} - often
    named = list(named)
    for n in named:
        open_words -= stems[n]
    while named:
        best = max(said, key=lambda n: len(open_words & stems[n]))
        if len(open_words & stems[best]) < 2:
            break
        named.append(best)
        open_words -= stems[best]
    return named


def _plain_words(text: str) -> str:
    return f" {' '.join(_TOKEN.findall(text.lower()))} "


def checked_quote(words: str, given: str, page: str) -> str:
    """The quote when it stands in one piece of ``given`` and in ``page``, else ``""``: nothing
    joined across a cut or a dropped paragraph passes."""
    words = words.strip()
    if len(words) >= _CUT_QUOTE_CHARS:
        words = words.rsplit(None, 1)[0]
    found = _plain_words(words)
    if sum(1 for w in found.split() if w[0].isalnum()) < MIN_QUOTE_WORDS:
        return ""
    in_piece = any(found in _plain_words(piece) for piece in given.split(_GAP.strip()))
    return words if in_piece and found in _plain_words(page) else ""


def link_address(url: str) -> str | None:
    """``url`` as it may stand in a Markdown link, or ``None`` when it may not be linked."""
    try:
        parts = urlsplit(url)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            return None
        if parts.username is not None or parts.password is not None:
            return None
    except ValueError:
        return None
    # Spaces, control characters, brackets and whatever is not ASCII are percent-encoded.
    address = quote(url, safe="!#$%&'*+,-./:;=?@_~")
    return address if len(address) <= MAX_ADDRESS_CHARS else None


def _line(text: str) -> str:
    """A stranger's words on one line, with no Markdown, no coded characters and no link."""
    return AUTOLINK.sub("\u200b", shown(" ".join(text.split())))


@dataclass(frozen=True)
class Page:
    url: str  # link_address(url) is not None
    title: str
    site: str


@dataclass(frozen=True)
class Cited:
    text: str
    pages: tuple[int, ...]  # places in the list of pages


@dataclass(frozen=True)
class Section:
    question: str
    sentences: tuple[Cited, ...]
    listed: bool = False  # the checked facts themselves, one line each


def _compose(
    labels: tuple[str, str, str],
    summary: list[Cited],
    sections: list[Section],
    missing: list[str],
    pages: list[Page],
) -> str:
    order: dict[int, int] = {}  # page -> its number, given at first use

    def cited(sentence: Cited) -> str:
        links = ""
        for page in sentence.pages:
            number = order.setdefault(page, len(order) + 1)
            links += f"[{number}]({link_address(pages[page].url)})"
        return f"{_line(sentence.text)} {links}"

    blocks = []
    if summary:
        blocks.append(" ".join(cited(s) for s in summary))
    for section in sections:
        lines = [cited(s) for s in section.sentences]
        body = "\n".join(f"- {line}" for line in lines) if section.listed else " ".join(lines)
        blocks.append(f"### {_line(section.question)}\n{body}")
    missing_title, sources_title, footer = labels
    if missing:
        blocks.append(f"### {missing_title}\n" + "\n".join(f"- {_line(q)}" for q in missing))
    sources = [
        f"{number}. [{_line(pages[page].title) or _line(pages[page].site)}]"
        f"({link_address(pages[page].url)}), {_line(pages[page].site)}"
        for page, number in order.items()
    ]
    blocks.append(f"### {sources_title}\n" + "\n".join(sources))
    blocks.append(footer)
    return "\n\n".join(blocks)


def report(
    language: str,
    summary: list[Cited],
    sections: list[Section],
    missing: list[str],
    pages: list[Page],
) -> str:
    """The report. When it is too long, sections are left out from the end."""
    labels = _LABELS.get(language, _LABELS["en"])
    kept = len(sections)
    while True:
        text = _compose(labels, summary, sections[:kept], missing, pages)
        if len(text) <= MAX_REPORT_CHARS or kept == 0:
            return text
        kept -= 1
