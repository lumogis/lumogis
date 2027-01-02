# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A chat sentence to a reminder draft, in English and German (LUM-1143). Pure: no I/O.

Code reads the sentence, not a model: a date is closed grammar, and patterns are instant and
the same with every model. The order of work:

1. is it a request for a reminder (or for the list of them)?
2. is it one that a clock cannot do ("when I get home")?
3. take the schedule words out, one small pattern at a time; what is left is the text.

A wrong reading must never look certain: when any word about time is left in the text, or two
of them disagree, the draft is ``unsure``.

Patterns see a lower-cased copy of the sentence of the same length, so a match's position is
a position in what the member wrote. A part that has been read is blanked there. A part that
was read but then not used (a second day or time) goes back into the text.
"""

from __future__ import annotations

import re
from calendar import monthrange
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import replace
from datetime import date
from datetime import datetime
from datetime import time
from datetime import timedelta
from datetime import timezone
from typing import Literal

from services.schedule_times import WEEKDAY_KEYS
from services.schedule_times import Repeat
from services.schedule_times import first_listed_day

MAX_SENTENCE = 500
MAX_MANAGE = 120

_BLANK = "\x00"


@dataclass(frozen=True)
class Draft:
    text: str
    date: date
    time: time
    repeat: Repeat
    every: int
    weekdays: tuple[str, ...]  # "mon" ... "sun"; only for weeks
    time_said: bool
    day_said: bool
    unsure: bool


@dataclass(frozen=True)
class Reading:
    #: "unsupported" is a repeat that a schedule can't do ("every 3 hours").
    kind: Literal["draft", "cannot", "unsupported", "manage"]
    draft: Draft | None = None


def _re(pattern: str) -> re.Pattern[str]:
    """Compile; an umlaut in the pattern also matches the spellings without it."""
    for letter, spellings in (("ä", "ä|ae|a"), ("ö", "ö|oe|o"), ("ü", "ü|ue|u"), ("ß", "ß|ss")):
        pattern = pattern.replace(letter, f"(?:{spellings})")
    return re.compile(pattern)


def plain(word: str) -> str:
    """A matched German word without umlauts, to look it up in a table."""
    for letter, ascii_ in (("ä", "a"), ("ö", "o"), ("ü", "u"), ("ß", "ss")):
        word = word.replace(letter, ascii_)
    return word.replace("ae", "a").replace("oe", "o").replace("ue", "u")


def _fold(text: str) -> str:
    """Lower case without changing any position."""
    low = "".join(c.lower() if len(c.lower()) == 1 else c for c in text)
    return low.replace("’", "'")


# ── words and numbers ────────────────────────────────────────────────────────

_NUMBERS = {
    "a couple of": 2, "a couple": 2, "a": 1, "an": 1, "one": 1, "two": 2, "three": 3,
    "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "twenty five": 25,
    "twenty-five": 25, "thirty": 30, "forty five": 45, "forty-five": 45, "forty": 40,
    "ninety": 90, "ner": 1, "vierzig": 40,
    "ein paar": 2, "einem": 1, "einer": 1, "einen": 1, "eine": 1, "eins": 1, "ein": 1,
    "zwei": 2, "drei": 3, "vier": 4, "funf": 5, "sechs": 6, "sieben": 7, "acht": 8,
    "neun": 9, "zehn": 10, "elf": 11, "zwolf": 12, "funfzehn": 15, "zwanzig": 20,
    "dreissig": 30, "funfundvierzig": 45, "anderthalb": 1.5, "eineinhalb": 1.5,
}  # fmt: skip
_NUM = (
    r"\d{1,3}|a couple of|a couple|an?|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|fifteen|twenty[ -]five|twenty|thirty|forty[ -]five|forty|ninety|ein paar|"
    r"ner|vierzig|einem|einer|einen|eine|eins|ein|zwei|drei|vier|fünfundvierzig|fünfzehn|fünf|sechs|"
    r"sieben|acht|neun|zehn|elf|zwölf|zwanzig|dreißig|anderthalb|eineinhalb"
)
_HOUR = (
    r"\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"eins|zwei|drei|vier|fünf|sechs|sieben|acht|neun|zehn|elf|zwölf"
)


def _number(word: str) -> float:
    """A whole number, but for "anderthalb"."""
    return int(word) if word.isdigit() else _NUMBERS[plain(word)]


#: How many in "every other day", "every 3rd month", "alle drei Jahre".
_COUNT = (
    r"other|second|third|fourth|(?:zweite|dritte|vierte)[nsr]?|\d{1,3}(?:st|nd|rd|th|\.)|" + _NUM
)
_COUNT_WORDS = {"oth": 2, "sec": 2, "zwe": 2, "thi": 3, "dri": 3, "fou": 4, "vie": 4}


def _count(word: str | None) -> int | None:
    """The number of a rhythm from 1 to 52; ``None`` when no whole number is said ("a
    couple", "ein paar", "anderthalb")."""
    if word is None:
        return 1
    if word.startswith(("other", "second", "third", "fourth", "zweite", "dritte", "vierte")):
        return _COUNT_WORDS[word[:3]]
    if word[0].isdigit():
        n = int(re.match(r"\d+", word)[0])
        if not word.isdigit() and n < 2:  # "every 1st" is a date
            return None
    elif "couple" in word or "paar" in word:
        return None
    else:
        n = _number(word)
    return int(n) if n == int(n) and 1 <= n <= 52 else None


_ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6,
    "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10, "fifteenth": 15,
    "twentieth": 20, "last day": 31, "ersten": 1, "zweiten": 2, "dritten": 3,
    "vierten": 4, "funften": 5, "zehnten": 10, "funfzehnten": 15, "letzten tag": 31,
}  # fmt: skip
_ORDINAL = (
    r"\d{1,2}(?:st|nd|rd|th|\.)?|first|second|third|fourth|fifth|sixth|seventh|eighth|"
    r"ninth|tenth|fifteenth|twentieth|last day|ersten|zweiten|dritten|vierten|fünften|"
    r"zehnten|fünfzehnten|letzten tag"
)


def _ordinal(word: str) -> int:
    if word[0].isdigit():
        return int(re.match(r"\d+", word)[0])
    return _ORDINALS[plain(word)]


MONTHS = {
    "january": 1, "februar": 2, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8, "september": 9, "october": 10,
    "november": 11, "december": 12, "januar": 1, "janner": 1, "marz": 3, "mai": 5,
    "juni": 6, "juli": 7, "oktober": 10, "dezember": 12, "jan": 1, "feb": 2, "mar": 3,
    "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sept": 9, "sep": 9, "oct": 10, "okt": 10,
    "nov": 11, "dec": 12, "dez": 12,
}  # fmt: skip
MONTH = (
    r"(?:january|februar|february|march|april|may|june|july|august|september|october|"
    r"november|december|januar|jänner|märz|mai|juni|juli|oktober|dezember|jan|feb|mar|apr|"
    r"jun|jul|aug|sept|sep|oct|okt|nov|dec|dez)(?![^\W\d_])"
)

_DAY_PREFIXES = {
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
    "die": 1, "mit": 2, "don": 3, "fre": 4, "sam": 5, "son": 6, "wen": 2,
    "mo": 0, "di": 1, "mi": 2, "do": 3, "fr": 4, "sa": 5, "so": 6,
}  # fmt: skip
_DAY = (
    r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|montag|dienstag|mittwoch|"
    r"donnerstag|freitag|samstag|sonnabend|sonntag|wensday|wednsday)"
)
#: Short forms, read only behind "on", "next", "every" and the like.
_SHORT_DAY = r"(?:mon|tues|tue|weds|wed|thurs|thur|thu|fri|sat|sun)"
#: German short forms, read only behind "am", "jeden" and "nächsten".
_GERMAN_SHORT_DAY = r"(?:mo|di|mi|do|fr|sa|so)"


def _weekday(word: str) -> int:
    return 5 if word.startswith("sonnabend") else _DAY_PREFIXES[word[:3]]


#: Hour suggested for a part of the day.
_PARTS = {"morning": 9, "noon": 12, "afternoon": 15, "evening": 19, "night": 20}
#: The hours each part of the day covers; a time outside them contradicts it.
_PART_HOURS = {
    "morning": range(0, 13), "noon": range(11, 15), "afternoon": range(12, 19),
    "evening": range(16, 24), "night": (*range(18, 24), *range(0, 6)),
}  # fmt: skip
_PART = (
    r"(?:morning|lunch ?time|afternoon|arvo|evening|night|morgen|früh|vormittag|nachmittag|"
    r"mittag|abend|nacht)"
)


#: For readers of their own (``services.automation_words``).
PART_HOURS = _PART_HOURS


def _part(word: str) -> str:
    spelled = plain(word).replace(" ", "")
    return {
        "morning": "morning", "morgen": "morning", "fruh": "morning", "vormittag": "morning",
        "lunchtime": "noon", "mittag": "noon", "nachmittag": "afternoon",
        "afternoon": "afternoon", "arvo": "afternoon", "evening": "evening", "abend": "evening",
        "night": "night", "nacht": "night",
    }[spelled.removesuffix("s")]  # fmt: skip


# ── is it a request? ─────────────────────────────────────────────────────────

