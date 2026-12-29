# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Every word of a wish must be understood, or there is no card (ADR 454).

Pure: no I/O. A message is read by taking away what each reader understood: the clock times
(``clock_words``), the sun and its offset, the days, the start's duration, the names and kinds of
the devices the automation really uses, the values, a word for each action in the right
direction, and a short list of filler words. What is left is the part nobody understood.

Words are also checked in their place. The schedule words belong to the whole automation
(:func:`misplaced`, :func:`days_twice`), and a word of a device's name counts where it names
that device (:func:`_by_name`).

The filler never holds a negation, an exception, a condition or a limit. A new word goes into it
only when leaving it out could not change what the card does.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from collections.abc import Sequence
from dataclasses import dataclass

from models.house_automations import DAYS
from services.house import names
from services.house import targets
from services.reminder_text import PART_HOURS


def lower(message: str) -> str:
    """One line in lower case, every position as ``clock_words`` has it."""
    text = " ".join(message.split())
    low = "".join(c.lower() if len(c.lower()) == 1 else c for c in text)
    return low.replace("’", "'")


def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


def _blank(text: str, spans: Sequence[tuple[int, int]]) -> str:
    for a, b in spans:
        text = text[:a] + " " * (b - a) + text[b:]
    return text


GERMAN = re.compile(
    r"\b(?:uhr|um|jede\w*|wenn|sobald|abends|morgens|nachts|licht|lampe\w*|das|die|der|den|und|bei"
    r"|falls|abend|nacht|sonnen\w*|immer|t[aä]glich|mach\w*|schalt\w*|bitte|rollos?|jalousien?"
    r"|am)\b"
)

# -- the sun ----------------------------------------------------------------------------------

_SUNSET = (
    r"sunset|sundown|dusk|dark|sonnenuntergang|dunkel(?:heit)?"
    r"|(?:the )?sun (?:sets|goes down|is setting|is going down|has set|has gone down)"
    r"|(?:die )?sonne (?:untergeht|untergegangen ist)"
)
_SUNRISE = (
    r"sunrise|dawn|sonnenaufgang|hell"
    r"|(?:the )?sun (?:rises|comes up|is rising|is coming up|has risen|has come up)"
    r"|(?:die )?sonne (?:aufgeht|aufgegangen ist)"
)
SUNSET = re.compile(rf"\b(?:{_SUNSET})\b")
SUNRISE = re.compile(rf"\b(?:{_SUNRISE})\b")


def sun_of(low: str) -> str | None:
    """ "sunset" or "sunrise" when the message names exactly one of them."""
    sunset, sunrise = bool(SUNSET.search(low)), bool(SUNRISE.search(low))
    return None if sunset == sunrise else "sunset" if sunset else "sunrise"


# -- amounts of time --------------------------------------------------------------------------

_NUMBERS = {
    "a": 1, "an": 1, "one": 1, "ein": 1, "eine": 1, "einer": 1, "einem": 1, "einen": 1,
    "two": 2, "zwei": 2, "three": 3, "drei": 3, "four": 4, "vier": 4, "five": 5, "fünf": 5,
    "six": 6, "sechs": 6, "seven": 7, "sieben": 7, "eight": 8, "acht": 8, "nine": 9, "neun": 9,
    "ten": 10, "zehn": 10, "fifteen": 15, "fünfzehn": 15, "twenty": 20, "zwanzig": 20,
    "thirty": 30, "dreißig": 30, "forty five": 45, "forty-five": 45, "fünfundvierzig": 45,
    "sixty": 60, "sechzig": 60, "ninety": 90, "neunzig": 90, "anderthalb": 1.5,
    "eineinhalb": 1.5,
}  # fmt: skip
_AMOUNT = (
    r"(?:(?<![\w.,:])(?:"
    r"(?P<half>half an?|eine halbe|einer halben|halbe)[ -]?(?:hour|stunde)"
    r"|(?P<quarter>(?:a )?quarter of an hour|(?:eine |einer )?viertel ?stunde)"
    rf"|(?P<n>\d+(?:[.,]\d+)?|{'|'.join(sorted(_NUMBERS, key=len, reverse=True))})[ -]?"
    r"(?P<unit>seconds?|secs?|sekunden?|minutes?|mins?|minuten?|hours?|hrs?|stunden?)"
    r"(?P<more> and a half)?"
    r")(?![a-zäöü]))"
)
AMOUNT = re.compile(_AMOUNT)


def minutes_of(m: re.Match[str]) -> int | None:
    """The minutes of an amount; ``None`` for seconds and for no whole number of minutes."""
    if m["half"]:
        return 30
    if m["quarter"]:
        return 15
    unit = m["unit"]
    if unit.startswith("sec") or unit.startswith("sek"):
        return None
    n = _NUMBERS.get(m["n"]) or float(m["n"].replace(",", "."))
    n = (n + (0.5 if m["more"] else 0)) * (60 if unit.startswith(("h", "stu")) else 1)
    return int(n) if n == int(n) else None


#: "sunrise plus 45 minutes": the sun first.
_OFFSET_AFTER = re.compile(
    rf"\b(?:{_SUNSET}|{_SUNRISE}) ?(?P<side>plus|minus|\+) ?{_AMOUNT}(?![\w])"
)
#: "30 minutes before sunset": the amount, which side, and the sun.
_OFFSET = re.compile(
    rf"{_AMOUNT} ?(?P<side>before|after|vor|nach)\b"
    rf"(?: (?:the|dem|der|it|it's|it is|gets|es))* (?=(?:{_SUNSET}|{_SUNRISE})\b)"
)


def sun_offset(low: str) -> tuple[int | None, tuple[int, int]] | None:
    """``(minutes, span)``, negative for before; ``None`` when no offset is said beside the sun."""
    m = _OFFSET.search(low) or _OFFSET_AFTER.search(low)
    if m is None:
        return None
    minutes = minutes_of(m)
    if minutes is not None and m["side"] in ("before", "vor", "minus"):
        minutes = -minutes
    return minutes, m.span()


# -- the days ---------------------------------------------------------------------------------

_FULL = (
    r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|montag|dienstag|mittwoch"
    r"|donnerstag|freitag|samstag|sonnabend|sonntag)(?:s|(?<=tag)en|(?<=woch)en|(?<=abend)en)?"
    r"(?:(?:morgen|früh|vormittag|mittag|nachmittag|abend|nacht)s?)?"
)
_SHORT_EN = r"mon|tues|tue|weds|wed|thurs|thur|thu|fri|sat|sun"
_SHORT_DE = r"mo|di|mi|do|fr|sa|so"
_WORKDAYS = (
    r"weekdays?|weeknights?|school ?days?|werktags?|werktagen|wochentags?|wochentagen"
    r"|schultags?|schultagen|unter der woche|work ?days?"
)
_WEEKEND = r"weekends?|wochenenden?|wochenends"
_ITEM = rf"(?<![a-zäöü])(?:{_FULL}|{_WORKDAYS}|{_WEEKEND}|{_SHORT_EN}|{_SHORT_DE})(?![a-zäöü])"
_TO = r"\s*(?:\bto\b|\bthrough\b|\bthru\b|\btill\b|\buntil\b|\bbis\b|-|–)\s*"
_NEXT = r"\.?(?:\s*[,&/]\s*|\s+)(?:(?:and|und|on|am|auch|every|each|jeden)\s+){0,2}"
_DAY_EXPR = re.compile(
    r"(?P<lead>(?:\b(?:on|every|each|jeden|jede|jedem|am|an|immer|von|from)\s+)*)"
    rf"(?P<days>{_ITEM}(?:(?:{_TO}|{_NEXT}){_ITEM})*)"
)
_EACH_ITEM = re.compile(rf"(?P<to>{_TO})?(?P<item>{_ITEM})")


def _day(item: str) -> list[int]:
    if re.fullmatch(_WORKDAYS, item):
        return [0, 1, 2, 3, 4]
    if re.fullmatch(_WEEKEND, item):
        return [5, 6]
    if item.startswith("sonnabend"):
        return [5]
    german = item.startswith(("mont", "die", "mit", "don", "fre", "sam", "son")) and len(item) > 4
    if german or item in _SHORT_DE.split("|"):
        return [_SHORT_DE.split("|").index(item[:2])]
    return [("mo", "tu", "we", "th", "fr", "sa", "su").index(item[:2])]


