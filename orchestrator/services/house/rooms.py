# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Words → devices for a question about the house: rooms and kinds of thing (LUM-1115).

Pure: it reads nothing. It only picks from the index it is given, which ``build_index`` made
without the excluded cameras, so a room answer can never add a hidden entity.

NOTE: the exclusion goes by name, so a lamp or a blind whose entity id starts with an excluded
camera's name is silently missing from a room answer (doors, windows and locks are not). The
guide says so.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import replace
from typing import Literal

from services.house import names
from services.house import registry

_Index = dict[str, names.EntityRef]


def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


#: What people call a kind of device, per domain. ``ha_write`` uses these for commands.
DEVICE_WORDS: dict[str, frozenset[str]] = {
    "light": _set("light lights lamp lamps"),
    "switch": _set("switch plug outlet socket"),
    "fan": _set("fan fans"),
    "climate": _set("heating heater thermostat climate temperature"),
    "cover": _set("blind blinds shutter shutters curtain curtains shade shades cover"),
    "media_player": _set("tv television speaker player music radio"),
    "vacuum": _set("vacuum hoover robot"),
}

_WINDOW_WORDS = _set("window windows fenster")
_DOOR_WORDS = _set("door doors tur turen tuer tueren")
_LIGHT_WORDS = DEVICE_WORDS["light"] | _set("licht lichter lampe lampen")
_BLIND_WORDS = DEVICE_WORDS["cover"] | _set(
    "covers rollo rollos rollladen jalousie jalousien vorhang vorhange"
)
# German compounds in device names count by their ending ("Küchenfenster", "Haustür"). Never in
# the question's words: "Wohnzimmerfenster" asked for goes by name.
_DOOR_ENDINGS = ("tur", "turen", "tuer", "tueren")
_NOT_A_DOOR = re.compile(r"[ak]tue?r(en)?$")  # "Temperatur", "Architektur"
_LIGHT_ENDINGS = ("licht", "lampe", "lampen", "leuchte", "leuchten")
_CONTACT_CLASSES = (None, "window", "door", "garage_door", "opening")
_SHUT_COVERS = ("window", "door", "garage", "gate")
_ON_OFF = ("switch", "input_boolean")

# Never matched loosely: there are no floors, and "all closed" from one "Upstairs Hall" is wrong.
_FLOOR_WORDS = _set("upstairs downstairs oben unten obergeschoss erdgeschoss")

# What a room's answer may not leave out without a word.
_OPENINGS = ("window", "door", "lock")

_GARAGE_WORDS = _set("garage garages gate gates")
#: What a model asks for when the question is "did I lock up?".
_HOUSE_WORDS = _set(
    "alarm security house entrance entry alarmanlage sicherheit haus eingang hauseingang"
)
_PLURAL_OPENINGS = _set("doors locks windows garages gates turen tueren schlosser")

_JOINERS = _set("and or und oder")
_ALL_WORDS = _set("all every alle")
_EVERYTHING = _set("everything anything things alles")
#: Say nothing next to a kind's word: "window sensors", "smoke detector", "window status".
_BESIDE_WORDS = _set("sensor sensors detector detectors contact contacts status")
#: Words that say nothing about which thing is meant.
FILLER = (
    registry.LEADING_WORDS
    | _JOINERS
    | _ALL_WORDS
    | _EVERYTHING
    | _set("any is are open closed on off locked unlocked offen zu")
)

# Room words that are not a room's name. An area with exactly such a name wins over them.
_HERE = frozenset(("here", "this room", "hier", "room")) | frozenset(
    f"{this} {room}" for this in ("diesem", "diesen", "dieser") for room in ("raum", "zimmer")
)
_EVERYWHERE = frozenset(
    ("house", "home", "whole house", "everywhere", "anywhere", "haus", "uberall")
    + ("ganze haus", "ganzen haus", "ganzes haus")
)

_OVERVIEW_DOMAINS = _set(
    "light switch fan climate cover lock alarm_control_panel vacuum media_player"
)
_OVERVIEW_CLASSES = {
    "binary_sensor": _set(
        "window door garage_door opening lock motion occupancy presence moisture smoke gas safety"
    ),
    # "window" and "opening": a handle that is a plain sensor, typed by ``names.build_index``.
    "sensor": _set("temperature humidity carbon_dioxide pm25 window opening"),
}


