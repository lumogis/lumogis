# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The days a sentence names, and whether its source names them (LUM-1201). Pure: no I/O.

English and German, for the check of the morning brief. A line is read carefully: a number
counts as a day only when the words around it make it one, so that no line is removed for "the
2nd floor". A source is read generously, so that no right line is removed for how its source
writes a day. A note or document with a regular rule ("every Friday", "monthly") is the
exception: only its full dates, its days written with their month and its own day count, since
which day the rule means now stands nowhere. A day of the month without a month ("on the 1st of
the month") is known, but not as today's: the source is read as usual, and "today" wants that day.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from datetime import timedelta

from models.agent import AgentSource
from services.day_facts import dates_in
from services.reminder_text import MONTH
from services.reminder_text import MONTHS
from services.reminder_text import plain

# What a read match is replaced by: dates apart from the rest, for "So" and "Do" before a date.
_DATE_BLANK = "\x00"
_BLANK = "\x01"
_ORDINAL = r"(?:st|nd|rd|th)"

# Day first ("28 December", "am 28. Dez."), month first ("December 28"), "28.12.". Month first
# wants a capital; "may" and "mar" are words too, and want one in either order.
_DAY_MONTHS = tuple(
    re.compile(pattern)
    for pattern in (
        rf"(?<![\w./])(?<!\d:)(?P<d>\d{{1,2}})(?:(?i:{_ORDINAL})|\.)?\s*(?:(?i:of)\s+)?"
        rf"(?<![^\W\d_])(?P<m>(?i:{MONTH}))",
        rf"(?<![^\W\d_])(?=[A-ZÄ])(?P<m>(?i:{MONTH}))\.?\s*(?P<d>\d{{1,2}}){_ORDINAL}?"
        r"(?![\w:]|\.\d)",
        r"(?<![\w./])(?<!\d:)(?i:(?<!kapitel )(?<!chapter )(?<!section )(?<!abschnitt )"
        r"(?<!version ))(?P<d>\d{1,2})\.(?P<m>\d{1,2})\.(?!\d)",
    )
)
# Forms that want a word before them: "on december 28", "due 28/12", "fällig 28.12".
_MONTH_AFTER = re.compile(
    rf"\b(?:on|by|due|until)\s+(?P<m>{MONTH})\.?\s*(?P<d>\d{{1,2}}){_ORDINAL}?(?![\w:]|\.\d)",
    re.IGNORECASE,
)
_NUMBERS_AFTER = re.compile(
    r"\b(?:(?P<due>due|fällig)(?:\s+(?:on|by|am|bis|zum))?|on|by|until|am|bis(?:\s+zum)?|zum)"
    r"\s+(?P<d>\d{1,2})(?P<sep>[./])(?P<m>\d{1,2})(?![\w/]|\.\d)"
    r"(?!\s*(?:uhr\b|h\b|km\b|kg\b|am\b|pm\b|%|€))",
    re.IGNORECASE,
)

# What "the 2nd ..." counts in English; in German the noun after "am 3." has a capital.
_COUNTED = (
    r"(?:floor|storey|story|birthday|anniversary|instal?ment|payment|reminder|notice|attempt|"
    r"time|day|week|round|lesson|class|grade|year|edition|quarter|form|page|dose|visit|place)s?"
)
_PUNCTUATION = r"$|[.,;:!?()\[\]\x00\x01–—-]"
_DAY_ALONE = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # After a word that asks for a day.
        rf"\b(?:on|by|until|till|from|due)\s+(?:the\s+)?(?P<d>\d{{1,2}}){_ORDINAL}\b"
        rf"(?!\s+(?:(?:and|or)\s+(?:the\s+)?\d{{1,2}}{_ORDINAL}\s+)?{_COUNTED}\b)"
        r"(?!\s+of\s+(?!(?:the|this|next|each|every)\s+month))",
        r"\b(?:am|bis(?:\s+(?:zum|spätestens))?|zum|ab(?:\s+dem)?|vom|den)\s+"
        r"(?P<d>\d{1,2})\.(?!\d)(?!\s*(?-i:[A-ZÄÖÜ]))(?!\s+(?:und\s+)?(?:letzte|mal\b))",
        # "the 28th" by itself: only where nothing follows that it could count.
        rf"\bthe\s+(?P<d>\d{{1,2}}){_ORDINAL}\b(?=\s*(?:{_PUNCTUATION}|(?:at|um)\b"
        r"|(?:of|for|and)\s+(?:the|this|next|each|every)\s+month"
        rf"|and\s+(?:the\s+)?\d{{1,2}}{_ORDINAL}\s*(?:{_PUNCTUATION})))",
    )
)