_POLITE = _re(
    r"(?:(?:hey|hi|hello|hallo|ok|okay|so|please|pls|plz|bitte|lumogis|can you|could you|"
    r"would you|will you|i need you to|i want you to|i'd like you to|"
    r"kannst du|kanst du|könntest du|würdest du)\b[ ,!]*)*"
)
_HEADS = {
    "en": _re(
        r"\b(?:remind (?:me|us)|set(?: me)?(?: up)?(?: an?)?(?: (?P<rep>daily|weekly|monthly|"
        r"yearly))? reminder|(?:give me|add|create) a reminder|give (?:me|us) a nudge|"
        r"(?:don'?t|do not) let (?:me|us) forget|"
        r"i (?:need|want) a(?: (?P<rep2>daily|weekly|monthly|yearly))? reminder)\b|"
        r"^reminder\b"  # "reminder tmrw 6am ...", "reminder: ..."
    ),
    "de": _re(
        r"\b(?:erinn?ere? (?:mich|uns)|erinn?erst du (?:mich|uns)|"
        r"(?:stelle?|setze?|mach) (?:mir )?(?:bitte )?eine (?:erinnerung|terminerinnerung)|"
        r"lass(?: bitte)? (?:mich|uns)(?: bitte)? nicht (?:zu )?vergessen)\b|"
        # "Freitag um 9 erinnern, dass ...": only with a schedule before it.
        r"(?<!\bzu )\berinn?ern(?=,? (?:dass|daran|an)\b)"
    ),
}
#: "Remind me" needs "to" or the like after it when no time is named; these do not.
_ALWAYS_A_REQUEST = _re(r"reminder|forget|erinnerung|nicht (?:zu )?vergessen")
#: "A reminder" is also a thing ("a reminder email template"): what may follow it.
_AFTER_NOUN = _re(
    r"(?:(?:please|bitte) )?(?:to(?! (?:the|my|this|a|an|our|your|his|her|their)\b)|for|that|"
    r"about|an|auf|für|zu|daran|dass|um)\b|[,.:;!?–\"'„“”‚‘«»-]"
)
# "Kannst du mich morgen daran erinnern, ..." and "... mir eine Erinnerung stellen": the verb
# comes last. (who is asked, the verb, whether a time has to be named)
_GERMAN_ASK = _re(r"\b(?:kannst du|kanst du|könntest du|würdest du)\b")
_GERMAN_VERB_LAST = [
    (_re(r"^mich\b"), _re(r"\berinn?ern\b"), False),
    (_re(r"^mir (?:bitte )?eine erinnerung\b"), _re(r"\b(?:stellen|setzen|machen)\b"), False),
    (_re(r"^(?:mir|uns)\b"), _re(r"\bbescheid (?:sagen|geben)\b"), True),
]
# Other German ways: (how it begins, the verb further on, whether a time has to be named)
_GERMAN_OTHER = [
    (
        _re(r"vergiss (?:bitte )?nicht,? (?:bitte )?(?=mich\b)mich\b"),
        _re(r"(?:\b(?:daran|dran) )?\bzu erinn?ern\b"),
        False,
    ),
    (_re(r"(?:sag|sage|gib) (?:mir|uns)\b"), _re(r"\bbescheid\b"), True),
    # "Ich möchte am 1. an die Miete erinnert werden", but not "... nicht erinnert werden"
    (
        _re(r"ich (?:möchte|will)\b(?![^.!?]*\b(?:nicht|nie|niemals|keine)\b)"),
        _re(r"\berinnert werden\b"),
        True,
    ),
    (
        _re(r"ich brauche\b"),
        _re(r"\beine erinnerung\b(?=$|[,:.!]| (?:an|am|um|in|zu|für|dass|daran)\b)"),
        True,
    ),
]
#: "... an den Müll, bitte erinnern", unless it is about somebody's memory. "... um Tom an
#: das Treffen zu erinnern" is what a text is for.
_GERMAN_AT_END = _re(r"(?:,? ?\bbitte)?(?: (?:daran|dran))?(?: bitte)?(?<!\bzu) erinn?ern[ .!]*$")
_ABOUT_MEMORY = _re(r"\b(?:mich|sich|dich|uns|nicht|kann|können|ich|wir)\b|\?")
#: A clause before the request that begins like this asks something: "Is the shop open ...?"
_GREETING = _re(r"(?:(?:hey|hi|hello|hallo|ok|okay|so|please|pls|plz|bitte|lumogis)\b[ ,!]*)*")
_ASKS_FIRST = {
    "en": _re(
        r"(?:is|are|am|was|were|do|does|did|has|have(?! to\b)|can|could|will|would|should|shall|"
        r"what|who|where|how|why|which|whether)\b"
    ),
    "de": _re(
        r"(?:ist|sind|war|waren|hat|haben|hast|kommt|kommen|gibt|geht|kann|kannst|wird|werden|"
        r"darf|weißt|was|wann|wie|wer|wo|wohin|woher|warum|ob|welche[rsn]?)\b"
    ),
}
#: "..., can you remind me?" asks for the reminder and nothing else.
_ONLY_ASKS_FOR_IT = _re(
    r"[,.;] *(?:(?:can|could) you (?:please )?remind (?:me|us)(?: please)?|"
    r"erinn?erst du (?:mich|uns)(?: (?:bitte|daran|dran))*) *\?$"
)
#: "Dentist on Friday, please remind me": nothing but these follows the request.
_ONLY_POLITE = {"", "please", "pls", "plz", "bitte", "dran", "daran", "bitte dran", "bitte daran"}
#: "..., can you please": what may stand between a clause and the request after it.
_ASKING = _re(r"(?:\b(?:can you|could you|would you|will you|please|pls|plz|bitte)\b[ ,]*)+$")
_ENDS_A_CLAUSE = _re(
    r"(?:[,.;]|\b(?:please|pls|plz|bitte))(?: (?:can you|could you|would you|will you|please|"
    r"pls|plz|bitte))* *$"
)
#: Words that say nothing beside a schedule.
_SMALL = _re(
    r"\b(?:please|pls|plz|bitte|and|und|then|dann|davor|vorher|daran|dran|beforehand|"
    r"starting|beginning|ab|beginnend)\b"
)
#: Words that begin a schedule: "starting Monday", "ab morgen".
_STARTS = _re(r"\b(?:starting|beginning|ab|beginnend)\b")

_MANAGE = [
    _re(p)
    for p in (
        r"(?:show|list|see|open)(?: me)?(?: (?:my|the|all my|all))? reminders",
        r"(?:what|which) reminders (?:do i have|have i got|are there)",
        r"what (?:are|'?s in) my reminders",
        r"(?:change|move|edit|pause|stop|cancel|delete|remove)"
        r" (?:my|the|a|all my) reminders?(?: (?:about|for|to) .+)?",
        r"zeige?(?: mir)? (?:meine |alle |alle meine |die )?erinnerungen(?: an)?",
        r"welche erinnerungen (?:habe ich|gibt es)",
        r"(?:ändere|verschiebe|pausiere|stoppe|lösche|entferne)"
        r" (?:meine|die|alle|alle meine) erinnerung(?:en)?(?: (?:an|für|zum|zur) .+)?",
    )
]

_CONDITION = _re(r"(when|whenever|if|once|as soon as|wenn|sobald|falls) ")
#: "... of what happened", "... about what we said", "... about the trip we took": the past.
_LOOKING_BACK = _re(
    r"(?:of|about|über|an) (?:(?:das,? )?(?:what|who|where|how|why|which|was|wann|wie|wer|wem|"
    r"wen|wo|wohin|woher|warum)\b|"
    r"(?:our|the|that)\b[^,.!?]{0,60}?\bwe\b(?!'re|'ll| are| will| need| have to| should|"
    r" must| can| have(?! (?:had|been|got|made|done|seen|\w+(?:ed|en))\b)))"
)
_QUESTION = _re(
    r"(?:what|who|where|how|why|which|whether|was|wann|wie|wer|wem|wen|wo|wohin|woher|ob|warum|"
    r"welche[rsn]?)\b"
)
_BE_DO_HAVE = _re(
    r"(?:is|are|was|were|am|do|does|did|has|have|had|ist|sind|war|waren|hat|hatte|haben)\b"
)
_SUBJECT = _re(
    r"(?:i|i'm|i'?ve|we|you|he|she|it|it's|they|the|my|our|your|his|her|their|there|this|that|"
    r"someone|somebody|ich|wir|du|er|sie|es|der|die|das|mein[er]?|unser[e]?|jemand)\b"
)


def _manage(sentence: str) -> bool:
    if len(sentence) > MAX_MANAGE:
        return False
    low = _fold(sentence).rstrip(" .!?")
    low = low[_POLITE.match(low).end() :].removesuffix(" please").removesuffix(" bitte")
    low = low.rstrip(" ,")
    return any(p.fullmatch(low) for p in _MANAGE)


@dataclass(frozen=True)
class _Request:
    lang: str
    before: str  # what stands before "remind me": only a schedule may
    after: str
    plain: bool  # a request also without a schedule
    needs_time: bool = False  # only a request when a schedule is read
    noun: bool = False  # "a reminder": may be a thing and no request
    at_end: bool = False  # the request follows what it is about
    head: str = ""  # the words of the request
    rep: str = ""  # "daily" of "set a daily reminder", put in front of ``after``


def _verb_last(sentence: str, start: int, head: re.Match[str], verb: re.Pattern[str]) -> str | None:
    """What stands between and around "mich ... erinnern", or ``None`` without the verb."""
    low = _fold(sentence)[start:]
    v = verb.search(low, head.end())
    if not v:
        return None
    rest = sentence[start:]
    return rest[head.end() : v.start()] + rest[v.end() :]


def _find_german(sentence: str, start: int) -> _Request | None:
    low = _fold(sentence)
    if _GERMAN_ASK.search(low[:start]):
        for head, verb, needs_time in _GERMAN_VERB_LAST:
            h = head.match(low[start:])
            after = _verb_last(sentence, start, h, verb) if h else None
            if after is not None:
                return _Request("de", "", after, True, needs_time)
    for head, verb, needs_time in _GERMAN_OTHER:
        h = head.match(low[start:])
        after = _verb_last(sentence, start, h, verb) if h else None
        if after is not None:
            return _Request("de", "", after, True, needs_time)
    return None


def _find_request(sentence: str) -> _Request | None:
    low = _fold(sentence)
    start = _POLITE.match(low).end()
    rest = low[start:]
    if german := _find_german(sentence, start):
        return german
    found = [(m.start(), lang, m) for lang, p in _HEADS.items() if (m := p.search(rest))]
    if not found:
        end = _GERMAN_AT_END.search(rest)
        if end and not _ABOUT_MEMORY.search(rest):
            body = sentence[start : start + end.start()]
            return _Request("de", "", body, True, needs_time=True, at_end=True)
        return None
    _, lang, m = min(found, key=lambda f: f[0])
    before, after = sentence[start : start + m.start()], sentence[start + m.end() :]
    tail = " ".join(_fold(after).replace(",", " ").strip(" .!?").split())
    if tail in _ONLY_POLITE and _ENDS_A_CLAUSE.search(_fold(before)):
        body = before[: len(_ASKING.sub("", _fold(before)))].rstrip(" ,;")
        return _Request(lang, "", body, True, needs_time=True, at_end=True)
    # "Erinnerst du mich ... an ...?" at the start needs a time; a bare "erinnern" one before it.
    if re.match(r"erinn?erst", m[0]):
        if before or not re.search(r"\b(?:an|ans|daran|dran)\b", _fold(after)):
            return None
        return _Request(lang, "", after, True, needs_time=True)
    if re.fullmatch(r"erinn?ern", m[0]) and not before:
        return None
    every = m.groupdict().get("rep") or m.groupdict().get("rep2") or ""
    if every:  # "set a daily reminder": the word is part of the schedule
        after = f" {every}{after}"
    noun = m[0].endswith(("reminder", "erinnerung"))
    plain = bool(_ALWAYS_A_REQUEST.search(m[0]))
    nudge = m[0].endswith("nudge")
    return _Request(lang, before, after, plain, needs_time=nudge, noun=noun, head=m[0], rep=every)


_CONNECTOR = _re(
    r"[ ,:-]*(?:(?:please|bitte|again|nochmal|noch mal)\b[ ,]*)*"
    r"(?:to|that|an|ans|daran|dran|dass)\b"
)
#: A time said in a way that is not understood ("every few days") is still a request.
_TIME_FIRST = _re(
    r"(?:every|each|on|in|at|next|later|sometime|end|before|after|\d|um|am|im|jeden|jede|"
    r"jedes|alle|später|nachher|irgendwann|a)\b"
)
#: A German sentence that ends on an infinitive with "zu" ("Milch zu kaufen", "anzurufen").
_ZU_INFINITIVE = _re(r"(?:\bzu \w+n|\b\w+zu\w+n)[ .!?]*$")