def _words(ref: names.EntityRef) -> set[str]:
    obj = ref.entity_id.split(".", 1)[-1]
    return set(names.normalise(names.fold(ref.name))) | set(names.normalise(names.fold(obj)))


def content(words: list[str]) -> list[str]:
    """The words that can say which thing is meant. "left" is a name's word ("Left sash"),
    except in "left open"."""
    return [
        w
        for i, w in enumerate(words)
        if w not in FILLER
        and not (w == "left" and words[i + 1 : i + 2] in (["open"], ["on"], ["unlocked"]))
    ]


@dataclass(frozen=True)
class Kind:
    key: str
    words: frozenset[str]
    matches: Callable[[names.EntityRef], bool]


def _window_named(words: set[str]) -> bool:
    return any(w in _WINDOW_WORDS or "fenster" in w for w in words)


def _door_named(words: set[str]) -> bool:
    return any(
        w in _DOOR_WORDS or (w.endswith(_DOOR_ENDINGS) and not _NOT_A_DOOR.search(w)) for w in words
    )


def _light_named(words: set[str]) -> bool:
    return any(w in _LIGHT_WORDS or w.endswith(_LIGHT_ENDINGS) for w in words)


def _bare_cover(ref: names.EntityRef) -> tuple[str, ...]:
    """The kinds of a cover without a device class, which only its name can tell."""
    words = _words(ref)
    if words & _BLIND_WORDS:
        return ("blind",)
    if _door_named(words) or words & {"garage", "gate"}:
        return ("door",)
    if _window_named(words):
        return ("window", "blind")
    return ("blind",)


def _opening(
    ref: names.EntityRef,
    kind: str,
    classes: tuple[str, ...],
    named: Callable[[set[str]], bool],
    other: Callable[[set[str]], bool],
) -> bool:
    """A window or a door sensor or cover: a word for it in the name decides over the class."""
    if ref.domain == "cover" and ref.device_class is None:
        return kind in _bare_cover(ref)
    if (
        (ref.domain == "binary_sensor" and ref.device_class in _CONTACT_CLASSES)
        or (ref.domain == "cover" and ref.device_class in _SHUT_COVERS)
        or names.is_handle(ref)
    ):
        words = _words(ref)
        return named(words) or (ref.device_class in classes and not other(words))
    return False


def is_window(ref: names.EntityRef) -> bool:
    # An "opening" with neither word is both, and so is a "Balkontür" of class window: a missed
    # open window is the worse mistake.
    typed = ref.device_class == "window" and (ref.domain == "binary_sensor" or names.is_handle(ref))
    return typed or _opening(ref, "window", ("window", "opening"), _window_named, _door_named)


def _is_lock(ref: names.EntityRef) -> bool:
    return ref.domain == "lock" or (ref.domain == "binary_sensor" and ref.device_class == "lock")


def _is_door(ref: names.EntityRef) -> bool:
    classes = ("door", "garage_door", "opening", "garage", "gate")
    return (
        _is_lock(ref)
        or _opening(ref, "door", classes, _door_named, _window_named)
        or (names.is_opener_switch(ref) and not _light_named(_words(ref)))
    )


def _is_light(ref: names.EntityRef) -> bool:
    if ref.domain in _ON_OFF:  # a light on a wall relay
        return _light_named(_words(ref))
    return ref.domain == "light"


def _is_blind(ref: names.EntityRef) -> bool:
    if ref.domain != "cover":
        return False
    if ref.device_class is None:
        return "blind" in _bare_cover(ref)
    return ref.device_class not in _SHUT_COVERS


def _of(*domains: str) -> Callable[[names.EntityRef], bool]:
    return lambda r: r.domain in domains


def _classed(**classes: str) -> Callable[[names.EntityRef], bool]:
    return lambda r: r.device_class in classes.get(r.domain, "").split()


def _kind(
    key: str,
    words: str,
    matches: Callable[[names.EntityRef], bool],
    *named: str,
    also: frozenset[str] = frozenset(),
) -> Kind:
    """A kind said as *words* (and *also*). A switch, or a sensor without a device class, of a
    *named* domain counts too with the kind's word in its name: a heater on a plug."""
    said = frozenset(words.split()) | also
    if not named:
        return Kind(key, said, matches)

    def or_named(r: names.EntityRef) -> bool:
        if matches(r):
            return True
        untold = r.domain in _ON_OFF or r.device_class is None
        return r.domain in named and untold and bool(_words(r) & said)

    return Kind(key, said, or_named)