# Sources only.
_SOURCE_DAYS = (
    re.compile(rf"(?<![\w./:])(?P<d>\d{{1,2}}){_ORDINAL}\b", re.IGNORECASE),
    re.compile(
        r"\b(?:am|bis(?:\s+zum)?|zum|ab(?:\s+dem)?|vom|den)\s+(?P<d>\d{1,2})\.(?!\d)",
        re.IGNORECASE,
    ),
)
_SOURCE_DAY_MONTHS = (
    # "28/12", "28.12"; "24/7" is no day.
    re.compile(r"(?<![\w./:])(?!24/7)(?P<d>\d{1,2})[./](?P<m>\d{1,2})(?![\w/]|\.\d)"),
    re.compile(rf"\b(?P<d>first of|ersten?)\s+(?P<m>{MONTH})", re.IGNORECASE),
)
_TO = r"\s*(?:-|–|—|\bto\b|\buntil\b|\bbis(?:\s+zum)?\b)\s*(?:the\s+)?"
# "28-30 December", "vom 28.12. bis 30.12.", "December 28-30": both ends and the days between.
_RANGES = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"(?<![\d./:])(?P<d>\d{{1,2}}){_ORDINAL}?"
        rf"(?:\.(?P<m>\d{{1,2}})\.?|\.?\s*(?:of\s+)?(?P<n>{MONTH})\.?|\.)?(?:\s*\d{{4}})?{_TO}"
        rf"(?P<e>\d{{1,2}}){_ORDINAL}?(?:\.(?P<f>\d{{1,2}})(?!\d)|\.?\s*(?:of\s+)?(?P<g>{MONTH}))",
        rf"(?<![^\W\d_])(?P<n>{MONTH})\.?\s*(?P<d>\d{{1,2}}){_ORDINAL}?{_TO}"
        rf"(?P<e>\d{{1,2}}){_ORDINAL}?(?![\d:]|\.\d)",
    )
)

# English and German names, Monday first.
_WEEKDAYS = (
    "monday|montag", "tuesday|dienstag", "wednesday|mittwoch", "thursday|donnerstag",
    "friday|freitag", "saturday|samstag|sonnabend", "sunday|sonntag",
)  # fmt: skip
# The time of day belongs to the weekday: "Freitag morgen" is not "morgen".
_WEEKDAY = re.compile(
    rf"\b(?:{'|'.join(f'({names})' for names in _WEEKDAYS)})"
    r"(?:s|\s?(?:abend|morgen|vormittag|mittag|nachmittag|früh))?\b",
    re.IGNORECASE,
)
_SHORT_DAYS = {
    "Mon": 0, "Tue": 1, "Tues": 1, "Wed": 2, "Thu": 3, "Thur": 3, "Thurs": 3, "Fri": 4,
    "Sat": 5, "Sun": 6, "Mo": 0, "Di": 1, "Mi": 2, "Do": 3, "Fr": 4, "Sa": 5, "So": 6,
}  # fmt: skip
_SHORT = "|".join(sorted(_SHORT_DAYS, key=len, reverse=True))
# Short names are words of their own ("So", "Do", "Sat"): only next to what makes them a day.
_ENGLISH_SHORT = r"(?:mon|tues?|wed|thu(?:rs?)?|fri|sat|sun)"
_SHORT_WEEKDAYS = (
    re.compile(rf"\b(?i:on|by|am|bis)\s+(?P<w>{_SHORT})\b\.?"),
    re.compile(
        rf"\b(?i:due|fällig)(?:\s+(?i:on|by|am|bis))?\s+(?P<w>(?i:{_ENGLISH_SHORT})|{_SHORT})\b\.?"
    ),
    re.compile(rf"\b(?P<w>(?!So,)(?:{_SHORT}))\b\.?,?\s*(?=\x00)"),
)
# Sources only: wherever it stands with a capital. "Do not", "So we" and "Fr. Weber" are none.
_SOURCE_SHORT = re.compile(
    r"\b(?P<w>Mon|Tues?|Wed|Thu(?:rs?)?|Fri|Sat|Sun|Mo|Di|Mi|Sa|Fr(?!\.\s+[A-ZÄÖÜ])"
    r"|(?:Do|So)(?!\s+[a-zäöü]))\b"
)
_A_DAY = rf"(?:(?i:{'|'.join(_WEEKDAYS)})|{_SHORT})"
# "Monday to Friday", "Mo-Fr".
_WEEKDAY_RANGE = re.compile(rf"\b(?P<a>{_A_DAY})\b\.?{_TO}(?P<b>{_A_DAY})\b")