def _is_plain_request(request: _Request, masked: str) -> bool:
    """``masked`` is the part after "remind me" with the schedule blanked."""
    after = _fold(request.after)
    unscheduled = masked.lstrip(f" ,:{_BLANK}")  # "remind me next Monday to ..."
    return bool(
        request.plain
        or _CONNECTOR.match(unscheduled)
        or (request.lang == "de" and _ZU_INFINITIVE.search(after))
        or (_TIME_FIRST.match(unscheduled) and _speaks_of_time(unscheduled))
    )


# ── the schedule ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Clock:
    hour: int
    minute: int
    suffix: str | None = None  # "am", "pm", "24" (as written), None (could be either)
    bare: bool = True  # said as a number ("at 5"), not as "half past five"


#: A word before a match that makes it part of the text ("the 5 pm meeting").
_OWNERS = _re(
    r"\b(?:the|my|a|das|dem|den|der|die|zum|zur|about|regarding|über|wegen|von|last|"
    r"letzten|letzte|vergangenen|first|third|fourth|ersten|dritten|or|oder|before|after|until|"
    r"till|vor|from|ans)$"
)


class _Scan:
    """One sentence being read: ``low`` loses what has been understood."""

    def __init__(self, sentence: str, lang: str, year: int) -> None:
        self.low = _fold(sentence)
        self.lang = lang
        self.year = year  # this year: a date in an earlier one is no date
        self.ends: dict[int, int] = {}  # where the words at a finding's position end
        self.fixed: set[int] = set()  # findings that are always used
        self.doubt = False
        self.days: list[tuple[int, tuple]] = []  # (position, what kind of day)
        self.clocks: list[tuple[int, _Clock]] = []
        self.parts: list[tuple[int, str]] = []
        self.repeat: Repeat = "none"
        self.every = 1
        self.rhythm_at: int | None = None  # where a rhythm of days, months or years was said
        self.weekdays: set[int] = set()
        self.month_day: int | None = None
        self.month_day_at: int | None = None
        self.week_offset = 0  # "next week": 1
        self.week_offset_at = 0
        self.relative: tuple[int, timedelta] | None = None

    def take(self, pattern: str, handle: Callable[[re.Match[str]], object]) -> None:
        """Run ``handle`` on each match that is not part of the text, and blank it unless
        it returns False."""
        for m in _re(pattern).finditer(self.low):
            if _OWNERS.search(self.low[: m.start()].rstrip(f" {_BLANK}")):
                continue
            if self.low.startswith("'s", m.end()):
                continue
            if handle(m) is False:
                continue
            self.ends[m.start()] = m.end()
            self.low = self.low[: m.start()] + _BLANK * len(m[0]) + self.low[m.end() :]

    def add_day(self, pos: int, *kind: object) -> None:
        self.days.append((pos, kind))

    def add_part(self, pos: int, word: str) -> None:
        self.parts.append((pos, _part(word)))

    def add_clock(
        self, pos: int, hour: int, minute: int = 0, suffix: str | None = None, bare: bool = True
    ) -> bool:
        """Note a time as said; False when there is no such time."""
        if hour > 23 or minute > 59 or (suffix in ("am", "pm") and not 1 <= hour <= 12):
            return False
        self.clocks.append((pos, _Clock(hour, minute, suffix, bare)))
        return True

    def several(self) -> bool:
        """Every few days, months or years."""
        return self.every > 1 and self.repeat != "week"

    def set_repeat(self, repeat: Repeat, every: int = 1) -> bool:
        """False when a rhythm of several days, months or years was read already: it is not
        replaced, and the later words stay in the text to be checked."""
        if self.several() and (repeat, every) != (self.repeat, self.every):
            self.doubt = True
            return False
        # A second monthly, yearly or daily rhythm replaces the first: check which was meant.
        if self.repeat not in ("none", "week") and (repeat, every) != (self.repeat, self.every):
            self.doubt = True
        self.repeat, self.every = repeat, every
        return True


_EVERY = r"\b(?:every|each|jeden|jede|jedes|immer)"
_EACH = r"\b(?:every|each|alle|jeden|jede|jedes)"
_ONCE = r"(?:\bonce )?"
#: Parts of the day that a rhythm may count; nights are refused.
_DAY_PART = (
    r"morning|lunch ?time|afternoon|arvo|evening|morgen|früh|vormittag|nachmittag|mittag|abend"
)
#: "Every third day of the month" is a date and no rhythm.
_OF_MONTH = (
    r" (?:(?:of|in) (?:the|every|each|a) month|im monat|des monats|(?:jedes|jeden) monats)\b"
)
_QUARTERLY = (
    r"\bquarterly\b|\bvierteljährlich\b|"
    rf"\b(?:every|each) quarter\b(?![- ](?:hour|of an hour|(?:past|to|after) (?:\d|(?:{_HOUR})\b)))"
)
_HALF_YEARLY = (
    r"\bhalbjährlich\b|\b(?:every|each) half(?: a)?[ -]year\b|\b(?:jedes|alle) halben? jahre?\b"
)
#: "every month", "every 3 months", "quarterly"
_MONTHLY = (
    rf"(?:{_ONCE}{_EACH} (?:(?P<n>{_COUNT}) )?(?:months?|monate?n?)\b|"
    rf"\b(?:monthly|monatlich|once a month)\b|(?P<q>{_QUARTERLY})|(?P<h>{_HALF_YEARLY}))"
)
#: What stands before a number that is a time of day.
_A_TIME = _re(r"(?:\b(?:at|by|um|gegen|around|about|past|to|after|nach|vor|halb)|@) ?$|\d[:.]$")
_AND = r"(?:,? and |,? und | & |, ?)"
_DAY_LIST = rf"{_DAY}s?(?:{_AND}{_DAY}s?){{0,6}}"
_SHORT_LIST = rf"{_SHORT_DAY}(?:{_AND}{_SHORT_DAY}){{0,6}}"


def _take_repeats(s: _Scan) -> None:
    def weeks(every: int, days: str | None = None) -> bool:
        # "Alle drei Wochen samstags": the days don't undo the three.
        if not s.set_repeat("week", s.every if s.repeat == "week" and every == 1 else every):
            return False
        if days:
            s.weekdays |= {_weekday(d) for d in re.findall(rf"{_DAY}|\b{_SHORT_DAY}\b", days)}
        return True

    # "every other day", "alle 3 Tage", "jeden zweiten Abend". These and the rhythms of months
    # and years run first, so that no rule for one unit takes their words or replaces them.
    def every_n_days(m: re.Match[str]) -> object:
        every = _count(m["n"])
        if every is None or (not m["part"] and m["n"] in ("14", "fourteen", "vierzehn")):
            return False  # 14 days are two weeks, read below
        if not s.set_repeat("day", every):
            return False
        s.rhythm_at = m.start()
        if m["part"]:
            s.add_part(m.start(), m["part"])
            s.fixed.add(m.start())
        return True

    s.take(
        rf"{_ONCE}{_EACH} (?P<n>{_COUNT}) (?:days?|tage?n?|(?P<part>{_DAY_PART})s?)\b"
        rf"(?!{_OF_MONTH})",
        every_n_days,
    )

    def every_days(m: re.Match[str]) -> object:
        every = _count(m["n"])
        if every is None:
            return False
        return weeks(every, m["days"])

    nth = (
        r"(?P<n>other|second|2nd|third|3rd|fourth|4th|zweiten|zweite|dritten|dritte|"
        r"vierten|vierte)"
    )
    of_month = (
        r"(?:of )?(?:every|each|the) month|(?:of|in) every month|jedes monats|jeden monats|"
        # "of" or the genitive is needed: "at 9 every 3 months" is no 9th.
        rf"des monats|of (?:every|each) (?P<n>{_COUNT}) months?|"
        rf"(?:jedes|jeden) (?P<g>{_COUNT}) monats"
    )

    def months(m: re.Match[str]) -> int | None:
        g = m.groupdict()
        return 3 if g.get("q") else 6 if g.get("h") else _count(g.get("n") or g.get("g"))

    def every_months(m: re.Match[str]) -> bool:
        every = months(m)
        if every is None or not s.set_repeat("month", every):
            return False
        s.rhythm_at = m.start()
        return True

    # "on the 15th of every month", "every 3 months on the 1st", "am 15. jedes Monats"
    def monthly(m: re.Match[str]) -> object:
        # "At 9 every month" and "at 9:30 monthly" name a time, not the 9th or the 30th.
        bare = m["day"].isdigit() and m.start() == m.start("day")
        if bare and _A_TIME.search(s.low[: m.start()]):
            return False
        n = _ordinal(m["day"])
        if not 1 <= n <= 31 or not every_months(m):
            return False
        s.month_day, s.month_day_at = n, m.start()
        return True

    day_of = rf"(?P<day>{_ORDINAL})"
    s.take(
        rf"(?:\b(?:on|am|jeden) )?(?:\bthe )?\b{day_of}(?: day)? (?:{of_month}|monthly)\b", monthly
    )
    # Not the first half of a date ("am 1.4.", "on 15/3", "on 1 March"): the date rules read that.
    s.take(
        rf"{_MONTHLY},? (?:on|am|zum) (?:the )?{day_of}(?![\w:]|[./]\d|\.? (?:of )?{MONTH})",
        monthly,
    )
    s.take(
        rf"{_EVERY} (?P<day>\d{{1,2}}(?:st|nd|rd|th))"
        rf"(?! (?:{_DAY}|{MONTH}|(?:days?|weeks?|months?|years?|nights?|{_DAY_PART})s?\b))",
        monthly,
    )
    s.take(_MONTHLY, every_months)
    # "um 9 jedes Monats": the 9 is a time, and the rest is still the rhythm.
    s.take(r"(?<=\d )(?:jedes|jeden) monats\b", every_months)

    # A year's date stays in the sentence and is read as a date.
    def every_years(m: re.Match[str]) -> object:
        every = _count(m["n"])
        if every is None or not s.set_repeat("year", every):
            return False
        s.rhythm_at = m.start()
        return True

    s.take(
        rf"{_ONCE}{_EACH} (?:(?P<n>{_COUNT}) )?(?:years?|jahre?n?)\b|"
        r"\b(?:yearly|annually|once a year|jährlich)\b",
        every_years,
    )
    s.take(
        rf"\b(?:every|each|jeden)(?= (?:{MONTH} \d|\d{{1,2}}(?:st|nd|rd|th|\.)? (?:of )?"
        rf"{MONTH}))",
        lambda m: s.set_repeat("year"),
    )

    # weekdays of the working week, weekends
    s.take(
        r"(?:\b(?:every|each|on|jeden|an|immer) )?\b(?:weekdays?|work ?days?|working days?|"
        r"werktags?|werktagen|wochentags|wochentagen)\b|\bunter der woche\b|"
        r"(?:\b(?:every|from|on) )?\bmonday (?:to|through|-) ?friday\b|"
        r"(?:\bvon )?\bmontags? bis freitags?\b",
        lambda m: weeks(1, "monday tuesday wednesday thursday friday"),
    )
    s.take(
        r"\b(?:every|each|jedes) (?:weekend|wochenende)\b|\b(?:on )?weekends\b|\bwochenends\b|"
        r"\ban (?:den )?wochenenden\b",
        lambda m: weeks(1, "saturday sunday"),
    )

    # "every second Tuesday", "every Monday and Thursday", "jeden zweiten Dienstag"
    days = rf"(?P<days>{_DAY_LIST}|{_SHORT_LIST}(?![a-z]))"
    s.take(rf"(?:\b(?:on|am) )?{_EVERY} (?:{nth} )?{days}", every_days)

    # "every 3 weeks on Saturday", "alle drei Wochen samstags", "fortnightly"
    def every_weeks(m: re.Match[str]) -> object:
        every = _count(m["n"])
        if every is None:
            return False
        return weeks(every)

    s.take(
        rf"(?:\b(?:every|each|alle|jede) )(?:(?P<n>{_COUNT}) )?(?:weeks?|wochen?)\b",
        every_weeks,
    )
    s.take(
        r"\balle (?:14|vierzehn) tage\b|\bfortnightly\b|\b(?:every|each) fortnight\b|"
        r"\b(?:every|each) (?:14|fourteen) days\b",
        lambda m: weeks(2),
    )
    s.take(r"\bweekly\b|\bonce a week\b|\bwöchentlich\b", lambda m: weeks(1))

    # "on Mondays", "Mondays and Wednesday", "on Mon and Wed", "montags und donnerstags"
    def listed(m: re.Match[str]) -> object:
        words = re.findall(rf"{_DAY}s?|\b{_SHORT_DAY}\b", m["days"])
        plural = any(re.fullmatch(rf"{_DAY}s", w) for w in words)
        if not plural:
            if not m["on"] or len(words) < 2:
                return False
            s.doubt = True  # these two days, or every week?
        return weeks(1, m["days"])

    any_day = rf"(?:{_DAY}s?|{_SHORT_DAY}(?![a-z]))"
    s.take(
        rf"(?:\b(?P<on>on|am|immer) )?\b(?P<days>{any_day}(?:{_AND}{any_day}){{0,6}})(?![a-z])",
        listed,
    )

    def german_short(m: re.Match[str]) -> object:
        if not weeks(1):
            return False
        s.weekdays.add(_weekday(m["days"]))
        return True

    if s.lang == "de":
        s.take(rf"\bjeden (?P<days>{_GERMAN_SHORT_DAY})\b\.?", german_short)

    # every day, "every morning", "täglich", "jeden Abend"
    def daily(m: re.Match[str]) -> object:
        if not s.set_repeat("day"):
            return False
        if m["part"]:
            s.add_part(m.start(), m["part"])
            s.fixed.add(m.start())
        return True

    s.take(
        rf"\b(?:every|each|jeden|jede) (?:single )?(?:day\b|tag\b|(?P<part>{_PART})s?\b)|"
        r"\bdaily\b|\btäglich\b|\bonce a day\b",
        daily,
    )