def _said_as_a_day(low: str, m: re.Match[str], items: list[re.Match[str]], i: int) -> bool:
    """ "so" and "do" are words too ("so um 7 Uhr"): days only when a list joins them to another
    day, or after "am" and "jeden"."""
    x, at = items[i], m.start("days")
    if re.match(r" (?:that|dass|turn|switch|open|close|the|i)\b", low[at + x.end("item") :]):
        return False
    if i == 0:
        return bool(
            re.search(r"(?:\b(?:am|jeden|jede|jedem|und|and)|[,&/]) *$", low[: at + x.start()])
        )
    before = items[i - 1]["item"]
    short = bool(re.fullmatch(f"{_SHORT_EN}|{_SHORT_DE}", before))
    gap = m["days"][items[i - 1].end() : x.start("item")]
    if x["to"] or re.search(r"[&/]|\b(?:and|und)\b", gap):
        return True
    if re.match(r" (?:um|gegen)\b", low[at + x.end("item") :]):
        return short and "," in gap
    return short or "," in gap


def days(low: str) -> tuple[list[str], list[tuple[int, int]]]:
    """The days said, in order of the week, and where they were said."""
    found: set[int] = set()
    spans = []
    for m in _DAY_EXPR.finditer(low):
        items = list(_EACH_ITEM.finditer(m["days"]))
        end = m.end()
        for i, x in enumerate(items):
            if x["item"] in ("so", "do") and not _said_as_a_day(low, m, items, i):
                items, end = items[:i], m.start("days") + (items[i - 1].end() if i else 0)
                break
        if not items:
            continue
        short = [bool(re.fullmatch(f"{_SHORT_EN}|{_SHORT_DE}", x["item"])) for x in items]
        # "so", "do" and "sat" alone are words, not days.
        if len(items) == 1 and short[0] and not m["lead"]:
            continue
        # "from Monday" is where a rhythm begins, not the day it runs on.
        if re.search(r"\b(?:from|von)\b", m["lead"]) and not any(x["to"] for x in items):
            continue
        previous = None
        for x in items:
            these = _day(x["item"])
            if x["to"] and previous is not None:
                last = these[0]
                found.update((previous + n) % 7 for n in range((last - previous) % 7 + 1))
            found.update(these)
            previous = these[-1]
        spans.append((m.start(), end))
    return [DAYS[d] for d in sorted(found)], spans


#: Any word that names a day, read or not.
DAY_WORD = re.compile(rf"{_ITEM.replace(f'|{_SHORT_EN}|{_SHORT_DE}', '')}|\bdays?\b|\btage?n?\b")

_DAILY = re.compile(
    r"\b(?:every|each|jeden|jede) (?:single )?(?:day|tag)\b|\bdaily\b|\btäglich\b"
    r"|\bonce a day\b"
)


def _day_spans(low: str) -> list[tuple[int, int]]:
    return days(_blank(low, [m.span() for m in AMOUNT.finditer(low)]))[1]


def days_twice(low: str) -> bool:
    """Two day expressions, or one beside "every day": which action runs when?"""
    return len(_day_spans(low)) + bool(_DAILY.search(low)) > 1


#: "Friday night at 1" is Saturday for a clock, and nobody can tell which was meant. So for any
#: day beside these and a time before five.
NIGHT = re.compile(
    r"\b(?:\w*(?:night|nacht|evening|abend)(?:s|ly)?|midnight|mitternacht|24(?::00)? uhr)\b"
)

# -- what starts it ---------------------------------------------------------------------------

_WHEN = (
    r"(?:when|whenever|as soon as|if|every time|once(?! a day)|wenn|sobald|falls|nachdem"
    r"|after(?= (?:[\w']+ ){1,6}?(?:has|have) been\b))"
)
_WHEN_WORD = re.compile(rf"\b{_WHEN}\b")
_CLAUSE = re.compile(r"[,;:]|(?<!\d)\.|\.(?!\d)|\bthen\b|\bdann\b")
_OPENS_A_CLAUSE = re.compile(rf"\W*(?:(?:and|und|immer) )?{_WHEN}\b")


_IF = re.compile(r"\b(?:when(?:ever)?|as soon as|once(?! a day)|if|wenn|sobald|falls)\b")
_IT_IS = re.compile(
    r" ?(?:(?:it's|it is|it gets|it|es|gets|is|at|um|outside|draußen|the clock strikes) )*"
)


def other_condition(low: str, left: str) -> bool:
    """For a time or sun start: a "when" or "if" that does not lead to the time or the sun."""
    clocks = {a for a, _ in _clock_spans(low, left)}
    for m in _IF.finditer(low):
        at = _IT_IS.match(low, m.end()).end()
        if low[at:].strip(" .!,") and not (
            at in clocks or any(p.match(low, at) for p in (SUNSET, SUNRISE, _OFFSET))
        ):
            return True
    return False


def _clause_bounds(low: str) -> list[tuple[int, int]]:
    stops = [m.span() for m in _CLAUSE.finditer(low)]
    return list(zip([0, *(b for _, b in stops)], [*(a for a, _ in stops), len(low)]))


#: A verb that begins the action: the start's clause is over there.
_ACTS = re.compile(
    r"\b(?:turn|switch|open|close|shut|dim|set|start|stop|play|pause|put|send|run|clean|vacuum"
    r"|lock|unlock|arm|disarm|raise|lower|heat|warm|pull|bring|make|have|let|leave|keep|fire up"
    r"|power up|kick off)\b"
)
#: Before it, the verb is part of the start ("is open", "I turn on") or a noun ("the vacuum").
_NO_ORDER_AFTER = _set(
    "is are be been was gets get got goes comes turns stays remains to i we you he she they it "
    "someone somebody anyone has have the a an my"
)
#: After it, the word is a noun: "the hall switch is turned on".
_NO_ORDER_BEFORE = _set(
    "is are was gets goes comes turns opens closes locks unlocks starts stops has have been sensor "
    "contact"
)
#: What happens, as far as it ends a clause that nothing else ends.
_HAPPENS = re.compile(
    r"\b(?:(?:(?:is|are|gets|goes|comes|turns|switches|stays|remains) (?:(?:switched|turned) )?"
    r"|(?:has|have) been )(?:on|off|open|opened|closed|shut|locked|unlocked)"
    r"|(?P<by>opens|closes)"
    r"|(?:is|are|gets) detected"
    r"|(?:sees|detects|senses|picks up) (?:motion|movement|someone|somebody|something|anyone)"
    r"|(?:(?:ist|sind|wird|werden|wurde|bleibt|\w*geht|sieht|erkennt|registriert|meldet|bewegt"
    r"|regt|öffnet|schließt|schliesst)"
    r"(?: (?:sich|was|etwas|jemanden|jemand|bewegung))*))(?![\w'])"
    r"(?: (?:(?:for )?(?:more|longer) than |for at least |for |seit |für )?"
    rf"{_AMOUNT}(?: lang)?| again\b| wieder\b)*"
    r"(?! (?:in|on|at|im|am|an|bei|of|by|for|seit|für|and \d)\b)"
)
_A_PERSON = re.compile(r"\b(?:i|we|he|she|someone|somebody|anyone|jemand|ich|wir)\b")


def _clause_end(low: str, at: int) -> int | None:
    """Where the clause that begins at *at* ends: a comma, "then", the first verb of the action,
    or its own verb. ``None`` when none of these stands there."""
    ends = [m.start() for m in [_CLAUSE.search(low, at)] if m]
    # German orders stand after the clause's own verb; "Front door lock abgeschlossen" is a name.
    for m in () if GERMAN.search(low) else _ACTS.finditer(low, at):
        before, after = tokens(low[at : m.start()]), tokens(low[m.end() :])
        if (
            len(before) > 1
            and before[-1].text not in _NO_ORDER_AFTER
            and not (after and after[0].text in _NO_ORDER_BEFORE)
        ):
            ends.append(m.start())
            break
    for m in _HAPPENS.finditer(low, at):
        # "when someone opens the door": the thing follows the verb.
        if not (m["by"] and _A_PERSON.search(low, at, m.start())):
            ends.append(m.end())
            break
    return min(ends) if ends else None


def start_span(low: str, start_words: str) -> tuple[int, int] | None:
    """Where the words about the start device stand: the whole clause from its "when", whatever
    the model copied of it. Without a "when", the model's copy."""
    said = lower(start_words).strip(" .,")
    copy = low.find(said) if said else -1
    found = list(_WHEN_WORD.finditer(low))
    if found:
        before = [m for m in found if copy >= 0 and m.start() <= copy]
        at = (before[-1] if before else found[0]).start()
        end = _clause_end(low, at)
        if end is None:
            copied = copy + len(said) if copy >= at else -1
            last = bool(low[:at].strip(" ,.!"))
            end = copied if copied > 0 and not last else len(low.rstrip(" .!?"))
        end = at + len(low[at:end].rstrip())
        if low[:at].strip(" ,.!?") or low[end:].strip(" ,.!?"):
            return at, end
    if copy < 0:
        return None
    end = copy + len(said)
    longer = re.match(rf" ?(?:for |seit |für )?{_AMOUNT}(?: lang)?", low[end:])
    end += longer.end() if longer else 0
    return (copy, end) if low[:copy].strip(" ,.") or low[end:].strip(" ,.") else None


