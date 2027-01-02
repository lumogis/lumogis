# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""All of Core's rules on an automation for Home Assistant (ADR 454).

An automation makes the house act by itself, so it is checked twice: :func:`prepare` when the
card is made and :func:`save` again at the press, on facts read fresh. Every action goes
through ``off_limits.check``; a lock or door may *start* one, which only reads it.

:func:`save` sends Home Assistant a one-time number only. Lumogis's component fetches the
automation from Core with its speaker token (:func:`redeem`) and builds the configuration
itself. Nothing here posts: ``ha_write`` stays the only module that does.

Logs hold the event and the result only: no sentence, name, alias or number.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import replace
from uuid import UUID

from actions.audit import write_audit
from models.actions import AuditEntry
from models.house_automations import DAYS
from models.house_automations import MAX_ACTIONS
from models.house_automations import Automation
from models.house_automations import AutomationLines
from models.house_automations import DeviceStart
from models.house_automations import LastingCall
from models.house_automations import SunStart
from models.house_automations import TimeStart
from services.house import connection
from services.house import ha_write
from services.house import names
from services.house import registry as registry_mod
from services.house import rooms
from services.house.errors import HouseReadError
from services.house.errors import HouseWriteError
from services.house.ha_client import HAClient
from services.house.off_limits import CallSpec
from services.house.off_limits import Refusal

from services import automation_words

_log = logging.getLogger(__name__)

SERVICE = ("lumogis", "save_automation")
PRESS_DEADLINE_SEC = 20.0
TICKET_TTL_SEC = 30.0
DESCRIPTION = "Made in Lumogis."
MAX_ALIAS = 120
MAX_WHEN = 300
MAX_DOES = 2000
_MAX_NAME = 80
_MAX_CHOICES = 5

#: Said for locking and unlocking, in the two languages (the tried patterns).
UNLOCK_WORDS = re.compile(r"\bunlock|\baufschlie|\baufsperr|\bentriegel", re.IGNORECASE)
LOCK_WORDS = re.compile(r"\block|\babschlie|\babsperr|\bverriegel", re.IGNORECASE)
_OPEN_SAID = re.compile(r"\bauf|offen|\bopen", re.IGNORECASE)

_CONTACT = frozenset(("door", "window", "opening", "garage_door"))
_MOTION = frozenset(("motion", "occupancy"))
_SWITCHED = frozenset(("light", "switch", "fan"))
_ARTICLES = frozenset("the a an my der die das den dem ein eine einen einem einer".split())
#: Domains whose devices a line can name; two that look the same get their entity id.
_NAMED = _SWITCHED | {"climate", "cover", "media_player", "vacuum", "lock", "binary_sensor"}

_DAY_NAMES = dict(
    zip(
        DAYS,
        ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
        strict=True,
    )
)


class Cannot(Exception):
    """No card. ``code`` says why; ``choices`` are names for "which one"."""

    def __init__(self, code: str, choices: Sequence[str] = ()) -> None:
        super().__init__(code)
        self.code = code
        self.choices = tuple(choices)


class SaveError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class Wish:
    """One thing to switch, in the member's own words."""

    action: str
    value: float | None
    device: str
    room: str


@dataclass(frozen=True)
class DeviceWish:
    """The device that starts it, in the member's own words."""

    change: str  # opens, closes, turns_on, turns_off, locks, unlocks, motion, none
    device: str
    room: str
    for_minutes: int


@dataclass(frozen=True)
class Used:
    """What the card's words are checked against: the devices the automation really uses."""

    names: tuple[str, ...]  # the switched ones: names, ids, rooms' names and aliases
    domains: frozenset[str]
    change: str = ""  # a device start: open, close, on, off, lock, unlock, motion or still
    start_domain: str = ""
    start_names: tuple[str, ...] = ()  # the same for the device that starts it
    rooms: frozenset[str] = frozenset()  # the folded words of every room of the house
    wishes: tuple[tuple[Wish, str], ...] = ()  # each as looked up, with its domain
    #: Words that name a device or its room by themselves: a one-word name, a room's word.
    alone: frozenset[str] = frozenset()
    start_alone: frozenset[str] = frozenset()
    #: The devices that are a whole action or the start by themselves, by name.
    only: frozenset[str] = frozenset()
    ends_itself: bool = False  # the start device is also switched back
    devices: int = 0  # the start's and the switched ones
    room_names: tuple[frozenset[str], ...] = ()  # per room: the words of its name and aliases
    #: Per wish: the device alone, without the room, means the same.
    spare_rooms: tuple[bool, ...] = ()


