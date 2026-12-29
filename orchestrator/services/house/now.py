# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""How the house is *now* is read, never remembered (LUM-908). Pure: text in, answer out.

A summary of an earlier chat ("most windows are closed, the shed door is open") reads to a small
model like an answer to today's question, and so does its own answer from an hour ago. Two
helpers: :func:`to_look_up` recognises a question that needs a fresh look, and
:func:`without_states` takes old states out of remembered text.

NOTE: English and German words only. A miss leaves the model to call ``house_state`` itself; a
false hit costs one read, and the model is told to leave it aside.
"""

from __future__ import annotations

import re

#: The tool that reads the house as it is, and those whose answers are true only for a moment.
TOOL = "house_state"
READS = frozenset((TOOL, "house_timeline"))

_FOLLOW_UP_WORDS = 6
_SHORT_WORDS = 5
_LOOK_BACK = 4
#: A question about the home is short; a longer message is a text that was pasted in.
_MAX_QUESTION = 1000


def _re(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


# German compounds count ("Haustür", "Dachfenster"), but "Motor" is no "Tor".
_GARAGE = r"garages?|garagen\w*"
_GATE = r"gates?|(?:hof|garten|einfahrts|roll)?tor(?:e|en)?"
_WINDOW = r"windows?|\w*fenstern?"
_DOOR = r"\w*doors?|\w*t(?:ü|ue)r(?:en)?"
_LOCK = r"locks|(?:door|smart|dead)\s?(?:lock|bolt)s?|\w*t(?:ü|ue)rschl(?:oss|össer)"
_ALARM = r"alarms?|alarmanlage"
_KINDS = (
    ("garage", _re(rf"\b(?:{_GARAGE})\b")),
    ("gate", _re(rf"\b(?:{_GATE})\b")),
    ("windows", _re(rf"\b(?:{_WINDOW})\b")),
    ("doors", _re(rf"\b(?:{_DOOR})\b")),
    ("locks", _re(rf"\b(?:{_LOCK})\b")),
    ("alarm", _re(rf"\b(?:{_ALARM})\b")),
    ("blind", _re(r"\b(?:blinds?|rollos?|roll?l(?:a|ä)den)\b")),
)
_GARAGE_DOOR = _re(r"\bgarage\s+doors?\b")
#: Windows the program, and doors that are no way into the home.
_NOT_MEANT = _re(
    r"\b(?:microsoft\s+windows|windows\s+(?:\d+|xp|vista|updates?|laptop|pc|computer|defender"
    r"|server|version|apps?|licen[cs]e|license|installation)|open[\s-]source|open\s+house"
    r"|(?:nursing|funeral|care|retirement)\s+homes?|white\s+house|alarm\s+clocks?"
    r"|(?:fridge|freezer|oven|car|dishwasher|washing\s+machine)\s+(?:doors?|windows?)"
    r"|(?:kühlschrank|backofen|auto|spülmaschinen|waschmaschinen)t(?:ü|ue)r)\b"
)
_OPEN_OR_SHUT = (
    r"open|opened|closed|shut|ajar|tilted|locked|unlocked|unsecured|secured?|bolted"
    r"|offen|geöffnet|geschlossen|abgeschlossen|verschlossen|aufgeschlossen|verriegelt|entriegelt"
    r"|abgesperrt|zugesperrt|gekippt|zugemacht"
)
_ARMED = r"armed|disarmed|scharf|unscharf"
_STATE = _re(rf"\b(?:{_OPEN_OR_SHUT}|{_ARMED})\b")
# Words with other uses count only with the thing itself: "Ist die Haustür zu?", "alarm on".
_STATE_BESIDE = _re(
    r"\b(?:on|off|set|up|down|status|state|auf|zu|an|aus|oben|unten|ist|sind)"
    r"(?:\s+(?:(?:right\s+)?now|at\s+(?:home|the\s+moment)|tonight|yet|again|jetzt|gerade))*\W*$"
)
#: The house by its name: "is the house locked up?"
_HOUSE = _re(
    r"\b(?:house|home(?!\s+(?:network|office|loan|page|screen|button|address|insurance|work"
    r"|server|depot)\b)"
    r"|shed|haus|zuhause|überall|schuppen)\b"
)
# "Is everything closed and locked?", "what's open?": one word for all of it, one for its state,
# and besides these only small words. Any other word, and it is about something else ("are all my
# tasks closed?") and nobody wants their doors read for that.
_ALL_OF_IT = frozenset(
    "what whats everything anything something all alles irgendwas irgendetwas etwas".split()
)
_SMALL_WORDS = frozenset(
    "hey ok okay so and or but lumogis und oder is are isn aren t s re ist sind steht did have has"
    " been i we you anyone someone leave left if that it hab habe haben hast ich wir noch still"
    " oben unten irgendwo yet really properly well gut both the doors now right at home moment in"
    " house tonight jetzt gerade for night overnight upstairs downstairs up von auch wirklich"
    " there here not nicht".split()
)
_ENGLISH_STATES = frozenset(
    "open opened closed shut ajar tilted locked unlocked unsecured secure secured bolted".split()
)
_IS_IT = _re(
    rf"\b(?:is|are|ist|sind)\s+(?:it|they|es|sie)\s+(?:\w+\s+)?(?:{_OPEN_OR_SHUT}|zu|auf)\b"
)
_SAFE = _re(r"\bhaus\b.{0,40}\bsicher\b")
_DONE_BY_US = _re(
    r"\b(?:did|have|has)\s+(?:i|we|you|anyone|anybody|someone|somebody|they|he|she|\w+)\b.{0,80}"
    r"\b(?:lock|close|shut|leave|left|arm|set)\b"
)
_LOCKED_UP = _re(
    r"\block(?:ed)?\s+(?:up|everything|the\s+(?:house|place))\b"
    r"|\bdid\s+(?:i|we)\s+lock\W*$|\b(?:hab\w*|hast)\s+(?:ich|wir|du|jemand)\b.{0,80}\babgeschlossen\b"
)

_ASKS = _re(
    r"^\W*(?:(?:hey|hi|ok|okay|so|and|but|please|lumogis|und|aber|bitte|sag\s+mal)\b\W*)*"
    r"(?:is|are|isn't|aren't|did|do|does|have|has|any|what|what's|whats|which|how|check|tell|show"
    r"|can|could|would|see|look|ist|sind|hab|habe|haben|hat|welche[rs]?|was|wie|sag|prüf\w*|schau\w*"
    r"|steht|stehen|kannst|guck\w*|weißt|i\s+(?:want|need|would\s+like)\s+to\s+know)\b"
)
_COPULA = _re(r"\b(?:is|are|was|were|ist|sind|war|waren)\b|'s\b")
#: What happened, or how something is done, is another question.
_NOT_NOW = _re(
    r"\b(?:when|how\s+(?:do|can|could|should|to|often|much|many\s+times)|should\s+i"
    r"|(?<!since\s)(?:yesterday|last\s+(?:night|week|month|time))|happened"
    r"|wann|wie\s+(?:kann|oft|viel)|soll\s+ich|(?<!seit\s)gestern|passiert)\b"
)
_SINCE_WHEN = _re(r"\b(?:since|seit)\s+(?:when|wann)\b")
# A command stays a command: a look before it would make it wait for a yes on a phone.
_COMMAND = _re(
    r"\b(?:turn|switch|dim|start|stop|play|remind|schalte\w*|mach|mache|stell|stelle|dreh\w*"
    r"|spiel\w*|erinner\w*|fahr|fahre|lass)\b|\bi\s+want\s+(?!to\s+know)"
    r"|^\W*(?:(?:hey|ok|okay|and|then|also|now|just|go|alright|please|lumogis|can|could|will|would|you"
    r"|und|dann|jetzt|bitte|kannst|du)\b\W*)*"
    r"(?:open|close|lock|unlock|shut|set|arm|disarm|öffne|schlie(?:ß|ss)e?|sperr\w*|verriegle)\b"
    # "Can you open the", "open garage door"; "open windows?" is a question.
    r"(?=\s+(?:the|my|our|all|it|up|die|das|den|der|alle)\b|[^?]*$)"
    # "Lights off", "Licht in der Garage an"
    r"|^(?!.*\b(?:is|are|isn't|aren't|was|were|did|ist|sind)\b)[^?]*\b(?:on|off|an|aus|up|down)(?:\W*$|\s*,)"
    r"|\bkannst\s+du\b.{0,80}\b(?:öffnen|schließen|aufmachen|zumachen|abschließen|aufschließen)\b"
)
#: "Front door?", "check the doors"
_JUST_THE_THING = _re(
    r"^\W*(?:\w+\W+){0,2}\w+\?\W*$"
    r"|^\W*(?:(?:can|could|would|you|please|bitte|kannst|du)\b\W*)*(?:check|prüfe?)\s+(?:on\s+)?"
    r"(?:the|my|all|die|das|alle)\s+(?:\w+\s+){0,3}\w+\W*$"
)
_AGAIN = _re(
    r"\b(?:now|still|again|sure|check|recheck|which(?:\s+ones?)?|since\s+when"
    r"|jetzt|noch|nochmal|wieder|sicher|wirklich|welche[rs]?|seit\s+wann)\b"
)
_WHAT_ABOUT = _re(
    r"^\W*(?:and|what\s+about|how\s+about|und|was\s+ist\s+mit|wie\s+ist\s+es\s+mit)\b"
)

_SENTENCE = re.compile(r"((?<=[.!?])\s+|\n+)")


def _kinds(text: str) -> list[str]:
    said = _GARAGE_DOOR.sub("garage", _NOT_MEANT.sub(" ", text))
    return [kind for kind, words in _KINDS if words.search(said)]


def _asked_in(sentence: str) -> list[str] | None:
    since_when = _SINCE_WHEN.search(sentence)
    if (_NOT_NOW.search(sentence) and not since_when) or _COMMAND.search(sentence):
        return None
    kinds = _kinds(sentence)
    if kinds and _JUST_THE_THING.search(sentence):
        return kinds
    # "windows closed" asks; "blinds closed" is an order at a speaker.
    short = (
        len(sentence.split()) <= _SHORT_WORDS
        and not _COPULA.search(sentence)
        and "blind" not in kinds
    )
    if not (sentence.rstrip().endswith("?") or _ASKS.search(sentence) or short):
        return None
    if _LOCKED_UP.search(sentence) or (not kinds and _SAFE.search(sentence)):
        return kinds
    sentence = _NOT_MEANT.sub(" ", sentence)
    state = _STATE.search(sentence)
    if kinds:
        if state or _STATE_BESIDE.search(sentence) or _DONE_BY_US.search(sentence):
            return kinds
        return None
    said = state or re.search(r"\bzu\W*$", sentence, re.IGNORECASE)  # "Ist alles zu?"
    return [] if _all_of_it(sentence) or (said and _HOUSE.search(sentence)) else None


def _all_of_it(sentence: str) -> bool:
    words = re.findall(r"\w+", sentence.lower())
    states = {w for w in words if _STATE.fullmatch(w) or w in ("zu", "auf")}
    if words and words[0] in ("did", "have", "has"):  # "Did we close everything?"
        states |= {"close", "lock"} & set(words)
    rest = set(words) - states
    if "you" in rest and not {"did", "have", "leave", "left"} & rest:
        return False  # "are you all open tonight?" is about a shop
    # "Ist was offen?", but not "was it open?"
    of_it = _ALL_OF_IT | ({"was"} if states - _ENGLISH_STATES else set())
    return bool(states and rest & of_it) and rest <= of_it | _SMALL_WORDS


def _asked(question: str) -> list[str] | None:
    """The kinds one message asks about, all its sentences together."""
    if _COMMAND.search(question):
        return None
    found = [
        got
        for part in _SENTENCE.split(question)
        if part.strip()
        if (got := _asked_in(part)) is not None
    ]
    if not found:
        return None
    if any(not kinds for kinds in found):
        return []
    return list(dict.fromkeys(kind for kinds in found for kind in kinds))


def to_look_up(question: str, earlier: list[str] | None = None) -> list[str] | None:
    """What ``house_state`` is asked for to answer *question*, or ``None``.

    ``[]`` is the whole house. *earlier* are the person's previous messages, oldest first: "and
    now?" and "what about the windows?" ask what they asked before.
    """
    question = (question or "").strip().replace("’", "'")
    if len(question) > _MAX_QUESTION:
        return None
    asked = _asked(question)
    if asked is not None or not earlier:
        return asked
    if (
        len(question.split()) > _FOLLOW_UP_WORDS
        or _COMMAND.search(question)
        or (_NOT_NOW.search(question) and not _SINCE_WHEN.search(question))
    ):
        return None
    kinds = _kinds(question)
    if not (_WHAT_ABOUT.search(question) and (kinds or _AGAIN.search(question))) and not (
        (_AGAIN.search(question) or _IS_IT.search(question)) and not kinds
    ):
        return None
    for i in range(1, min(_LOOK_BACK, len(earlier)) + 1):
        before = _asked(earlier[-i][:_MAX_QUESTION].strip().replace("’", "'"))
        if before is not None:
            return kinds or before
        if len(earlier[-i].split()) > _FOLLOW_UP_WORDS:
            return None  # they went on to something else
    return None


#: Everything "is the window open?" is made of. At a speaker that is the window of its own room.
_NO_PLACE = frozenset(
    "is are isn't aren't it they there a an any the this that these those my our did do does have "
    "has i we you anyone someone leave left close closed shut open opened ajar up down still now "
    "right yet again currently today tonight just please thanks "
    "hey hi ok okay so and or but lumogis check tell show see me "
    "if whether can could would what's about what how status state in here room "
    "ist sind es das die der den dem ein eine einen hab habe haben ich wir du und oder aber bitte "
    "hier diesem raum zimmer im noch jetzt gerade auf zu offen geöffnet geschlossen "
    "zugemacht gekippt was mit "
    "window windows fenster fenstern blind blinds rollo rollos rollladen rolladen".split()
)
#: What ``house_state`` narrows to the speaker's room. Doors and locks it never does.
_BY_ROOM = ("windows", "blind")


def widened(kinds: list[str], question: str, earlier: list[str]) -> list[str]:
    """*kinds* for ``house_state``, which reads only the speaker's room for "windows". When the
    question says more than that ("all the windows", "the kitchen window"), every room is read:
    each line names its room, and the model finds the one that was meant. "And now?" says as much
    as the question it goes back to."""
    if _asked(question) is None:
        before = (e for e in reversed(earlier[-_LOOK_BACK:]) if _asked(e[:_MAX_QUESTION]))
        question = f"{question} {next(before, '')[:_MAX_QUESTION]}"
    words = re.findall(r"[^\W\d_][\w'-]*", question.lower().replace("’", "'"))
    if all(w in _NO_PLACE for w in words):
        return kinds
    return [f"all {kind}" if kind in _BY_ROOM else kind for kind in kinds]


# --- old states in remembered text -------------------------------------------------------

# Only what a sentence says of a thing at home counts: the thing, "is" or "was", and its state close
# together. "Doors open at 7 pm", "opened an account and got a door key" and "the spare key is in
# the garage" stay.
_THING = (
    rf"(?:{_GARAGE}|{_GATE}|{_WINDOW}|{_DOOR}|{_LOCK}|lock|{_ALARM}|shed|openings|entrances?"
    r"|\w*sensors?|blinds?|shutters?|curtains?|everything|nothing"
    r"|\w*kontakte?|rollos?|roll?l(?:a|ä)den|jalousien?|alles|nichts)"
)
_ADVERB = (
    r"(?:(?:still|now|currently|also|already|all|both|not|left|turned|switched|securely|fully|reported"
    r"|as|found|noch|jetzt|gerade|auch|schon|alle|beide|nicht|wieder|aktuell|fest|wide|properly|weit)\s+){0,3}"
)
_BE = r"(?:is|are|was|were|be|been|being|left|remains?|isn't|aren't|wasn't|weren't)"
_SEIN = r"(?:ist|sind|war|waren|steht|stehen|stand|standen|stood)"
_SEIT = r"(?:seit\s+(?:\w+\s+){1,3}?)?"  # "ist seit gestern offen"
# "Open from 7", "closed on Mondays", "secured by a PIN" tell a rule, not a state.
# After "is" or "has been", "for two hours" and "for the night" are about this once.
_THIS_ONCE = (
    r"(?:for|für)\s+(?:\w+\s+){0,2}?(?:now|moment|while|nights?|evening|day|days|weeks?|hours?"
    r"|minutes?|ages|nacht|moment|stunden?|minuten?|tage?n?|wochen?)\b"
)
_NOT_A_RULE = (
    r"(?!\s+(?:at|to|for|from|until|daily|by|with|every|von|bis|für)\b"
    r"|\s+(?:on|am)\s+(?:\w*days?|\w*tags?|weekends?|wochenende)\b)"
)
_IS_SO = rf"(?:{_OPEN_OR_SHUT}|{_ARMED}|angelehnt|auf\s+kipp)\b{_NOT_A_RULE}"
_THING_IS = _re(
    rf"\b{_THING}\b.{{0,60}}?\b(?:{_BE}|{_SEIN})\s+{_SEIT}{_ADVERB}"
    rf"(?:{_IS_SO}|(?:{_OPEN_OR_SHUT}|{_ARMED})\s+{_THIS_ONCE})"
)
# A rule is told in the present: "was locked at ten" is what happened.
_THING_WAS = _re(
    rf"\b{_THING}\b.{{0,60}}?\b(?:was|were|been|war|waren|stand|standen|stood)\s+{_ADVERB}"
    rf"(?:{_OPEN_OR_SHUT}|{_ARMED}|angelehnt|auf\s+kipp)\b"
    r"(?!\s+(?:by|with|to|from|every|von|mit)\b|\s+(?:on|am)\s+\w*(?:days?|tags?)\b)"
)
# "Study Window (window): closed", "all windows closed", "found the garage door open"
_THING_SO = _re(
    rf"\b{_THING}(?:\s*\([^)]{{0,30}}\))?(?:\s*[:,=]\s*|\s+[-–]\s+|\s+){_ADVERB}{_IS_SO}"
)
_LEFT_OPEN = _re(
    rf"\b(?:left|leaving)\s+(?:\w+\s+){{0,3}}{_THING}\s+(?:wide\s+)?(?:open|unlocked|on|up)\b"
    rf"|\bforgot\s+to\s+(?:close|lock|shut)\s+(?:\w+\s+){{0,3}}{_THING}\b"
    r"|\blocked\s+up\s+(?:the|their|his|her)\s+(?:house|home|shed)\b"
    rf"|\b(?:is|are|was|were)\s+(?:\w+\s+)?(?:open|unlocked)\s+(?:{_WINDOW}|{_DOOR})\b"
)
_MOVED = _re(
    rf"\b(?:{_GARAGE}|{_GATE}|{_WINDOW}|{_DOOR}|blinds?|shutters?|rollos?|roll?l(?:a|ä)den)\b.{{0,40}}"
    rf"\b(?:{_BE}\s+{_ADVERB}(?:up|down)|{_SEIN}\s+{_ADVERB}(?:zu|auf|oben|unten))\b"
)
_HOUSE_IS = _re(rf"\b(?:house|home|haus)\s+(?:{_BE}|{_SEIN})\s+{_ADVERB}{_IS_SO}")
_NOT_ON_A = r"(?!\s+(?:an?|the|der|die|das|dem|einem|einer|every|\w*days?)\b)"  # "on a timer"
_ALARM_IS = _re(
    rf"\b(?:{_ALARM})\s+(?:{_BE}|{_SEIN})\s+(?:\w+\s+){{0,2}}"
    rf"(?:set|on|off|active|activated|inactive|mode|aktiv\w*|an|aus)\b{_NOT_ON_A}(?!\s+to\b)"
)
_SWITCHED = _re(
    r"\b(?:lights?|lamps?|heating|heater|fans?|plugs?|switch(?:es)?|air\s?con\w*)\b.{0,40}"
    rf"\b{_BE}\s+{_ADVERB}(?:on|off)\b{_NOT_ON_A}"
    r"|\b(?:\w*lichte?r?|\w*lampen?|heizung|ventilator|steckdosen?)\b.{0,40}"
    rf"\b{_SEIN}\s+{_ADVERB}(?:an|aus|eingeschaltet|ausgeschaltet)\b"
)
_IS_HOME = _re(
    r"\b(?:is|are|was|were|ist|sind|war|waren)\s+(?:\w+\s+)?(?:(?:at\s+)?home|zu\s?hause|daheim)\W*$"
)
_MEASURED = _re(r"\b(?:temperature|humidity|thermostat|temperatur|luftfeuchte|\w*sensor)\b")
_READING = _re(r"\d\s*(?:°|degrees|grad\b|%)")
_READ_NOW = _re(
    r"\b(?:\w*sensor|shows|currently|right\s+now|at\s+the\s+moment|aktuell|gerade|derzeit)\b"
)
_STATES = (
    _THING_IS,
    _THING_WAS,
    _THING_SO,
    _LEFT_OPEN,
    _HOUSE_IS,
    _MOVED,
    _ALARM_IS,
    _SWITCHED,
    _IS_HOME,
)
# What someone wants or always does was told on purpose; it says nothing about now.
_WISH = _re(
    r"\b(?:wants?(?!\s+to\s+(?:know|check|see))|likes?|prefers?|always|never|usually|should|must|keeps?"
    r"|kept|needs?\s+to\s+be|every\s+(?:day|night|evening|morning)|möchte|mag|immer|nie|soll\w*|muss"
    r"|(?:after|before)\s+each|twice|rules?|regeln?)\b"
)
_TOLD_AS_NOW = _re(
    r"\b(?:since|currently|right\s+now|confirmed|reported|seit|derzeit|aktuell|bestätigt\w*)\b"
    r"|\bis\s+(?:open|closed|locked|unlocked)\s+(?:and|but)\b"
)
# "The door is unlocked, so you should lock it": advice about now. But "the shed is locked, so
# the children must ask" was told on purpose, and "if the window is open, so ..." is a rule.
_SO = _re(r",?\s+(?:so|daher|deshalb)\s+(?=(?:\w+\s+)?(?:you|the\s+user|du|ihr)\b)")
_CONDITION = _re(r"\b(?:if|when|whenever|while|unless|wenn|falls|sobald|solange)\b")
# "It was locked." right after a sentence about the door; "Yes, all closed."
_IT_IS = _re(
    r"^\W*(?:(?:and|but|both|all|they|it|these|es|sie|beide|alle)\b\W*)+"
    rf"(?:(?:{_BE}|{_SEIN}|'s|'re)\b\s*)?{_ADVERB}{_IS_SO}"
)
_WAS = _re(r"\b(?:was|were|war|waren)\b")
_YES_IT_IS = _re(
    r"^\W*(?:yes|no|ja|nein)\b\W*(?:(?:both|all|they|it|es|sie|beide|alle|alles|everything)\b\W*)*"
    rf"(?:(?:{_BE}|{_SEIN}|'s|'re)\b\s*)?{_ADVERB}{_IS_SO}"
)


def says_a_state(sentence: str) -> bool:
    """Does it say how something at home is or was: open, locked, on, at home, 21 degrees?"""
    said = _NOT_MEANT.sub(" ", sentence)
    if _WISH.search(said) and not _TOLD_AS_NOW.search(said):
        said = _SO.split(said, maxsplit=1)[0]
        if _WISH.search(said) or _CONDITION.search(said):
            return False
    return (
        any(words.search(said) for words in _STATES)
        or bool(_YES_IT_IS.search(said))
        or bool(_MEASURED.search(said) and _READING.search(said) and _READ_NOW.search(said))
    )


def without_states(text: str) -> str:
    """*text* without the sentences and lines that say how something at home was.

    A whole sentence goes: half of one could say the opposite.
    """
    parts = _SENTENCE.split(text or "")
    kept: list[str] = []
    dropped = named = False  # the sentence before: it went, or it tells of a door or a window
    for i in range(0, len(parts), 2):
        if not parts[i]:
            continue
        # "The door was checked. It was locked.", but "The café has a red door. It is open late."
        goes_on = dropped or (named and bool(_WAS.search(parts[i])))
        dropped = says_a_state(parts[i]) or (goes_on and bool(_IT_IS.search(parts[i])))
        named = bool(_kinds(parts[i]))
        if not dropped:
            kept.append(parts[i] + (parts[i + 1] if i + 1 < len(parts) else ""))
    return "".join(kept).strip()