_STATE = re.compile(
    r"\b(?:has|have|had) been\b|\b(?:is|are|it's)\b(?! (?:seen|detected|sensed|picked"
    r"|registered)\b)"
    r"|\b(?:stays?|stayed|remains?|remained|bleibt|bleiben|ist|sind|war|seit)\b"
    r"|\b(?:länger|mehr) als\b|\b(?:longer|more) than\b"
)


def may_last(clause: str) -> bool:
    """Only a state can have held for some minutes: "has been open", "no motion". After an event
    ("opens", "is seen") an amount of time says how long the action lasts."""
    return bool(_STATE.search(clause) or NO_MOTION.search(clause))


def lasting_condition(low: str, span: tuple[int, int]) -> bool:
    """For a device start: a second "when" or "if", or "and the lamp is on" behind the start."""
    for m in _IF.finditer(low):
        if span[0] <= m.start() < span[1]:
            continue
        lead = tokens(low[m.end() : span[0]]) if m.end() <= span[0] else None
        # the word that leads to the start's words
        if lead is None or any(t.text not in _FILLER | _START_FILLER for t in lead):
            return True
    also = _AND_SO.search(low, span[0])
    return bool(also) and also.start() <= span[1] + 1


_AND_SO = re.compile(
    r"\b(?:and|und|sowie) (?:[\w']+ ){0,4}?(?:(?:is|are|ist|sind|it's) (?:still |noch )?"
    r"(?:on|off|open|closed|an|aus|offen|zu|auf)|(?:an|aus|offen|zu|auf) (?:ist|sind))\b"
)

# -- is it asked for ----------------------------------------------------------------------------

#: Words that make a sentence a wish, whatever its form.
_WISHED = re.compile(
    r"\b(?:please|pls|plz|bitte|kindly|should|shall|soll\w*|want\w*|need|möchte|i'd (?:like|love)"
    r"|i would (?:like|love)|would (?:it )?be|it'd be|make sure|automatically|automatisch"
    r"|(?:can|could|will|would) you|(?:kannst|könntest|würdest) du|hätte gern\w*"
    r"|wäre (?:es )?(?:schön|toll|nett|super)|dafür sorgen|be so kind|automation|automatisierung"
    r"|rule|regel|from now on|ab (?:jetzt|sofort)|lights out)\b"
)
_POLITE_START = re.compile(
    r"^\W*(?:(?:hi|hiya|hey|hello|yo|hallo|moin|huhu|ok|okay)\b(?: there\b)?\W*)*"
    r"(?:can|could|will|would|kann|könnte|kannst|könntest|würdest) (?:the|my|all|der|die|das|you"
    r"|du)\b"
)
#: Behind the start only what is asked of the reader: "will the lamp turn on?" is a question.
_CAN_YOU = re.compile(r", ?(?:(?:can|could|would|will) you|(?:kannst|könntest|würdest) du)\b")
#: "When it gets dark, will the lamp turn on?"
_ASKS = re.compile(
    r", ?(?:will|does|do|is|are|wird|werden|ist|sind|geht|gehen) (?!you\b)[^,]*\?\s*$"
)
#: A verb that tells someone to do it.
_ORDER = re.compile(
    r"\b(?:turn|switch|open|close|shut|dim|set|start|stop|play|pause|put|send|run|clean|vacuum|lock"
    r"|unlock|arm|disarm|raise|lower|heat|warm|pull|bring|fire(?= up)|power(?= up)|kick|make"
    r"|knip|tell|leave|keep|have(?= (?:the|my)\b)"
    r"|mach|mache|schalt|schalte|stell|stelle|fahr|fahre|dreh|drehe|lass|lasse|zieh|ziehe|dimm"
    r"|dimme"
    r"|starte|stoppe|pausiere|spiel|spiele|schließ|schließe|öffne|knips|sauge|halte|wechsel|schmeiß"
    r"|sag|schick)\b"
)
#: Before such a verb, these make it a report: "I turn on ...", "to turn off".
_WHO = _set("i we you he she they it wife husband to ich wir er sie es the a my die das der")
#: "das Licht um 7 ausschalten": the German way to write an order down.
_TO_DO = re.compile(
    r"\b\w*(?:schalten|machen|stellen|fahren|drehen|lassen|starten|stoppen|öffnen|schließen"
    r"|schliessen|dimmen|ziehen|saugen|schicken|pausieren|spielen|schmeißen|knipsen)\b"
)
#: "when the door opens", taken out before a sentence without an order is looked at.
_WHEN_IT = re.compile(
    rf"\b{_WHEN}\b[^,.;!?]*?\b(?:opens?|closes|goes|gets|comes|turns|is|are|it's|has(?: been)? \w+"
    r"|stays?|remains?|starts|stops|moves|sees|detects|picks up \w+|ist|sind|wird|war|bleibt|bewegt"
    r"|erkennt|sieht(?: was| etwas)?|regt|wurde|habe|hat|\w*geht|\w+(?<!ge)macht)\b"
)
#: What is left of a sentence after its conditions, for the look at a sentence without an order.
_AFTER_IF = re.compile(
    r"\b(?:when|whenever|as soon as|as long as|if|once|unless|wenn|sobald|falls|solange|nachdem)\b"
    r"[^,.;!?]*"
)
#: "porch lamp off at 7": a state or a value and no verb of a report.
_BARE = re.compile(
    r"\b(?:on|off|open|an|aus|auf|zu|ein|hoch|runter|offen|up|down)\b(?! (?:the|my|mon|tues|wednes"
    r"|thurs|fri|satur|sun))|\d ?(?:%|°|percent|prozent|degrees?|grad)"
)
_REPORTS = re.compile(
    r"\b(?:is|are|was|were|goes|went|comes|came|turns|turned|switches|switched|opens|opened|closes"
    r"|has|have|had|been|did|does|gets|got|starts|started|left|broke|forgot|runs|ran|ist|sind|war"
    r"|waren|geht|ging|läuft|lief|hat|habe|hatte|wurde|i|we|he|she|they|ich|wir)\b"
)
#: "It's dark, turn on the light": a reason to do it now, not a time.
_DARK_NOW = re.compile(
    r"(?:^|[,.;!?:]|\b(?:and|und|because|weil|denn)\b) *(?:it's|it is|es ist|es wird) "
    r"(?:(?:so|schon|getting|already|too|zu) )*(?:dark|dunkel)\b"
)


def is_request(low: str) -> bool:
    """Does the message ask for something? A statement or a question about the house does not."""
    if _DARK_NOW.search(low) or _ASKS.search(low):
        return False
    # "When it gets dark, can you ..." asks as much as "Can you ...".
    if _WISHED.search(low) or _POLITE_START.match(low) or _CAN_YOU.search(low):
        return True
    rest = _WHEN_IT.sub(" ", low)
    for m in _ORDER.finditer(rest):
        before = tokens(re.split(r"[,.;:!?]", rest[: m.start()])[-1])
        if m[0] == "have" and re.search(r"\bbeen\b", rest):
            continue
        if not before or before[-1].text not in _WHO:
            return True
    if _TO_DO.search(rest) and not re.search(r"\b(?:ich|wir)\b", rest):
        return True
    # Without the conditions up to the next comma, else without "when the door opens" alone.
    return any(
        _BARE.search(said) and not _REPORTS.search(said)
        for said in (_AFTER_IF.sub(" ", low), _AFTER_IF.sub(" ", rest))
    )


# -- the words --------------------------------------------------------------------------------