@dataclass(frozen=True)
class _House:
    index: dict[str, names.EntityRef]  # what a command may mean
    reg: registry_mod.Registry


def _load_house(deadline: float, *, fresh: bool) -> _House:
    conn = connection.load_home_assistant()
    client = HAClient(conn)
    excluded = connection.load_excluded_cameras()
    if fresh:
        index = client.states_snapshot(excluded, deadline=deadline)[0]
    else:
        index = client.states_index(excluded, deadline=deadline)
    if fresh:
        registry_mod.forget(conn)  # a relay moved to the garage a minute ago is off limits
    reg = registry_mod.load(conn, deadline=deadline)
    if reg is None or reg.level != "full":
        # Without the rooms and devices, "is it in the garage?" has no answer. A command may go
        # on without them; something that lasts may not.
        raise HouseReadError("bad_response")
    return _House(names.for_commands(index, excluded), reg)


# -- the words on the card ------------------------------------------------------------------


def _clean(text: str) -> str:
    """A name from Home Assistant as one line without control characters or template marks."""
    kept = "".join(
        " " if unicodedata.category(c).startswith(("C", "Z")) or c in "{}" else c for c in text
    )
    return " ".join(kept.split())[:_MAX_NAME] or "Device"


class _Labels:
    def __init__(self, house: _House) -> None:
        self.house = house
        self.seen = Counter(self._base(i)[2] for i, r in house.index.items() if r.domain in _NAMED)

    def _base(self, entity_id: str) -> tuple[str, str, tuple[str, str]]:
        name = _clean(self.house.index[entity_id].name)
        reg = self.house.reg
        area = reg.area_name_of(entity_id) if reg else None
        room = _clean(area) if area else ""
        return name, room, (name.casefold(), room.casefold())

    def __call__(self, entity_id: str, *, rooms_too: bool = True) -> str:
        """ "Kitchen light (Kitchen)"; with its entity id when another looks the same."""
        name, room, key = self._base(entity_id)
        beside = [room] if room and rooms_too else []
        if self.seen[key] > 1:
            beside.append(entity_id)
        return f"{name} ({', '.join(beside)})" if beside else name


def _joined(words: Sequence[str]) -> str:
    if len(words) < 2:
        return "".join(words)
    return f"{', '.join(words[:-1])} and {words[-1]}"


def _minutes(n: int) -> str:
    return f"{n} minute{'' if n == 1 else 's'}"


def _days(days: Sequence[str]) -> str:
    """ "Every day", "Monday to Friday", "Every weekend", "Every Monday and Friday"."""
    if not days or len(days) == 7:
        return "Every day"
    if tuple(days) == DAYS[:5]:
        return "Monday to Friday"
    if tuple(days) == DAYS[5:]:
        return "Every weekend"
    return "Every " + _joined([_DAY_NAMES[d] for d in days])


def _on_days(days: Sequence[str]) -> str:
    """The days behind "When ..."; "" for every day."""
    if not days or len(days) == 7:
        return ""
    if tuple(days) == DAYS[:5]:
        return ", Monday to Friday"
    if tuple(days) == DAYS[5:]:
        return ", at weekends"
    return ", on " + _joined([f"{_DAY_NAMES[d]}s" for d in days])


def _change(ref: names.EntityRef, to: str, for_minutes: int) -> str:
    """What happens to the device that starts it: "is opened", "has been on for 5 minutes"."""
    motion = ref.domain == "binary_sensor" and ref.device_class in _MOTION
    contact = ref.domain == "binary_sensor" and not motion
    if motion:
        if not for_minutes:
            return "sees motion" if to == "on" else "stops seeing motion"
        what = "motion" if to == "on" else "no motion"
        return f"has seen {what} for {_minutes(for_minutes)}"
    if contact or ref.domain == "cover":
        opened = to in ("on", "open")
        if not for_minutes:
            return "is opened" if opened else "is closed"
        return f"has been {'open' if opened else 'closed'} for {_minutes(for_minutes)}"
    if ref.domain == "lock":
        if not for_minutes:
            return f"is {to}"
        return f"has been {to} for {_minutes(for_minutes)}"
    if not for_minutes:
        return f"is switched {to}"
    return f"has been {to} for {_minutes(for_minutes)}"