_TEMPERATURE = _classed(sensor="temperature")
KINDS: tuple[Kind, ...] = (
    _kind("window", "", is_window, also=_WINDOW_WORDS),
    _kind("door", "", _is_door, also=_DOOR_WORDS),
    _kind("lock", "lock locks schloss schlosser", _is_lock),
    _kind("light", "", _is_light, also=_LIGHT_WORDS),
    _kind("blind", "", _is_blind, *_ON_OFF, also=_BLIND_WORDS),
    _kind(
        "heating",
        "heaters thermostats heizung heizungen",
        _of("climate"),
        *_ON_OFF,
        also=DEVICE_WORDS["climate"] - {"temperature"},
    ),
    _kind(
        "temperature",
        "temperature temperatures temperatur",
        lambda r: r.domain == "climate" or _TEMPERATURE(r),
        "sensor",
    ),
    _kind(
        "humidity", "humidity feuchtigkeit luftfeuchtigkeit", _classed(sensor="humidity"), "sensor"
    ),
    _kind(
        "motion",
        "motion movement occupancy presence bewegung",
        _classed(binary_sensor="motion occupancy presence"),
        "binary_sensor",
    ),
    _kind("fan", "ventilator ventilatoren", _of("fan"), *_ON_OFF, also=DEVICE_WORDS["fan"]),
    _kind(
        "switch",
        "switches plugs outlets sockets schalter steckdose steckdosen",
        _of("switch"),
        also=DEVICE_WORDS["switch"],
    ),
    _kind(
        "media",
        "media tvs televisions speakers players fernseher musik lautsprecher",
        _of("media_player"),
        *_ON_OFF,
        also=DEVICE_WORDS["media_player"],
    ),
    _kind("vacuum", "vacuums staubsauger", _of("vacuum"), *_ON_OFF, also=DEVICE_WORDS["vacuum"]),
    _kind(
        "battery",
        "battery batteries batterie batterien",
        _classed(sensor="battery", binary_sensor="battery"),
    ),
    _kind("leak", "leak leaks leck", _classed(binary_sensor="moisture"), "binary_sensor"),
    _kind("smoke", "smoke rauch gas", _classed(binary_sensor="smoke gas"), "binary_sensor"),
)


@dataclass(frozen=True)
class Found:
    refs: tuple[names.EntityRef, ...] = ()  # not capped, no duplicates, best first
    wide: bool = False  # a room or kind answer: one fresh read, lines name their room
    status: Literal["ok", "not_found", "no_such_room", "which_room_are_you_in"] = "ok"
    areas: tuple[str, ...] = ()  # areas that were searched
    from_hint: bool = False  # the room is the speaker's, nobody named it
    overview: bool = False  # everything in a room, no thing named
    loose: bool = False  # the areas only fit words inside the thing: they choose no camera
    unplaced: tuple[names.EntityRef, ...] = ()  # windows, doors, locks in no area, not listed
    floor: bool = False  # found by name although a floor was said that no room is called


def _found(refs: Sequence[names.EntityRef], **kw) -> Found:
    unique = tuple(dict.fromkeys(refs))
    return Found(unique, status="ok" if unique else "not_found", **kw)


def members(kind: Kind, index: _Index, reg: registry.Registry | None = None) -> list:
    """Every entity of a kind, without (batteries aside) diagnostic ones. Hidden and
    configuration ones are dropped before this, by ``find``."""
    out = reg.diagnostic if reg is not None and kind.key != "battery" else frozenset()
    refs = (r for k, r in index.items() if k not in out and kind.matches(r))
    return sorted(refs, key=lambda r: (r.rank, r.entity_id))


def _members_of(kinds: list[Kind], index: _Index, reg: registry.Registry | None) -> list:
    return list(dict.fromkeys(r for kind in kinds for r in members(kind, index, reg)))