#: A word for an action or a change, by what it says.
_SAYS = {
    "on": "on ein an anschalten einschalten anmachen angehen angeht angemacht anschalte "
    "einschalte anmache anzuschalten einzuschalten anzumachen anzugehen angeschaltet "
    "eingeschaltet anschaltet einschaltet anmacht anschmeißen anschmeisse anschmeissen anschmeiße "
    "anknipsen anknipse",
    "off": "off aus ausschalten ausmachen ausgehen ausgeht ausgemacht ausschalte ausmache "
    "auszuschalten auszumachen auszugehen ausgeschaltet ausschaltet abschalten abschalte "
    "abschaltet abgeschaltet ausknipsen ausmacht abzuschalten abmachen abmacht abzumachen abgehen "
    "abgeht abzugehen abknipsen",
    "open": "open opens opened up auf hoch rauf hinauf raise offen öffne öffnen öffnet "
    "geöffnet aufmacht aufmachen aufgehen aufgeht hochfahren hochgehen hochmachen aufzumachen "
    "hochzufahren aufgemacht hochziehen hochzieht hochgefahren hochgezogen rauffahren",
    "close": "close closes closed shut down zu runter herunter hinunter lower schließe "
    "schliesse schließen schliessen schließt schliesst zumachen zugehen zugeht runterfahren "
    "herunterfahren runtergehen zuzumachen geschlossen zugemacht runterlassen runterlässt "
    "herunterlassen runterziehen runterdrehen runtergefahren heruntergefahren zumacht",
    "dim": "dim dimmed dimme dimmen dimm",
    "play": "play spiel spiele spielen abspielen",
    "pause": "pause pausiere pausieren stop stopp stoppe stoppen anhalten",
    "start": "start starts starte starten run clean saug sauge saugen saugt staubsaugen putzen "
    "losschicken losfahren loslegen loslegt laufen mitlaufen anlaufen",
    "home": "home back dock base zurück station",
    "lock": "lock locks locked abschließe abschließt abschließen abgeschlossen verriegelt "
    "verriegle",
    "unlock": "unlock unlocks unlocked aufschließe aufschließt aufschließen aufgeschlossen "
    "entriegelt entriegle",
    "motion": "motion movement bewegung",
}
_WORD_SAYS = {word: what for what, words in _SAYS.items() for word in words.split()}
#: Which of them each action may be asked with.
_ASKED_WITH = {
    "turn_on": _set("on"),
    "turn_off": _set("off"),
    "open": _set("open"),
    "close": _set("close"),
    "play": _set("play on start"),
    "pause": _set("pause"),
    "start_cleaning": _set("start on"),
    "return_to_base": _set("home"),
}
_WITH_A_VALUE = _set("on dim open close")  # "turn the heating down to 18"
_DIRECTIONS = frozenset(
    names.fold(w) for what in ("on", "off", "open", "close", "dim") for w in _SAYS[what].split()
)
_AGAINST = (_set("on off"), _set("open close"))
#: A plain switch, light or fan is switched on by "start" and off by "stop".
_STARTABLE = _set("switch light fan")
_OF_CLEANING = _set("clean saug sauge saugen saugt staubsaugen putzen")
_STOP = _set("stop stopp stoppe stoppen")

#: A verb of several words: what it says stands on the word ``v``, the other words of the match
#: are read with it.
_PHRASES = tuple(
    (re.compile(pattern), says)
    for pattern, says in (
        (r"\b(?P<v>fire|power) up\b", "on"),
        (r"\bkick (?P<v>off)\b", "start"),
        # "schalte das Licht ab", not "ab 6:15" or "ab jetzt"
        (r"\b(?:schalt|dreh)\w*\b[^,.;!?]*?\b(?P<v>ab)\b(?= *(?:$|[,.;!?]|und\b|um\b))", "off"),
        (r"\b(?P<v>send)\b(?=[^,.;!?]*?\b(?:home|back|dock|base)\b)", "home"),
        (r"\bgets? (?P<v>going)\b", "start"),
        (r"\bshut (?P<v>off)\b", "off"),
        (r"\b(?P<v>shut)(?=(?: (?!and\b|und\b)[\w']+){1,4}? off\b)", "off"),
        (r"\blights (?P<v>out)\b", "off"),
        (r"\bon (?P<v>pause)\b", "pause"),
        # "warm the bathroom to 22" only: "on warm days" is a limit.
        (r"(?P<v>)\bwarm(?: up)?(?= (?:[\w']+ ){1,5}?(?:to|auf) \d)", ""),
        (r"\b(?P<v>start) cleaning(?: with)?\b", "start"),
        (r"\bhalte?\b(?=[^,.;!?]*?\b(?P<v>an)\b)", "pause"),
    )
)
#: "die Rollos sind unten": only of the start, "unten" alone may mean downstairs.
_DOWN_OR_UP = ((re.compile(r"\b(?P<v>unten)(?= (?:ist|sind)\b)"), "close"),)


def _phrases(
    low: str, start: tuple[int, int] | None = None
) -> tuple[dict[int, str], list[tuple[int, int]]]:
    """What a verb of several words says, by the place of its word, and the words read with it."""
    says: dict[int, str] = {}
    spans = []
    found = [(m, what) for p, what in _PHRASES for m in p.finditer(low)]
    if start:
        found += [(m, what) for p, what in _DOWN_OR_UP for m in p.finditer(low, *start)]
    for m, what in found:
        a, b = m.span("v")
        says[a] = what
        spans += [(m.start(), min(a, m.end())), (min(b, m.end()), m.end())]
    return says, [(a, b) for a, b in spans if a < b]


def _said_by(t: Token, says: dict[int, str]) -> str | None:
    return says.get(t.at) or _WORD_SAYS.get(t.text)


_FILLER = _set(
    # English
    "the a my our all both every each always please kindly can could would will you i i'd we want "
    "like to it it's is gets get goes has have been be being when whenever as soon time at "
    "in on of for automatically make sure that hey hi ok okay lumogis and then also sharp "
    "exactly turn turns turned switch switches switched put set make have o'clock there so "
    # German
    "der die das den dem des ein eine einen einem einer mein meine meinen meinem unser unsere "
    "unseren bitte und sowie wenn sobald jeden jede jedes jedem immer dann soll sollen sollte "
    "im ins am um es wird werden ist sind automatisch kannst du könntest würdest ich möchte "
    "will hätte gern gerne mal doch hallo alle beide uhr zum zur bei mach mache macht machen "
    "schalt schalte schaltet schalten stell stelle stellt stellen fahr fahre fahren fährt dreh "
    "drehe lass lasse lassen dass genau pünktlich sich gehen geht werde wurde auch too"
    # politeness: none of these narrows or turns round a wish
    " thanks thank danke me mir need come comes should shall pls plz hiya yo moin huhu hello"
    " kindly immediately sofort"
    # verbs without a direction of their own: an action still needs one, or a value
    " zieh ziehe pull bring knip knips schmeiß schmeiss schmeißen have has itself steht hätte"
    " könnte dort"
)
#: Filler of the start's clause only.
_START_FILLER = _set(
    "i ich someone somebody anyone jemand man there's there seen detected sees detects sensed "
    "erkannt registriert gibt switched turned turns are sind"
)
#: Words that belong to the kind of a device, beyond the ones commands know.
_KINDS = {
    "light": "light lights lamp lamps licht lichter lampe lampen leuchte leuchten beleuchtung "
    "brightness helligkeit",
    "cover": "blind blinds shutter shutters curtain curtains shade shades cover covers rollo "
    "rollos rollladen rolladen rollläden rolläden jalousie jalousien rollladens",
    "climate": "heating heater thermostat heizung heizungen temperature temperatur",
    "fan": "fan fans ventilator lüfter speed",
    "media_player": "tv television fernseher radio speaker lautsprecher music musik volume "
    "lautstärke telly",
    "vacuum": "vacuum hoover robot staubsauger saugroboter roboter",
    "switch": "switch plug plugs outlet socket sockets steckdose steckdosen schalter stecker",
    "binary_sensor": "door window sensor tür fenster motion movement bewegung bewegungsmelder "
    "bewegungssensor melder",
    "lock": "lock schloss",
}
_ALIKE = {"cover": "blind", "climate": "heating", "media_player": "media"}


def kind_words(domain: str) -> frozenset[str]:
    """Folded."""
    said = targets.kind_words(_ALIKE.get(domain, domain)) | targets.kind_words(domain)
    return frozenset(names.fold(w) for w in (said | _set(_KINDS.get(domain, ""))))


def all_kind_words() -> frozenset[str]:
    return frozenset().union(*(kind_words(d) for d in _KINDS))


#: Words for one kind of thing, any of which the model may give for another of its group.
_SAME_KIND = tuple(
    frozenset(names.fold(w) for w in group.split())
    for group in (
        *(v for k, v in _KINDS.items() if k != "binary_sensor"),
        "door tür",
        "window fenster",
        "sensor motion movement bewegung bewegungsmelder bewegungssensor melder",
    )
)
#: "warm it to 18 degrees" says heating.
_SAID_BY_ITS_UNIT = (_KINDS["climate"].split(), _set("warm heat degrees degree grad °"))


def is_said(words: str, said: Collection[str], rooms: Sequence[Collection[str]] = ()) -> bool:
    """Does every word of a device or a room stand among *said*, the folded words of the message:
    itself, a part of one of them, its parts, a word for the same kind of thing, or another name
    of the same room (*rooms*: the words of each room's names)?"""

    def stands(word: str) -> bool:
        return made_of(word, said) or (
            len(word) > 2 and any(s.startswith(word) or s.endswith(word) for s in said)
        )

    def one(word: str) -> bool:
        units, unit_said = _SAID_BY_ITS_UNIT
        return (
            word in _FILLER
            or word.isdigit()
            or stands(word)
            or any(word in group and any(map(stands, group)) for group in _SAME_KIND)
            or any(word in room and any(map(stands, room)) for room in rooms)
            or (word in units and not unit_said.isdisjoint(said))
        )

    return all(one(w) for w in names.normalise(names.fold(words)))


