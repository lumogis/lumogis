# ruff: noqa: E501 - the prompt is the tried one, word for word
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A chat message that asks the home to do something by itself, to a card (ADR 454).

One typed question to the model at home, on the member's own message only. The model copies
and names; code decides what starts it, on which days, what it may switch, and whether every
word of the message is understood (``automation_words``). Half a wish makes no card: a short
question or sentence instead.
Nothing here writes: the browser does, after a press. No message, name or device is logged.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from datetime import time as clock
from uuid import uuid4

from models.chat_actions import AutomationProposal
from models.chat_actions import ProposalSource
from models.house_automations import DAYS
from models.house_automations import SunStart
from models.house_automations import TimeStart
from models.structured_tasks import ChatAutomationReply
from services.house import automations
from services.house import list_commands
from services.house import names
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from services.reminder_text import ClockWords
from services.reminder_text import clock_words

from services import automation_words
from services import chat_actions
from services import home_reader

_log = logging.getLogger(__name__)

TASK = chat_actions.TASK
SCHEMA_NAME = "chat_automation"
ASK_TOKENS = 500
MAX_MESSAGE_CHARS = 300
PREPARE_DEADLINE_SEC = 12.0
GATE_DEADLINE_SEC = 5.0

SYS = """You read one message a person typed to their household assistant and fill in the fields. You do not answer the message. The message is in English or German.
wants: automation when the person wants the home to do something by itself: at a time, every day or on some days, at sunrise or sunset, or whenever something in the house happens. something_else for a question, a reminder for a person, a list, a note, something to do once or right now, or changing or deleting an automation.
starts: what starts it. time: a clock time. sunset or sunrise: the sun, also some minutes before or after it; "when it gets dark" is sunset. device: something in the house is switched, opened, closed, locked, unlocked or sees motion. other: anything else, such as a person coming home or leaving, the weather, a temperature or a date.
at: only for time: the clock time in 24 hours as HH:MM. "11 every night" is 23:00, "7 in the morning" is 07:00. Else empty.
offset_minutes: minutes after sunset or sunrise, negative for before; else 0.
start_words, start_device, start_room, start_change, for_minutes: only for device: the words about what starts it, copied from the message; the thing and its room; what happens to it; how many minutes it has to stay so. Else empty, none and 0.
start_change: opens for "is opened", "is open", "aufgeht", "offen". closes for "zugeht". unlocks for "unlock", "aufschließen". locks for "lock", "abschließen".
weekdays: the days it runs on; empty for every day or night. "weekdays" and "school days" are mon to fri.
actions: everything the home should do then. "open the blinds and turn on the lamp" is two entries. For each entry:
 words: the part of the message that asks for it, copied.
 do: open for "open", "up", "auf", "hoch". close for "close", "down", "zu", "runter". lock for "lock". unlock for "unlock". set_brightness for "dim" or a percentage of a light. set_temperature for degrees. turn_on for "on", "an", "ein". turn_off for "off", "aus". alarm for an alarm system. other when nothing fits.
 device: the thing in the person's own words, "all the lights" stays "all the lights". room: the room they name, else empty. value: the percentage or degrees they name, else -1.
also_wants: nothing when the fields above hold the whole message. another_time: it asks for two different times, as in "on at 6 and off at 11". for_how_long: how long it stays on. a_condition: only if something else is also true. an_exception: all but one. something_else: a colour, a message, anything else."""

#: For the ordinary turn, when the message passed the word gate and no card came.
NOTE = (
    "Nothing was set up in Home Assistant for this message: no automation was made or changed. "
    "Don't say that it was. If the member wants the home to do something by itself, tell them "
    "to say when and what in one sentence, for example: turn off the kitchen light at 11 every "
    "night."
)

# -- the sentences ----------------------------------------------------------------------------

_NOTHING = " Nothing was saved."
CARD_TEXT = "Here is the automation. Nothing is saved until you press Save automation."
CANNOT_START = (
    "I can start an automation at a time, at sunrise or sunset, or when something in the house "
    "is switched, opened, closed, locked or sees motion. I can't start one that way." + _NOTHING
)
ANOTHER_TIME = (
    "I can only use one start time per automation. Ask for each time in its own message." + _NOTHING
)
FOR_HOW_LONG = (
    "I can't switch something back after a while. Ask for switching it back as its own "
    "automation, with its own time." + _NOTHING
)
A_CONDITION = "I can't add conditions to an automation, only a start and days." + _NOTHING
AN_EXCEPTION = (
    "I can't leave one device out. Name the devices you want, one message each if need be."
    + _NOTHING
)
SOMETHING_ELSE = (
    "I can only switch devices in an automation: no colours, messages, scenes or scripts."
    + _NOTHING
)
OFF_LIMITS = (
    "Locks, alarms and garage, gate and door openers are off limits, also in automations."
    + _NOTHING
)
NOT_POSSIBLE = "I can't do that in an automation." + _NOTHING
AT_WHAT_TIME = 'At what time? Say it like "at 23:00" or "at 11 pm".' + _NOTHING
WHICH_DAYS = 'On which days? Say them like "Monday and Friday".' + _NOTHING
ONLY_WEEKDAYS = "I can only make it run every day or on days of the week." + _NOTHING
BAD_OFFSET = (
    "I can start it up to 180 minutes before or after sunrise or sunset. Say how many minutes."
    + _NOTHING
)
NOT_UNDERSTOOD = (
    'I didn\'t understand this part: "{}".'
    + _NOTHING
    + " Say it more simply or in separate messages."
)
WHICH_NIGHT = (
    "After midnight it is already the next day. Say the day the clock shows then, like "
    '"Saturday at 1 am".' + _NOTHING
)
FAR_FROM_THE_SUN = (
    "With days of the week I can start up to 120 minutes before or after sunrise or sunset."
    + _NOTHING
)
NEWER_COMPONENT = "Home Assistant needs the newer Lumogis component." + _NOTHING
UNREACHABLE = "I couldn't reach Home Assistant just now." + _NOTHING
BUSY = "Your home is busy just now. Try again in a moment."