def named_after(words: set[str], own_area: str | None, area: str, reg: registry.Registry) -> bool:
    """Do *words* (of a device or camera placed in *own_area*) name it after *area*?

    Not after a room with a longer name: "Home Office lamp" is not in the Office.
    """
    elsewhere = own_area if own_area != area else None
    theirs = [set(w) for w in registry.area_words(reg, elsewhere)] if elsewhere else []
    for run in registry.area_words(reg, area):
        said = set(run)
        if (
            said <= words
            and not any(said <= own for own in theirs)
            and not any(
                said < set(longer) <= words
                for other in reg.areas
                for longer in registry.area_words(reg, other)
            )
        ):
            return True
    return False


def _belongs(ref: names.EntityRef, areas: list[str], reg: registry.Registry) -> bool:
    """Placed in one of *areas*, or named after one."""
    own = reg.area_of(ref.entity_id)
    return own in areas or any(named_after(_words(ref), own, a, reg) for a in areas)


def camera_in(
    camera: str, room: str, areas: tuple[str, ...], index: _Index, reg: registry.Registry | None
) -> bool:
    """Is this Frigate camera one of the room's? By the areas when some were found, else by the
    room's own words ("driveway")."""
    words = names.normalise(names.fold(camera))
    if areas and reg is not None:
        entity = "camera." + "_".join(words)
        own = reg.area_of(entity) if entity in index else None
        return own in areas or any(named_after(set(words), own, a, reg) for a in areas)
    return any(set(form) <= set(words) for form in registry.spoken_forms(room))


def _members_in(
    kinds: list[Kind], areas: list[str], index: _Index, reg: registry.Registry
) -> list[names.EntityRef]:
    """Members placed in these areas or named after one."""
    return [r for r in _members_of(kinds, index, reg) if _belongs(r, areas, reg)]


def kinds_in(text: str) -> tuple[list[Kind], list[str], bool]:
    """Kinds, the other words, and whether the text is only kinds.

    Several kinds are only kinds when joined ("windows and doors"). "Door lock" or "window
    blinds" may be a device's name, so those are tried as a name first.
    """
    words = names.normalise(names.fold(text))
    said = content(words)
    kind_words = {w for k in KINDS for w in k.words}
    kinds: list[Kind] = []
    rest: list[str] = []
    for i, word in enumerate(said):
        beside = {*said[max(i - 1, 0) : i], *said[i + 1 : i + 2]}
        if word in _BESIDE_WORDS and kind_words & beside:
            continue
        kind = next((k for k in KINDS if word in k.words), None)
        if kind is None:
            rest.append(word)
        elif kind not in kinds:
            kinds.append(kind)
    pure = bool(kinds) and not rest and (len(kinds) == 1 or bool(_JOINERS & set(words)))
    return kinds, rest, pure


def _in_room_names(words: list[str], reg: registry.Registry | None) -> set[int]:
    """Where *words* are part of a room's name or alias."""
    runs = (run for a in (reg.areas if reg else ()) for run in registry.area_words(reg, a))
    return {i for run in runs for i in names.positions(words, run)}


def is_exact(thing: str, ref: names.EntityRef) -> bool:
    """Is *thing* this device's full name or its entity id?"""
    words = names.normalise(names.fold(thing))
    return bool(words) and (
        names.normalise(names.fold(ref.name)) == words
        or ref.entity_id.lower() == thing.strip().lower()
    )


def _called(reg: registry.Registry | None, name: str) -> list[str]:
    """The areas called exactly *name*, leading filler words or not."""
    if reg is None:
        return []
    forms = registry.spoken_forms(name)
    return next((a for w in forms if (a := registry.areas_called(reg, w))), [])


def _loosely(reg: registry.Registry | None, name: str) -> list[str]:
    """Areas whose name only holds these words ("bedroom"). Never for a floor's word."""
    if _FLOOR_WORDS & set(names.normalise(names.fold(name))):
        return []
    return registry.areas_for_name(reg, name)


