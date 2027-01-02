# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A chat message about reminders to a fixed answer and a card (LUM-1143).

Core answers such a message itself, before any model: a model would say "I'll remind you"
and nothing would happen. Nothing is saved here; the card's button does that through the
reminders API.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from dataclasses import replace
from datetime import datetime
from datetime import timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from services.online_activity import member_timezone
from services.schedule_times import WEEKDAY_KEYS
from services.schedule_times import Schedule

from services import reminder_text

_log = logging.getLogger(__name__)

CANNOT = (
    "I can only remind you at a set time for now. I can't look something up or wait for "
    "something to happen first, so I haven't set a reminder."
)
CANNOT_TIME = (
    "I don't know your time zone yet, so I haven't set a reminder. Choose it under Settings, "
    "Notifications, or add the reminder under Reminders."
)
CANNOT_REPEAT = (
    "I can't repeat a reminder that way yet. I can repeat it every day, every weekday, on days "
    "of the week you choose, or every few days, weeks, months or years. I haven't set a reminder."
)
MANAGE = "You can change, pause or delete your reminders below, or under Reminders."
_SET_IT = "Nothing is set until you press Set reminder below. Under Reminders you see what is set."
#: Voice mode reads the answer aloud and shows no buttons.
_SET_IT_SPOKEN = "Nothing is set until you press Set reminder on the card in the chat."
_SUGGESTED = "You didn't say when, so I suggest a time."
_CHECK = "Please check the date and time."

#: For the model, when a message speaks of reminding and was not read as a request.
MODEL_NOTE = (
    "You cannot set, change or delete reminders yourself, so never say that you have or will. "
    "If the user wants a reminder, tell them to open Reminders in the menu, or to write it in "
    "a message without a file attached, like 'Remind me on Friday at 9 to call the plumber'. "
    "If they ask about something else, just answer that."
)
_SPEAKS_OF_REMINDING = re.compile(
    r"remind|nudge|erinn?er|nicht (?:zu )?vergessen|let (?:me|us) forget", re.IGNORECASE
)

#: With no day said, one of these means the day may stand in a text (LUM-1212): the chat's
#: action step may then read it.
_ELSEWHERE = re.compile(
    # "before bed" and "after work" alone are times of day.
    r"\b(?:danach|davor|nach de[mnr]\b"
    r"(?! (?:arbeit|schule|essen|\w+essen|frühstück)\b))|"
    r"\b(?:(?:before|after)(?! (?:bed|work|dinner|lunch|school)(?=\s*(?:[^\w\s]|$)|\s+to\b))|"
    r"the day of|last day|the morning of|vorher|vor|vorabend|am letzten tag)\b|"
    r"\bwhen\b.*\bdue\b",
    re.IGNORECASE,
)
#: A text the member names. A capital "Bill" is a name.
_A_SOURCE = re.compile(
    r"\b(?:letter|email|invoice|(?-i:bill)|quote|form|notice|manual|document|file|note|list)\b|"
    r"(?:brief|rechnung|angebot|formular|anleitung|dokument|datei|notiz)\b",
    re.IGNORECASE,
)


def names_a_source(message: str) -> bool:
    return bool(_A_SOURCE.search(message))


_MARKDOWN = re.compile(r"([\\`*_~\[\]<>#|])")


@dataclass(frozen=True)
class ChatReminder:
    text: str
    card: dict | None
    #: False: no day was said and a text may give it, so the action step may try first.
    settled: bool = True


def unlinked(markdown: str) -> str:
    """Escaped Markdown in which a web address stays words and becomes no link."""
    return re.sub(r"(?i)(https?|www)([:.])", r"\1\\\2", markdown)


def _quoted(text: str) -> str:
    """The member's words inside a Markdown answer: one line, nothing read as formatting."""
    return f'"{unlinked(_MARKDOWN.sub(r"\\\1", " ".join(text.split())))}"'