def thing_words(words: str) -> list[str]:
    """What is left of an action's words without its verb and the small words: the thing."""
    return [
        t.text
        for t in tokens(words.replace("’", "'"))
        if not t.text[0].isdigit()
        and t.text.lower() not in _WORD_SAYS
        and t.text.lower() not in _FILLER
    ]


#: No device or room is called by a longer word, and a run of letters costs nothing.
_LONGEST_WORD = 40


def made_of(word: str, pieces: Collection[str]) -> bool:
    """ "küchenlicht" from "küche" and "licht" (folded), with German linking letters."""
    if word in pieces:
        return True
    if len(word) > _LONGEST_WORD:
        return False
    rest_is = [False] * (len(word) + 1)  # is word[i:] made of the pieces?
    for i in reversed(range(len(word))):
        rest_is[i] = word[i:] in pieces or any(
            rest_is[at] and _is_head(word[i:at], pieces) for at in range(i + 3, len(word) - 2)
        )
    return rest_is[0]


def _is_head(head: str, pieces: Collection[str]) -> bool:
    return head in pieces or (head[-1] in "ns" and head[:-1] in pieces)


@dataclass(frozen=True)
class Token:
    at: int
    end: int
    text: str

    @property
    def folded(self) -> str:
        return names.fold(self.text)


_TOKEN = re.compile(r"\d+(?:[.,:]\d+)*|[^\W\d_]+(?:'[^\W\d_]+)*|%|°")


def tokens(text: str) -> list[Token]:
    return [Token(m.start(), m.end(), m[0]) for m in _TOKEN.finditer(text)]


# -- what a verb says -------------------------------------------------------------------------


def said_to_do(text: str, german: bool) -> set[str]:
    """What the words of an action say happens: "on", "off", "open", "play", "start" and so on.
    *german*: the message is, so that "an" is a direction."""
    low = lower(text)
    says, spans = _phrases(low)
    every = tokens(_blank(low, spans))
    found = set()
    for i, t in enumerate(every):
        what = _said_by(t, says)
        after = every[i + 1].text if i + 1 < len(every) else ""
        if (
            what in (None, "motion", "dim", "lock", "unlock")
            or _place_on(every, t)
            or (t.text == "an" and not german)
            or (t.text == "ein" and after not in ("", "und", "bitte"))  # "ein Licht"
        ):
            continue
        found.add(what)
    return found


# -- slips of the keyboard --------------------------------------------------------------------


def _swapped(word: str) -> set[str]:
    return {word[:i] + word[i + 1] + word[i] + word[i + 2 :] for i in range(len(word) - 1)}


#: "teh", "theres": a small word with two letters swapped or its apostrophe left out. Read past,
#: never rewritten, and only of words that name no direction, day, time, device, room,
#: condition or negation and join no clauses.
_SLIPPED = frozenset(
    slip
    for word in "the please should could there's that's".split()
    for slip in (_swapped(word) | {word.replace("'", "")}) - {word}
)


# -- "the fountain, I mean" -------------------------------------------------------------------


def without_explanations(
    message: str, device_names: Collection[str]
) -> tuple[str, list[str], bool]:
    """The message without "(Front door lock)", "also die Hallway light" or "the Fountain I
    mean", the devices so named, and whether each stands directly behind its own name. The caller
    checks that they are ones already meant, and else that there is only one device."""
    text = " ".join(message.split())
    named: list[str] = []
    behind = True
    article = r"(?:(?:the|die|der|das|den) )?"
    for name in sorted(device_names, key=len, reverse=True):
        said = re.escape(" ".join(name.split()))
        # "also" is "that is" in German and one more thing in English.
        so = "also|" if GERMAN.search(lower(text)) else ""
        for pattern in (
            rf" ?\( ?{article}{said} ?\)",
            rf", ?(?:{so}ich meine|i mean|that is|that's),? {article}{said}(?![\w])",
            rf", ?{article}{said},? (?:i mean|meine ich)(?![\w])",
        ):
            found = list(re.finditer(pattern, text, flags=re.I))
            for m in reversed(found):
                before = text[: m.start()].rstrip(" ,").lower()
                behind = behind and bool(re.search(rf"(?<![\w]){said.lower()}$", before))
                text = text[: m.start()] + text[m.end() :]
            if found:
                named.append(name)
    return text, named, behind


@dataclass(frozen=True)
class Ask:
    """One action of the automation: what it does and the words the member used for it."""

    do: str
    words: str  # device and room
    value: float | None = None
    domain: str = ""  # of the devices it switches


@dataclass(frozen=True)
class Read:
    """What the fields and the devices say, for the words to be checked against."""

    asks: Sequence[Ask]
    names: Sequence[str]  # names and areas of the devices the automation uses
    domains: Collection[str]  # of the devices it switches
    model_words: Sequence[str]  # the model's device and room words
    hour: int | None = None  # a clock start
    sun: str | None = None  # a sun start
    start: tuple[int, int] | None = None  # a device start: where its words stand
    change: str = ""  # open, close, on, off, lock, unlock, motion or still
    start_domain: str = ""  # its kind words count in the start's words only
    start_names: Sequence[str] = ()  # these and the next count in the start's words only
    start_model_words: Sequence[str] = ()
    for_minutes: int = 0
    alone: Collection[str] = ()  # words that name a device or its room by themselves
    start_alone: Collection[str] = ()
    ends_itself: bool = False  # "when it has been on for 30 minutes, turn it off again"


_PART_WORDS = {
    "morning": "morning", "mornings": "morning", "morgen": "morning", "morgens": "morning",
    "früh": "morning", "vormittag": "morning", "vormittags": "morning",
    "afternoon": "afternoon", "afternoons": "afternoon", "nachmittag": "afternoon",
    "nachmittags": "afternoon", "evening": "evening", "evenings": "evening", "abend": "evening",
    "abends": "evening", "night": "night", "nights": "night", "nightly": "night",
    "nacht": "night", "nachts": "night",
}  # fmt: skip
#: What a device start can't have beside it.
OF_THE_CLOCK = frozenset(_PART_WORDS) | _set("day daytime tag tagsüber dark dunkel noon mittag")
NO_MOTION = re.compile(
    r"\bno (?:more |longer )?(?:motion|movement)\b|\b(?:motion|movement) (?:has )?(?:stops|stopped"
    r"|ends|ended)\b|\bno longer (?:sees?|detects?) (?:any )?(?:motion|movement)\b"
    r"|\b(?:keine[n]? bewegung)(?: mehr)?\b|\bnicht mehr (?=(?:\w+ ){0,3}?bewegung)"
    r"|\bbewegung (?:\w+ ){0,3}?(?:aufhört|endet|nicht mehr)\b"
    r"|\bnothing (?:has )?move[sd]?\b|\b(?:sich )?nichts (?:mehr )?(?:bewegt|regt)(?: sich)?\b"
)
#: "picks up movement", "jemanden erkennt": the ways to say a motion sensor sees something.
_MOTION_SAID = re.compile(
    r"\b(?:picks? up|picked up|sees|detects|senses|registers|erkennt|sieht|registriert|meldet)"
    r"(?: (?:any|some|a|eine|einen))?"
    r" (?:motion|movement|someone|somebody|something|anyone|person"
    r"|jemanden|jemand|etwas|was|bewegung)\b"
    r"|\b(?:jemanden|jemand|etwas|was|bewegung) (?:erkennt|sieht|registriert|meldet)\b"
    r"|\bsich\b(?=(?: \w+){0,3}? (?:etwas|jemand|was) (?:bewegt|regt)\b)"
    r"|\b(?:etwas|jemand|was) (?:bewegt|regt)(?: sich)?\b|\b(?:something|someone|somebody) moves\b"
)
_CHANGES = {
    "on": "turns_on",
    "off": "turns_off",
    "open": "opens",
    "close": "closes",
    "lock": "locks",
    "unlock": "unlocks",
}


#: After one of these, "on the porch light" switches it on; after anything else it is a place.
_PUTS = frozenset(
    "turn turns turning turned switch switches switching switched power fire put kick".split()
)


def _place_on(every: list[Token], t: Token) -> bool:
    """ "the lamp on the porch", "an der Tür": a place, not a direction."""
    i = every.index(t)
    return (
        t.text in ("on", "an")
        and i + 1 < len(every)
        and every[i + 1].text in _ARTICLES
        and not (i and every[i - 1].text in _PUTS)
    )