def unscoped(
    thing: str, room: str, hint: str | None, index: _Index, reg: registry.Registry | None
) -> tuple[str, str, str | None]:
    """``(thing, room, hint)`` with "the whole house" taken out: the one place that knows it.

    A room that means the whole home is no room. "In the house", "everywhere" and "everything"
    leave the thing, empty when nothing else is left. Each switches the speaker's room off. A
    device or a room called exactly like this keeps its words.
    """
    forms = registry.spoken_forms(room)
    if not _called(reg, room) and any(" ".join(w) in _EVERYWHERE for w in forms):
        room, hint = "", None
    words = names.normalise(names.fold(thing))
    if any(is_exact(thing, r) for r in index.values()) or _called(reg, thing):
        return thing, room, hint
    kept = _in_room_names(words, reg)  # "home office" keeps its "home"
    dropped: set[int] = set()
    for phrase in sorted(_EVERYWHERE, key=lambda p: -len(p.split())):
        found = names.positions(words, phrase.split())
        if not found & kept:
            dropped |= found
    rest = [w for i, w in enumerate(words) if i not in dropped]
    if all(w in FILLER for w in rest) and (dropped or _EVERYTHING & set(words)):
        return "", room, hint if room and not dropped else None  # "anything open" here
    if dropped:
        return " ".join(rest), room, None
    return thing, room, hint


def is_opening(ref: names.EntityRef) -> bool:
    """A window, door or lock, by its class or by its name."""
    return any(k.matches(ref) for k in KINDS if k.key in _OPENINGS)


def _overview(ref: names.EntityRef, reg: registry.Registry) -> bool:
    if ref.entity_id in reg.diagnostic:
        return False
    if ref.device_class is None and is_opening(ref):
        return True  # a window or door its name alone tells
    return ref.domain in _OVERVIEW_DOMAINS or ref.device_class in _OVERVIEW_CLASSES.get(
        ref.domain, ()
    )


def _resolve(query: str, index: _Index) -> list[names.EntityRef]:
    """By name, never cut here: the open one may be the sixth. ``service`` cuts, and says so."""
    return names.resolve([query], index, fold_text=True, limit=None)[query]


def _unplaced(
    kinds: list[Kind], words: list[str], index: _Index, reg: registry.Registry
) -> list[names.EntityRef]:
    """Members in no area whose names hold *words*."""
    return [
        r
        for r in _members_of(kinds, index, reg)
        if reg.area_of(r.entity_id) is None and set(words) <= _words(r)
    ]


def named_areas(
    room: str, hint: str | None, reg: registry.Registry | None
) -> tuple[list[str], bool, list[str]]:
    """The areas a room word means, whether it was "here", and the word when it only fits
    loosely."""
    forms = registry.spoken_forms(room)
    here, loose = False, []
    areas = _called(reg, room)
    if not areas:
        here = any(" ".join(w) in _HERE for w in forms)
        if here:
            areas = [hint] if hint else []
        elif areas := _loosely(reg, room):
            loose = forms[-1]
    return ([hint] if hint in areas else areas), here, loose


def room_in(thing: str, reg: registry.Registry) -> tuple[list[str], list[str]] | None:
    """The longest run of words in *thing* that is a room's name, and the words around it."""
    words = names.normalise(names.fold(thing))
    for size in range(len(words), 0, -1):
        for at in range(len(words) - size + 1):
            if areas := registry.areas_called(reg, words[at : at + size]):
                return areas, words[:at] + words[at + size :]
    return None


def _in_rooms(
    thing: str,
    words: list[str],
    room: str,
    areas: list[str],
    index: _Index,
    reg: registry.Registry,
    loose: Sequence[str] = (),
) -> Found:
    """*words* are what is left of *thing* without the room. Never looks in other rooms for a
    kind: the person named this one."""
    searched = {"areas": tuple(areas)}
    inside = {k: r for k, r in index.items() if _belongs(r, areas, reg)}
    # A device called exactly this comes first: with a room given, unless another room has it.
    exact = [
        r
        for r in index.values()
        if is_exact(thing, r)
        and (not room or reg.area_of(r.entity_id) is None or r.entity_id in inside)
    ]
    rest = content(words)
    if not rest:  # the room itself: what is called that, then what is in it
        others = sorted(
            (r for r in inside.values() if _overview(r, reg)),
            key=lambda r: (r.rank, r.entity_id),
        )
        refs = [*exact, *_resolve(thing or room, inside), *others]
        return _found(refs, wide=True, overview=True, **searched)
    kinds, other, pure = kinds_in(" ".join(words))
    if pure:
        refs = [*exact, *_members_in(kinds, areas, index, reg)]
        if loose:  # "Bedroom window" in no area, beside the sashes of the Main Bedroom
            refs += _unplaced(kinds, list(loose), index, reg)
        return _found(refs, wide=True, **searched)
    refs = [*exact, *_resolve(" ".join(rest), inside)]
    if not refs and kinds and other:
        pool = {r.entity_id: r for r in _members_in(kinds, areas, index, reg)}
        refs = _resolve(" ".join(other), pool)
    if not refs and kinds and not other:
        refs = _members_in(kinds[-1:], areas, index, reg)
    return _found(refs, wide=True, **searched)