_CANNOT = {
    "off_limits": OFF_LIMITS,
    "offline": "That device isn't answering just now." + _NOTHING,
    "unknown_device": "I couldn't find that device." + _NOTHING,
    "start_unknown": "I couldn't find the device that should start it. Say its name." + _NOTHING,
    "start_media": CANNOT_START,
    "start_is_action": "A device can't start an automation that switches it." + _NOTHING,
    "component_missing": NEWER_COMPONENT,
    "say_which": "Say which device you mean by its name." + _NOTHING,
    "too_many": "That is too many devices for one automation." + _NOTHING,
    "twice": "One device would be switched twice. Say each device once." + _NOTHING,
}


def _sentence(exc: automations.Cannot) -> str:
    if exc.code in ("which", "start_which") and exc.choices:
        said = exc.choices
        listed = f"{', '.join(said[:-1])} or {said[-1]}" if len(said) > 1 else said[0]
        return f"Which one do you mean: {listed}? Say it again with its name.{_NOTHING}"
    return _CANNOT.get(exc.code, NOT_POSSIBLE)


@dataclass(frozen=True)
class Answer:
    text: str
    card: AutomationProposal | None = None
    code: str = ""  # for the log


# -- may it be a wish --------------------------------------------------------------------------

_POLITE = re.compile(
    r"^\W*(?:(?:hi|hiya|hey|hello|yo|hallo|moin|huhu|ok|okay)\b(?: there\b)?\W*)*(?:please |bitte )?"
    # "Could the lamp go on at 7?" asks for it; "Will the lamp ...?" asks about it.
    r"(?:(?:can|could|will|would|kannst|k[oö]nntest|w[uü]rdest) (?:you|du)"
    r"|(?:can|could|k[oö]nnte|kann) (?:the|my|all|der|die|das))\b",
    re.I,
)
_QUESTION = re.compile(
    r"^\W*(?:what|why|how|where|who|which|whose|is|are|am i|was|were|does|did|has|have(?! (?:the|my|all)\b)"
    r"|do (?:you|i|we|they)"
    r"|when (?:is|are|am|was|were|does|did|do|will|can|should)"
    r"|wie|was|warum|wieso|wo|wer|welche\w*|wann|ist|sind|hat|haben|gibt)\b",
    re.I,
)
_REMINDS = re.compile(
    r"\b(?:remind\w*|nudge|erinn?er\w*|don'?t (?:let me )?forget|nicht vergessen)\b", re.I
)
_A_LIST = re.compile(chat_actions.LISTW, re.I)
_A_NOTE = re.compile(
    r"^\W*(?:(?:please|bitte) )?(?:note|notiz\w*|notier\w*|jot|write (?:\w+ ){0,3}down|make a note|take a note|save|merk\w*|schreib\w*)\b"
    r"|" + chat_actions.NEWNOTE,
    re.I,
)
_CHANGES_ONE = re.compile(
    r"^\W*(?:(?:please|bitte|can you|could you) )*(?:delete|remove|cancel|change|edit|update|disable|enable|l[oö]sch\w*|entfern\w*|[aä]nder\w*|deaktivier\w*|aktivier\w*)\b"
    r"|\b(?:delete|remove|disable|enable|change|l[oö]sch\w*|entfern\w*|deaktivier\w*)\b.*\b(?:automation|automatisierung)"
    r"|\b(?:automation|automatisierung)\w*\b.*\b(?:l[oö]schen|entfernen|[aä]ndern|deaktivieren)\b",
    re.I,
)
_GERMAN = re.compile(
    r"\b(?:uhr|um|jede\w*|wenn|sobald|falls|abends|morgens|nachts|licht|lampe\w*|das|der|und|bei|abend|nacht|sonnen\w*|immer|t[aä]glich|mach\w*|schalt\w*|bitte|rollos?|jalousien?)\b",
    re.I,
)
# A word that says what to do. "run" alone also means a jog.
_SWITCH_EN = (
    r"turn|switch|open|close|shut|dim|set|start|stop|play|pause|put|send|vacuum|clean|lock|unlock"
    r"|arm|disarm|raise|lower|heat|on|off|up|down|pull|bring|warm|kick off|get going|gets going"
    r"|lights out|run (?:the|my)"
)
_SWITCH_DE = (
    r"an|aus|auf|zu|ein|hoch|runter|offen|\w*schalt\w*|\w*mach\w*|\w*(?:an|aus|auf|zu)ge(?:ht|hen)"
    r"|[oö]ffne\w*|\w*schlie[sß]\w*|dimm\w*|\w*stell\w*|starte?\w*|stopp?\w*|\w*spiel\w*|\w*fahr\w*"
    r"|heiz\w*|sperr\w*|saug\w*|leucht\w*|dreh\w*|\w*schmei[sß]\w*|\w*knips\w*|los(?:schicken|legen|legt)"
    r"|\w*lassen|\w*ziehen|pausier\w*"
)
_SWITCHES_EN = re.compile(rf"\b(?:{_SWITCH_EN})\b|%|°|\bdegrees\b", re.I)
_SWITCHES_DE = re.compile(rf"\b(?:{_SWITCH_EN}|{_SWITCH_DE})\b|%|°|\bgrad\b", re.I)
#: A time, a rhythm or an event: what may start it.
_RHYTHM = re.compile(
    r"\b(?:when|whenever|as soon as|once(?! a day)|if|after (?=(?:\w+ ){1,6}?(?:has|have) been\b)"
    r"|falls|every|each|daily|nightly|wenn|sobald|nachdem|jede[nmsr]?|immer|t[aä]glich"
    r"|midnight|noon|mitternacht)\b",
    re.I,
)
#: A wish that something should not happen. "No motion" is a start, not one of these.
_NEGATED = re.compile(
    r"\b(?:don['’]?t|do not|never|stop \w+ing|no longer|not any ?more|nicht mehr|niemals|nie mehr|h[oö]r auf)\b",
    re.I,
)