def change_said(clause: str) -> str | None:
    """What the words about the start say happens, when they say one thing only."""
    low = lower(clause)
    if NO_MOTION.search(low):
        return "still"
    if _MOTION_SAID.search(low) or re.search(r"\bmotion\b|\bmovement\b|bewegung", low):
        return "motion"
    says, spans = _phrases(low, (0, len(low)))
    every = tokens(_blank(low, spans))
    german = bool(GERMAN.search(low))
    found = [
        (t.text, _CHANGES[what])
        for t in every
        if (what := _said_by(t, says)) in _CHANGES
        and not _place_on(every, t)
        and not (t.text == "an" and not german)
    ]
    if len({c for _, c in found}) > 1:  # "the lock is unlocked": "lock" names the thing
        found = [(w, c) for w, c in found if w != "lock"]
    changes = {c for _, c in found}
    return changes.pop() if len(changes) == 1 else None


# -- the schedule words -----------------------------------------------------------------------

#: Words ``clock_words`` blanks beside a time that are no time themselves.
_ARTICLES = _set("the a an der die das den dem ein eine einen")
_BESIDE_A_TIME = _set("in the on of am at der die")
_CONNECTS = re.compile(r"\b(?:and|und|then|dann|sowie)\b|[,;]|(?<!\d)\.(?!\d)")
_BEFORE_A_RHYTHM = _set("every each jeden jede immer at in the am please bitte")


def _clock_spans(low: str, left: str) -> list[tuple[int, int]]:
    """The words of the clock times."""
    return [
        (t.at, t.end)
        for t in tokens(low)
        if not left[t.at : t.end].strip()
        and t.text not in _PART_WORDS
        and t.text not in _BESIDE_A_TIME
    ]


def _sun_spans(low: str, sun: str | None) -> list[tuple[int, int]]:
    if not sun:
        return []
    word = SUNSET if sun == "sunset" else SUNRISE
    # "dark in the hall" is a light sensor, not the sun.
    spans = [m.span() for m in word.finditer(low) if not re.match(r" (?:in|im) ", low[m.end() :])]
    offset = sun_offset(low)
    return spans + ([offset[1]] if offset else [])


def _is_name(every: list[Token], i: int, said: Sequence[list[str]], kinds: frozenset[str]) -> bool:
    """ "night light": the next word is that name's next word, or the word for its kind."""
    if i + 1 >= len(every):
        return False
    word, after = every[i].folded, every[i + 1].folded
    return any(
        word in name and (after in kinds or after in name[name.index(word) + 1 :][:1])
        for name in said
    )


def _parts(low: str, read: Read) -> list[Token]:
    """The words for a part of the day that are not a device's name."""
    every = tokens(low)
    said = _name_words((*read.names, *read.start_names, *read.model_words))
    kinds = all_kind_words()
    return [
        t
        for i, t in enumerate(every)
        if t.text in _PART_WORDS and not _is_name(every, i, said, kinds)
    ]


def _part_spans(low: str, left: str, read: Read) -> list[tuple[int, int]]:
    """The parts of the day that agree with the start and belong to its time: nothing joins
    them to another clause, or they open the sentence about its one action."""
    anchors = _clock_spans(low, left) if read.hour is not None else _sun_spans(low, read.sun)
    dotless = re.sub(r"\b([ap])\.m\.?", r"\1 m ", low)
    spans = []
    for t in _parts(low, read):
        part = _PART_WORDS[t.text]
        agrees = (read.hour is not None and read.hour in PART_HOURS[part]) or (
            (read.sun == "sunset" and part in ("evening", "night"))
            or (read.sun == "sunrise" and part == "morning")
        )
        if not agrees:
            continue
        beside = any(
            not _CONNECTS.search(dotless[min(b, t.end) : max(a, t.at)]) for a, b in anchors
        )
        leads = len(read.asks) < 2 and all(x.text in _BEFORE_A_RHYTHM for x in tokens(low[: t.at]))
        if beside or leads:
            spans.append((t.at, t.end))
    return spans


def _wrong_part_of_day(low: str, read: Read) -> bool:
    """ "Freitagabend": the day is read, its part has to agree too."""
    for m in re.finditer(rf"\b{_FULL}\b", low):
        part = re.search(r"(morgen|früh|abend|nacht|mittag|vormittag)s?$", m[0])
        word = _PART_WORDS.get(part[1]) if part else None
        if word and read.hour is not None and read.hour not in PART_HOURS[word]:
            return True
    return False


#: Words that change nothing about the wish.
_IDLE = re.compile(
    r"\bfrom now on\b|\bab (?:jetzt|sofort)\b|\bas well\b(?! as\b)"
    r"|\b(?:go|came|went)(?= (?:on|off|up|down|to)\b)"
    r"|(?<!the )\bback(?= (?:on|off)\b)"  # "switch it back on", not "at the back"
)
_OUTSIDE = r"(?:outside|draußen)"
#: A wish said politely. The words count only together, so none of them is filler alone.
_POLITELY = re.compile(
    r"\b(?:(?:it )?would (?:it )?be|it'd be) (?:so )?(?:nice|great|lovely) if\b"
    r"|\bi(?:'d| would) love\b|\bbe so kind (?:as )?to\b"
    r"|\bw[aä]re (?:es )?(?:schön|toll|nett|super),? wenn\b|\bdafür sorgen\b"
)


def without_politeness(low: str) -> str:
    """So that the "if" of "would be nice if" is no condition."""
    return _blank(low, [m.span() for m in _POLITELY.finditer(low)])


def _idle(low: str, sun: str | None) -> list[tuple[int, int]]:
    spans = [m.span() for m in (*_IDLE.finditer(low), *_POLITELY.finditer(low))]
    # "only on weekdays": said of the days alone.
    for at, _ in _day_spans(low):
        if only := re.search(r"\b(?:only|nur) $", low[:at]):
            spans.append(only.span())
    if sun:  # "dark outside", "draußen dunkel"
        word = SUNSET if sun == "sunset" else SUNRISE
        for m in word.finditer(low):
            if after := re.compile(rf" {_OUTSIDE}\b").match(low, m.end()):
                spans.append(after.span())
            if before := re.search(rf"\b{_OUTSIDE} $", low[: m.start()]):
                spans.append(before.span())
    return spans


def misplaced(low: str, left: str, read: Read) -> bool:
    """With several actions the schedule words stand before the first or after the last of
    them, and not the same kind at both ends: else one of them belongs to one action."""
    if len(read.asks) < 2:
        return False
    slots = [
        (a, b, "time")
        for a, b in (
            *_clock_spans(low, left),
            *((t.at, t.end) for t in _parts(low, read)),
            *_sun_spans(low, read.sun),
        )
    ]
    slots += [(a, b, "days") for a, b in _day_spans(low)]
    slots += [(*m.span(), "days") for m in _DAILY.finditer(low)]
    taken = _blank(low, [(a, b) for a, b, _ in slots] + _idle(low, read.sun))
    named = _named((*read.names, *read.model_words))
    kinds = frozenset().union(*(kind_words(d) for d in read.domains))
    acts = [
        t.at
        for t in tokens(taken)
        if not (read.start and read.start[0] <= t.at < read.start[1])
        and (
            (t.text in _WORD_SAYS and t.text != "an")
            or (t.text not in _FILLER and made_of(t.folded, named | kinds))
        )
    ]
    if not acts:
        return False
    first, last = acts[0], acts[-1]
    # "A on and B only on Mondays": said of B alone.
    for at, _ in _day_spans(low):
        only = re.search(r"\b(?:only|nur)(?: (?:on|at|am))? $", low[:at])
        if only and only.start() > first:
            return True
    if any(first < a < last for a, _, _ in slots):
        return True
    return bool({k for _, b, k in slots if b <= first} & {k for a, _, k in slots if a > last})


#: "-5", "< 18", "über 21": not the value that was read.
_COMPARED = re.compile(r"(?:[-+−±<>≤≥~]|\b(?:minus|plus|über|unter|above|below)) ?$")


#: "um 30 Prozent", "down 20 percent": by so much, not to it.
_UP_OR_DOWN = r"(?:up|down|hoch|runter|herunter|rauf|höher|higher|lower)"
_TO_IT = re.compile(r"\b(?:to|auf|at|zu|bei) $")


def _relative(low: str, a: int, b: int) -> bool:
    before = low[:a]
    if _TO_IT.search(before):
        return False
    if re.search(rf"\bum $|\b{_UP_OR_DOWN} (?:by )?$", before):
        return True
    clause = re.split(r"[,;.!?]|\b(?:and|und|then|dann)\b", low[b:])[0]
    return bool(re.match(rf"(?: [\w']+){{0,2}}? {_UP_OR_DOWN}\b", clause))