def _take_relative(s: _Scan) -> None:
    """ "in 20 minutes", "in einer halben Stunde", "3 days from now", "next week"."""

    def from_now(pos: int, delta: timedelta) -> object:
        """A time counted from this minute; there can be only one."""
        if s.relative is not None:
            s.doubt = True
            return False
        s.relative = (pos, delta)
        return None

    s.take(
        r"\bin (?:half an hour|(?:einer|ner) halben stunde)\b",
        lambda m: from_now(m.start(), timedelta(minutes=30)),
    )
    s.take(
        r"\bin (?:a quarter of an hour|(?:einer|ner) viertelstunde)\b",
        lambda m: from_now(m.start(), timedelta(minutes=15)),
    )
    units = {"h": "hours", "min": "minutes", "hou": "hours", "hr": "hours", "hrs": "hours",
             "stu": "hours",
             "day": "days", "tag": "days", "wee": "weeks", "woc": "weeks"}  # fmt: skip

    def span(count: float, unit: str) -> timedelta:
        return timedelta(**{units.get(unit[:3], "minutes"): count})

    def counted(m: re.Match[str]) -> object:
        g = m.groupdict()
        n, word = _number(g["n"]), g["unit"]
        half = 0.5 if g.get("half") or g.get("half2") else 0
        if n > 999:
            return False
        if word.startswith(("month", "monat", "year", "jahr")):
            if half or n != int(n):
                return False
            s.add_day(m.start(), "months", int(n) * (12 if word.startswith(("y", "j")) else 1))
            return None
        delta = span(n + half, word)
        if g.get("n2"):
            delta += span(_number(g["n2"]), g["unit2"])
        # "in 2 days" keeps the time of day; "in 36 hours" and "in 2 days and 3 hours"
        # are counted from now.
        if word.startswith(("day", "tag", "week", "woc")) and not g.get("n2") and not half:
            s.add_day(m.start(), "offset", delta.days)
            return None
        return from_now(m.start(), delta)

    unit = (
        r"(?P<unit>minutes?|minuten?|mins?|hours?|hrs?|stunden?|days?|tagen?|weeks?|wochen?|"
        r"months?|monaten?|monat|years?|jahren?|jahr|h|m)"
    )
    small = r"(?P<unit2>minutes?|minuten?|mins?|hours?|hrs?|stunden?|h|m)"
    halves = r"(?: and a half| und eine halbe)"
    # "in 1 hour 30 minutes", "in two and a half hours", "in an hour and a half"
    whole = (
        # "2h" and "10min" may be written as one word.
        rf"(?P<n>{_NUM})(?P<half>{halves})?(?: |(?<=\d)){unit}(?P<half2>{halves})?"
        rf"(?:(?:,| and| und)? ?(?P<n2>{_NUM}) ?{small})?"
    )
    s.take(rf"\b(?:in|after) {whole}\b(?: time| from now)?", counted)
    s.take(rf"\b{whole} from now\b", counted)

    s.take(r"\bin a fortnight\b", lambda m: s.add_day(m.start(), "offset", 14))
    s.take(
        r"\b(?:next week|nächste woche|in der nächsten woche)\b",
        lambda m: setattr(s, "week_offset", 1) or setattr(s, "week_offset_at", m.start()),
    )
    s.take(
        r"\b(?:next month|nächsten monat|im nächsten monat)\b",
        lambda m: s.add_day(m.start(), "vague", "month"),
    )
    s.take(
        r"(?:\b(?:on|at|over|this|next|the|am|dieses|nächstes) ){0,2}\b(?:weekend|wochenende)\b",
        lambda m: s.add_day(m.start(), "vague", "weekend"),
    )


def _take_dates(s: _Scan) -> None:
    on = r"(?:\b(?:on|am|for|für|den|vom|zum) )?(?:\bthe |\bden |\bdem )?"
    year = r"(?:,? (?P<y>(?:19|20)\d\d))?"

    def on_date(m: re.Match[str]) -> object:
        g = m.groupdict()
        month = g["m"]
        month = int(month) if month.isdigit() else MONTHS[plain(month)]
        y = int(g["y"]) if g.get("y") else None
        if y is not None:
            y += 2000 if y < 100 else 0
            if y < s.year:  # "3 May 2019" tells about the past
                return False
        day = _ordinal(g["d"])
        try:  # 2028 is a leap year: is there such a day at all?
            date(y or 2028, month, day)
        except ValueError:
            return False
        s.add_day(m.start(), "date", y, month, day)

    s.take(rf"{on}\b(?P<y>20\d\d)-(?P<m>\d\d)-(?P<d>\d\d)\b", on_date)
    # Day before month.
    s.take(rf"{on}\b(?P<d>\d{{1,2}})[/.](?P<m>\d{{1,2}})[/.](?P<y>(?:19|20)?\d\d)\b", on_date)
    s.take(rf"{on}\b(?P<d>\d{{1,2}})\.(?P<m>\d{{1,2}})\.(?!\d)", on_date)
    s.take(r"\b(?:on|am|for) (?P<d>\d{1,2})/(?P<m>\d{1,2})(?![\d/])", on_date)
    day = rf"(?P<d>{_ORDINAL})"
    s.take(rf"{on}(?<![\w.:]){day} ?(?:of )?(?P<m>{MONTH}){year}", on_date)
    s.take(rf"{on}\b(?P<m>{MONTH})\.? (?:the )?(?P<d>\d{{1,2}}(?:st|nd|rd|th)?)(?![\w:]){year}",
           on_date)  # fmt: skip

    def day_of_month(m: re.Match[str]) -> object:
        n = _ordinal(m["d"])
        if not 1 <= n <= 31:
            return False
        if s.repeat == "month":
            s.month_day, s.month_day_at = n, m.start()
        else:
            s.add_day(m.start(), "day_of_month", n)

    s.take(r"\b(?:on|by) the (?P<d>\d{1,2}(?:st|nd|rd|th))\b", day_of_month)
    # "Thursday the 7th"
    s.take(r"(?<=day )the (?P<d>\d{1,2}(?:st|nd|rd|th))\b", day_of_month)
    s.take(r"\bam (?P<d>\d{1,2}\.(?!\d)|ersten|zweiten|dritten|fünfzehnten)(?= |$|,)", day_of_month)


_AT = r"(?:(?:\b(?:at|by|um|gegen|around|about)|@) ?)"
_AM_PM = r"(?P<s>a\.?m\.?|p\.?m\.?)(?![a-z\d])"


def _take_english_times(s: _Scan) -> None:
    """ "6 am", "7.15pm": read before everything else, so that no later pattern takes this
    "am" for the German preposition. "Quarter to 9 am" is left to the clocks."""
    if s.lang != "en":
        return
    s.take(
        rf"(?:{_AT})?(?<![\d.:/])(?<!past )(?<!to )(?<!half )(?<!after )"
        rf"\b(?P<h>\d{{1,2}})(?:[:.](?P<min>\d\d))? ?{_AM_PM}",
        lambda m: s.add_clock(m.start(), int(m["h"]), int(m["min"] or 0), m["s"].replace(".", "")),
    )


