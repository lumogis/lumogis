# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
""" "Put milk on the shopping list", recognised from the member's own message (LUM-1198).

English and German word rules, no model, no I/O (ADR 431; the style of
``services/asked_documents.py``). The **whole** message must be the command, the items are copied
from it and nothing else is ever looked at, so no text from a mail, a document or a web page can
take part. A message that is not clearly a command is an ordinary turn.

Linear on purpose: the message is capped, whitespace is collapsed first, the verb and the list
are anchored to the two ends, and no quantifier is nested without a bound.

The sentences Core answers with are here too, so the check for "Core answered about an add
earlier in this chat" reads the same words that are written.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

MAX_MESSAGE_CHARS = 300
MAX_ITEMS = 10
MAX_ITEM_CHARS = 200


@dataclass(frozen=True)
class Command:
    items: tuple[str, ...]
    list_name: str


_LEADING = re.compile(r"^(?:please|bitte|hey|lumogis)\b[ ,!:]*", re.IGNORECASE)
_ASKING = re.compile(r"^(?:(?:can|could|would) you|kannst du)\b[ ,]*", re.IGNORECASE)
_TRAILING_PLEASE = re.compile(r"[ ,]+(?:please|bitte)$", re.IGNORECASE)
# "to do list" is one name; unhyphenated, its "to" would read as "... to the list".
_TO_DO = re.compile(r"\bto do(?= list\b)", re.IGNORECASE)

_EN_VERB = r"(?:put|add|write|stick)"
_EN_PREP = r"(?:on to|onto|on|to)"
_NAME = r"(?P<name>[^ ,;:]+(?: [^ ,;:]+){0,3})"
_EN_TAIL = re.compile(
    rf"^{_EN_VERB} (?P<items>.+) {_EN_PREP} (?:(?:the|our|my) )?{_NAME} list$", re.IGNORECASE
)
_EN_HEAD = re.compile(
    rf"^add to (?:(?:the|our|my) )?{_NAME} list ?: ?(?P<items>.+)$", re.IGNORECASE
)

_DE_VERB = r"(?:setze?|schreibe?|packe?|tue?|mache?)"
_DE_ARTICLE = r"(?:(?:die|unsere|meine|den|unseren|meinen) )?"
_DE_NAME = r"(?P<name>(?:[^ ,;:]+ ){0,3}[^ ,;:]*(?:liste|zettel))"
_DE_PUT = re.compile(
    rf"^{_DE_VERB} (?P<items>.+) auf {_DE_ARTICLE}{_DE_NAME}(?: drauf)?$", re.IGNORECASE
)
_DE_TO = r"(?:zur|zum|zu unserer|zu meiner|zu unserem|zu meinem)"
_DE_ADD = re.compile(rf"^(?:füge?|fuege?) (?P<items>.+) {_DE_TO} {_DE_NAME} hinzu$", re.IGNORECASE)
_DE_ASKED = re.compile(
    rf"^(?P<items>.+) auf {_DE_ARTICLE}{_DE_NAME} (?:setzen|schreiben|packen|tun|machen)$",
    re.IGNORECASE,
)
_DE_ASKED_ADD = re.compile(
    rf"^(?P<items>.+) {_DE_TO} {_DE_NAME} (?:hinzufügen|hinzufuegen)$", re.IGNORECASE
)

#: A list name may not start with one of these: "add milk to the list" names no list.
_NOT_A_NAME = frozenset(
    "the our my a an this that these those your his her their its another some "
    "die der das den dem ein eine einen einem einer diese dieser diesen diesem jede jeden".split()
)
_BARE_NAMES = frozenset(("liste", "zettel"))
_PARTICLES = frozenset("some also please bitte mal noch auch mir uns etwas".split())
_TRAILING_PARTICLES = frozenset("bitte please auch noch also too mit".split())
#: An item that starts with one of these points at something else in the chat.
_POINTING = frozenset(
    "it this that these those them everything all dies diese dieses diesen diesem "
    "sie es alles both beides what was your ingredients zutaten".split()
)
_POINTING_STARTS = (
    "the above",
    "the missing",
    "the ingredients",
    "the rest",
    "die zutaten",
    "den rest",
)
_OF_THEM = re.compile(r"\bof (?:them|these|those)\b", re.IGNORECASE)
#: "das Brot" is an item; "das", "das alles", "die da" and "den hier" point.
_GERMAN_POINTERS = frozenset(("das", "die", "den"))
_AFTER_A_POINTER = frozenset(("alles", "da", "hier"))
_ARTICLES = frozenset(("the", "die", "der", "das", "den"))
_SECOND_LIST = re.compile(
    r"\b(?:on|onto|to)\b.*\blist\b|\bauf\b.*(?:liste|zettel)\b", re.IGNORECASE
)
_COMMA = re.compile(r"(?<![0-9]),|,(?![0-9])|;")
_LAST_AND = re.compile(r" (?:and|und) ", re.IGNORECASE)
_LEADING_AND = re.compile(r"^(?:and|und) ", re.IGNORECASE)


def _bare(text: str) -> tuple[str, bool] | None:
    """The message without "please", "can you" and the closing mark, and whether it asked."""
    asked = False
    while True:
        found = _LEADING.match(text)
        if found is None:
            found = _ASKING.match(text)
            asked = asked or found is not None
        if found is None:
            break
        text = text[found.end() :]
    if text.endswith("?"):
        if not asked:
            return None
        text = text[:-1]
    text = _TRAILING_PLEASE.sub("", text.rstrip(" .!")).rstrip(" .!,")
    return text, asked


def _unfilled(part: str) -> str:
    """One item without the "please", "noch" and the like at either end."""
    words = part.split()
    while words and words[0].lower().strip(".!") in _PARTICLES:
        words.pop(0)
    while words and words[-1].lower().strip(".!") in _TRAILING_PARTICLES:
        words.pop()
    return " ".join(words)


def _split_items(text: str) -> list[str]:
    parts = [p for p in map(_unfilled, _COMMA.split(text)) if p]
    if len(parts) > 1:  # "milk, eggs and bread": only a list with a comma splits at "and"
        last = _LEADING_AND.sub("", parts.pop())
        cuts = list(_LAST_AND.finditer(last))
        if cuts:
            parts += [last[: cuts[-1].start()], last[cuts[-1].end() :]]
        else:
            parts.append(last)
    return [p for p in map(_unfilled, parts) if p]


def _points(phrase: str) -> bool:
    low = phrase.lower()
    words = low.split(" ")
    if words[0] in _GERMAN_POINTERS and (len(words) == 1 or words[1] in _AFTER_A_POINTER):
        return True
    return (
        words[0] in _POINTING
        or any(low == s or low.startswith(s + " ") for s in _POINTING_STARTS)
        or _OF_THEM.search(low) is not None
    )


def _points_elsewhere(item: str) -> bool:
    """Does the item, or what follows an "and" left inside it, point at something else?"""
    return any(_points(p) for p in map(_unfilled, _LAST_AND.split(item)) if p)


def _without_article(item: str) -> str:
    """ "the milk" is "milk", so it matches the "milk" already on the list."""
    first, _, rest = item.partition(" ")
    return rest if rest and first.lower() in _ARTICLES else item


# An item that names where the things are is no thing (LUM-1212): the chat's action step reads
# the source and shows a card instead.
_SOURCE_WORD = (
    r"(?:(?:letter|(?:e-?)?mail|invoice|(?-i:bill)|quote|form|notice|manual|document|file|note|list|pdf|flyer|leaflet)s?|"
    r"\w*(?:brief|rechnung|angebot|formular|anleitung|dokument|datei|notiz)(?:e|en|es|s|n)?)\b"
)
_NAMES_A_SOURCE = re.compile(
    # A recipe book, card or box is a thing.
    r"\bingredients\b|\brecipes?\b(?![- ](?:book|card|box)(?:es|s)?\b)|"
    r"\w*(?:rezept(?:e|en|es|s)?|zutaten)\b|"
    # "from the letter", not "a box of note paper" or "a card for Bill".
    rf"\b(?:from|in|aus) (?:\S+ ){{1,3}}?{_SOURCE_WORD}|"
    rf"\b(?:vom|im|von der|in der) (?:\S+ ){{0,3}}?{_SOURCE_WORD}|"
    r"\b(?:from|aus) (?:e-?mail|letter|invoice)s?$|"
    r"^(?:(?:the|a|some|my|our|die|das|den|meine|unsere) )?"
    r"(?:things|stuff|items|tasks|sachen|dinge)"
    r" (?:\S+ )*?(?:from|for|in|aus|für|vom)\b",
    re.IGNORECASE,
)


def parse(message: str) -> Command | None:
    """The command the whole message is, or ``None`` for an ordinary turn."""
    text = message.strip()
    if not text or len(text) > MAX_MESSAGE_CHARS or len(text.splitlines()) > 1:
        return None
    bare = _bare(" ".join(text.split()))
    if bare is None:
        return None
    text, asked = bare
    text = _TO_DO.sub("to-do", text)
    patterns = [_EN_TAIL, _EN_HEAD, _DE_PUT, _DE_ADD]
    if asked:
        patterns += [_DE_ASKED, _DE_ASKED_ADD]
    found = next((m for m in (p.match(text) for p in patterns) if m), None)
    if found is None:
        return None
    name = found["name"].strip()
    if name.split(" ", 1)[0].lower() in _NOT_A_NAME or name.lower() in _BARE_NAMES:
        return None
    if _SECOND_LIST.search(found["items"]):
        return None
    items = _split_items(found["items"])
    if not items or len(items) > MAX_ITEMS:
        return None
    if any(len(i) > MAX_ITEM_CHARS or _points_elsewhere(i) for i in items):
        return None
    if any(_NAMES_A_SOURCE.search(i) for i in items):
        return None
    return Command(tuple(map(_without_article, items)), name)


# -- "this chat has added before", or the message wanted to --------------------------------

_ADD_VERB = re.compile(
    r"\b(?:add|put|write|stick|setze?n?|schreib(?:e|en)?|packe?n?|tue?n?|mache?n?"
    r"|füge?n?|fuege?n?|hinzufügen|hinzufuegen)\b",
    re.IGNORECASE,
)
_LIST_WORD = re.compile(
    r"(?:shopping|grocery|to[- ]?do|task) list"
    r"|(?:einkaufs|aufgaben|to[- ]?do[- ]?)(?:liste|zettel)",
    re.IGNORECASE,
)
#: How each answer Core gives to a list command begins.
_ADD_ANSWER = re.compile(
    r"^(?:Added “[^\n]*?” to "
    r"|“[^\n]*?” (?:is|are) already on "
    r"|“[^\n]*?” (?:was|were) not added to "
    r"|Home Assistant didn't answer in time\. “[^\n]*?” may be on the list: "
    r"|Which list do you mean: )"
)


def mentions_add(message: str) -> bool:
    """An adding verb beside a shopping or to-do list: it may have meant to add."""
    return bool(_LIST_WORD.search(message) and _ADD_VERB.search(message))


def is_add_answer(text: str) -> bool:
    """Is this one of Core's own answers to a list command, also one that added nothing?

    After "Which list do you mean?" a bare "Groceries" is an ordinary turn, and the model must
    not claim an add there either.
    """
    fixed = (UNREACHABLE, READ_ONLY, NO_SUCH_LIST, UNEXPECTED)
    return text.startswith(fixed) or bool(_ADD_ANSWER.match(text))


# -- what Core answers ----------------------------------------------------------------------

_MARKDOWN = re.compile(r"([\\`*_\[\]<>~|])")

UNREACHABLE = "I couldn't reach Home Assistant, so nothing was added."
READ_ONLY = "Lumogis can't add to that list."
NO_SUCH_LIST = "There is no such list in Home Assistant."
UNEXPECTED = "Something went wrong, so check the list before you add it again."


def plain(text: str) -> str:
    """Item text and list names as plain words, not Markdown."""
    return _MARKDOWN.sub(r"\\\1", text)


def _quoted(items: Sequence[str]) -> str:
    return ", ".join(f"“{plain(i)}”" for i in items)


def which_list(list_names: Sequence[str]) -> str:
    named = [plain(n) for n in list_names]
    choice = ", ".join(named[:-1]) + f" or {named[-1]}"
    return f"Which list do you mean: {choice}? Say it with the list's name."


def no_such_list(list_names: Sequence[str]) -> str:
    if not list_names:
        return NO_SUCH_LIST
    return f"{NO_SUCH_LIST} Your lists are: {', '.join(plain(n) for n in list_names)}."


def add_answer(
    list_name: str,
    added: Sequence[str],
    already: Sequence[str],
    not_sent: Sequence[str] = (),
    unclear: str | None = None,
) -> str:
    """What was added, then what was not, then what is unclear, each named."""
    name = plain(list_name)
    out = []
    if added:
        out.append(f"Added {_quoted(added)} to {name}.")
    if already:
        verb = "is" if len(already) == 1 else "are"
        where = "it" if added else name
        out.append(f"{_quoted(already)} {verb} already on {where}.")
    if not_sent:
        verb = "was" if len(not_sent) == 1 else "were"
        out.append(f"{_quoted(not_sent)} {verb} not added to {name}.")
    if unclear is not None:
        out.append(
            f"Home Assistant didn't answer in time. {_quoted([unclear])} may be on the list: "
            "check before you add it again."
        )
    return " ".join(out)