def _switches(text: str) -> bool:
    """A word for what to do, or a kind of device, which may then only need a value."""
    pattern = _SWITCHES_DE if _GERMAN.search(text) else _SWITCHES_EN
    if pattern.search(_ON_A_DAY.sub(" ", text)):
        return True
    kinds = automation_words.all_kind_words()
    return any(
        automation_words.made_of(t.folded, kinds)
        for t in automation_words.tokens(automation_words.lower(text))
    )


#: "on Friday" names a day and switches nothing.
_ON_A_DAY = re.compile(
    r"\bon\s+(?=(?:the\s+\d|(?:mon|tues|wednes|thurs|fri|satur|sun)days?\b))", re.I
)


_GREETING = re.compile(
    r"^\W*(?:good (?:morning|afternoon|evening|night)|guten (?:morgen|tag|abend))\b[,!.]+ *", re.I
)
_AT_24 = re.compile(r"\b24(?::00)?(?= uhr\b)", re.I)
# Two more ways to say a clock time, rewritten so that ``clock_words`` reads them.
_BY_MIDNIGHT = re.compile(r"\bquarter (to|past) midnight\b", re.I)
# "um punkt 7" is at 7.
_ON_THE_DOT = re.compile(r"\b(?:um )?punkt (?=\d|halb\b|viertel\b)", re.I)
_FROM_A_TIME = re.compile(r"\bfrom (?=\d{1,2}:\d\d\b(?! ?(?:to|until|till|-|–)))", re.I)


def _as_said(message: str) -> str:
    """Without a greeting at the beginning (its "evening" is no time), and "24 Uhr" as 0."""
    text = _AT_24.sub("0", _GREETING.sub("", " ".join(message.split())))
    text = _ON_THE_DOT.sub("um ", text)
    text = _BY_MIDNIGHT.sub(lambda m: "23:45" if m[1].lower() == "to" else "0:15", text)
    return _FROM_A_TIME.sub("at ", text)


def _ordinary(text: str) -> bool:
    """A question, a reminder, a note or a list."""
    polite = bool(_POLITE.search(text))
    if not polite and (text.endswith("?") or _QUESTION.search(text)):
        return True
    if _REMINDS.search(text) or _A_NOTE.search(text):
        return True
    return bool(_A_LIST.search(text)) or list_commands.parse(text) is not None


def _switches_by_itself(text: str) -> bool:
    """A word for what to do or a kind of device, and a time, a day, a rhythm or an event."""
    if not _switches(text):
        return False
    low = automation_words.lower(text)
    if automation_words.SUNSET.search(low) or automation_words.SUNRISE.search(low):
        return True
    if _RHYTHM.search(text):
        return True
    words = clock_words(text)
    return bool(words.times or words.weekdays or automation_words.days(low)[0])


def may_be_wish(message: str) -> bool:
    """The word gate: with :func:`about_the_house` it only decides whether the model is asked."""
    text = _as_said(message)
    if not text or len(text) > MAX_MESSAGE_CHARS:
        return False
    if _ordinary(text) or _CHANGES_ONE.search(text):
        return False
    if _NEGATED.search(automation_words.NO_MOTION.sub(" ", automation_words.lower(text))):
        return False
    return _switches_by_itself(text)