def _does(call: LastingCall, things: str) -> str:
    data = call.data
    fixed = {
        "turn_on": "Turn on {}",
        "turn_off": "Turn off {}",
        "open_cover": "Open {}",
        "close_cover": "Close {}",
        "stop_cover": "Stop {}",
        "media_play": "Play {}",
        "media_pause": "Pause {}",
        "start": "Start {}",
        "return_to_base": "Send {} home",
    }
    if "brightness_pct" in data:
        return f"Set {things} to {data['brightness_pct']:g} percent brightness"
    if "percentage" in data:
        return f"Set the speed of {things} to {data['percentage']:g} percent"
    if "temperature" in data:
        return f"Set {things} to {data['temperature']:g} degrees"
    if "volume_level" in data:
        return f"Set the volume of {things} to {round(data['volume_level'] * 100):g} percent"
    return fixed.get(call.service, "Change {}").format(things)


def lines(automation: Automation, house: _House, *, rooms_too: bool = True) -> AutomationLines:
    """The card's words, made from the fields and the devices' present names; never a model's."""
    label = _Labels(house)
    start, days = automation.start, automation.weekdays
    if isinstance(start, TimeStart):
        when = f"{_days(days)} at {start.at}"
    elif isinstance(start, SunStart):
        offset = start.offset_minutes
        if offset:
            side = "after" if offset > 0 else "before"
            when = f"{_days(days)}, {_minutes(abs(offset))} {side} {start.kind}"
        else:
            when = f"{_days(days)} at {start.kind}"
    else:
        ref = house.index[start.entity_id]
        name = label(start.entity_id, rooms_too=rooms_too)
        when = f"When {name} {_change(ref, start.to, start.for_minutes)}{_on_days(days)}"
    does = [
        _does(call, _joined([label(i, rooms_too=rooms_too) for i in call.entity_ids]))
        for call in automation.actions
    ]
    # Never cut: the member presses for what the card says.
    if len(when) > MAX_WHEN or any(len(d) > MAX_DOES for d in does):
        raise Cannot("too_many")
    return AutomationLines(when=when, does=does)


def alias(automation: Automation, house: _House) -> str:
    """The name in Home Assistant, from the same words as the card."""
    said = lines(automation, house, rooms_too=False)
    return f"{'; '.join(said.does)}, {said.when[0].lower()}{said.when[1:]}"[:MAX_ALIAS]


# -- what the member calls it -----------------------------------------------------------------

#: A second word for a device or a kind of device that the look-up knows by another one.
_ALSO_CALLED = {
    "lüfter": "ventilator",
    "saugroboter": "staubsauger",
    **dict.fromkeys(("rolläden", "rollläden", "rolladen", "rollladen"), "rollos"),
    **dict.fromkeys(("haustür", "haustüre"), "front door"),
    **dict.fromkeys(("hintertür", "hintertüre"), "back door"),
    "kaffeemaschine": "coffee machine",
}
#: The German words that may stand for an English name, and the other way the card's words count.
_PAIRS = {
    english: tuple(g for g, e in _ALSO_CALLED.items() if e == english)
    for english in ("front door", "back door", "coffee machine")
}


def _usual(words: str) -> str:
    return " ".join(_ALSO_CALLED.get(w.lower(), w) for w in words.split())


def also_said(word: str) -> str:
    """The word as the look-up may have it: "kaffeemaschine" is the "coffee machine"."""
    other = _usual(word)
    return word if other == word else f"{word} {other}"


_AND = re.compile(r"\s*,\s*|\s+(?:and|und|sowie)\s+", re.IGNORECASE)


def _each(wish: Wish, house: _House) -> list[Wish]:
    """ "Garden lights and the porch light" as two wishes. Only when each part is a full name or
    ends in a kind of device: "kitchen and hall lights" is not split."""
    parts = [_plain(p) for p in _AND.split(wish.device)]
    kinds = automation_words.all_kind_words()

    def whole(said: str) -> bool:
        words = names.normalise(names.fold(said))
        return bool(words) and (
            words[-1] in kinds or any(rooms.is_exact(said, r) for r in house.index.values())
        )

    if len(parts) < 2 or any(rooms.is_exact(wish.device, r) for r in house.index.values()):
        return [wish]
    if not all(whole(p) for p in parts):
        return [wish]
    return [replace(wish, device=p) for p in parts]