def _values(low: str, said: str, read: Read) -> list[tuple[int, int]]:
    """The values of the actions in *low*; *said* is the message with nothing blanked."""
    spans = []
    for value in {a.value for a in read.asks if a.value is not None}:
        number = f"{value:g}".replace(".", "[.,]")
        spans += [
            m.span()
            for m in re.finditer(
                rf"(?:\b(?:to|auf|at|zu|bei) )?(?<![\d.,:])(?P<v>{number})(?![\d:]|[.,]\d)"
                r"(?: ?(?:%|percent\b|per cent\b|prozent\b|degrees?\b|grad\b|° ?[cf]?\b|°))?",
                low,
            )
            if not _COMPARED.search(low[: m.start("v")])
            and not _relative(said, m.start("v"), m.end())
        ]
    return spans


def _name_words(said: Sequence[str]) -> list[list[str]]:
    return [names.normalise(names.fold(n)) for n in said]


def _named(said: Sequence[str]) -> frozenset[str]:
    """The folded words of some names, as far as they can make a word understood."""
    words = [w for n in _name_words(said) for w in n]
    # A name never makes a direction understood: "on" in "Lamp on the porch" does not count.
    return frozenset(words) - _DIRECTIONS


#: "create a rule that ..." says what the card is, not what it does.
_ASKS_FOR_IT = re.compile(
    r"\b(?:set up|create|make)(?: me)? (?:an? )?(?:automation|rule)\b"
    r"|\b(?:erstell\w*|leg\w*)(?: mir)? (?:bitte )?eine (?:automation|regel)\b(?: an\b)?"
)


def _by_name(
    low: str,
    every: list[Token],
    i: int,
    region: list[Token],
    said: list[list[str]],
    kinds: frozenset[str],
    alone: Collection[str],
) -> bool:
    """Is this word of a name said of that device? Beside another word of the name or a kind
    word in the same clause; alone only a room's word or the whole name, once in its part. A
    word for a part of the day only before the name's next word or the kind word."""
    word = every[i].folded
    if every[i].text in OF_THE_CLOCK:
        return _is_name(every, i, said, kinds)
    beside = {
        every[j].folded
        for j in (i - 1, i + 1)
        if 0 <= j < len(every)
        and not re.search(
            r"[,;.!?]", low[min(every[i].end, every[j].end) : max(every[i].at, every[j].at)]
        )
    }
    if word in alone or made_of(word, alone | all_kind_words()):  # "küchenrollos"
        return [t.folded for t in region].count(word) == 1
    return any(word in name and beside & (kinds | (set(name) - {word})) for name in said)


def _clauses(low: str, start: tuple[int, int] | None) -> list[int]:
    """The edges of the parts of a message, the start's words being one of their own."""
    cuts = [
        m.start()
        for m in re.finditer(
            r"[;!?]|,(?!\d)|(?<!\d)\.|\.(?!\d)|\b(?:and|und|sowie|then|dann)\b", low
        )
    ]
    if start:
        cuts = [c for c in cuts if not start[0] < c < start[1]] + list(start)
    return sorted({0, len(low), *cuts})


def unread(low: str, left: str, read: Read) -> list[Token]:
    """The words of the message that nothing understood, in order.

    ``low`` is :func:`lower` of the message, ``left`` the same with the clock times blanked.
    """
    spans = _day_spans(low) + [m.span() for m in _DAILY.finditer(low)]
    spans += _part_spans(low, left, read) + _idle(low, read.sun)
    says_at, with_verbs = _phrases(low, read.start)
    spans += with_verbs
    if read.hour is not None:  # "from 6:15", "starting at 6", "punkt 8"
        began = r"\bstarting(?= at\b)|\b(?:from|ab)(?= (?:\d|quarter\b|half\b))"
        began += r"|\bpunkt(?= (?:mitternacht|midnight|mittag|noon)\b)"
        spans += [m.span() for m in re.finditer(began, low)]
    if read.ends_itself:  # "schalt sie wieder aus": the device that started it
        spans += [
            m.span()
            for m in re.finditer(r"\b(?:again|wieder|it|sie|es|ihn)\b", low)
            if not (read.start and read.start[0] <= m.start() < read.start[1])
        ]
    rest = _blank(left, spans)
    rest = _blank(rest, _sun_spans(low, read.sun))
    if read.start:
        a, b = read.start
        for m in AMOUNT.finditer(rest, a, b):
            if minutes_of(m) == read.for_minutes:
                long = re.compile(r" lang\b").match(rest, m.end(), b)
                before = re.compile(
                    r"\b(?:(?:for )?(?:more|longer) than|länger als|mehr als|for at least|for"
                    r"|seit|für|at least|mindestens) $"
                ).search(rest, a, m.start())
                rest = _blank(
                    rest,
                    [(before.start() if before else m.start(), long.end() if long else m.end())],
                )
        # "closed again" is how it starts; "stays open for 5 minutes" is how long.
        stays = r"|stays?|stayed|remains?|remained|bleibt" if read.for_minutes else ""
        rest = _blank(
            rest,
            [m.span() for m in re.compile(rf"\b(?:again|wieder{stays})\b").finditer(rest, a, b)],
        )
        if read.change == "still":
            for m in list(NO_MOTION.finditer(rest, a, b)):
                rest = _blank(rest, [m.span()])
                if m[0].startswith("nicht mehr"):  # its "bewegung" stands further on
                    after = re.compile(r"bewegung").search(rest, m.end(), b)
                    rest = _blank(rest, [after.span()] if after else [])
                for seen in re.compile(r"\b(?:sieht|erkennt|registriert|war)\b").finditer(
                    rest, a, b
                ):
                    rest = _blank(rest, [seen.span()])
        if read.change == "motion":
            seen_at = [m.span() for m in _MOTION_SAID.finditer(rest, a, b)]
            rest = _blank(rest, seen_at)
    rest = _blank(rest, _values(rest, low, read))
    rest = _blank(rest, [m.span() for m in _ASKS_FOR_IT.finditer(rest)])

    switched = _named((*read.names, *read.model_words))
    starting = _named((*read.start_names, *read.start_model_words))  # in the start's words
    spoken = _name_words((*read.names, *read.model_words))
    spoken_at_start = _name_words((*read.start_names, *read.start_model_words))
    kinds = frozenset().union(*(kind_words(d) for d in read.domains))
    of_the_start = kind_words(read.start_domain) if read.start_domain else frozenset()
    german = bool(GERMAN.search(low))
    every = tokens(low)
    edges = _clauses(low, read.start)
    regions = [
        [t for t in every if a <= t.at < b and rest[t.at : t.end].strip()]
        for a, b in zip(edges, edges[1:])
    ]
    left_words: list[Token] = []
    actions: list[Token] = []  # the words for an action, checked clause by clause below
    mentioned: list[int] = []  # where a device is called by its kind, outside the start
    changed = read.start is not None and bool(
        (read.change == "still" and NO_MOTION.search(low, *read.start))
        or (read.change == "motion" and _MOTION_SAID.search(low, *read.start))
    )
    for i, t in enumerate(every):
        if rest[t.at : t.end].strip() == "":
            continue
        inside = read.start is not None and read.start[0] <= t.at < read.start[1]
        word, folded = t.text, t.folded
        after = every[i + 1].text if i + 1 < len(every) else ""
        says = _said_by(t, says_at)
        # "the back door light" is not explained by the back door that starts it.
        own = starting if inside else switched
        said = spoken_at_start if inside else spoken
        of_a_kind = kinds | (of_the_start if inside else frozenset())
        if word == "an" and not german:
            continue
        if word == "ein" and after and after not in ("und", "wenn", "um", "jeden", "bitte"):
            following = every[i + 1]
            if not (
                low[t.end : following.at].strip() or rest[following.at : following.end].isspace()
            ):
                continue  # "ein Licht": the article
        # "If the back door opens": the word that opens the start's words.
        if word in ("if", "falls", "after", "nachdem", "once") and read.start:
            if t.at <= read.start[0] and not low[t.end : read.start[0]].strip():
                continue
            if inside and not tokens(low[read.start[0] : t.at]):
                continue
        # "when the door and the window open" names a second thing that starts it.
        if inside and word in ("and", "und", "sowie", "or", "oder"):
            following = [x.folded for x in every[i + 1 :] if x.text not in _ARTICLES]
            if following and following[0] in all_kind_words():
                left_words.append(t)
                continue
        if inside and folded in of_the_start and not says:
            continue
        if says and inside:  # in the start's words: the change the automation waits for
            # A motion word left after "no motion" was taken out says the opposite, unless it
            # is part of the sensor's name.
            if says == "motion" and read.change == "still":
                beside = {every[j].folded for j in (i - 1, i + 1) if 0 <= j < len(every)}
                if not any(folded in n and beside & (set(n) - {folded}) for n in said):
                    left_words.append(t)
            elif says == read.change:
                changed = True
            elif not (folded in own or (word == "on" and after in ("the", "my"))):
                left_words.append(t)
            continue
        if not inside and word not in _FILLER:
            if folded in kinds or (folded not in own and made_of(folded, own | kinds)
                                   and any(folded.endswith(k) for k in kinds)):  # fmt: skip
                mentioned.append(t.at)
        if folded in own and folded not in kinds:
            alone = read.start_alone if inside else read.alone
            region = next(r for r in regions if t in r)
            if word in _FILLER or _by_name(low, every, i, region, said, of_a_kind, alone):
                continue
            left_words.append(t)
            continue
        if folded not in kinds and made_of(folded, own | kinds):
            continue
        if folded in kinds:
            # "and the lamp" is one more thing, unless a device or the member's word has it.
            before = [x.text for x in every[:i] if x.text not in ("the", "die", "der", "das")]
            if folded not in own and before and before[-1] in ("and", "und"):
                left_words.append(t)
            continue
        if says:
            actions.append(t)
            continue
        # "once it's dark", "once the door opens"; "once at 7" is one time only.
        if word == "once" and after in ("it", "it's", "the", "my"):
            continue
        if word in _FILLER or word in _SLIPPED or (inside and word in _START_FILLER):
            continue
        left_words.append(t)
    # One action, but "the hall light and the hall lamp": the second is one more thing.
    if len(read.asks) == 1 and not left_words:
        for m in re.finditer(r"\b(?:and|und|sowie)\b", low):
            if any(a < m.start() for a in mentioned):
                left_words += [t for t in every if t.at in mentioned and t.at > m.start()]
    # "Lass das Licht an" leaves it as it is.
    if any(t.text in ("on", "off", "an", "aus", "zu", "offen", "auf") for t in actions):
        left_words += [t for t in every if t.text in ("lass", "lasse", "lassen")]
    if read.start and not changed:
        left_words += [t for t in every if read.start[0] <= t.at < read.start[1]]
    if german:
        left_words += _an_of_a_direction(low, every, edges)
    if _wrong_part_of_day(low, read):
        left_words += [t for t in every if re.fullmatch(_FULL, t.text)]
    left_words += _wrong_way(low, every, actions, read, says_at)
    return sorted(set(left_words), key=lambda t: t.at)