def may_claim(message: str) -> bool:
    """A message the word gate keeps from the model that the chat model could still take for an
    automation ("never turn on ...", "delete the sunset ..."): it gets :data:`NOTE`."""
    text = _as_said(message)
    return not may_be_wish(text) and not _ordinary(text) and _switches_by_itself(text)


def about_the_house(message: str) -> bool:
    """Does the message name a device, a room or a kind of device of this house?"""
    own = automations.house_words(deadline=time.monotonic() + GATE_DEADLINE_SEC)
    if not own:
        return False
    kinds = automation_words.all_kind_words()
    pieces = own | kinds
    return any(
        automation_words.made_of(t.folded, pieces)
        for t in automation_words.tokens(automation_words.lower(message))
    )


# -- the question ------------------------------------------------------------------------------


def ask(user_id: str, message: str) -> ChatAutomationReply:
    """The fields of the message. Raises ``HomeReadError``."""
    reply, _model = home_reader.read(
        TASK,
        ChatAutomationReply,
        user_id=user_id,
        system=SYS,
        content=message,
        max_tokens=ASK_TOKENS,
        breaker_scope=chat_actions.BREAKER_SCOPE,
        schema_name=SCHEMA_NAME,
    )
    _log.info("chat_automations: ask wants=%s chars=%d", reply.wants == "automation", len(message))
    return reply


# -- better sentences for what a card can't hold ------------------------------------------------

_DURATION = re.compile(
    r"\b(?:for|f[uü]r)\b.{0,14}?\b(?:minutes?|mins?|hours?|seconds?|minuten?|stunden?|sekunden?)\b"
    r"|\b(?:minuten|minutes|stunden?|sekunden) lang\b|\b(?:stunde|minute|sekunde)n?lang\b"
)
_AGAIN = re.compile(r"\b(?:again|until|till|wieder|bis(?! auf\b))\b")
_AGAIN_HERE = re.compile(r"\b(?:again|wieder)\b")
#: "half 9" is half past eight to some and half past nine to others.
_HALF = re.compile(r"\bhalf (1[0-2]|[1-9])\b(?! ?(?:an? )?(?:hours?|minutes?|mins?|%|percent))")
_CONDITION = re.compile(
    r"\b(?:unless|only if|only when|only while|nur wenn|sofern|au[sß]er wenn|while|w[aä]hrend)\b"
)
#: An amount of time that is not "so long before or after" a time: it lasts.
_ONE_TIME = re.compile(
    r"\b(?:once,? (?:when(?:ever)?|as soon as|if|every time)|einmal,? (?:wenn|sobald|falls))\b"
)
_LASTING = re.compile(automation_words.AMOUNT.pattern + r"(?! ?(?:before|after|vor|nach)\b)")
_ONLY = re.compile(r"\b(?:only|nur)\b")
#: With words nobody understood, these say it was a condition.
_IF_OR_WHEN = re.compile(r"\b(?:if|when|whenever|as soon as|falls|wenn|sobald|solange)\b")
#: A weekend is two days of the week; to ``clock_words`` it is one vague day.
_WEEKENDS = re.compile(r"(?:\b(?:on|at|over|the|am|an) )*\b(?:weekends?|wochenenden?|wochenends)\b")
_NOT_EVERY_WEEK = frozenset("this next tonight diese diesen diesem nächste nächsten".split())
_EXCEPT = re.compile(
    r"\b(?:except|excluding|apart from|other than|au[sß]er|bis auf(?!\s+\d)|ausgenommen|but not|not on|nicht am|not at)\b"
)
_NOTIFY = re.compile(
    r"\b(?:tell me|send me|notify|text me|message me|sag mir|schick mir|benachrichtig\w*|let me know)\b"
)
_OTHER_THINGS = re.compile(
    r"\b(?:red|blue|green|yellow|white|purple|orange|pink|colou?r\w*|rot|blau|gr[uü]n|gelb|wei[sß]|lila|farbe\w*"
    r"|message|messages|notif\w*|send|tell|nachricht\w*|schick\w*|scenes?|scripts?|szene\w*|skript\w*)\b"
)
_ALARM = re.compile(
    r"\b(?:dis)?arm(?:s|ed|ing)?\b|alarm|\bsiren|sirene|scharf ?(?:stell|schalt)", re.I
)