def _one_or_the_room(wish: Wish, ids: set[str], said: str, house: _House) -> None:
    """ "The light in the kitchen" with a "Kitchen light" and a second lamp there: that one, or
    every light of the room? Nobody can tell, so it is asked."""
    kinds = automation_words.all_kind_words()
    asked = names.normalise(names.fold(_plain(wish.device)))
    if len(ids) < 2 or not wish.room or not asked or not set(asked) <= kinds:
        return
    if _EVERY_ONE.search(said):
        return
    reg = house.reg
    called = []
    for entity_id in ids:
        area = reg.area_of(entity_id)
        if not area or entity_id not in house.index:
            continue
        rooms_of = [reg.areas.get(area, ""), *reg.area_aliases.get(area, ())]
        of_the_room = {w for n in rooms_of for w in names.normalise(names.fold(n))}
        words = names.normalise(names.fold(house.index[entity_id].name))
        if set(words) - kinds and all(
            automation_words.made_of(w, of_the_room | kinds) for w in words
        ):
            called.append(entity_id)
    if len(called) == 1:
        label = _Labels(house)
        choices = [*called, *sorted(ids - set(called))]
        raise Cannot("which", [label(i) for i in choices[:_MAX_CHOICES]])


_EVERY_ONE = re.compile(r"\b(?:all|every|alle|sämtliche)\b", re.IGNORECASE)


def _compound(wish: DeviceWish, pool: dict, reg: registry_mod.Registry | None) -> list:
    """ "Küchenfenster": the window in the Küche."""
    word = _plain(wish.device)
    for kind in sorted(automation_words.all_kind_words(), key=len, reverse=True):
        if " " in word or not names.fold(word).endswith(kind):
            continue
        head = word[: -len(kind)]
        for room in (head, head[:-1] if head[-1:] in ("n", "s") else ""):
            if reg and room and (areas := rooms.named_areas(room, None, reg)[0]):
                if wish.room and rooms.named_areas(_plain(wish.room), None, reg)[0] != areas:
                    continue
                return _resolve(word[len(head) :], room, pool, reg)
    return []


# -- which device starts it -----------------------------------------------------------------


def _fits(ref: names.EntityRef, to: str) -> bool:
    """Can this device change that way?"""
    if to in ("open", "closed"):
        return ref.domain == "cover"
    if to in ("locked", "unlocked"):
        return ref.domain == "lock"
    if ref.domain == "binary_sensor":
        return ref.device_class in _CONTACT | _MOTION
    return ref.domain in _SWITCHED


_CANDIDATES = {
    "opens": lambda r: (
        r.domain == "cover" or (r.domain == "binary_sensor" and r.device_class in _CONTACT)
    ),
    "turns_on": lambda r: r.domain in _SWITCHED,
    "locks": lambda r: r.domain == "lock",
    "motion": lambda r: r.domain == "binary_sensor" and r.device_class in _MOTION,
}
_CANDIDATES["still"] = _CANDIDATES["motion"]
_CANDIDATES["closes"] = _CANDIDATES["opens"]
_CANDIDATES["turns_off"] = _CANDIDATES["turns_on"]
_CANDIDATES["unlocks"] = _CANDIDATES["locks"]


def _heard(change: str, message: str) -> str:
    """What happens: as the member's words about the start say it, else the model's reading."""
    if said := automation_words.change_said(message):
        return said
    if change in ("locks", "unlocks") and not (
        UNLOCK_WORDS.search(message) or LOCK_WORDS.search(message)
    ):
        if _OPEN_SAID.search(message):
            return "opens"  # "aufgeht" is opening
        return "closes" if change == "locks" else "opens"
    return change


def _to(change: str, ref: names.EntityRef) -> str:
    if change in ("locks", "unlocks"):
        return "locked" if change == "locks" else "unlocked"
    on = change in ("opens", "turns_on", "motion")
    if ref.domain == "cover":
        return "open" if on else "closed"
    return "on" if on else "off"


def _plain(words: str) -> str:
    return " ".join(w for w in words.split() if names.fold(w) not in _ARTICLES)