def _take_clocks(s: _Scan) -> None:
    at, add = _AT, s.add_clock

    # "half past six", "quarter to 8", "halb acht", "Viertel vor neun", "zehn nach 5"
    def around(m: re.Match[str]) -> object:
        hour = _number(m["h"])
        if not 1 <= hour <= 23:
            return False
        word = m["m"]
        if word in ("half", "halb"):
            minute = 30
        elif word.endswith(("quarter", "viertel")):
            minute = 15
        else:
            minute = _number(word)
        way = m["way"] or ""
        kind = (m.groupdict().get("s") or "").replace(".", "")
        if kind:  # "quarter to 12 pm" is 11:45 in the morning: count on the 24 hour clock
            hour = hour % 12 + (12 if kind == "pm" else 0)
        if way in ("to", "vor") or (word == "halb"):
            minute = 60 - minute
            if kind:
                hour = (hour - 1) % 24
            else:
                hour = (hour - 2) % 12 + 1 if hour <= 12 else hour - 1
        return add(m.start(), hour, minute, "24" if kind else None, bare=False)

    lead = rf"(?:{at}|\b(?:for|für) )?"
    s.take(rf"{lead}\b(?P<m>halb) (?P<way>)(?P<h>{_HOUR})\b(?: uhr\b)?", around)
    way = rf"(?P<way>past|after|to|nach|vor) (?P<h>{_HOUR})\b(?: uhr\b)?"
    if s.lang == "en":
        way += rf"(?: ?{_AM_PM})?"
    s.take(
        rf"{lead}\b(?P<m>(?:a )?quarter|viertel|half) (?:minutes? )?{way}",
        around,
    )
    # "five to eight people" is no time: a number of minutes needs "at" or "minutes".
    number = r"(?:five|ten|twenty[ -]five|twenty|fünf|zehn|zwanzig|\d{1,2})"
    s.take(rf"{at}(?P<m>{number}) (?:minutes? )?{way}", around)
    s.take(rf"{lead}\b(?P<m>{number})(?= minutes) minutes {way}", around)
    s.take(
        rf"{at}(?P<m>half) (?P<way>)(?P<h>{_HOUR})\b",
        lambda m: add(m.start(), _number(m["h"]), 30, bare=False),
    )

    s.take(
        rf"(?:{at}|\bzur )?\b(?:noon|midday|12 noon|mittags?(?! *\d))\b",
        lambda m: add(m.start(), 12, suffix="24"),
    )
    s.take(
        rf"(?:{at})?\b(?:midnight|mitternacht)\b",
        lambda m: add(m.start(), 0, suffix="24"),
    )

    # "am" and "pm" only in English: in German "um 9 am Freitag" is no morning.
    suffix = r"(?P<s>a\.?m\.?|p\.?m\.?|o'?clock|uhr|h)" if s.lang == "en" else r"(?P<s>uhr|h)"
    end = r"(?![a-z\d])"
    not_amount = r"(?! ?(?:%|€|\$|euros?|dollars?|percent|prozent|km\b|kg\b|grad\b|degrees?))"

    def digits(m: re.Match[str]) -> object:
        g = m.groupdict()
        hour = int(g["h"])
        minute = int(g.get("min") or g.get("min2") or 0)
        word = (g.get("s") or "").replace(".", "")
        if word in ("am", "pm"):
            kind = word
        elif word in ("uhr", "h") or (len(g["h"]) == 2 and g["h"][0] == "0"):
            kind = "24"
        elif s.lang == "de" and g.get("min"):  # German writes "6:45" on the 24 hour clock
            kind = "24"
        else:
            kind = None
        return add(m.start(), hour, minute, kind)

    minutes = r"(?:[:.](?P<min>\d\d))?"
    s.take(
        rf"(?:{at})?(?<![\d.:/])\b(?P<h>\d{{1,2}}){minutes} ?{suffix}{end}"
        rf"(?: (?P<min2>[0-5]\d)\b)?",
        digits,
    )
    s.take(rf"{at}(?P<h>\d{{1,2}}){minutes}(?![\da-z/]|\.\d|:\d){not_amount}", digits)
    # "tomorrow 9:30": a colon needs no "at" right after a day that was read.
    s.take(r"(?:(?<=\x00 )|(?<=\x00))(?P<h>\d{1,2}):(?P<min>\d\d)(?!\d)", digits)

    def spelled(m: re.Match[str]) -> object:
        minute = {None: 0, "fifteen": 15, "thirty": 30, "forty five": 45, "forty-five": 45}
        word = (m["s"] or "").replace(".", "")
        kind = word if word in ("am", "pm") else "24" if word == "uhr" else None
        minutes_ = _number(m["after"]) if m["after"] else minute[m["min"]]
        return add(m.start(), _number(m["h"]), int(minutes_), kind)

    s.take(
        rf"{at}\b(?P<h>one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|zwei|drei|"
        rf"vier|fünf|sechs|sieben|acht|neun|zehn|elf|zwölf)\b"
        rf"(?: (?P<min>fifteen|thirty|forty[ -]five))?(?: {suffix}{end})?"
        rf"(?:(?<=uhr) (?P<after>fünfundvierzig|fünfzehn|dreißig|zwanzig|zehn|fünf)\b)?",
        spelled,
    )


def _take_days(s: _Scan) -> None:
    def day(offset: int, part: str | None = None) -> Callable[[re.Match[str]], None]:
        def handle(m: re.Match[str]) -> None:
            s.add_day(m.start(), "offset", offset)
            if part:
                s.parts.append((m.start(), part))

        return handle

    s.take(r"\bfirst thing\b(?: in the morning)?", lambda m: s.parts.append((m.start(), "morning")))
    s.take(r"\b(?:the )?day after (?:tomorrow|tmrw)\b|\bübermorgen\b", day(2))
    s.take(r"\btonight\b", day(0, "night"))
    s.take(r"\bthis (?=(?:morning|afternoon|arvo|evening)\b)", day(0))
    s.take(r"(?:\bfor )?\b(?:today|heute|later today)\b", day(0))
    s.take(r"(?:\b(?:for|für|bis) )?\b(?:tomorrow|tmrw|tmr|tomorow|tommorow)\b", day(1))
    # "morgen" is tomorrow; "am Morgen" is a part of the day and "guten Morgen" a greeting.
    s.take(r"(?<!\bam )(?<!\bguten )(?<!\bden )(?:\b(?:für|bis) )?\bmorgen\b", day(1))

    lead = (
        r"(?:\b(?:on|am|for|für|this|next|coming|this coming|diesen|nächsten|nächste|"
        r"kommenden|an diesem|am nächsten|on an?|an einem) )"
    )

    def weekday(m: re.Match[str]) -> None:
        if s.repeat == "week" and not s.weekdays:
            s.weekdays.add(_weekday(m["day"]))
            s.fixed.add(m.start())
        else:
            s.add_day(m.start(), "weekday", _weekday(m["day"]))
        if m.groupdict().get("part"):
            s.add_part(m.start(), m["part"])

    # German writes "Freitagabend" as one word.
    compound = r"(?: ?(?P<part>morgen|früh|vormittag|mittag|nachmittag|abend|nacht))?"
    s.take(rf"{lead}{{0,2}}\b(?P<day>{_DAY}){compound}\b", weekday)
    s.take(rf"{lead}{{1,2}}(?P<day>{_SHORT_DAY})\b", weekday)
    if s.lang == "de":
        s.take(rf"\b(?:am|nächsten) (?P<day>{_GERMAN_SHORT_DAY})\b\.?", weekday)
        # "so 3" is no Sunday; "mi" and "do" only before a time or a date.
        s.take(r"(?<!\bin )\b(?P<day>mo|di|fr|sa)\b\.?(?= ?\d)", weekday)
        s.take(
            rf"(?<!\bin )\b(?P<day>mi|do)\b[.,]?(?= ?\d{{1,2}}(?:[:.]\d\d| ?uhr\b|"
            rf"\.\d{{1,2}}\.|\. ?{MONTH}))",
            weekday,
        )
        # "do 3.1.": the date has been read and blanked by now.
        dates = {pos for pos, kind in s.days if kind[0] in ("date", "day_of_month")}
        s.take(
            r"\b(?P<day>mi|do)\b[.,]?(?= ?\x00)",
            lambda m: weekday(m) if {m.end(), m.end() + 1} & dates else False,
        )
        return
    # Without "on": "thurs" is always a day; "sat" and "sun" only where a schedule stands.
    s.take(r"\b(?P<day>thurs|thur|thu|tues|weds)\b", weekday)
    at_schedule = r"(?:^|(?<=\x00)|(?<=\x00 )|(?<=\| ))"
    s.take(rf"{at_schedule}(?P<day>{_SHORT_DAY})\b(?= (?:at |\d|\x00))", weekday)


def _take_parts(s: _Scan) -> None:
    lead = r"(?:\b(?:in the|in|at|during the|am|at the|zum) )"

    def part(m: re.Match[str]) -> None:
        s.add_part(m.start(), m["part"])

    s.take(rf"{lead}(?P<part>{_PART})\b", part)
    s.take(r"\b(?:at )?(?P<part>lunch ?time)\b", part)
    s.take(r"\bat (?P<part>lunch)\b", lambda m: s.parts.append((m.start(), "noon")))
    # Alone, beside a day or a time: "tomorrow morning", "8 Uhr abends", "Freitag früh".
    s.take(
        r"(?:(?<=\x00 )|(?<=\x00))(?P<part>(?:morning|afternoon|arvo|evening|night|früh|"
        r"vormittag|nachmittag|mittag|abend|nacht)s?|morgens)\b",
        part,
    )
    s.take(r"\b(?P<part>morgens|vormittags|nachmittags|abends|nachts)\b", part)


# ── putting it together ──────────────────────────────────────────────────────


def _months_later(today: date, months: int) -> date:
    year, month = divmod(today.month - 1 + months, 12)
    year, month = today.year + year, month + 1
    return date(year, month, min(today.day, monthrange(year, month)[1]))


def _next_with(base: date, day: int, month: int | None = None) -> date:
    """The first date from ``base`` on that really has this day (and month): "the 31st"
    must start in a month that has one."""
    found = base
    for _ in range(366 * 8):
        if found.day == day and (month is None or found.month == month):
            return found
        found += timedelta(days=1)
    return base


def _day_date(s: _Scan, kind: tuple, today: date) -> date:
    what = kind[0]
    if what == "offset":
        return today + timedelta(days=kind[1])
    if what == "months":
        return _months_later(today, kind[1])
    if what == "weekday":
        ahead = (kind[1] - today.weekday()) % 7 or 7  # always the next one after today
        if s.week_offset:  # "Friday next week"
            monday = today + timedelta(days=7 - today.weekday())
            return monday + timedelta(days=kind[1])
        return today + timedelta(days=ahead)
    if what == "day_of_month":
        return _next_with(today, kind[1])
    if what == "vague":
        if kind[1] == "weekend":
            return today + timedelta(days=(5 - today.weekday()) % 7 or 7)
        return _months_later(today.replace(day=1), 1)
    _, year, month, day = kind
    if year is None:
        return _next_with(today, day, month)
    return date(year, month, day)


def _hour(clock: _Clock, part: str | None) -> int:
    """The hour from 0 to 23 of a time as said, with the part of the day."""
    hour = clock.hour
    if clock.suffix in ("am", "pm"):
        return hour % 12 + (12 if clock.suffix == "pm" else 0)
    if part in ("afternoon", "evening"):
        return hour + 12 if 1 <= hour <= 11 else hour
    if part == "night":
        return hour + 12 if 6 <= hour <= 11 else hour
    if part == "noon":
        return hour + 12 if 1 <= hour <= 4 else hour
    if clock.suffix is None and part is None and 1 <= hour <= 6:
        return hour + 12
    return hour