def _extra(reply: ChatAutomationReply, low: str, words: ClockWords, no_days: str) -> str | None:
    """The sentence for something the message plainly asks that the fields can't hold.
    ``no_days``: the message with the days blanked ("Monday until Friday" is no second time)."""
    if _EXCEPT.search(low):
        return AN_EXCEPTION
    suns = bool(automation_words.SUNSET.search(low)) + bool(automation_words.SUNRISE.search(low))
    times = len({t for t, _ in words.times})
    if times + suns > 1 or _AGAIN.search(no_days):
        return ANOTHER_TIME
    if reply.starts != "device" and _DURATION.search(low):
        return FOR_HOW_LONG
    if reply.starts == "time" and _LASTING.search(low):
        return FOR_HOW_LONG
    if clock_words(_WEEKENDS.sub(" ", low)).beyond_week or _ONE_TIME.search(low):
        return ONLY_WEEKDAYS
    if _CONDITION.search(low) or (reply.also_wants == "a_condition" and _ONLY.search(low)):
        return A_CONDITION
    if reply.starts == "device" and (times or suns):
        return A_CONDITION
    if reply.starts in ("time", "sun", "sunset", "sunrise") and automation_words.other_condition(
        low, words.left
    ):
        return A_CONDITION
    if _NOTIFY.search(low) or (reply.also_wants == "something_else" and _OTHER_THINGS.search(low)):
        return SOMETHING_ELSE
    return None


# -- the fields, settled by code ---------------------------------------------------------------


def _time_start(reply: ChatAutomationReply, words: ClockWords) -> TimeStart | None:
    """A sure reading wins over the model. An unsure one keeps the model's time when that is the
    same or twelve hours off. No time read: the model's is not used."""
    if not words.times:
        return None
    said, sure = next((w for w in words.times if w[1]), words.times[0])
    if not sure:
        try:
            meant = clock.fromisoformat(reply.at.strip())
        except ValueError:
            return None
        if meant.minute != said.minute or meant.hour % 12 != said.hour % 12:
            return None
        said = meant
    return TimeStart(kind="time", at=f"{said.hour:02d}:{said.minute:02d}")


def _sun_start(low: str) -> SunStart | str | None:
    """The sun start, a sentence, or ``None`` when the message names neither or both. The
    minutes are the ones said, never the model's."""
    kind = automation_words.sun_of(low)
    if kind is None:
        return None
    found = automation_words.sun_offset(low)
    if found is None and automation_words.AMOUNT.search(low):
        return FOR_HOW_LONG
    offset = 0 if found is None else found[0]
    if offset is None or not -180 <= offset <= 180:
        return BAD_OFFSET
    return SunStart(kind=kind, offset_minutes=offset)


def _duration(low: str, span: tuple[int, int]) -> int | None:
    """How long the start device has to stay so; ``None`` when the message holds an amount of
    time that is not that: elsewhere, or after an event."""
    found = list(automation_words.AMOUNT.finditer(low))
    if not found:
        return 0
    inside = len(found) == 1 and span[0] <= found[0].start() < span[1]
    if not inside or not automation_words.may_last(low[span[0] : span[1]]):
        return None
    return automation_words.minutes_of(found[0]) or None


def _locks(reply: ChatAutomationReply, part: str) -> bool:
    if any(a.do in ("lock", "unlock", "alarm") for a in reply.actions):
        return True
    said = " ".join([part, *(a.words for a in reply.actions)])
    return bool(
        automations.UNLOCK_WORDS.search(said)
        or automations.LOCK_WORDS.search(said)
        or _ALARM.search(said)
    )


_LIGHT = re.compile(r"light|lamp|licht|leuchte|beleuchtung", re.I)
_HEATING = re.compile(r"grad|degree|°|heiz|heat|thermost|climat", re.I)
_FAN = re.compile(r"\bfans?\b|ventilator|l[uü]fter", re.I)
_MEDIA = re.compile(
    r"\btv\b|radio|speaker|music|volume|televis|fernseh|lautsprecher|lautst|musik", re.I
)
_VACUUM = re.compile(r"vacuum|hoover|staubsaug|saugrobot|roomba", re.I)
_DOES = frozenset(
    "turn_on turn_off open close set_brightness set_temperature set_fan_speed set_volume play pause start_cleaning return_to_base".split()
)
_WITH_VALUE = frozenset(("set_brightness", "set_temperature", "set_fan_speed", "set_volume"))


#: Every light of the house, with no room said.
_ALL_LIGHTS = re.compile(r"(?:all (?:the |of the )?lights|alle (?:die )?(?:lichter|lampen))", re.I)
_WHOLE_HOUSE = frozenset(("house", "home", "haus"))


def _stands(words: str, said: str) -> bool:
    return all(w in said for w in names.normalise(names.fold(words)))


def _device(device: str, words: str, message: str) -> str:
    """The model's device; when none of its words stand in the message ("9999"), the words
    for the device in the action's own words, if those do."""
    said = names.fold(message)
    if any(w in said for w in names.normalise(names.fold(device))):
        return device
    own = " ".join(automation_words.thing_words(words))
    return own if own and _stands(own, said) else device


_COVER = re.compile(r"blind|shutter|curtain|shade|rollo|roll+[aä]den|jalous|vorhang|markise", re.I)
#: What a set of said verbs does to a media player, a vacuum and anything that is switched.
_ONS = frozenset(("on", "start"))
_ROBOT = re.compile(r"\brobot(?:er)?\b", re.I)


