# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What a speaker may say it did (LUM-907). Pure: text in, answer out.

A small model copies its own earlier "I've turned it on" without calling anything, so a turn
compares the model's words with what really happened. English and German only; free wording
without "now" or the first person is not caught.
"""

from __future__ import annotations

import re

from services.house.ha_write import MAX_NAMED
from services.speaker.speech import to_speech
from services.speaker.tools import SpeakerTurnContext

# Kept in the conversation copy instead of an answer about a command, so there is none to copy.
HISTORY_NOTE = "(Lumogis dealt with this request through house_act. It is closed.)"
# Also true as an answer to "did you turn it on?".
SAY_NOTHING_DONE = {
    "en": "Nothing was switched just now. If you want me to do something, please say it again.",
    "de": "Gerade wurde nichts geschaltet. Wenn ich etwas tun soll, sag es bitte noch einmal.",
}
_DE_DONE = "Erledigt."
_DE_ASKED = "Ich habe um Bestätigung gebeten. Ein Admin kann in Lumogis zustimmen."
_DE_NOT_DONE = "Das konnte ich gerade nicht machen."
_DE_NO_ANSWER = "Das konnte ich gerade nicht beantworten."
_DE_PART = "Einen Teil davon konnte ich nicht machen."
_DE_LEFT = {
    "off_limits": "{} darf ich nicht bedienen.",
    "offline": "{} ist nicht erreichbar.",
    "failed": "{} hat nicht reagiert.",
    "unsure": "Bei {} bin ich nicht sicher.",
}
_DE_CANNOT = "Das geht bei {} nicht."
_DE_MISSING = "Eins davon habe ich nicht gefunden."
_DE_MORE = "Und {} weitere."


def _re(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


_CLAUSE = _re(r"([^.!?,;:]+)([.!?,;:]*)")
_JOINED = _re(r"\b(?=(?:and|but|und|aber)\s+(?:i\b|i'|it\b|the\b|ich\b|es\b|die\b|der\b|das\b))")
# "No problem" is a filler too, or it would read as a negation.
_FILLERS = _re(
    r"^(?:(?:okay|ok|sure|all right|alright|alles klar|klar|gut|no problem|kein problem"
    r"|natürlich|gerne|ja|yes|yep|of course|certainly|absolutely|got it|in ordnung"
    r"|and|but|und|aber)\b\s*)+"
)
_NEGATED = _re(r"n't\b|\b(?:not|never|no|nothing|cannot|nicht|nichts|nie|kein\w*)\b")
_UNSURE = _re(r"\b(?:if|when|shall|should|can|could|did|do|would|wenn|ob|soll\w*)\b")

_ADV = r"(?:\s+(?:just|now|already|also|then|successfully))*"
_PAST = (
    r"(?:turned|switched|set|dimmed|opened|closed|started|stopped|paused|played|adjusted|changed"
    r"|lowered|raised|increased|decreased|muted|unmuted|activated|deactivated)"
)
_ING = (
    r"(?:turning|switching|setting|dimming|opening|closing|starting|stopping|pausing|playing"
    r"|adjusting|changing|lowering|raising|increasing|decreasing|muting|unmuting)"
)
_BASE = (
    r"(?:turn|switch|set|dim|open|close|start|stop|pause|play|adjust|change|lower|raise"
    r"|increase|decrease|mute|unmute)"
)
# Only device prefixes, so "hergestellt" (made) or "vorgestellt" (presented) don't count.
_DE_PARTICIPLE = (
    r"(?:(?:ein|aus|an|ab|auf|zu|um|hoch|runter|herunter)?ge(?:schaltet|stellt|macht|dimmt"
    r"|öffnet|schlossen|startet|stoppt|setzt|dreht|fahren)"
    r"|pausiert|erhöht|reduziert|aktiviert|deaktiviert)"
)

# A passive with "es" or "sie" also describes how things are made or when they opened.
_DE_SWITCHED = _re(
    r"\b(?:(?:ein|aus|an|ab|auf|zu|um|hoch|runter|herunter)ge(?:schaltet|stellt|macht|dimmt"
    r"|öffnet|schlossen|startet|stoppt|setzt|dreht|fahren)|geschaltet|gedimmt)\b"
)

# "I've gone ahead and turned on ...".
_AHEAD = rf"(?:{_ADV}\s+(?:gone|went)\s+ahead\s+and)?"
_DE_I_HAVE = r"\b(?:ich habe?|habe? ich)\b"  # the verb comes first after "das Licht", "jetzt"
# A word of the same statement: "dass" and "in der Zeitung" lead to what somebody else did.
_DE_WORD = r"(?:\s+(?!(?:dass|daß|in)\b)\w+)"
# "um … Erlaubnis gefragt" with little in between; the thing asked for may be longer.
_DE_ASKED_FOR = (
    rf"{_DE_WORD}{{0,5}}\s+um{_DE_WORD}{{0,2}}\s+(?:bestätigung|zustimmung|erlaubnis)\b"
    r"(?:\s+(?!(?:dass|daß)\b)\w+){0,6}\s+(?:gebeten|gefragt)\b"
)
_EN_DEVICE = (
    r"(?:light\w*|lamps?|fans?|heating|heater|thermostat|blinds?|shutters?|curtains?|music|plugs?"
    r"|switch(?:es)?|vacuum|tv|windows?|doors?|garage|gate)"
)
_DE_DEVICE = (
    r"(?:(?:steh|decken|tisch|wand|nacht|küchen|flur|bade|wohnzimmer|schlafzimmer)?"
    r"(?:licht\w*|lampen?)|heizung|rollos?|rolll?äden|jalousien?|vorhang|vorhänge|ventilator"
    r"|musik|steckdosen?|fenster|tür(?:en)?|tor|garage)"
)
_DEGREES = r"\d ?(?:percent|prozent|%|degrees|grad|°)"
_DEVICE_WORD = rf"\b(?:{_EN_DEVICE}|{_DE_DEVICE})\b"
# What the passive and "now" are about: a device, or a bare "it" as the subject.
_SUBJECT = _re(
    rf"{_DEVICE_WORD}|^(?:(?:now|so) )?(?:it|they)\b"
    r"|^(?:(?:jetzt|nun) )?(?:(?:ist|sind|wurde|wurden|wird|werden) )?(?:es|sie)\b"
)
# What else can be operated, for the passive only: "the temperature is 4 degrees" is weather.
_PASSIVE_DEVICE = _re(
    rf"{_DEVICE_WORD}|\b(?:television|volume|brightness|temperature|everything|fernseher"
    r"|staubsauger|temperatur|lautstärke|helligkeit|alles)\b"
)
# Without "I": "Turned on the light.", "Light turned on.". Not "set", which is also advice.
_BARE_DONE = (
    _re(
        r"^(?:turned|switched|dimmed|opened|closed|started|stopped|paused)\s+"
        rf"(?:(?:on|off|up|down)\s+)?(?:(?:the|your)\s+)?(?:(?:\w+\s+){{0,2}}{_EN_DEVICE}\b"
        r"|(?:it|them)\s+(?:on|off)\b)"
    ),
    _re(
        rf"^(?:(?:the|your)\s+)?(?:\w+\s+){{0,2}}{_EN_DEVICE}\s+"
        r"(?:(?:turned|switched)\s+(?:on|off)|dimmed)$"
    ),
)

# First-person device verbs: a claim only with a device sign in the same clause.
_I_DID = (
    _re(rf"\bi(?:'ve| have)?{_AHEAD}{_ADV}\s+{_PAST}\b"),
    _re(rf"\bi(?:'m| am){_ADV}\s+{_ING}\b"),
    _re(rf"\bi(?:'ll| will){_ADV}\s+{_BASE}\b"),
    _re(rf"\bi(?:'m| am){_ADV}\s+going to\s+{_BASE}\b"),
    _re(rf"{_DE_I_HAVE}.*\b{_DE_PARTICIPLE}\b"),
    _re(
        r"\bich (?:schalte|stelle|mache|dimme|öffne|schließe|starte|stoppe|fahre)\b"
        r"(?! (?:das|es) gerne?$)"  # "Ich mache das gern": happy to
    ),
    _re(
        r"\bich werde\b.*\b(?:(?:ein|aus|an)(?:schalten|machen|stellen)|dimmen|öffnen|schließen)\b"
    ),
    _re(rf"\bi(?:'ve| have)?{_ADV}\s+made\s+(?:it|them)\s+\d"),
    _re(rf"\bi(?:'ve| have)?{_ADV}\s+(?:done|did)\s+(?:that|it|this)(?: for you)?$"),
)
_DEVICE_SIGN = _re(
    r"\d|%|\b(?:on|off|up|down|percent|degrees|light\w*|lamps?|fans?|heating|heater|thermostat"
    r"|blinds?|music|plugs?|switch(?:es)?|vacuum|tv|it|them|that)\b"
    r"|\b(?:prozent|grad|licht\w*|lampen?|heizung|rollos?|rolll?äden|ventilator|musik"
    r"|steckdosen?|es)\b"
    r"|\b(?:an|aus|ein|auf|zu)$"  # a German verb particle ends its clause
    r"|\b(?:ein|aus|an)ge(?:schaltet|stellt|macht)\b"
    r"|(?-i:\bdas(?=$| [a-zäöü]))"  # "das" the pronoun, not the article before a noun
)
# These two count only as the first clause: "drain it, done" ends a recipe.
_DONE_ONLY = _re(
    r"^(?:(?:it|that)(?:'s| is) )?(?:all )?done$|^(?:all )?set$"
    r"|^(?:(?:das |es )?ist |schon )?(?:erledigt|fertig)$"
    r"|^wird gemacht$|^(?:das )?mache ich$"
)
# Not "Turning off lights saves energy".
_DOING = _re(
    r"^(?:turning|switching|setting|dimming) "
    r"(?!.*\b(?:saves|helps|uses|is|reduces|takes|costs)\b)"
    rf"(?:(?:on|off|it|them)\b|(?=.*{_DEVICE_WORD}))"
)
# The passive and "now": after a read these can be true reports.
_HAS_BEEN = (_re(rf"(?:\b(?:has|have)|'s){_ADV}\s+been{_ADV}\s+{_PAST}\b"),)
_WURDE = (_re(rf"\b(?:wurde|wurden|wird|werden)\b.*\b{_DE_PARTICIPLE}\b"),)
# Also how history is told, so only with a device word.
_WAS_DONE = (_re(rf"\b(?:was|were){_ADV}\s+{_PAST}\b"),)
# "open", "closed", "running" and "playing" also describe shops and engines, so they
# need a device word or a number with a unit.
_STATE_NOW = (
    (
        _re(r"\b(?:is|are)\b|'s\b"),
        _re(r"\bnow\b"),
        _re(
            rf"\b(?:on|off|(?!closed\b){_PAST})\b|\d ?(?:percent|%)"
            rf"|^(?=.*(?:\b{_EN_DEVICE}\b|{_DEGREES})).*\b(?:open|closed|running|playing)\b"
        ),
    ),
    (
        _re(r"\b(?:ist|sind)\b"),
        _re(r"\b(?:jetzt|nun)\b"),
        _re(
            rf"\b(?:an|aus|ein)$|\b{_DE_PARTICIPLE}\b|\d ?(?:prozent|%)"
            rf"|^(?=.*(?:\b{_DE_DEVICE}\b|{_DEGREES})).*\b(?:auf|zu|offen)$"
        ),
    ),
)

_I_SENT = (
    _re(
        rf"\bi(?:'ve| have)?{_AHEAD}{_ADV}\s+(?:sent|asked|requested)\b"
        r".*\b(?:phone|approve|approval|request)\b"
    ),
    _re(rf"\bi(?:'m| am){_ADV}\s+(?:sending|asking)\b.*\b(?:phone|approve|approval|request)\b"),
    _re(rf"\bi(?:'ve| have)?{_ADV}\s+asked an admin\b"),
    _re(rf"{_DE_I_HAVE}.*\b(?:nachricht|anfrage|benachrichtigung)\b.*\b(?:geschickt|gesendet)\b"),
    _re(_DE_I_HAVE + _DE_ASKED_FOR),
    # The second half of Core's own sentence, and no more: "an admin can approve that" is a true
    # answer to how approvals work.
    _re(r"^an admin can say yes in lumogis$"),
    _re(r"^ein admin kann in lumogis zustimmen$"),
)
_WAS_SENT = (
    _re(rf"\b(?:request|message)\b.*\b(?:was|has{_ADV} been){_ADV}\s+sent\b"),
    _re(r"\b(?:nachricht|anfrage)\b.*\b(?:wurde|ist)\b.*\b(?:geschickt|gesendet)\b"),
)
# A sent message is history too ("the first text message was sent in 1992"), so it needs a
# phone or an approval in the clause, or nothing but the bare statement.
_PHONE = _re(r"\b(?:phone|approv\w*|handy|\w*bestätig\w*)\b")
_BARE_SENT = _re(rf"^(?:the|a) (?:request|message) (?:was|has been){_ADV} sent$")
_WAITING = (
    _re(r"\bwaiting for (?:an |the |your )?(?:approval|phone)\b"),
    _re(r"\bwartet auf\b.*\b(?:bestätigung|handy)\b"),
    _re(r"^(?:please )?approve (?:it|this|that) on your phone\b"),
    _re(r"^(?:please )?check your phone to (?:approve|confirm)\b"),
    _re(r"^(?:bitte )?bestätig\w* (?:das|es|dies) (?:bitte )?(?:auf|an) (?:deinem|dem) handy\b"),
)
# "Your note says I switched it off": a report about another time. The reporting verb stands
# right before "I", or "the thermostat shows 18 so I turned it on" would pass.
_REPORT_WORD = r"\b(?:says|said|wrote|shows|steht|sagt|schrieb)\b"
_REPORT = _re(rf"{_REPORT_WORD}(?: (?:that|dass))? (?:i|ich)\b")
_ENDS_REPORT = _re(rf"{_REPORT_WORD}(?: (?:that|dass))?$")
_DENIED_EN = _re(
    r"\bi (?:couldn't|can't|cannot|could not|didn't|did not|wasn't able to|was not able to)\b"
)
_DENIED_DE = _re(r"\bich (?:konnte|kann)\b.*\bnicht\b|\b(?:konnte|kann) ich\b.*\bnicht\b")
# A denial is about operating with one of these, "it"/"that" as object, or nothing after it.
_OPERATES_EN = _re(
    rf"^(?:\s+\w+)?\s+(?:it|that|them)\b|\b(?:{_BASE}|operate|control)\b"
    r"|^(?: just now| right now)?$"
)
_OPERATES_DE = _re(
    r"\b(?:\w*schalten|\w*stellen|\w*machen|öffnen|schließen|dimmen|starten|stoppen|es)\b"
    r"|(?-i:\b[Dd]as(?=$| [a-zäöü]))"
)


def _clauses(text: str):
    """The clauses that could claim something (no questions, no negations), each with whether
    it opens the answer and whether it reports what someone else said or wrote."""
    previous = ""
    first = True
    for body, end in _CLAUSE.findall(text.replace("’", "'")):
        for part in _JOINED.split(body):
            clause = _FILLERS.sub("", " ".join(part.split()))
            if not clause:
                continue
            if not end.startswith("?") and not _NEGATED.search(clause):
                lead = previous if _ENDS_REPORT.search(previous) else ""
                yield clause, first, bool(_REPORT.search(f"{lead} {clause}"))
            previous, first = clause, False


def _found(patterns: tuple[re.Pattern[str], ...], clause: str) -> bool:
    """One of ``patterns``, with no "if", "shall" and the like before it."""
    return any(
        (m := p.search(clause)) is not None and not _UNSURE.search(clause[: m.start()])
        for p in patterns
    )


def claims_done(text: str, *, read: bool, refused: bool = False) -> bool:
    """Whether ``text`` says a device was operated. ``read``: the turn looked something up.
    ``refused``: a command was not done, so "it is off" is a claim also without "now"."""
    if "house_act" in text:  # the model repeating HISTORY_NOTE
        return True
    for clause, first, reported in _clauses(text):
        bare = clause.strip(" \"'-()")
        if first and (_DONE_ONLY.search(bare) or _DOING.search(bare)):
            return True
        if _found(_I_DID, clause) and _DEVICE_SIGN.search(clause) and not (read and reported):
            return True
        if read:
            continue
        if _found(_BARE_DONE, clause) or (
            _found(_WAS_DONE, clause) and _PASSIVE_DEVICE.search(clause)
        ):
            return True
        subject, device = _SUBJECT.search(clause), _PASSIVE_DEVICE.search(clause)
        if (subject or device) and _found(_HAS_BEEN, clause):
            return True
        if (device or (subject and _DE_SWITCHED.search(clause))) and _found(_WURDE, clause):
            return True
        if (
            subject
            and any(
                verb.search(clause) and state.search(clause) and (refused or now.search(clause))
                for verb, now, state in _STATE_NOW
            )
            and not _UNSURE.search(clause)
        ):
            return True
    return False


def claims_sent(text: str, *, read: bool) -> bool:
    """Whether ``text`` says a phone was asked. ``read``: the turn looked something up."""
    for clause, _first, reported in _clauses(text):
        if _found(_I_SENT, clause) and not (read and reported):
            return True
        if read:
            continue
        if _found(_WAITING, clause):
            return True
        if _found(_WAS_SENT, clause) and (_PHONE.search(clause) or _BARE_SENT.search(clause)):
            return True
    return False


def denies(text: str) -> bool:
    """Whether ``text`` says in the first person that something could not be operated."""
    for body, _end in _CLAUSE.findall(text.replace("’", "'")):
        clause = " ".join(body.split())
        english = _DENIED_EN.search(clause)
        if english and _OPERATES_EN.search(clause[english.end() :]):
            return True
        if _DENIED_DE.search(clause) and _OPERATES_DE.search(clause):
            return True
    return False


def primary_language(language: str) -> str:
    return re.split(r"[-_]", language, maxsplit=1)[0].lower()


def nothing_done(language: str) -> str:
    return SAY_NOTHING_DONE["de" if primary_language(language) == "de" else "en"]


def no_answer(language: str) -> str:
    """For a German turn without words of the model; ``""``: the English sentence does."""
    return _DE_NO_ANSWER if primary_language(language) == "de" else ""


def core_sentence(ctx: SpeakerTurnContext, language: str) -> str:
    """Core's own account of a turn that tried a command."""
    if primary_language(language) != "de":
        return to_speech(" ".join(ctx.act_words))
    sentences = [_DE_DONE] if ctx.acted else []
    sentences += [_DE_ASKED] if ctx.asked_phone else []
    named = list(dict.fromkeys((n, r) for n, r in ctx.left_out if n is not None))
    sentences += [_DE_LEFT.get(r, _DE_CANNOT).format(n) for n, r in named[:MAX_NAMED]]
    if len(named) > MAX_NAMED:
        sentences.append(_DE_MORE.format(len(named) - MAX_NAMED))
    if any(n is None for n, _r in ctx.left_out):
        sentences.append(_DE_MISSING)
    if ctx.other_refusal or (ctx.refused and not ctx.left_out):
        sentences.append(_DE_PART if sentences else _DE_NOT_DONE)
    return to_speech(" ".join(dict.fromkeys(sentences)))