def _resolve(
    device: str, room: str, pool: dict[str, names.EntityRef], reg: registry_mod.Registry | None
) -> list[names.EntityRef]:
    """``names.resolve`` (a full name first), else ``rooms.find``."""
    device, room = _plain(device), _plain(room)
    areas = rooms.named_areas(room, None, reg)[0] if room and reg else []
    if device:
        said = [r for r in pool.values() if rooms.is_exact(device, r)]
        hits = names.resolve([device], pool, fold_text=True, limit=None)[device]
        hits = said or hits
        if not hits and room:
            both = f"{room} {device}"
            hits = names.resolve([both], pool, fold_text=True, limit=None)[both]
        if areas and len(hits) > 1:
            hits = [r for r in hits if reg.area_of(r.entity_id) in areas] or hits
        if hits:
            # A device by that name in another room than the one said is not the one meant.
            if areas and all(reg.area_of(r.entity_id) not in (None, *areas) for r in hits):
                return []
            return hits
    if not (device or room):
        return []
    return list(rooms.find(device, room or None, None, pool, reg).refs)


def trigger_ref(wish: DeviceWish, message: str, house: _House) -> tuple[names.EntityRef, str]:
    """``(device, to)`` for the start the member described, or :class:`Cannot`."""
    change = _heard(wish.change, message)
    fits = _CANDIDATES.get(change)
    if fits is None:
        raise Cannot("start_unknown")
    reg = house.reg
    unseen = (reg.skip | reg.diagnostic) if reg else frozenset()
    pool = {i: r for i, r in house.index.items() if i not in unseen and fits(r)}
    hits = (
        _resolve(wish.device, wish.room, pool, reg)
        or _resolve(_usual(wish.device), wish.room, pool, reg)
        or _compound(wish, pool, reg)
    )
    if not hits and change in ("motion", "still") and reg:
        # "motion in the hall": the one sensor of the room that was named.
        areas = rooms.named_areas(_plain(wish.room), None, reg)[0] if wish.room else []
        if not areas and (found := rooms.room_in(wish.device, reg)):
            areas = found[0]
        hits = [r for r in pool.values() if reg.area_of(r.entity_id) in areas]
    if not hits:
        # "When the TV starts playing": a player's states are no plain on and off.
        players = {i: r for i, r in house.index.items() if r.domain == "media_player"}
        if change in ("turns_on", "turns_off") and _resolve(wish.device, wish.room, players, reg):
            raise Cannot("start_media")
        raise Cannot("start_unknown")
    if len(hits) > 1:
        label = _Labels(house)
        raise Cannot("start_which", [label(r.entity_id) for r in hits[:_MAX_CHOICES]])
    return hits[0], _to(change, hits[0])


def ends_start(start: DeviceStart, calls: Sequence) -> bool:
    """ "When it has been on for 30 minutes, turn it off": the one thing done to the device that
    starts it ends what was waited for, so the automation can't start itself again."""
    ends = {"on": "turn_off", "open": "close_cover"}.get(start.to)
    did = [c.service for c in calls if start.entity_id in c.entity_ids]
    return did == [ends]


# -- the card -------------------------------------------------------------------------------

_REFUSED = {
    "off_limits": "off_limits",
    "offline": "offline",
    "unknown_entity": "unknown_device",
    "say_which": "say_which",
    "too_many": "too_many",
}


def _twice(calls: Sequence) -> bool:
    """Is one device in two actions? Which of them would count, nobody could say."""
    ids = [i for c in calls for i in set(c.entity_ids)]
    return len(ids) != len(set(ids))