def _done(said: set[str], device: str, model: str) -> str | None:
    """The action the verbs name for this kind of device; ``None`` when they don't name one.
    The kind is the device's word or, failing that, what the model's *model* action is for."""
    vacuum = bool(_VACUUM.search(device) or _ROBOT.search(device)) or model in (
        "start_cleaning",
        "return_to_base",
    )
    media = bool(_MEDIA.search(device)) or model in ("play", "pause")
    if vacuum and "home" in said and said <= _ONS | {"home"}:
        return "return_to_base"
    said = said - {"home"}  # "the back door light"
    if not said:
        return None
    if _COVER.search(device):
        return said.pop() if said in ({"open"}, {"close"}) else None
    if media:
        if said <= {"play", "start"}:  # "turn on the TV" is not to play it
            return "play"
        return "pause" if said == {"pause"} else "turn_off" if said == {"off"} else None
    if vacuum:
        return "start_cleaning" if said <= _ONS else None
    if said <= _ONS:
        return "turn_on"
    return "turn_off" if said in ({"off"}, {"pause"}) else None


def _wishes(
    reply: ChatAutomationReply, message: str, part: str = "", *, german: bool = False
) -> list[automations.Wish] | None:
    """One wish per action of the model; ``None`` when one of them can't be done. *message* has
    its times blanked: "at 20:30" is not 20 percent. *part*: what is not the start or the days.

    What to do is read from the verbs: of the whole of *part* when they agree, else of the
    action's own words. The model's ``do`` counts where no verb says it."""
    whole = automation_words.said_to_do(part, german)
    out = []
    for a in reply.actions:
        action = a.do
        device = _device(a.device.strip(), a.words, message)
        if a.value < 0 and action not in ("lock", "unlock", "alarm"):
            own = automation_words.lower(a.words).strip(" .,")
            said = whole
            if len(reply.actions) > 1 and own and own in part:
                said = automation_words.said_to_do(own, german) or whole
            action = _done(said, f"{device} {a.room}", action) or action
        if action not in _DOES:
            return None
        # The model gives whole numbers; "21,5 Grad" is read from the message.
        said = a.value >= 0 and re.search(
            rf"(?<![\d.,:]){a.value}(?:[.,]\d)?(?![\d:]|[.,]\d)", message
        )
        value = float(said[0].replace(",", ".")) if said else None
        percent = said and re.match(
            r" ?(?:%|percent\b|per cent\b|prozent\b)", message[said.end() :], re.I
        )
        if action == "turn_on" and value is not None:
            what = f"{a.words} {device}"
            if _HEATING.search(what):
                action = "set_temperature"
            elif _FAN.search(device):
                action = "set_fan_speed"
            elif _MEDIA.search(what):
                action = "set_volume"
            else:  # only a light has a brightness: anything else is refused when looked up
                action = "set_brightness"
        if action == "turn_on" and _VACUUM.search(device):
            action = "start_cleaning"
        if action in _WITH_VALUE:
            # "speed 3", "Stufe 2": a step of the fan, not 3 percent.
            if value is None or (action == "set_fan_speed" and not percent):
                return None
        else:
            value = None
        room = a.room.strip()
        if not room and _ALL_LIGHTS.fullmatch(device):
            room = "house"
        out.append(automations.Wish(action, value, device, room))
    return out or None


def _answer(text: str, code: str) -> Answer:
    _log.info("chat_automations: %s", code)
    return Answer(text, code=code)


def _not_understood(message: str, found: list, *, device: bool) -> Answer:
    """The best sentence for the words nobody understood."""
    said = {t.text for t in found}
    low = automation_words.lower(message)
    if device and said & automation_words.OF_THE_CLOCK:
        return _answer(A_CONDITION, "condition")
    if said & _NOT_EVERY_WEEK:
        return _answer(ONLY_WEEKDAYS, "not_every_week")
    if _IF_OR_WHEN.search(low) if not device else said & {"if", "falls", "solange"}:
        return _answer(A_CONDITION, "condition")
    return _answer(NOT_UNDERSTOOD.format(automation_words.quote(message, found)), "not_understood")


def _named_after_a_day(low: str) -> list[tuple[str, list[tuple[int, int]]]]:
    """The devices said by a name that holds a day, and where those days stand."""
    found = []
    for name in automations.day_names(deadline=time.monotonic() + GATE_DEADLINE_SEC):
        said = automation_words.lower(name)
        inside = automation_words.days(f"on {said}")[1]
        for m in re.finditer(rf"\b{re.escape(said)}\b", low):
            spans = [(m.start() + max(a - 3, 0), m.start() + b - 3) for a, b in inside]
            found.append((name, spans))
    return found