# ── repeats a schedule can't do ──────────────────────────────────────────────

_SEVERAL = (
    r"(?:other|second|2nd|third|3rd|fourth|4th|few|couple of|paar|zweite[nsr]?|dritte[nsr]?|"
    r"vierte[nsr]?|[2-9]|\d{2,3}|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|zwei|"
    r"drei|vier|fünf|sechs|sieben|acht|neun|zehn|elf|zwölf)"
)
#: Any number, also one that is not read ("eighteen", "100th").
_ANY_NUMBER = (
    rf"(?:{_SEVERAL}|\d+(?:st|nd|rd|th|\.)?|one|hundred|hundert|"
    r"\w+(?:teen|ty|zehn|zig|ßig)(?:[ -]\w+)?)"
)
_UNIT = (
    r"(?:days?|tag|tage|tagen|weeks?|wochen?|months?|monat|monats|monate|monaten|years?|jahr|"
    r"jahre|jahren|nights?|nacht|nächte|nächten|hours?|stunden?|minutes?|minuten?)\b"
)
_NTH = r"(?:first|1st|second|2nd|third|3rd|fourth|4th|last|ersten|zweiten|dritten|vierten|letzten)"
_CANT_REPEAT = [
    _re(p)
    for p in (
        # every few days, alle ein paar Wochen, every one and a half weeks
        rf"{_EACH} (?:(?:a|an|ein) )?(?:few|couple(?: of)?|paar|anderthalb|eineinhalb) {_UNIT}",
        rf"{_EACH} (?:{_ANY_NUMBER}|a|an) (?:and a half|und eine halbe) {_UNIT}",
        # hours, minutes, half hours and nights
        rf"{_EACH} {_ANY_NUMBER} (?:hours?|stunden?|minutes?|minuten?)\b",
        rf"{_EACH} (?:hour|minute|stunde)\b|\bhourly\b|\bstündlich\b",
        rf"{_EACH} (?:(?:a )?(?:half|quarter of)(?: an)?[ -]hour|quarter[ -]hour|"
        r"(?:halben?|viertel) ?stunden?|viertelstunde)\b",
        rf"{_EACH} {_ANY_NUMBER} (?:nights?|nacht|nächte|nächten)\b",
        # every third day of the month: a date
        rf"{_EACH} {_SEVERAL} (?:days?|tag|tage|tagen){_OF_MONTH}",
        # the first Monday of the month
        rf"\b{_NTH} {_DAY} (?:(?:of|in) (?:the|every|each|a) month|im monat|des monats|"
        r"(?:jedes|jeden) monats)",
        rf"{_EACH} (?:first|1st|last|ersten|letzten) {_DAY}",
        # every 3 months on the first Monday
        rf"(?:{_EACH} (?:{_ANY_NUMBER} )?(?:months?|monate?n?)|{_QUARTERLY}|"
        rf"\b(?:monthly|monatlich))\b,? (?:on|am) (?:the )?{_NTH} {_DAY}",
        # every weekday except Friday
        rf"\b(?:every|each|daily|weekdays|jeden|täglich|werktags)\b[^.!?]{{0,60}}?"
        rf"\b(?:except|but not|apart from|außer) (?:(?:on|am|for|the) )?"
        rf"(?:{_DAY}|{_SHORT_DAY}\b|weekends?\b|wochenende\b)",
    )
]
#: A numbered repeat that no rule has read: a number above 52, or words in an odd place.
#: "The every 3 weeks meeting" is part of the text.
_UNREAD_REPEAT = _re(rf"(?<!\bthe )(?<!\bmy ){_EACH} {_ANY_NUMBER} {_UNIT}")


def _cant_repeat(sentence: str, left: str) -> int | None:
    """Where the words for such a repeat begin, or ``None``. ``left`` is the sentence with
    what has been read blanked."""
    low = _fold(sentence)
    found = [m.start() for p in _CANT_REPEAT if (m := p.search(low))]
    if m := _UNREAD_REPEAT.search(left):
        found.append(m.start())
    return min(found, default=None)


# ── words about time left in the text ────────────────────────────────────────

_SPOKEN_HOUR = (
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|zwei|drei|vier|fünf|"
    r"sechs|sieben|acht|neun|zehn|elf|zwölf)\b"
)
#: Any of these left over makes a draft unsure. Unsure only opens the form, so be generous.
_TIME_WORDS = [
    _re(p)
    for p in (
        # days
        rf"\b{_DAY}s?\b",
        r"\b(?:mon|tues|tue|weds|wed|thurs|thur|thu|fri|sat|sun)\b(?!')",
        rf"\b(?:am|jeden|nächsten) {_GERMAN_SHORT_DAY}\b",
        # months
        r"\b(?:january|february|march|april|may|june|july|august|september|october|november|"
        r"december|januar|jänner|februar|märz|mai|juni|juli|oktober|dezember)\b",
        rf"\d(?:st|nd|rd|th|\.)? (?:of )?{MONTH}|\b{MONTH} \d",
        # parts of the day and days near by
        r"\b(?:noon|midday|midnight|mitternacht|morning|afternoon|arvo|evening|night|tonight|"
        r"lunch ?time|morgens?|früh|vormittags?|mittags?|nachmittags?|abends?|nachts?)\b",
        r"\b(?:today|tomorrow|tmrw|yesterday|heute|übermorgen|gestern|later|soon|afterwards|"
        r"nachher|später|bald|gleich|irgendwann)\b",
        r"\b(?:in a bit|in a while|some ?time)\b",
        # repeats
        r"\b(?:every|each|jeden|jede|jedes|daily|weekly|fortnightly|monthly|yearly|annually|"
        r"hourly|täglich|wöchentlich|monatlich|jährlich|stündlich|twice|zweimal|dreimal|"
        r"times (?:a|per)|alle \w+ (?:tage|wochen|monate|stunden))\b",
        # something that has to happen first
        r"\b(?:when|as soon as|if) (?:i|we|he|she|it|they)\b",
        r"\b(?:wenn|sobald|falls) (?:ich|wir|er|sie|es)\b",
        # relations
        r"\b(?:except|until|till|außer|vorher)\b",
        # lengths of time
        r"\b(?:weeks?|weekends?|fortnight|months?|years?|wochen?|wochenende|monat[sen]{0,2}|"
        r"jahr[sen]{0,2})\b",
        rf"\b(?:\d+|a|an|few|couple of|next|last|paar|einer|einem|{_SPOKEN_HOUR}) (?:\w+ )?"
        r"(?:seconds?|minutes?|hours?|days?|minuten?|stunden?|tagen?|tage)\b",
        # numbers where a time stands
        r"\d ?(?:a\.?m\b|p\.?m\b|uhr\b|o'?clock\b|h\b)|\d(?:st|nd|rd|th)\b",
        r"\b\d{1,2}[:.]\d\d\b|\b\d{1,2}[/.]\d{1,2}",
        r"(?:\b(?:at|um|gegen|by|around|on|am|to|past|and|or|und|oder|the)|@) ?\d",
        rf"\b(?:at|um|gegen) {_SPOKEN_HOUR}",
        rf"\b(?:half|quarter|halb|viertel|five|ten|twenty) (?:(?:past|to) )?{_SPOKEN_HOUR}",
        rf"\b(?:or|oder) (?:halb|at|um|{_SPOKEN_HOUR})",
        r"\b(?:second|another|zweites|noch ein) (?:time|mal|day|tag)\b",
    )
]
#: A time that belongs to the text: "the 5 pm meeting".
_OWNED_TIME = _re(
    r"\b(?:the|my|a|das|dem|die|der|den|zum) \d{1,2}(?:[:.]\d\d)?"
    r"(?: ?[ap]\.?m\b\.?| uhr\b| o'?clock\b)?(?![\d:./]|st|nd|rd|th)"
)


_RELATION = r"\b(?:before|after|from|ab|bis|vor|nach)\b"
_ANY_RELATION = _re(_RELATION)
#: Without a day or time read, "leave before the rush" is no word about time; "before
#: Monday" and "nach 5" are.
_TIMED_RELATION = _re(
    rf"{_RELATION} (?:(?:the|dem|den|der) )?(?:\d|{_SPOKEN_HOUR}|(?:{_DAY}s?|{_SHORT_DAY}|"
    rf"{MONTH}|today|tomorrow|tonight|noon|midday|midnight|lunch|morning|afternoon|evening|"
    r"night|weekend|next|last|this|heute|morgen|übermorgen|mittag|abend|nacht|wochenende|"
    r"nächste[nmrs]?)\b)|\b(?:before|after|nach|vor) (?:work|school|breakfast|dinner|"
    r"feierabend|der arbeit|der schule|dem essen)\b"
)
#: Beside a day or a time, "the day before ..." means that day or time is not the one.
_BEFORE = _re(r"\b(?:before|vor)\b")
_HOLIDAY = _re(r"\b(?:christmas|easter|new year|weihnachten|ostern|neujahr|silvester)\b")

_DAY_WORDS = (
    "today tomorrow tonight monday tuesday wednesday thursday friday saturday sunday heute "
    "morgen übermorgen montag dienstag mittwoch donnerstag freitag samstag sonnabend sonntag"
).split()
#: Real words one letter away from one of those.
_NOT_TYPOS = set(
    "morning mornings morgens money sundae leute beute meute heule heuer borgen sorgen morden "
    "montage montags dienstags mittwochs donnerstags freitags samstags sonntags".split()
) | {word + end for word in _DAY_WORDS for end in ("", "s", "e")}


def _one_letter_off(word: str, other: str) -> bool:
    """One letter wrong, missing or too many, or two swapped."""
    if word == other or abs(len(word) - len(other)) > 1:
        return False
    i = next((i for i, (a, b) in enumerate(zip(word, other)) if a != b), min(len(word), len(other)))
    a, b = word[i:], other[i:]
    return a[1:] == b[1:] or a[1:] == b or a == b[1:] or (a[:2] == b[1::-1] and a[2:] == b[2:])


def _mistyped_day(low: str) -> bool:
    return any(
        word not in _NOT_TYPOS and any(_one_letter_off(word, day) for day in _DAY_WORDS)
        for word in re.findall(r"[a-zäöü]{5,}", low)
    )


def _time_words(low: str) -> bool:
    return any(p.search(low) for p in _TIME_WORDS)


def _speaks_of_time(low: str) -> bool:
    """For telling a request from other talk: any word that may be about time."""
    return _time_words(low) or bool(_ANY_RELATION.search(low) or _HOLIDAY.search(low))


def _unread(text: str, another_read: bool, day_read: bool) -> bool:
    """Whether words about time are still in the text. "The 5 pm meeting" is not one when
    another time or day was read, nor a holiday's name when a day was."""
    low = _fold(text)
    if another_read:
        low = _OWNED_TIME.sub(" ", low)
    if _time_words(low) or _TIMED_RELATION.search(low) or _mistyped_day(low):
        return True
    return not day_read and bool(_HOLIDAY.search(low))