def _used(
    house: _House,
    switched: Sequence[str],
    start: TimeStart | SunStart | DeviceStart,
    wishes: Sequence[tuple[Wish, str]],
    only: Sequence[str],
    ends_itself: bool,
    spare_rooms: Sequence[bool],
) -> Used:
    reg = house.reg

    def also_called(name: str) -> list[str]:
        plain = " ".join(names.normalise(name))
        return [g for english, german in _PAIRS.items() if english in plain for g in german]

    def said(ids: Sequence[str]) -> tuple[str, ...]:
        found: list[str] = []
        for i in dict.fromkeys(ids):
            if i not in house.index:
                continue
            found += [house.index[i].name, i.split(".", 1)[1], *also_called(house.index[i].name)]
            if area := reg.area_of(i):
                found += [reg.areas.get(area, ""), *reg.area_aliases.get(area, ())]
        return tuple(found)

    def alone(ids: Sequence[str]) -> frozenset[str]:
        found: set[str] = set()
        for i in set(ids) & set(house.index):
            name = names.normalise(names.fold(house.index[i].name))
            found.update(name if len(name) == 1 else ())
            found.update(names.fold(g) for g in also_called(house.index[i].name))
            if area := reg.area_of(i):
                for said_as in (reg.areas.get(area, ""), *reg.area_aliases.get(area, ())):
                    found.update(names.normalise(names.fold(said_as)))
        return frozenset(found)

    started = [start.entity_id] if isinstance(start, DeviceStart) else []
    change = start_domain = ""
    if isinstance(start, DeviceStart):
        ref = house.index[start.entity_id]
        start_domain = ref.domain
        on = start.to in ("on", "open", "locked")
        if ref.domain == "binary_sensor" and ref.device_class in _MOTION:
            change = "motion" if on else "still"
        elif ref.domain in ("binary_sensor", "cover"):
            change = "open" if on else "close"
        elif ref.domain == "lock":
            change = "lock" if on else "unlock"
        else:
            change = "on" if on else "off"
    domains = frozenset(i.split(".", 1)[0] for i in switched)
    in_house = [*reg.areas.values(), *(a for al in reg.area_aliases.values() for a in al)]
    words = frozenset(w for n in in_house for w in names.normalise(names.fold(n)))
    return Used(
        said(switched),
        domains,
        change,
        start_domain,
        said(started),
        words,
        tuple(wishes),
        alone(switched),
        alone(started),
        frozenset(house.index[i].name for i in [*only, *started] if i in house.index),
        ends_itself,
        len({*switched, *started}),
        tuple(
            frozenset(
                w
                for n in (name, *reg.area_aliases.get(area, ()))
                for w in names.normalise(names.fold(n))
            )
            for area, name in reg.areas.items()
        ),
        tuple(spare_rooms),
    )


def _room_is_spare(wish: Wish, found: list, utterance: str, house: _House, deadline: float) -> bool:
    """ "radio pause" with the model's "Living room": the room picks nothing."""
    if not wish.room:
        return True
    try:
        other = replace(wish, device=_usual(wish.device), room="")
        alone = _work(other, utterance, house, deadline)
    except Cannot:
        return False
    return {i for s in alone for i in s.entity_ids} == {i for s in found for i in s.entity_ids}


def _is_a_name(words: str, house: _House) -> bool:
    return any(rooms.is_exact(words, r) for r in house.index.values())


def _work(wish: Wish, utterance: str, house: _House, deadline: float) -> list[CallSpec]:
    """The checked calls of one wish. Half of a wish is worse than none."""
    device = wish.device
    first, _, rest = device.strip().partition(" ")
    # "die Garden lights" is the device of that name, not every light in the garden. A device
    # that is really called "Den Spot" keeps its first word.
    if names.fold(first) in _ARTICLES and not _is_a_name(device, house):
        device = rest if _is_a_name(rest, house) else device
    prepared = ha_write.prepare(
        device,
        wish.action,
        wish.value,
        room=wish.room or None,
        deadline=deadline,
        utterance=utterance,
        lasting=True,
    )
    work = prepared.work
    if prepared.refusal is not None:
        raise Cannot(_REFUSED.get(prepared.refusal.reason, "cannot_do"))
    if work.choices:
        label = _Labels(house)
        raise Cannot("which", [label(i) for i in work.choices if i in house.index])
    if work.left_out:
        reasons = {x.reason for x in work.left_out}
        for reason in ("off_limits", "offline", "unknown_entity"):
            if reason in reasons:
                raise Cannot(_REFUSED[reason])
        raise Cannot("cannot_do")
    if not work.checked:
        raise Cannot("cannot_do")
    return [c.spec for c in work.checked]


def _without(utterance: str, start_words: str | None) -> str:
    """The message without the words about the start. Only the rest may name a device to
    switch: a garage door may start an automation, which only reads it."""
    low = automation_words.lower(utterance)
    at = low.find(start_words) if start_words else -1
    if at < 0:
        return utterance
    text = " ".join(utterance.split())
    return f"{text[:at]} {text[at + len(start_words) :]}"