def _without_explaining(
    reply: ChatAutomationReply, message: str
) -> tuple[ChatAutomationReply, str, list[str], bool]:
    """The message and the model's words without "the Fountain, I mean"; the devices so
    explained, and whether each was said directly before its explanation."""
    deadline = time.monotonic() + GATE_DEADLINE_SEC
    device_names = automations.device_names(deadline=deadline)
    shorter, explained, behind = automation_words.without_explanations(message, device_names)

    def plain(said: str) -> str:
        return automation_words.without_explanations(said, explained)[0]

    fields = reply.model_copy(
        update={
            "start_device": plain(reply.start_device),
            "actions": [
                a.model_copy(update={"device": plain(a.device), "words": plain(a.words)})
                for a in reply.actions
            ],
        }
    )
    said = names.fold(shorter)
    # "also the porch lamp" is one more device, not an explanation: then nothing is taken out.
    if explained and all(
        _stands(_device(a.device, a.words, shorter), said) for a in fields.actions
    ):
        return fields, shorter, explained, behind
    return reply, message, [], True


def _never_said(
    reply: ChatAutomationReply,
    low: str,
    span: tuple[int, int] | None,
    used: automations.Used,
) -> bool:
    """Is a device or a room of the card one the message never mentions?"""
    outside = low if span is None else automation_words._blank(low, [span])

    def heard(text: str) -> set[str]:
        found = [t.text for t in automation_words.tokens(text)]
        return {names.fold(w) for said in found for w in automations.also_said(said).split()}

    switched = heard(outside)
    started = set() if span is None else heard(low[span[0] : span[1]])
    if span is not None:
        clause = low[span[0] : span[1]]
        if automation_words.change_said(clause) in ("motion", "still"):
            started.add("motion")
        start_words = f"{reply.start_device} {reply.start_room}"
        if not automation_words.is_said(start_words, started, used.room_names):
            return True
    points_back = bool(_POINTS_BACK & switched)
    for (wish, _), spare in zip(used.wishes, used.spare_rooms):
        room = "" if spare or wish.room in _WHOLE_HOUSE else wish.room
        words = f"{wish.device} {room}"
        if automation_words.is_said(words, switched, used.room_names):
            continue
        # "turn it off": the device that starts it
        if not (points_back and automation_words.is_said(words, started, used.room_names)):
            return True
    return False


#: "turn it off": the device that starts it.
_POINTS_BACK = frozenset(("", "it", "sie", "es", "ihn"))


def _pointed(reply: ChatAutomationReply) -> ChatAutomationReply:
    """One action on "it" behind a device start is one on that device; Core allows it only when
    it ends what was waited for."""
    if reply.starts != "device" or len(reply.actions) != 1:
        return reply
    action = reply.actions[0]
    said = [t.text for t in automation_words.tokens(automation_words.lower(action.words))]
    if action.device.strip().lower() not in _POINTS_BACK or not _POINTS_BACK & set(said):
        return reply
    again = {"device": reply.start_device, "room": reply.start_room}
    return reply.model_copy(update={"actions": [action.model_copy(update=again)]})