# A rule: a rule word with what it counts ("every second Friday"), with only number words and the
# like between, so that "alle Kinder bis Dienstag" is none; an adverb such as "monthly"; a weekday
# in the plural; "per week", "once a month", "$15 a week", but not "within a month"; or "first
# Friday of the month". "Every day" is none: each day is right.
_COUNTED_BY_A_RULE = (
    rf"(?:(?:{'|'.join(_WEEKDAYS)})(?:s|abend|morgen|vormittag|mittag|nachmittag|früh)?s?"
    r"|mon|tues?|wed|thu(?:rs?)?|fri|sat|sun|(?-i:Mo|Di|Mi|Do|Fr|Sa|So)"
    r"|days?|weeks?|week-?ends?|fortnights?|months?|quarters?|years?"
    r"|tag(?:e|es|en)?|wochen?|wochenenden?|monat(?:e|es|en|s)?|quartal(?:e|es|s)?"
    r"|jahr(?:e|es|en|s)?"
    r"|\d{1,2}(?:st|nd|rd|th|\.)|first|second|third|fourth|fifth|sixth|last|other"
    r"|(?:erste|zweite|dritte|vierte|fünfte|letzte)[nrsm]?)"
)
_BETWEEN = (
    r"(?:\d{1,3}|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|few|couple|of|the|these"
    r"|and|or|to|single|calendar|school|pay|working|business|odd|even|every"
    r"|und|oder|zwei|drei|vier|fünf|sechs|sieben|acht|neun|zehn|elf|zwölf|vierzehn|paar"
    r"|einzelne[nrsm]?|(?:un)?gerade[nrsm]?)"
)
_HAS_RULE = re.compile(
    r"\b(?:every|each|alternat(?:e|ing)|jede[nrsm]?|alle)\b(?!\s+(?:day|tag)\b)"
    rf"(?:[^\w]+{_BETWEEN}){{0,3}}?[^\w]+"
    rf"{_COUNTED_BY_A_RULE}(?!\w)"
    r"|\b(?:bi-?)?(?:weekly|fortnightly|monthly|quarterly|yearly)\b"
    r"|\b\w*(?:wöchentlich|monatlich|vierteljährlich|jährlich)\w{0,2}\b"
    r"|tägig\w{0,2}\b"
    r"|\b(?:(?:mon|tues|wednes|thurs|fri|satur|sun)days"
    r"|(?:montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonnabend|sonntag)"
    r"(?:abend|morgen|vormittag|mittag|nachmittag|früh)?s)\b"
    r"|\b(?:per|pro)[ -](?:week|fortnight|month|quarter|year|annum|woche|monat|quartal|jahr)\b"
    r"|(?:\b(?:once|twice|times|dollars?|euros?|pounds?)|[\d€])\s+(?:a|each) "
    r"(?:week|fortnight|month|quarter|year)\b"
    r"|\b(?:einmal|zweimal|dreimal|\d mal) (?:die|in der) woche\b"
    rf"|\bim (?:quartal\b|monat\b(?!\s+(?:{MONTH}))|jahr\b(?!\s+\d))"
    r"|\bannually\b"
    r"|(?:\b(?:first|second|third|fourth|last|[1-5](?:st|nd|rd|th)"
    r"|(?:erste|zweite|dritte|vierte|letzte)[nrsm]?)|\b[1-5]\.)"
    rf" (?:{'|'.join(_WEEKDAYS)}) (?:(?:of|in) the month|des monats)\b",
    re.IGNORECASE,
)
# A day of the month, its month not said.
_DAY_OF_THE_MONTH = re.compile(
    r"\b(?:\d{1,2}(?:st|nd|rd|th)|first|last|end|start|beginning)"
    r"(?: (?:working |business )?day)? of (?:the )?month\b"
    r"|(?:\b\d{1,2}\.|\b(?:ersten?|letzten?|anfang|ende|mitte))"
    r"(?: (?:werk|arbeits|bank)?tag)? des monats\b"
    r"|\bmonats(?:anfang|ende|mitte)\b",
    re.IGNORECASE,
)
# What a line about a regular thing may not say unless a full date of the source is today.
_NOW = re.compile(
    r"\b(?:today|tonight|this (?:morning|afternoon|evening)|now|heute|jetzt)\b", re.IGNORECASE
)
_DUE = re.compile(r"\b(?:due|fällig\w{0,2})\b", re.IGNORECASE)
_FIRST = re.compile(r"\b(?:first|ersten?)\b", re.IGNORECASE)