def _loose_room(
    thing: str, hint: str | None, index: _Index, reg: registry.Registry
) -> Found | None:
    """A kind and words that only fit rooms loosely ("bedroom window"): those rooms' members,
    with what the words find by name."""
    kinds, other, pure = kinds_in(thing)
    if pure or not kinds or not other:
        return None
    areas = _loosely(reg, " ".join(other))
    if not areas:
        return None
    chosen = [hint] if hint in areas else areas
    said = names.normalise(names.fold(thing))
    if not _JOINERS & set(said):
        kinds = kinds[-1:]
    named = [
        r
        for r in _resolve(" ".join(content(said)), index)
        if reg.area_of(r.entity_id) not in set(areas) - set(chosen)
    ]
    refs = [
        *_members_in(kinds, chosen, index, reg),
        *named,
        *_unplaced(kinds, other, index, reg),
    ]
    return _found(refs, wide=True, areas=tuple(chosen), loose=True)


def _of_kind(
    kinds: list[Kind], thing: str, hint: str | None, index: _Index, reg: registry.Registry | None
) -> Found | None:
    """A kind with no room named: the speaker's room, else the whole house."""
    # Doors and locks are never narrowed: "are the doors locked?" must not leave out the front one.
    whole = any(k.key in ("door", "lock") for k in kinds) or bool(
        _ALL_WORDS & set(names.normalise(names.fold(thing)))
    )
    near = _members_in(kinds, [hint], index, reg) if hint and reg and not whole else []
    refs = near or _members_of(kinds, index, reg)
    if not refs:
        return None
    refs = [*(r for r in index.values() if is_exact(thing, r)), *refs]
    if near:
        return _found(refs, wide=True, areas=(hint,), from_hint=True)
    return _found(refs, wide=True)


def _anywhere(thing: str, hint: str | None, index: _Index, reg: registry.Registry | None) -> Found:
    thing_words = names.normalise(names.fold(thing))
    kinds, other, pure = kinds_in(thing)
    if pure and (found := _of_kind(kinds, thing, hint, index, reg)):
        return found
    refs = _resolve(thing, index) or _resolve(" ".join(content(thing_words)), index)
    if kinds and other and not any(is_exact(thing, r) for r in index.values()):
        # "left window" is also "Left sash", "garage door" also a garage cover "Garage roller"
        pool = {r.entity_id: r for r in _members_of(kinds, index, reg)}
        also = _resolve(" ".join(other), pool)
        return _found([*refs, *also], wide=not set(also) <= set(refs))
    if refs or not kinds:
        return _found(refs)
    return _of_kind(kinds[-1:], thing, hint, index, reg) or _found([])


def _only_that_device(thing: str, index: _Index, reg: registry.Registry) -> bool:
    """Is *thing* a device's full name, and neither a kind, a room, nor a room and a kind?

    In those cases the name is joined with what else it means, so a closed "Living room window"
    never hides an open sash beside it.
    """
    if not any(is_exact(thing, r) for r in index.values()) or kinds_in(thing)[2]:
        return False
    if _called(reg, thing):
        return False
    inside = room_in(thing, reg)
    return not (inside and kinds_in(" ".join(inside[1]))[2])


def _without_room(
    thing: str, hint: str | None, index: _Index, reg: registry.Registry | None
) -> Found:
    if reg is None:
        return _anywhere(thing, None, index, reg)
    if _only_that_device(thing, index, reg):
        return _found(_resolve(thing, index))
    if inside := room_in(thing, reg):
        areas, words = inside
        return _in_rooms(thing, words, "", [hint] if hint in areas else areas, index, reg)
    return _loose_room(thing, hint, index, reg) or _anywhere(thing, hint, index, reg)