def prepare(
    start: TimeStart | SunStart | DeviceWish,
    weekdays: Sequence[str],
    wishes: Sequence[Wish],
    utterance: str,
    *,
    deadline: float,
    start_words: str | None = None,
) -> tuple[Automation, AutomationLines, Used]:
    """The automation, its card's words and what it uses, or :class:`Cannot`. Never posts.

    ``start_words``: the part of the message about a start device; else the whole message.

    House errors (``HouseReadError``, ``HouseBusy``, ``HouseNotConnected``) propagate.
    """
    house = _load_house(deadline, fresh=False)
    if isinstance(start, DeviceWish):
        ref, to = trigger_ref(start, start_words or utterance, house)
        if not 0 <= start.for_minutes <= 1440:
            raise Cannot("cannot_do")
        start = DeviceStart(
            kind="device", entity_id=ref.entity_id, to=to, for_minutes=start.for_minutes
        )
    said = _without(utterance, start_words)
    worked = []
    for wish in [w for whole in wishes for w in _each(whole, house)]:
        try:
            worked.append((wish, _work(wish, said, house, deadline)))
        except Cannot as exc:
            other = replace(wish, device=_usual(wish.device))
            if exc.code != "unknown_device" or other == wish:
                raise
            # The member's own words stay: the message is checked against them.
            worked.append((wish, _work(other, said, house, deadline)))
    for wish, found in worked:
        _one_or_the_room(wish, {i for spec in found for i in spec.entity_ids}, said, house)
    specs = [spec for _, found in worked for spec in found]
    got = ha_write.check_lasting(specs, house.reg, deadline=deadline)
    if isinstance(got, Refusal):
        raise Cannot(_REFUSED.get(got.reason, "cannot_do"))
    calls = got[0]
    ids = {i for c in calls for i in c.entity_ids}
    if not calls or len(calls) > MAX_ACTIONS:
        raise Cannot("too_many")
    if not ids <= set(house.index):
        raise Cannot("cannot_do")
    if _twice(calls):
        raise Cannot("twice")
    ends_itself = isinstance(start, DeviceStart) and start.entity_id in ids
    if ends_itself and not ends_start(start, calls):
        raise Cannot("start_is_action")
    client = HAClient(connection.load_home_assistant())
    if not client.has_service(*SERVICE, deadline=deadline):
        raise Cannot("component_missing")
    automation = Automation(
        start=start,
        weekdays=[] if len(set(weekdays)) == 7 else [d for d in DAYS if d in weekdays],
        actions=[
            LastingCall(
                domain=c.domain,
                service=c.service,
                entity_ids=list(c.entity_ids),
                data=dict(c.data),
            )
            for c in calls
        ],
    )
    switched = [i for s in specs for i in s.entity_ids] + sorted(ids)  # groups and members
    looked_up = [(wish, found[0].domain) for wish, found in worked]
    alone = [
        s[0] for _, found in worked if len(s := list({i for c in found for i in c.entity_ids})) == 1
    ]
    spare = [_room_is_spare(wish, found, said, house, deadline) for wish, found in worked]
    used = _used(house, switched, start, looked_up, alone, ends_itself, spare)
    return automation, lines(automation, house), used


# -- the press ------------------------------------------------------------------------------

_tickets: dict[str, tuple[float, dict]] = {}
_tickets_lock = threading.Lock()


def _issue(payload: dict) -> str:
    """A one-time number for *payload*: 32 random bytes, good once and for a short while."""
    ticket = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _tickets_lock:
        for old in [t for t, (end, _) in _tickets.items() if end <= now]:
            del _tickets[old]
        _tickets[ticket] = (now + TICKET_TTL_SEC, payload)
    return ticket


def _drop(ticket: str) -> None:
    with _tickets_lock:
        _tickets.pop(ticket, None)


def redeem(ticket: str) -> dict | None:
    """The automation behind *ticket*, once; ``None`` when unknown, used or too old."""
    with _tickets_lock:
        hit = _tickets.pop(ticket, None)
    if hit is None or hit[0] <= time.monotonic():
        return None
    return hit[1]


def _checked_again(automation: Automation, house: _House, deadline: float) -> None:
    """Everything the card's making required, on fresh facts. The request is trusted in nothing."""
    start = automation.start
    ids = [i for call in automation.actions for i in call.entity_ids]
    start_ids = [start.entity_id] if isinstance(start, DeviceStart) else []
    if not set(ids + start_ids) <= set(house.index):
        raise SaveError(409, "changed")
    specs = [
        CallSpec(c.domain, c.service, tuple(c.entity_ids), dict(c.data)) for c in automation.actions
    ]
    got = ha_write.check_lasting(specs, house.reg, deadline=deadline)
    if isinstance(got, Refusal):
        codes = {"off_limits": "off_limits", "unknown_entity": "changed"}
        raise SaveError(409, codes.get(got.reason, "refused"))
    if _twice(automation.actions):
        raise SaveError(409, "refused")
    if got[1]:  # a group would switch whatever it holds later, unchecked
        raise SaveError(409, "refused")
    if isinstance(start, DeviceStart) and (
        (start.entity_id in ids and not ends_start(start, automation.actions))
        or not _fits(house.index[start.entity_id], start.to)
    ):
        raise SaveError(409, "refused")