_SENTENCE_END = _re(r"(?<=[.!?]) (?=[A-ZÄÖÜa-zäöü])")
_NO_END = _re(r"\b(?:a\.m|p\.m|dr|mr|mrs|ms|st|no|nr|ca|z\.b|bzw)\.$")
_GOES_ON = _re(rf"(?:{MONTH}|jedes|jeden|des|um)\b")


def _split_first(sentence: str) -> tuple[str, str]:
    """``(first sentence with its full stop, the rest)``; "am 1. März" does not end one."""
    for m in _SENTENCE_END.finditer(sentence):
        head, tail = sentence[: m.start()], sentence[m.end() :]
        low = _fold(head)
        if _NO_END.search(low) and not tail[:1].isupper():
            continue
        # German writes "am 1." and goes on; so does "24.1. um".
        if re.search(r"\d\.$", low) and (
            tail[:1].islower()
            or _GOES_ON.match(_fold(tail))
            or re.search(r"\b(?:am|den|jeden|vom|zum) \d{1,2}\.$", low)
        ):
            continue
        if re.search(r"\b(?:dr|mr|mrs|ms|st)\.$", low):
            continue
        return head, tail
    return sentence, ""


_LEADING = {
    "en": _re(r"(?:to|that|about|of|for|and|please|again|me|then)\b|[,.:;!?–-]"),
    "de": _re(
        r"(?:an|ans|auf|daran|dran|dass|zu|bitte|nochmal|noch mal|für|und|dann)\b|[,.:;!?–-]"
    ),
}
_TRAILING = _re(
    r"(?:\b(?:please|bitte|on|at|for|um|am|and|und|to|by|from|ab|erinnern)|[,.:;!?–-])$"
)


def _clean_text(left: str, lang: str) -> str:
    """What is left of the first sentence, as the member spelled it."""
    text = " ".join(left.split()).replace(" ,", ",")
    while True:
        low = _fold(text)
        if m := _LEADING[lang].match(low):
            text = text[m.end() :].lstrip()
        elif m := _TRAILING.search(low):
            text = text[: m.start()].rstrip()
        else:
            return text


def _cannot(request: _Request, scan: _Scan, offset: int) -> str | None:
    """``"cannot"`` for something a clock cannot do, ``"ask"`` for a question to the model.

    ``offset`` is where the part after "remind me" starts in the scanned sentence.
    """
    masked = scan.low[offset:]
    said_before = _BLANK in scan.low[:offset]
    skipped = len(masked) - len(masked.lstrip(f" ,:{_BLANK}"))
    original = request.after[skipped:]
    low = _fold(request.after)[skipped:]
    for word in ("please ", "bitte ", "again ", "nochmal ", ", "):
        if low.startswith(word):
            low, original = low[len(word) :], original[len(word) :]
    # A time right after "remind me" or before it makes it a request: "remind me tomorrow
    # about the form we got".
    said_first = said_before or _BLANK in masked[:skipped]
    if not said_first and _LOOKING_BACK.match(low):
        return "ask"
    if m := _CONDITION.match(low):
        rest = low[m.end() :]
        if _BE_DO_HAVE.match(rest):
            return "ask"
        clause = re.split(r"[,.!?]| to ", rest)[0].rstrip()
        if re.search(r"\b(?:is|are|was|were|ist|war)$", clause):
            return "ask"
        name = original[m.end() : m.end() + 1].isupper()  # "when Sam arrives"
        return "cannot" if name or _SUBJECT.match(rest) else None
    if _QUESTION.match(low):
        # A time before the question means "tell me then"; after it, it belongs to the question.
        return "cannot" if said_first or scan.repeat != "none" else "ask"
    return None


def _scan(request: _Request, now: datetime) -> tuple[_Scan, str, str, int]:
    """Read the schedule words. Returns the scan, the sentence scanned, the later sentences
    and where the part after "remind me" starts."""
    after = request.after.strip()
    first, rest = (after, "") if request.at_end else _split_first(after)
    joined = f"{request.before} | {first}" if request.before else first
    offset = len(request.before) + 3 if request.before else 0
    scan = _Scan(joined, request.lang, now.year)
    for step in (
        _take_english_times,
        _take_repeats,
        _take_relative,
        _take_dates,
        _take_days,
        _take_clocks,
        _take_parts,
    ):
        step(scan)
    return scan, joined, rest, offset


def read(sentence: str, now: datetime) -> Reading | None:
    """What the sentence asks of reminders; ``None`` for an ordinary message.

    ``now`` is aware, in the member's zone.
    """
    if len(sentence) > MAX_SENTENCE:
        return None
    sentence = " ".join(sentence.split())
    if _manage(sentence):
        return Reading("manage")
    request = _find_request(sentence)
    if request is None:
        return None

    scan, joined, rest, offset = _scan(request, now)
    first = joined[offset:]
    said = _said(scan)
    if request.needs_time and not said:
        return None
    # "Lass uns nicht vergessen, dass ..." is talk; "Lass mich nicht vergessen, Oma
    # anzurufen" asks.
    if request.head.startswith("lass") and not said:
        if "uns" in request.head.split() or not _ZU_INFINITIVE.search(_fold(first)):
            return None
    if request.at_end and _asks_something(sentence, request.lang):
        return None
    asked = sentence.endswith("?") and not _ONLY_ASKS_FOR_IT.search(_fold(sentence))
    if request.before:
        # Before "remind me" only a schedule and small words may stand.
        head = scan.low[: offset - 2]
        if _SMALL.sub("", head).strip(f" ,.!{_BLANK}") or not said:
            if not _ENDS_A_CLAUSE.search(_fold(request.before)):
                return None
            if _asks_something(sentence, request.lang):
                return None
            # "Every few days water them, remind me at 9": say what can't be done.
            if _cant_repeat(joined, scan.low) is not None:
                return Reading("unsupported")
            return _clause_first(request, now)
    if request.noun:
        follows = scan.low[offset + len(request.rep) :].lstrip(" ")
        scheduled = follows.startswith(_BLANK)
        if request.head == "reminder":  # only "reminder <schedule>" and "reminder: ..."
            if not (scheduled or follows.startswith(":")):
                return None
        elif request.head.startswith("i "):  # "I need a reminder to ...", no "... email"
            if not (scheduled or re.match(r"to\b", follows) and _AFTER_NOUN.match(follows)):
                return None
        elif follows and not (scheduled or _AFTER_NOUN.match(follows)):
            return None
    verdict = _cannot(replace(request, after=first), scan, offset)
    if verdict == "ask":
        return None
    if verdict == "cannot":
        return Reading("cannot")
    if not _is_plain_request(replace(request, after=first), scan.low[offset:]):
        if not said or (first.endswith("?") and not request.before):
            return None
    # "Am 8. Mai erinnern an ..." may name what the day commemorates.
    doubt = bool(re.fullmatch(r"erinn?ern", request.head)) and any(
        kind[0] in ("date", "day_of_month") and pos < offset for pos, kind in scan.days
    )
    doubt |= request.at_end and asked
    # "Starting Monday, remind me ..." with no rhythm may have meant one.
    began = bool(_STARTS.search(_fold(request.before)))
    cant = _cant_repeat(joined, scan.low)
    if cant is None:
        draft = _draft(scan, offset, joined, rest, now)
        doubt |= began and draft.repeat == "none"
        return Reading("draft", replace(draft, unsure=draft.unsure or doubt))
    # After a day or a time the words may belong to the text ("... every 2 months").
    found = [pos for pos, _ in (*scan.days, *scan.clocks, *scan.parts)]
    if scan.relative:
        found.append(scan.relative[0])
    if not any(pos < cant for pos in found):
        return Reading("unsupported")
    return Reading("draft", replace(_draft(scan, offset, joined, rest, now), unsure=True))


def _asks_something(sentence: str, lang: str) -> bool:
    """Whether the sentence begins with a verb or a question word."""
    low = _fold(sentence)
    return bool(_ASKS_FIRST[lang].match(low, _GREETING.match(low).end()))


def _said(scan: _Scan) -> bool:
    """Whether any schedule was read."""
    return bool(
        scan.days
        or scan.clocks
        or scan.parts
        or scan.relative
        or scan.week_offset
        or scan.repeat != "none"
    )


def _clause_first(request: _Request, now: datetime) -> Reading | None:
    """ "I have to hand it in on Wednesday, remind me on Monday": the clause is the text and
    what follows the request is only a schedule."""
    clause = request.before[: len(_ASKING.sub("", _fold(request.before)))].rstrip()
    if not clause.endswith((",", ".", ";")):
        return None
    scan, joined, rest, offset = _scan(replace(request, before=""), now)
    # "Every 3 months change the filter, remind me ab dem 1. Februar": the rhythm is the
    # clause's. When the rest can't be read, say so rather than stay silent.
    told = _Scan(clause, request.lang, now.year)
    _take_repeats(told)
    rhythm = told.several() and scan.repeat == "none"
    failed = Reading("unsupported") if rhythm else None
    if rhythm:
        scan.take(r"\b(?:(?:ab|from|starting) )+(?=\x00)", lambda m: None)
    if rest or not _said(scan) or _SMALL.sub("", scan.low).strip(f" ,.!?{_BLANK}"):
        return failed
    if rhythm:
        scan.repeat, scan.every = told.repeat, told.every
        scan.month_day = told.month_day
    text = _clean_text(clause, request.lang)
    if not text:
        return failed
    draft = _draft(scan, offset, joined, rest, now)
    return Reading("draft", replace(draft, text=(text[0].upper() + text[1:])[:500], unsure=True))


def _adjacent(scan: _Scan, one: int, other: int) -> bool:
    """Whether only read words stand between the findings at these two positions."""
    first, second = sorted((one, other))
    # "every 6 months starting 1 March": the word joins the two.
    between = _STARTS.sub("", scan.low[scan.ends[first] : second])
    return not between.strip(f" ,{_BLANK}")


def _text(scan: _Scan, offset: int, joined: str, rest: str, used: set[int]) -> tuple[str, bool]:
    """What was not used for the schedule, as the member wrote it, and whether an "ab" that
    belonged to a read day or time was dropped."""
    found = [pos for pos, _ in (*scan.days, *scan.clocks, *scan.parts)]
    if scan.week_offset:
        found.append(scan.week_offset_at)
    back: set[int] = set()
    for pos in set(found) - used - scan.fixed:
        back.update(range(pos, scan.ends[pos]))
    stray: set[int] = set()
    if scan.lang == "de":
        for m in re.finditer(rf"\bab +(?={_BLANK})", scan.low):
            if m.start() >= offset and m.end() not in back:
                stray.update(range(m.start(), m.end()))
    # "... the filter starting 1 March every 6 months": the word belongs to the day.
    begun: set[int] = set()
    if scan.lang == "en" and scan.repeat != "none":
        day_starts = {pos for pos, _ in scan.days} & used
        # "the engine is starting" is what to check.
        word = rf"(?<!\bis )(?<!\bare )\b(?:starting|beginning) +(?={_BLANK})"
        for m in re.finditer(word, scan.low):
            if m.start() >= offset and m.end() in day_starts:
                begun.update(range(m.start(), m.end()))
    left = "".join(
        c
        for i, c in enumerate(joined)
        if i >= offset and i not in stray | begun and (scan.low[i] != _BLANK or i in back)
    )
    text = _clean_text(left, scan.lang)
    if text and rest and not text.endswith((".", "!", "?")):
        stop = joined.rstrip()[-1:]
        text += stop if stop in (".", "!", "?") else "."
    text = " ".join(t for t in (text, rest.strip()) if t)
    return (text[:1].upper() + text[1:])[:500] or "Reminder", bool(stray)