_COUNT = {
    "a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "einem": 1, "einer": 1, "eine": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "sechs": 6,
    "sieben": 7,
}  # fmt: skip
_IN_DAYS = re.compile(
    rf"\b(?:in|within|innerhalb von)\s+(?P<n>\d{{1,3}}|{'|'.join(_COUNT)})\s+"
    r"(?P<u>days?|tag(?:en)?|weeks?|wochen?)\b",
    re.IGNORECASE,
)
# "heute Morgen" is this morning, "am nächsten Morgen" some morning.
_NOT_TOMORROW = "".join(
    f"(?<!{word} )"
    for word in ("heute", "guten", "am", "jeden", "nächsten", "zweiten", "diesem", "gestern")
)
_AHEAD = (
    (2, re.compile(r"\b(?:day after tomorrow|übermorgen)\b", re.IGNORECASE)),
    (1, re.compile(rf"\b{_NOT_TOMORROW}(?:tomorrow|morgen)\b", re.IGNORECASE)),
)
_TODAY = re.compile(r"\b(?:today|tonight|heute)\b", re.IGNORECASE)
# For a document. "Today: sign the form" is a fair way to put an open thing; these say when it
# must be done.
_DUE_TODAY = re.compile(
    r"\b(?:due (?:(?:by|on) )?(?:today|tonight)|by today|(?:today|tonight) is due"
    r"|heute(?: \w+){0,4} fällig|fällig(?: \w+){0,2} heute|bis heute)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Named:
    # A full date, or (month, day) without a year; month None for a day alone.
    dates: tuple[date | tuple[int | None, int], ...]
    weekdays: tuple[int, ...]  # Monday 0
    ahead: tuple[int, ...]  # days from the day of writing


def _month(name: str) -> int | None:
    # ``.get``: IGNORECASE also matches the long s and the dotless i, which no table holds.
    return int(name) if name.isdigit() else MONTHS.get(plain(name.lower()))


def _weekday_of(name: str) -> int | None:
    full = _WEEKDAY.fullmatch(name)
    return full.lastindex - 1 if full else _SHORT_DAYS.get(name.title())


def _ranges(text: str) -> list[tuple[int, int]]:
    """``(month, day)`` of every day of every range of dates in ``text``."""
    out = []
    for pattern in _RANGES:
        for match in pattern.finditer(text):
            part = match.groupdict()
            last_month = _month(part.get("f") or part.get("g") or part.get("m") or part["n"] or "")
            month = _month(part.get("m") or part["n"] or "") or last_month
            try:  # 2027 and 2028: any range up to a year, with 29 February
                first = date(2027, month, int(part["d"]))
                last = date(2027, last_month, int(part["e"]))
                if last < first:
                    last = date(2028, last_month, int(part["e"]))
            except (TypeError, ValueError):
                continue
            if (last - first).days <= 62:
                days = (first + timedelta(days=n) for n in range((last - first).days + 1))
                out += [(d.month, d.day) for d in days]
    return out


def read_days(text: str, *, source: bool = False) -> Named:
    """The days ``text`` names, as a line or as a source. "today" and "heute" are not among
    them."""
    text = " ".join(text.split())
    dates: list[date | tuple[int | None, int]] = []
    weekdays: list[int] = []
    ahead: list[int] = []

    def take(pattern: re.Pattern[str], use, blank: str = _BLANK) -> None:
        nonlocal text

        def read(match: re.Match[str]) -> str:
            return blank * len(match[0]) if use(match) else match[0]

        text = pattern.sub(read, text)

    def day_month(match: re.Match[str]) -> bool:
        if match["m"] in ("may", "mar"):
            return False
        month = _month(match["m"])
        day = int(match["d"]) if match["d"].isdigit() else 1  # "first of"
        if month is None or not (1 <= month <= 12 and 1 <= day <= 31):  # "at 9.30." is a time
            return False
        dates.append((month, day))
        return True

    def numbers_after(match: re.Match[str]) -> bool:
        # Without "due" only what is hardly a fraction or an amount: "28/12", "28.12".
        if not match["due"]:
            if match["sep"] == "/" and (int(match["d"]) <= 12 or match[0].endswith("24/7")):
                return False
            if match["sep"] == "." and len(match["m"]) != 2:
                return False
        return day_month(match)

    def day_alone(match: re.Match[str]) -> bool:
        day = int(match["d"])
        if not 1 <= day <= 31:
            return False
        dates.append((None, day))
        return True

    def weekday(match: re.Match[str]) -> bool:
        weekdays.append(match.lastindex - 1)
        return True

    def short_weekday(match: re.Match[str]) -> bool:
        day = _weekday_of(match["w"])
        if day is None:
            return False
        weekdays.append(day)
        return True

    def weekday_range(match: re.Match[str]) -> bool:
        first, last = _weekday_of(match["a"]), _weekday_of(match["b"])
        if first is None or last is None:
            return False
        weekdays.extend((first + n) % 7 for n in range((last - first) % 7 + 1))
        return True

    def in_days(match: re.Match[str]) -> bool:
        n = match["n"]
        count = int(n) if n.isdigit() else _COUNT.get(n.lower())
        if count is None:
            return False
        ahead.append(count * (7 if match["u"][0].lower() == "w" else 1))
        return True

    # Each match is blanked before the next pattern runs, so "3 May 2028" is one day.
    if source:
        dates += _ranges(text)
    for when, start, end in dates_in(text):
        dates.append(when)
        text = text[:start] + _DATE_BLANK * (end - start) + text[end:]
    for pattern in (*_DAY_MONTHS, _MONTH_AFTER):
        take(pattern, day_month, _DATE_BLANK)
    take(_NUMBERS_AFTER, numbers_after, _DATE_BLANK)
    if source:
        for pattern in _SOURCE_DAY_MONTHS:
            take(pattern, day_month, _DATE_BLANK)
    for pattern in _DAY_ALONE:
        take(pattern, day_alone)
    if source:
        for pattern in _SOURCE_DAYS:
            take(pattern, day_alone)
        take(_WEEKDAY_RANGE, weekday_range)
    take(_WEEKDAY, weekday)
    for pattern in _SHORT_WEEKDAYS:
        take(pattern, short_weekday)
    if source:
        take(_SOURCE_SHORT, short_weekday)
    for days, pattern in _AHEAD:
        take(pattern, lambda _match, days=days: ahead.append(days) or True)
    take(_IN_DAYS, in_days)
    return Named(tuple(dates), tuple(weekdays), tuple(ahead))


def _around(today: date, back: int, forward: int) -> list[date]:
    return [today + timedelta(days=n) for n in range(-back, forward + 1)]


def _dates(named: date | tuple[int | None, int], today: date) -> set[date]:
    """The days that ``named`` can mean: without a year, a year each way; without a month,
    31 days."""
    if isinstance(named, date):
        return {named}
    month, day = named
    reach = 31 if month is None else 366
    around = _around(today, reach, reach)
    return {d for d in around if d.day == day and month in (None, d.month)}


def _days_of(source: AgentSource, today: date) -> tuple[set[date], set[int]]:
    """Every day ``source`` names, and the weekdays it writes."""
    days = {source.day} if source.day else set()
    spoken: set[int] = set()
    written = [when for when, _start, _end in dates_in(source.when)]
    if source.kind == "event":
        days.update(written)
        if len(written) == 2:  # "... to ...": the days between are the appointment's too
            first, last = written
            days.update(first + timedelta(days=n) for n in range(min((last - first).days, 62)))
    # A note's distances count from the day it was written or changed, whichever fits.
    counted_from = [*written, *([source.created] if source.created else [])]
    for text in (source.title, source.text, source.passage):
        named = read_days(text, source=True)
        for one in named.dates:
            days |= _dates(one, today)
        spoken.update(named.weekdays)
        if source.kind == "note":
            ahead = named.ahead + ((0,) if _TODAY.search(text) else ())
            days.update(when + timedelta(days=n) for when in counted_from for n in ahead)
    days |= {d for d in _around(today, 7, 7) if d.weekday() in spoken}
    return days, spoken


def unsupported(text: str, source: AgentSource, today: date, *, note: str = "") -> bool:
    """Does ``text``, or a suggestion's ``note``, name a day that ``source`` does not?"""
    theirs = [" ".join(t.split()) for t in (source.title, source.text, source.passage)]
    theirs_say = [t.lower() for t in theirs]
    regular = source.kind != "event" and any(_HAS_RULE.search(t) for t in theirs)
    monthly = source.kind != "event" and any(_DAY_OF_THE_MONTH.search(t) for t in theirs)
    again: tuple[set[int], set[int]] = (set(), set())  # weekdays and days of the month
    if regular:  # what a line with a rule of its own may repeat
        said = read_days(" ".join(theirs), source=True)
        month_days = {d[1] for d in said.dates if isinstance(d, tuple) and d[0] is None}
        if any(_FIRST.search(t) for t in theirs_say):
            month_days.add(1)
        again = set(said.weekdays), month_days
    dates: list[date | tuple[int | None, int]] = []
    weekdays: list[int] = []
    ahead: list[int] = []
    due = named_any = False
    # Title and note are read apart: "Book room 12" and "May need a key" make no 12 May.
    for part in (" ".join(text.split()), " ".join(note.split())):
        if source.kind == "event" and _TODAY.search(part):
            ahead.append(0)
        elif source.kind == "document" and _DUE_TODAY.search(part):
            ahead.append(0)
        rule = False
        if monthly:
            due = due or bool(_DUE.search(part) and not _DAY_OF_THE_MONTH.search(part))
            if _NOW.search(part):
                ahead.append(0)
        if regular:
            rule = bool(_HAS_RULE.search(part))
            due = due or bool(_DUE.search(part))
            if _NOW.search(part):
                ahead.append(0)
        else:
            # "in 10 days" as the source says it is the source's word, not a day worked out.
            part = _IN_DAYS.sub(
                lambda m: _BLANK if any(m[0].lower() in said for said in theirs_say) else m[0],
                part,
            )
        named = read_days(part)
        named_any = named_any or bool(named.dates or named.weekdays or named.ahead)
        repeated_weekdays, repeated_days = again if rule else (set(), set())
        dates += [
            d
            for d in named.dates
            if not (isinstance(d, tuple) and d[0] is None and d[1] in repeated_days)
        ]
        weekdays += [w for w in named.weekdays if w not in repeated_weekdays]
        ahead += named.ahead
    # That something regular or monthly is due, with no word of when, reads as due now.
    if due and not (named_any or ahead):
        return True
    if not (dates or weekdays or ahead):
        return False
    if regular:
        days = {when for t in theirs for when, _start, _end in dates_in(t)}
        days |= {source.day} if source.day else set()
        # "by 29 December" is a day also beside a rule. Read as a line: a period has two ends.
        for t in theirs:
            for one in read_days(t).dates:
                if isinstance(one, tuple) and one[0] is not None:
                    days |= _dates(one, today)
        spoken: set[int] = set()
    else:
        days, spoken = _days_of(source, today)
    matched = [_dates(one, today) & days for one in dates]
    if not all(matched) or any(today + timedelta(days=n) not in days for n in ahead):
        return True
    # A weekday is right beside its date, when the source writes it, or for a day of the source
    # from today to a week ahead.
    right = spoken | {d.weekday() for d in days if 0 <= (d - today).days <= 7}
    right |= {min(found, key=lambda d: abs((d - today).days)).weekday() for found in matched}
    return not right.issuperset(weekdays)