_RESULTS = {
    "no_ticket": (409, "not_fetched"),
    "refused": (409, "refused"),
    "not_editable": (409, "not_editable"),
    "not_loaded": (409, "not_editable"),
    "failed": (504, "save_unknown"),
}


def save(user_id: str, request_id: UUID, automation: Automation, shown: AutomationLines) -> str:
    """The press: ``"saved"`` or ``"already"``. Raises :class:`SaveError` or a house error.

    No write slot: nothing is switched, and holding it would refuse commands for seconds.
    """
    deadline = time.monotonic() + PRESS_DEADLINE_SEC
    conn = connection.load_home_assistant()
    if not HAClient(conn).has_service(*SERVICE, deadline=deadline):
        raise SaveError(409, "component_missing")
    house = _load_house(deadline, fresh=True)
    _checked_again(automation, house, deadline)
    try:
        current = lines(automation, house)
    except Cannot:
        raise SaveError(409, "refused") from None
    if current != shown:
        raise SaveError(409, "changed")

    automation_id = f"lumogis_{request_id.hex}"
    payload = {
        "v": 1,
        "id": automation_id,
        "alias": alias(automation, house),
        "description": DESCRIPTION,
        **automation.model_dump(),
    }
    ticket = _issue(payload)
    try:
        result = ha_write.HAWriter(conn).save_automation(ticket, deadline=deadline)
    except HouseWriteError as exc:
        _log.info("house_automations: save result=%s", exc.code)
        if exc.code == "auth":
            raise HouseReadError("auth") from None
        if exc.code == "rejected":
            raise SaveError(409, "refused") from None
        _audit(user_id, automation_id, automation, "unknown")
        raise SaveError(504, "save_unknown") from None
    finally:
        _drop(ticket)
    _log.info("house_automations: save result=%s", result)
    if result not in ("saved", "already"):
        status, code = _RESULTS.get(result, (504, "save_unknown"))
        if code == "save_unknown":
            _audit(user_id, automation_id, automation, "unknown")
        raise SaveError(status, code)
    _audit(user_id, automation_id, automation, result)
    return result


def _audit(user_id: str, automation_id: str, automation: Automation, result: str) -> None:
    """Who saved what; "unknown" when Home Assistant may or may not have it."""
    entity_ids = [i for call in automation.actions for i in call.entity_ids]
    write_audit(
        AuditEntry(
            action_name="__house_automation__.saved",
            connector="homeassistant",
            mode="do",
            input_summary=json.dumps({"automation": automation_id, "entity_ids": entity_ids}),
            result_summary=json.dumps({"result": result}),
            user_id=user_id,
        )
    )


def house_words(*, deadline: float) -> frozenset[str]:
    """The folded words of this house's device and room names, from the kept lists. Empty when
    Home Assistant can't be read."""
    index, reg = _kept_lists(deadline)
    said = [t for r in index.values() for t in (r.name, r.entity_id.split(".", 1)[1])]
    said += [
        g
        for t in said
        for english, german in _PAIRS.items()
        if english in t.lower()
        for g in german
    ]
    if reg is not None:
        said += [*reg.areas.values(), *(a for al in reg.area_aliases.values() for a in al)]
    return frozenset(w for t in said for w in names.normalise(names.fold(t)) if len(w) > 2)


def device_names(*, deadline: float) -> list[str]:
    index, _ = _kept_lists(deadline)
    return [r.name for r in index.values()]


def day_names(*, deadline: float) -> list[str]:
    """The names of devices that hold a day of the week ("Sunday lamp")."""
    index, _ = _kept_lists(deadline)
    return [r.name for r in index.values() if automation_words.days(f"on {r.name.lower()}")[0]]


def _kept_lists(deadline: float) -> tuple[dict, registry_mod.Registry | None]:
    try:
        conn = connection.load_home_assistant()
        excluded = connection.load_excluded_cameras()
        index = names.for_commands(
            HAClient(conn).states_index(excluded, deadline=deadline), excluded
        )
        reg = registry_mod.load(conn, deadline=deadline)
    except Exception as exc:  # noqa: BLE001 - no house, no words
        _log.info("house_automations: the names could not be read (%s)", type(exc).__name__)
        return {}, None
    return index, reg