def prepare_card(reply: ChatAutomationReply, message: str) -> Answer | None:
    """The card, or why there is none; ``None`` when the message is an ordinary turn."""
    if reply.wants != "automation":
        return None
    asked, message = message, _as_said(message)
    reply, message, explained, behind = _without_explaining(reply, message)
    if not automation_words.is_request(automation_words.lower(message)):
        return None  # a statement or a question: an ordinary turn
    low = automation_words.without_politeness(automation_words.lower(message))
    words = clock_words(message)
    # "the Sunday lamp": a day in a device's name is no schedule.
    named = _named_after_a_day(low)
    dated = automation_words._blank(low, [s for _, days in named for s in days])
    said_days, spans = automation_words.days(dated)
    no_days = automation_words._blank(low, spans)
    if reply.starts in ("other", "time") and not words.times:
        if automation_words.sun_of(low):
            reply = reply.model_copy(update={"starts": "sunset"})  # "wenn es dunkel wird"
        elif reply.start_device.strip() and automation_words.start_span(low, ""):
            reply = reply.model_copy(update={"starts": "device"})  # "when there is no motion"
    if reply.starts == "other" and len(words.times) == 1:
        reply = reply.model_copy(update={"starts": "time"})  # anything beside it is left over
    if reply.starts == "other":
        return _answer(CANNOT_START, "cannot_start")
    span = None
    again = False  # "turn it off again": no second time when it is the start device
    if reply.starts == "device":
        reply = _pointed(reply)
        span = automation_words.start_span(low, reply.start_words)
        if span is not None:  # "closed again" among the start's words is no second time
            a, b = span
            no_days = no_days[:a] + _AGAIN_HERE.sub(" ", no_days[a:b]) + no_days[b:]
            if len(reply.actions) == 1 and _AGAIN_HERE.search(no_days):
                again, no_days = True, _AGAIN_HERE.sub(" ", no_days)
    if (said := _extra(reply, low, words, no_days)) is not None:
        return _answer(said, "more_than_fields")

    start: TimeStart | SunStart | automations.DeviceWish
    minutes = 0
    if reply.starts == "time":
        found = _time_start(reply, words)
        if found is None:
            half = None if automation_words.GERMAN.search(low) else _HALF.search(low)
            said = f'Do you mean "half past {half[1]}"? ' if half else ""
            return _answer(said + AT_WHAT_TIME, "no_time")
        start = found
    elif reply.starts == "device":
        if span is None:
            return _answer(CANNOT_START, "no_start_words")
        if automation_words.lasting_condition(low, span):
            return _answer(A_CONDITION, "condition")
        minutes = _duration(low, span)
        if minutes is None:
            return _answer(FOR_HOW_LONG, "duration")
        start = automations.DeviceWish(
            reply.start_change, reply.start_device.strip(), reply.start_room.strip(), minutes
        )
    else:
        sun = _sun_start(low)
        if sun is None:
            return None
        if isinstance(sun, str):
            return _answer(sun, "offset")
        start = sun

    part = low if span is None else f"{low[: span[0]]} {low[span[1] :]}"
    if _locks(reply, part):
        return _answer(OFF_LIMITS, "off_limits")
    night = isinstance(start, TimeStart) and start.at < "05:00" and 0 < len(said_days) < 7
    if night and automation_words.NIGHT.search(automation_words.lower(asked)):
        return _answer(WHICH_NIGHT, "which_night")
    # The days are the ones code reads; the model's are a hint. Asked about: a day word code
    # can't read, several day expressions, and a model that read the very opposite ("off").
    meant = set(reply.weekdays) if len(set(reply.weekdays)) < 7 else set()
    unclear = (
        not said_days
        and automation_words.DAY_WORD.search(dated)
        or automation_words.days_twice(dated)
        or meant == set(DAYS) - set(said_days)
    )
    if meant and meant != set(said_days) and unclear:
        return _answer(WHICH_DAYS, "which_days")
    days = said_days if len(said_days) < 7 else []
    if isinstance(start, SunStart) and days and abs(start.offset_minutes) > 120:
        return _answer(FAR_FROM_THE_SUN, "offset")
    part = words.left if span is None else automation_words._blank(words.left, [span])
    wishes = _wishes(
        reply,
        words.left,
        automation_words._blank(part, spans),
        german=bool(automation_words.GERMAN.search(low)),
    )
    if wishes is None:
        return _answer(NOT_POSSIBLE, "not_possible")

    try:
        automation, lines, used = automations.prepare(
            start,
            days,
            wishes,
            message,
            deadline=time.monotonic() + PREPARE_DEADLINE_SEC,
            start_words=low[span[0] : span[1]] if span else None,
        )
    except automations.Cannot as exc:
        return _answer(_sentence(exc), exc.code)
    except (HouseNotConnected, HouseReadError):
        return _answer(UNREACHABLE, "unreachable")
    except HouseBusy:
        return _answer(BUSY, "busy")

    # A room of the model's that the house doesn't have ("downstairs") is not understood.
    in_house = used.rooms | _WHOLE_HOUSE

    def room(said: str) -> str:
        return " ".join(w for w in names.normalise(names.fold(said)) if w in in_house)

    read = automation_words.Read(
        asks=[
            automation_words.Ask(w.action, f"{w.device} {w.room}", w.value, domain)
            for w, domain in used.wishes
        ],
        names=used.names,
        domains=used.domains,
        model_words=[w.device for w, _ in used.wishes] + [room(a.room) for a in reply.actions],
        hour=int(start.at[:2]) if isinstance(start, TimeStart) else None,
        sun=start.kind if isinstance(start, SunStart) else None,
        start=span,
        change=used.change,
        start_domain=used.start_domain,
        start_names=used.start_names,
        start_model_words=(reply.start_device, room(reply.start_room)),
        for_minutes=minutes,
        alone=used.alone | used.rooms,
        start_alone=used.start_alone | used.rooms,
        ends_itself=used.ends_itself,
    )
    if again and not used.ends_itself:
        return _answer(ANOTHER_TIME, "another_time")
    stray = [n for n in explained if n not in used.only]
    if explained and not behind and used.devices > 1:
        stray = explained
    if stray:
        return _answer(NOT_UNDERSTOOD.format(stray[0]), "not_understood")
    if unused := [n for n, _ in named if n not in (*used.names, *used.start_names)]:
        return _answer(NOT_UNDERSTOOD.format(unused[0]), "not_understood")
    if automation_words.misplaced(dated, words.left, read):
        return _answer(ANOTHER_TIME, "another_time")
    left = automation_words.unread(dated, words.left, read)
    # "all the lights" widened to the house, while the message names a room after all.
    if not left and any(
        _ALL_LIGHTS.fullmatch(a.device.strip()) and not a.room for a in reply.actions
    ):
        left = [t for t in automation_words.tokens(low) if t.folded in used.rooms]
    if left:
        return _not_understood(message, left, device=span is not None)
    if _never_said(reply, low, span, used):
        return _answer(NOT_POSSIBLE, "never_said")
    if automation_words.days_twice(dated):
        return _answer(WHICH_DAYS, "which_days")
    card = AutomationProposal(
        kind="automation",
        source=ProposalSource(kind="message", title=""),
        id=str(uuid4()),
        automation=automation,
        lines=lines,
    )
    _log.info("chat_automations: card")
    return Answer(CARD_TEXT, card, "card")