def _with_room(
    thing: str, room: str, hint: str | None, index: _Index, reg: registry.Registry | None
) -> Found:
    areas, here, loose = named_areas(room, hint, reg)
    if here and not areas:
        return Found(status="which_room_are_you_in")
    if reg is None or not areas:  # the room is not known: by name only
        refs = _resolve(f"{room} {thing}".strip(), index)
        kinds, _, pure = kinds_in(thing)
        if pure:  # "door" in "garage" is also a garage cover "Garage roller"
            pool = {r.entity_id: r for r in _members_of(kinds, index, reg)}
            said = content(names.normalise(names.fold(room)))
            refs += _resolve(" ".join(said), pool)
        if refs or reg is None:
            return _found(refs)
        return Found(status="no_such_room")
    words = names.normalise(names.fold(thing))
    named = [w for a in areas for w in registry.area_words(reg, a)]
    for run in sorted([*named, *registry.spoken_forms(room)], key=len, reverse=True):
        said = names.positions(words, run)
        words = [w for i, w in enumerate(words) if i not in said]
    return _in_rooms(thing, words, room, areas, index, reg, loose)


def _left_out(
    thing: str, found: Found, index: _Index, reg: registry.Registry
) -> tuple[names.EntityRef, ...]:
    """Windows, doors and locks in no area that a room's answer does not list: those asked
    for, all of them when the question was the room itself."""
    asked = KINDS if found.overview else kinds_in(thing)[0]
    openings = [k for k in asked if k.key in _OPENINGS]
    return tuple(r for r in _unplaced(openings, [], index, reg) if r not in found.refs)


def _unknown_floor(thing: str, room: str, index: _Index, reg: registry.Registry | None) -> bool:
    """Was a floor said that no room is called, and not as part of one device's full name?"""
    words = names.normalise(names.fold(thing if _called(reg, room) else f"{room} {thing}"))
    named = _in_room_names(words, reg)
    if not any(w in _FLOOR_WORDS and i not in named for i, w in enumerate(words)):
        return False
    return not any(is_exact(thing, r) for r in index.values())


def asks_of_an_opening(thing: str) -> bool:
    """Does it name a door, window, lock, garage, gate, the alarm or the whole house?"""
    words = set(names.normalise(names.fold(thing)))
    return any(k.key in _OPENINGS for k in kinds_in(thing)[0]) or bool(
        words & (_GARAGE_WORDS | _HOUSE_WORDS)
    )


def asks_for_windows(thing: str) -> bool:
    kinds, _, pure = kinds_in(thing)
    return pure and [k.key for k in kinds] == ["window"]


def asks_for_all(asked: list[str]) -> bool:
    """A question about the doors, windows or locks of the house, not about one of them: "doors",
    "front doors", or several doors at once, as a model asks to find out if all is locked up."""
    doors = 0
    for thing in asked:
        kinds, _, pure = kinds_in(thing)
        openings = [k for k in kinds if k.key in _OPENINGS]
        words = set(names.normalise(names.fold(thing)))
        if (openings and pure) or words & _PLURAL_OPENINGS:
            return True
        doors += bool(openings or words & _GARAGE_WORDS)
    return doors > 1


def find(
    thing: str, room: str | None, hint: str | None, index: _Index, reg: registry.Registry | None
) -> Found:
    """What a question means by *thing* and *room* (either may be empty, not both).

    *hint* is the area of the speaker the question was asked at. A device asked for by its
    full name is never narrowed by it.
    """
    thing, room, hint = unscoped((thing or "").strip(), (room or "").strip(), hint, index, reg)
    kinds = kinds_in(thing)[0]
    # A room's or a kind's answer has hidden and configuration entities only by their full name.
    if reg is not None and (room or kinds or room_in(thing, reg)):
        index = {k: r for k, r in index.items() if k not in reg.skip or is_exact(thing, r)}
    if room:
        found = _with_room(thing, room, hint, index, reg)
    else:
        found = _without_room(thing, hint, index, reg)
    if found.areas:  # a room's answer
        found = replace(found, unplaced=_left_out(thing, found, index, reg))
    if found.refs and _unknown_floor(thing, room, index, reg):
        found = replace(found, floor=True)
    # More than five of a kind: open things first and a said cut.
    return replace(found, wide=True) if kinds and len(found.refs) > names.MAX_PER_NAME else found