def _later(now: datetime, delta: timedelta) -> datetime:
    """``delta`` after ``now`` as real time passes (the clocks may change in between),
    rounded up to the next minute."""
    then = (now.astimezone(timezone.utc) + delta).astimezone(now.tzinfo)
    if then.second or then.microsecond:
        then = then.replace(second=0, microsecond=0) + timedelta(minutes=1)
    return then


def _draft(scan: _Scan, offset: int, joined: str, rest: str, now: datetime) -> Draft:
    today = now.date()
    now_time = now.time().replace(second=0, microsecond=0)
    unsure = scan.doubt
    repeat, every = scan.repeat, scan.every

    # The day.
    days = sorted(scan.days, key=lambda d: d[0])
    dates = [_day_date(scan, kind, today) for _, kind in days]
    # "Monday 12 April": the date counts; a weekday that does not fit it makes it unsure.
    exact = [d for d, (_, kind) in zip(dates, days) if kind[0] in ("date", "day_of_month")]
    if exact:
        named = {kind[1] for _, kind in days if kind[0] == "weekday"}
        unsure |= bool(named - {exact[0].weekday()})
        dates = [exact[0] if kind[0] == "weekday" else d for d, (_, kind) in zip(dates, days)]
        dates.sort(key=lambda d: d != exact[0])
    week_offset = bool(scan.week_offset) and not exact
    if week_offset and not dates:
        dates = [today + timedelta(days=7 - today.weekday())]
        unsure = True
    unsure |= len(set(dates)) > 1 or any(kind[0] == "vague" for _, kind in days)
    start = dates[0] if dates else None
    # A year needs a month: "every 2 years on the 5th" names none.
    if repeat == "year" and all(kind[0] == "day_of_month" for _, kind in days):
        unsure = True

    # The part of the day and the time. One that follows another day belongs to that day.
    other = min((pos for (pos, _), d in zip(days, dates) if d != start), default=len(joined))
    part_at, part = min((p for p in scan.parts if p[0] < other), default=(None, None))
    clock_at, clock = min(
        (c for c in scan.clocks if c[0] < other), default=(None, None), key=lambda c: c[0]
    )
    unsure |= len({p for _, p in scan.parts}) > 1
    unsure |= len({(_hour(c, part), c.minute) for _, c in scan.clocks}) > 1
    at = None
    if clock is not None:
        hour = _hour(clock, part)
        at = time(hour, clock.minute)
        unsure |= clock.bare and clock.suffix is None and part is None and clock.hour in (5, 6)
        if part is not None and hour not in _PART_HOURS[part]:
            unsure = True
            if not _adjacent(scan, part_at, clock_at):
                at, clock = None, None  # "tomorrow morning ... the appointment at 2 pm"
    time_said = at is not None or part is not None
    day_said = start is not None

    if clock is not None and clock.hour == 0 and part == "night" and start == today:
        start += timedelta(days=1)  # "tonight at midnight"
    if at is None and part is not None:
        at = time(_PARTS[part])

    used = set()
    if scan.relative is not None:
        then = _later(now, scan.relative[1])
        unsure |= time_said or (day_said and start != then.date())
        start, at, time_said, day_said = then.date(), then.time(), True, True
    else:
        used.update(p for p in (part_at, clock_at if clock else None) if p is not None)
        if repeat == "none" and at is not None and start in (None, today) and at <= now_time:
            later = time(at.hour + 12, at.minute) if at.hour < 12 else None
            if (
                clock is not None
                and clock.suffix is None
                and part is None
                and later
                and later > now_time
            ):
                at = later  # "at 8" said at 14:20 is 20:00
            elif start is None:
                start = today + timedelta(days=1)
            else:
                unsure = True  # it has passed: the card opens the form
    # The days that agree with the one taken have been used.
    for pos, kind in days:
        if kind[0] == "weekday":
            agrees = kind[1] == start.weekday()
        else:
            agrees = _day_date(scan, kind, today) == start
        if agrees:
            used.add(pos)
    if week_offset:
        used.add(scan.week_offset_at)

    if at is None:
        at = time(9, 0)
        if start == today and at <= now_time and repeat == "none":
            at = time(min(now.hour + 1, 23), 0)
            unsure = True

    several = repeat != "none" and scan.several()
    # "every 3 months ... on Monday": the two don't go together.
    if repeat in ("month", "year") or several:
        unsure |= any(kind[0] == "weekday" for _, kind in days)
    # "In 2 hours ... she needs the drops every 2 weeks": once, or a repeat?
    unsure |= scan.relative is not None and repeat != "none"
    # "tomorrow ... the pump runs every 2 months": the words may belong to the text. So for a
    # day of the month.
    if several and scan.rhythm_at is not None:
        said_at = [pos for pos, _ in days]
        said_at += [scan.month_day_at] if scan.month_day_at is not None else []
        unsure |= any(not _adjacent(scan, pos, scan.rhythm_at) for pos in said_at)

    weekdays = tuple(sorted(scan.weekdays))
    # "every weekday at 6:45" in English may well be the morning.
    if scan.lang == "en" and (repeat == "day" or scan.weekdays >= set(range(5))):
        unsure |= clock is not None and clock.suffix is None and part is None and clock.hour <= 6
    base = start or today
    if repeat == "none":
        if start is None:
            ahead = scan.clocks or scan.parts
            base = today if ahead and at > now_time else today + timedelta(days=1)
        unsure |= base < today
    else:
        if start is None and at <= now_time:
            base = today + timedelta(days=1)
        if repeat == "week":
            weekdays = weekdays or (base.weekday(),)
            base = first_listed_day(base, weekdays)
        elif repeat == "month" and scan.month_day:
            base = _next_with(base, scan.month_day)
            day_said = True
        elif repeat == "year" and days and days[0][1][0] == "date":
            base = _next_with(base, days[0][1][3], days[0][1][2])

    # "every 3 months" with no start named could begin today or in three months.
    unsure |= several and repeat in ("month", "year") and not day_said

    text, dropped = _text(scan, offset, joined, rest, used)
    low = _fold(text)
    unsure |= dropped or bool(_ANY_RELATION.match(low))  # "ab Montag", "before bed"
    if scan.days or scan.clocks or scan.parts or scan.relative:
        unsure |= bool(_BEFORE.search(low))
    another_read = bool(scan.days or scan.clocks or scan.relative)
    return Draft(
        text=text,
        date=base,
        time=at,
        repeat=repeat,
        every=every if repeat != "none" else 1,
        weekdays=tuple(WEEKDAY_KEYS[d] for d in weekdays),
        time_said=time_said,
        day_said=day_said,
        unsure=unsure or _unread(text, another_read, bool(scan.days)),
    )


# ── clock words, for automations (ADR 454) ───────────────────────────────────

_SOUNDS_GERMAN = _re(
    r"\b(?:uhr|um|jede[nmsr]?|wenn|sobald|abends|morgens|nachts|mittags|vormittags|nachmittags|"
    r"täglich|werktags|wochentags|montags?|dienstags?|mittwochs?|donnerstags?|freitags?|"
    r"samstags?|sonntags?|viertel|halb|und|soll\w*|mach\w*|schalt\w*|stell\w*|licht|rollos?|"
    r"jalousien?|heizung)\b"
)
_ENGLISH_HALF_DAY = _re(r"\d ?[ap]\.?m\b")


@dataclass(frozen=True)
class ClockWords:
    """The clock times and weekdays a sentence says, and nothing it does not."""

    #: ``(time, sure)``. Not sure: it could also be twelve hours off.
    times: tuple[tuple[time, bool], ...]
    weekdays: tuple[str, ...]  # "mon" ... "sun", only those said
    #: A day or a rhythm that is not "these weekdays, every week": once, a date, every second
    #: week, every few hours, monthly.
    beyond_week: bool
    #: The sentence in lower case with only the times, and the parts of the day used for them,
    #: blanked. Nothing else: what was not used must not go missing.
    left: str


def clock_words(text: str) -> ClockWords:
    """The schedule steps of :func:`read` on any sentence, without a request for a reminder and
    without "the next time this hour comes": the answer never depends on the present time."""
    sentence = " ".join(text[:MAX_SENTENCE].split())
    low = _fold(sentence)
    german = bool(_SOUNDS_GERMAN.search(low)) and not _ENGLISH_HALF_DAY.search(low)
    # The year only tells a past date from a coming one; every date is refused by the caller.
    scan = _Scan(sentence, "de" if german else "en", 2000)
    for step in (
        _take_english_times,
        _take_repeats,
        _take_relative,
        _take_dates,
        _take_days,
        _take_clocks,
        _take_parts,
    ):
        step(scan)

    times: list[tuple[time, bool]] = []
    used: set[int] = set()  # where the times and their parts of the day stand
    day_at = {pos for pos, _ in scan.days}
    for pos, clock in sorted(scan.clocks, key=lambda c: c[0]):
        at, part = next(
            ((at, p) for at, p in sorted(scan.parts) if _adjacent(scan, at, pos)), (None, None)
        )
        if part is None and len(scan.clocks) == 1:
            # "jeden Abend das Licht um 10 Uhr aus": the evening counts from further away too.
            said = {p for _, p in scan.parts}
            part = said.pop() if len(said) == 1 else None
        used.add(pos)
        if at is not None and at not in day_at:  # "tonight" stays: it says more than a part
            used.add(at)
        hour = _hour(clock, part)
        sure = clock.suffix in ("am", "pm", "24") or clock.hour == 0 or clock.hour > 12
        if part is not None:
            sure = hour in _PART_HOURS[part]
        times.append((time(hour, clock.minute), sure))

    days = set(scan.weekdays)
    days.update(kind[1] for _, kind in scan.days if kind[0] == "weekday")
    return ClockWords(
        times=tuple(dict.fromkeys(times)),
        weekdays=tuple(WEEKDAY_KEYS[d] for d in sorted(days)),
        beyond_week=(
            any(kind[0] != "weekday" for _, kind in scan.days)
            or bool(scan.week_offset)
            or scan.relative is not None
            or scan.every > 1
            or scan.repeat in ("month", "year")
            or _cant_repeat(sentence, scan.low) is not None
        ),
        left="".join(
            " " if any(a <= i < scan.ends[a] for a in used) else c
            for i, c in enumerate(_fold(sentence))
        ),
    )