def draft_card(
    draft: reminder_text.Draft, zone: ZoneInfo, now: datetime, voice: bool
) -> ChatReminder:
    """The sentence and the card for one reminder; used here and for one read from a text."""
    weekdays = tuple(WEEKDAY_KEYS.index(d) for d in draft.weekdays)
    schedule = Schedule(
        start=draft.date,
        at=draft.time,
        zone=zone,
        repeat=draft.repeat,
        every=draft.every,
        weekdays=weekdays,
    )
    # A time that has passed still needs words; the card then asks for another.
    first = schedule.next_after(now) or schedule.latest_until(now)
    when = schedule.words(first, now=now)
    parts = [f"I can remind you: {_quoted(draft.text)}, {when}."]
    if not draft.time_said and not draft.day_said:
        parts.append(_SUGGESTED)
    parts.append(_SET_IT_SPOKEN if voice else _SET_IT)
    if draft.unsure:
        parts.append(_CHECK)
    card = {
        "kind": "draft",
        # Made here, so that pressing the button again makes no second reminder.
        "id": str(uuid4()),
        "text": draft.text,
        "date": draft.date.isoformat(),
        "time": f"{draft.time:%H:%M}",
        "repeat": draft.repeat,
        "every": draft.every,
        "weekdays": list(draft.weekdays),
        # The zone the sentence was read in: the card is saved with it.
        "timezone": zone.key,
        "when": when,
        "unsure": draft.unsure,
    }
    return ChatReminder(" ".join(parts), card)


def check_it(reminder: ChatReminder) -> ChatReminder:
    """The draft marked "check the date and time": the text it should come from gave none."""
    if reminder.card is None or reminder.card.get("unsure"):
        return reminder
    return replace(
        reminder, text=f"{reminder.text} {_CHECK}", card={**reminder.card, "unsure": True}
    )


def system_note(question: str, history: list[dict] | None = None) -> str | None:
    """:data:`MODEL_NOTE` when this message or one of the member's two before it speaks of
    reminding."""
    earlier = [m.get("content") or "" for m in history or () if m.get("role") == "user"][-2:]
    said = (question, *earlier)
    return MODEL_NOTE if any(_SPEAKS_OF_REMINDING.search(t) for t in said) else None


#: "Erinner mich daran, wann die Anmeldung fällig ist", "remind me on the day the receipt is due,
#: 8am": the day has to be looked up.
_ASKS_WHEN = re.compile(
    r"(?:bis |ab )?wann\b|(?:by |until )?when\b|(?:on|by) the day\b|(?:am|an dem) tag\b|davor\b",
    re.I,
)


#: "Am Samstag vor dem Ausflug", "on Friday before the trip": which Saturday, only a text knows.
#: "On Friday before work", "before swimming" or "after the gym" is this Friday, and so is "on
#: Friday, before the trip, buy water".
_DAY_BESIDE = re.compile(
    r"\b(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day|"
    r"(?:(?:mon|diens|donners|frei|sams|sonn)tag|mittwoch|sonnabend)"
    r"(?:früh|morgen|vormittag|mittag|nachmittag|abend)?)"
    r"(?: (?:morning|afternoon|evening|night|früh|morgen|vormittag|mittag|nachmittag|abend))? (?:"
    r"(?:before|after) (?:the|our)\b"
    r"(?! (?:gym|shops?|shopping|kids|children|news|school run|weekend|holidays?)\b)|"
    r"(?:vorm|(?:vor|nach) (?:de[mnr]|unser\w*))\b"
    r"(?! (?:arbeit|schule|kita|sport|training|\w*essen|frühstück|einkauf\w*|schlafen\w*|"
    r"schwimm\w*|turnen|duschen|büro|zubettgehen|wochenende|ferien|urlaub)\b)|"
    r"(?:davor|danach|vorher)\b)",
    re.I,
)


def answer(
    user_id: str, question: str, *, voice: bool = False, now: datetime | None = None
) -> ChatReminder | None:
    """The answer to a message about reminders, or ``None`` for any other message.

    Never raises: on any error the message goes the ordinary way.
    """
    try:
        now = now or datetime.now(timezone.utc)
        reading = reminder_text.read(question, now)
        if reading is None:
            return None
        if reading.kind == "cannot":
            return ChatReminder(CANNOT, None, settled=False)
        if reading.kind == "unsupported":
            return ChatReminder(CANNOT_REPEAT, None)
        if reading.kind == "manage":
            return ChatReminder(MANAGE, {"kind": "list"})
        # The chat request names no zone; the web app saved the browser's on its first visit.
        zone, source = member_timezone(user_id, None)
        if source == "utc":  # never silently UTC
            return ChatReminder(CANNOT_TIME, None)
        local = now.astimezone(zone)
        reading = reminder_text.read(question, local)  # again: "tomorrow" is the member's
        draft = reading.draft
        made = draft_card(draft, zone, local, voice)
        return replace(
            made,
            settled=not _DAY_BESIDE.search(question)
            and (
                draft.day_said
                or not (
                    _ASKS_WHEN.match(draft.text)
                    or _ELSEWHERE.search(question)
                    or names_a_source(question)
                )
            ),
        )
    except Exception as exc:  # noqa: BLE001 - never the message's words in the log
        _log.warning("reminders: reading a chat message failed: %s", type(exc).__name__)
        return None