#: "an Sonntagen", "an jedem Sonntag": there "an" can only belong to the day.
_AN_BEFORE_A_DAY = re.compile(r"an (?!(?:jedem|einem)\b|[a-zäöü]+en\b)")


def _an_of_a_direction(low: str, every: list[Token], edges: list[int]) -> list[Token]:
    """ "um 7 Uhr an sonntags aus": beside another direction, "an" may be one too."""
    spans = _day_spans(low)
    out = []
    for a, b in spans:
        if not _AN_BEFORE_A_DAY.match(low, a):
            continue
        start, end = max(e for e in edges if e <= a), min(e for e in edges if e > a)
        if any(
            start <= t.at < end
            and not any(x <= t.at < y for x, y in spans)
            and _WORD_SAYS.get(t.text) in ("on", "off", "open", "close")
            for t in every
        ):
            out += [t for t in every if t.at == a]
    return out


def _means(word: str, what: str | None, ask: Ask) -> bool:
    """May this word ask for that action?"""
    if what in (_WITH_A_VALUE if ask.value is not None else _ASKED_WITH.get(ask.do, frozenset())):
        return True
    if what == "start" and word not in _OF_CLEANING:  # "start the coffee machine", "run it at 23"
        return ask.value is not None or (ask.do == "turn_on" and ask.domain in _STARTABLE)
    return ask.do == "turn_off" and word in _STOP and ask.domain in _STARTABLE


def _number(text: str) -> float | None:
    """ "21,5" as a number; ``None`` for a word or a time."""
    return float(text.replace(",", ".")) if re.fullmatch(r"\d+(?:[.,]\d+)?", text) else None


def _wrong_way(
    low: str, every: list[Token], said: list[Token], read: Read, says_at: dict[int, str]
) -> list[Token]:
    """Each action needs a word of its own direction in its own part of the message, and every
    such word needs an action. A part without one borrows it: "turn off A and B", "A und B aus".
    """
    edges = _clauses(low, read.start)
    parts = [
        [
            t
            for t in every
            if a <= t.at < b and not (read.start and read.start[0] <= t.at < read.start[1])
        ]
        for a, b in zip(edges, edges[1:])
    ]
    parts = [
        p
        for p in parts
        if p and any(t.text not in ("and", "und", "sowie", "then", "dann") for t in p)
    ]
    if not parts:
        return []
    keys = {t.at for t in said}
    own = [[t for t in p if t.at in keys and not _place_on(every, t)] for p in parts]
    # "turn off the light on the porch" keeps that "on" out, "turn on the light" keeps it in.
    for p, words in zip(parts, own):
        if not words:
            words += [t for t in p if t.at in keys]
    bearing = [i for i, words in enumerate(own) if words]
    group: list[int | None] = []
    for i in range(len(parts)):
        if i in bearing:
            group.append(i)
            continue
        before = max((b for b in bearing if b < i), default=None)
        after = min((b for b in bearing if b > i), default=None)
        verb_last = before is not None and own[before][-1] == _last_word(parts[before])
        group.append(before if before is not None and (after is None or not verb_last) else after)
    located: list[list[int]] = []
    for ask in read.asks:
        wanted = set(names.normalise(names.fold(ask.words)))
        score = [len(wanted & {t.folded for t in p}) for p in parts]
        if not max(score):  # "Küchenlicht" for a "Licht" in the "Küche"
            score = [
                sum(any(len(w) > 2 and w in t.folded for t in p) for w in wanted) for p in parts
            ]
        best = max(score)
        # No part names it, and several say what to do: which is its own, nobody can tell.
        lost = not best and len(bearing) > 1
        located.append([] if lost else [i for i, n in enumerate(score) if n == best])
    wrong: list[Token] = []
    if not all(located):
        wrong = [t for p in parts for t in p]
    accepted: set[int] = set()
    for ask, where in zip(read.asks, located):
        hits = [
            t
            for i in where
            if group[i] is not None
            for t in own[group[i]]  # type: ignore[index]
            if _means(t.text, _said_by(t, says_at), ask)
        ]
        accepted.update(t.at for t in hits)
        # "A and B to 30", "A to 30 and B": the value stands with one of them only.
        if ask.value is not None and len(read.asks) > 1:
            stands = [t for t in every if _number(t.text) == ask.value]
            if not any(t in parts[i] for t in stands for i in where):
                wrong += stands or [t for i in where for t in parts[i]]
        if (
            not hits
            and ask.value is None
            and not any(own[group[i]] for i in where if group[i] is not None)
        ):
            wrong += [t for i in where for t in parts[i]]  # no word says what to do with it
    for words in own:
        kinds = {_said_by(t, says_at) for t in words}
        if any(pair <= kinds for pair in _AGAINST):
            wrong += words
        wrong += [t for t in words if t.at not in accepted and not _place_on(every, t)]
    # Every action without a value has a word that says it, or the part is not understood.
    if not wrong:
        for ask, where in zip(read.asks, located):
            near = [t for i in where if group[i] is not None for t in own[group[i]]]  # type: ignore[index]
            if ask.value is None and not any(
                _means(t.text, _said_by(t, says_at), ask) for t in near
            ):
                wrong += [t for i in where for t in parts[i]]
    return wrong


def _next(every: list[Token], t: Token) -> str:
    i = every.index(t)
    return every[i + 1].text if i + 1 < len(every) else ""


def _last_word(part: list[Token]) -> Token:
    words = [t for t in part if t.text not in ("bitte", "please", "and", "und", "then", "dann")]
    return (words or part)[-1]


#: A leftover that says nothing alone is quoted with what follows it.
_NEEDS_MORE = _set(
    "but not never except by no only nicht nur ohne this next diese diesen dieser nächste "
    "nächsten half halb außer"
)


def quote(message: str, found: Sequence[Token]) -> str:
    """The first stretch of *found*, as the member wrote it, 60 characters at most."""
    text = " ".join(message.split())
    first = last = found[0]
    every = tokens(lower(message))
    index = {t.at: i for i, t in enumerate(every)}
    for t in found[1:]:
        if index[t.at] - index[last.at] > 2 or re.search(r"[,;.]", text[last.end : t.at]):
            break
        last = t
    if first == last and first.text in _NEEDS_MORE:
        last = every[min(index[first.at] + 2, len(every) - 1)]
    said = text[first.at : last.end]
    return said if len(said) <= 60 else said[:59].rstrip() + "…"
