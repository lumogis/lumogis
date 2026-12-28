# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Names → Home Assistant entities, notability ranks and the words a state is shown in.

Home Assistant's raw values are not answers (a door binary sensor that is ``on`` is
*open*), so every state a model reads goes through :func:`phrase`.

NOTE: the ``garage`` / ``gate`` / ``door`` word rule is English. Devices found by their
type (lock, cover, door-class sensor) work in any language; a switch named in another
language is found only by asking for it by name.

NOTE: names resolve by ``friendly_name`` and entity id only. Home Assistant areas and
aliases need the websocket or the template API and are not read.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta

#: Frigate's detection labels the tool accepts in ``about``.
FRIGATE_LABELS = ("person", "car", "dog", "cat", "bicycle", "motorcycle", "package")

_WORD_KEYWORDS = frozenset(("garage", "gate", "door"))
_POSITION_CLASSES = frozenset(("door", "window", "garage_door", "opening", "lock"))
#: Given to a sensor by ``_handle_class`` only; Home Assistant has no sensor of these types.
_HANDLE_CLASSES = frozenset(("window", "opening"))
_SAFETY_CLASSES = frozenset(("moisture", "smoke", "gas", "safety"))
_RANK0_DOMAINS = frozenset(("lock", "alarm_control_panel", "cover", "person"))
_RANK1_DOMAINS = frozenset(("light", "switch", "script", "scene", "automation"))

#: What a window handle says when the window is tilted: open at the top, common in Germany.
_TILTED = frozenset(("tilt", "tilted", "gekippt", "kipp", "kippstellung"))
_OPEN_WORDS = frozenset(("open", "opened", "ajar", "offen", "geöffnet", "auf"))
_CLOSED_WORDS = frozenset(("closed", "shut", "geschlossen", "zu"))
_POSITION_WORDS = _OPEN_WORDS | _CLOSED_WORDS
#: Closed too, but alone no sign of a handle: a car also says "locked".
_LOCKED_WORDS = frozenset(("locked", "verriegelt", "abgeschlossen"))
_ACTIVE_STATES = frozenset(
    ("on", "opening", "closing", "unlocked", "unlocking", "locking", "jammed", "triggered")
).union(_OPEN_WORDS, _TILTED)
_SWITCHES = frozenset(("switch", "input_boolean"))
_UNCERTAIN_STATES = frozenset(("unavailable", "unknown", ""))
_LOCK_WORDS = frozenset(("lock", "locks"))
_DOOR_WORDS = frozenset(("door", "doors"))
_WINDOW_WORDS = frozenset(("window", "windows"))
#: A window by its name, also inside a German compound; used only to doubt "all are closed".
_WINDOW_IN_NAME = re.compile(r"window|fenster|skylight|velux|dachluke", re.IGNORECASE)
_DOOR_IN_NAME = re.compile(r"(?<!in)(?<!out)door|(?<![ak])t(?:ü|ue)r", re.IGNORECASE)
#: A window or door handle; RHS and SRH are Homematic's, in the name of one nobody renamed.
_HANDLE_IN_NAME = re.compile(
    r"handle(?!s|r|.?count)|(?<!zu)(?<!an)(?<!ein)(?<!be)griff(?!in)|(?<![a-z])(?:rhs|srh)(?![a-z])",
    re.IGNORECASE,
)
_CONTACT_IN_NAME = re.compile(r"contact|kontakt", re.IGNORECASE)
_WAY_IN = re.compile(
    _DOOR_IN_NAME.pattern + r"|slider|entrance|entry|eingang"
    r"|(?<![a-z])(?:garagen|garten|hof|einfahrts?|scheunen|roll|sektional)?tor(?![a-z])",
    re.IGNORECASE,
)
#: What a sensor without a type is called when it may sit at a window.
_OPENING_IN_NAME = re.compile(
    r"contact(?!or)|kontakt|opening|öffnung|(?<![a-z])(?:open|offen|reed|sash|hatch)(?![a-z])"
    r"|luke|oberlicht|dachklappe|lichtkuppel|casement|transom|tilt|gekippt",
    re.IGNORECASE,
)
#: "Window Blind" is a blind; "Shade House Window" and "Window by the Shade Sail" are windows.
_SHADE_IN_NAME = re.compile(
    r"(?:(?:blind|curtain|shade|shutter|rollo|raffstore|awning|markise)s?|covering|venetian"
    r"|roll?l(?:a|ä)den|jalousien?|vorhang|lamellen)(?:\W+(?:position|status|state|zustand))?\W*$",
    re.IGNORECASE,
)
#: What a contact or handle also reports, and windows that are none: of a computer, of time.
_BESIDE_A_WINDOW = re.compile(
    r"batter|last.?seen|firmware|version|update|address|ssid|signal|behaviou?r|vibrat|zeitfenster|wartungsfenster"
    r"|(?:active|focused|watering|delivery|maintenance|charging|(?<![a-z])time).?window"
    r"|window.?(?:title|manager|cleaner)",
    re.IGNORECASE,
)
#: Machines and shaken things also say "open" or "tilted". Never held against a named window.
_MACHINE_IN_NAME = re.compile(
    r"vibrat|mower|mähroboter|mailbox|briefkasten|washer|washing(?!.?room)|wasch(?!k|raum)|dryer|trockner"
    r"|spülmaschine|geschirrsp|(?<![a-z])(?:oven|ofen|backofen|last)(?![a-z])|fridge|freezer"
    r"|kühlschrank|gefrier|letzte|doorbell|klingel",
    re.IGNORECASE,
)
_GARAGE_WORDS = frozenset(("garage", "garages", "gate", "gates"))
_KIND_WORDS = _LOCK_WORDS | _DOOR_WORDS | _WINDOW_WORDS
#: What a model asks for when the question is "did I lock up?".
_HOUSE_WORDS = frozenset(("alarm", "security", "house", "home", "entrance", "entry"))
_OPENING_WORDS = _DOOR_WORDS | _WINDOW_WORDS | _GARAGE_WORDS
_SINGULAR = {f"{w}s": w for w in ("lock", "door", "window", "garage", "gate")}
#: Covers that are no door: an open blind must not stand before an open door.
_SHADES = frozenset(("blind", "curtain", "shade", "awning", "damper"))
#: The switches Frigate's integration makes of every camera ("Side Gate detect").
_CAMERA_SWITCHES = frozenset(
    (
        "detect",
        "motion",
        "recordings",
        "snapshots",
        "audio",
        "contrast",
        "autotracker",
        "detection",
        "detections",
        "alerts",
    )
)
#: Words of a question that say nothing about which thing is meant.
_QUESTION_FILLER = frozenset(
    ("the", "my", "our", "all", "any", "every", "and", "of", "open", "closed", "locked", "unlocked")
)

#: How long after its start Home Assistant's devices still report in.
RESTART_SETTLES = timedelta(minutes=5)
MANY_AT_ONCE = 20

MAX_PER_NAME = 5
MAX_SUMMARY_LINES = 25

_SPLIT = re.compile(r"[^a-z0-9]+")


def normalise(text: str) -> list[str]:
    """Lower-case tokens: ``_ . -`` and punctuation split, nothing else is kept."""
    return [t for t in _SPLIT.split((text or "").lower()) if t]


def fold(text: str) -> str:
    """NFKD, combining marks dropped, lower-case: ``Haustür`` → ``haustur``, ``Zoë`` → ``zoe``.

    Deliberately not the NFKC + casefold of ``entity_links._key``, ``biography_conflict`` or
    ``turn_taint.normalise``: house names are matched against *spoken* text, and speech-to-text
    drops diacritics, so accent-insensitive matching is the point here. Those three compare
    *written* text, where ``Zoë`` and ``Zoe`` may be two people. Use ``fold`` for spoken names
    and those helpers for written text.
    """
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


@dataclass(frozen=True)
class EntityRef:
    entity_id: str
    name: str
    domain: str
    device_class: str | None
    rank: int
    #: The words a window handle lists as its own (``options``), lower case.
    options: frozenset[str] = frozenset()


class Index(dict[str, EntityRef]):
    """Every entity by its id. ``hidden``: what tells of a door, a lock or the alarm and is missing
    here only because their name begins like an excluded camera's."""

    hidden: tuple[EntityRef, ...] = ()
    #: About when Home Assistant started: nothing in it has changed before.
    started: datetime | None = None


def _domain(entity_id: str) -> str:
    return entity_id.split(".", 1)[0]


def _object_id(entity_id: str) -> str:
    return entity_id.split(".", 1)[1] if "." in entity_id else entity_id


def _tokens(name: str, entity_id: str) -> set[str]:
    return set(normalise(name)) | set(normalise(_object_id(entity_id)))


def has_any_word(
    name: str, entity_id: str, words: frozenset[str], *, fold_text: bool = False
) -> bool:
    """Does any of *words* match a whole token of the friendly name or the object id?

    ``fold_text=True`` folds both inputs first (:func:`fold`); the default leaves the text as
    given, which is what :func:`has_word` has always done.
    """
    if fold_text:
        name, entity_id = fold(name), fold(entity_id)
    return bool(_tokens(name, entity_id) & words)


def has_word(name: str, entity_id: str) -> bool:
    """The D2 word rule: a keyword matches a whole token, never a substring."""
    return has_any_word(name, entity_id, _WORD_KEYWORDS)


def _slug(text: str) -> str:
    """Home Assistant's own entity-id form: lower case, every run of other characters a ``_``."""
    return "_".join(normalise(text))


def excluded_by_camera(entity_id: str, excluded: list[str] | tuple[str, ...]) -> bool:
    """D19: an entity whose object id is, or starts with, an excluded camera's name.

    Both sides are slugified: Frigate allows ``-`` in a camera name and Home Assistant turns
    it into ``_`` in the entity id (``front-door`` makes ``camera.front_door``).
    """
    obj = _slug(_object_id(entity_id))
    for cam in excluded:
        c = _slug(cam)
        if c and (obj == c or obj.startswith(c + "_")):
            return True
    return False


def _has_run(hay: list[str], needle: list[str]) -> bool:
    n = len(needle)
    if n == 0 or n > len(hay):
        return False
    return any(hay[i : i + n] == needle for i in range(len(hay) - n + 1))


def positions(words: list[str], run: list[str]) -> set[int]:
    """Where *run* stands in *words*; empty when it is not there."""
    n = len(run)
    return {
        i
        for at in range(len(words) - n + 1)
        if words[at : at + n] == run
        for i in range(at, at + n)
    }


def row_hidden(row: dict, excluded: list[str] | tuple[str, ...]) -> bool:
    """D19: does a logbook/history row name an excluded camera in any field?"""
    if not excluded:
        return False
    for key in ("entity_id", "context_entity_id"):
        v = row.get(key)
        if isinstance(v, str) and excluded_by_camera(v, excluded):
            return True
    keys = ("name", "message", "context_entity_id_name", "context_message")
    said = [normalise(v) for key in keys if isinstance(v := row.get(key), str)]
    return any(_has_run(words, needle) for needle in map(normalise, excluded) for words in said)


def _started(states: list) -> datetime | None:
    """The oldest "last changed" of all, when many things share it: a start of Home Assistant sets
    it for everything. ``None`` when nothing shows such a moment."""
    times = []
    for s in states:
        try:
            at = datetime.fromisoformat(s["last_changed"])
        except (KeyError, TypeError, ValueError):
            continue
        if at.tzinfo is not None:
            times.append(at)
    oldest = min(times, default=None)
    together = sum(at - oldest <= RESTART_SETTLES for at in times)
    return oldest if together >= MANY_AT_ONCE else None


def _word(state: object) -> str:
    return state.strip().lower() if isinstance(state, str) else ""


def _options(attrs: dict) -> frozenset[str]:
    options = attrs.get("options")
    return frozenset(map(_word, options)) if isinstance(options, list) else frozenset()


def _handle_class(eid: str, name: str, dc: str | None, state: object, attrs: dict) -> str | None:
    """``window`` for a sensor that tells in words how a window stands, or ``opening`` when its
    name says door.

    Home Assistant has no type for these: EnOcean and Homematic handles are plain sensors that say
    "open", "closed" or "tilted", Overkiz and HomematicIP list these words in ``options``. Some
    integrations add an untyped "... Tilt" beside the contact.
    """
    domain, text = _domain(eid), f"{name} {_object_id(eid)}"
    handle, window = bool(_HANDLE_IN_NAME.search(text)), bool(_WINDOW_IN_NAME.search(text))
    if not handle and (
        _SHADE_IN_NAME.search(name) or (_MACHINE_IN_NAME.search(text) and not window)
    ):
        return None
    if domain == "binary_sensor":
        return "opening" if dc is None and _TILTED & set(normalise(name)[-1:]) else None
    if domain != "sensor" or dc not in (None, "enum") or attrs.get("unit_of_measurement"):
        return None
    if _BESIDE_A_WINDOW.search(text):  # "PC Active Window" can say "Open": the title of a program
        return None
    said = _word(state)
    door = bool(_DOOR_IN_NAME.search(text))
    listed = _options(attrs)
    words = {said, *listed}
    if words & _TILTED and (not listed or words & _POSITION_WORDS):
        found = True
    elif words & _POSITION_WORDS:
        found = window or door or handle
    else:
        # Offline, or silent since a restart: only when the name is clear. A computer has many
        # sensors with "Windows" in their names.
        found = is_uncertain(said) and (handle or (window and bool(_CONTACT_IN_NAME.search(text))))
    if not found:
        return None
    return "opening" if door else "window"


def may_be_an_unread_window(ref: EntityRef, state: str) -> bool:
    """A plain sensor called after a window or a handle that is silent, or says something nobody
    here understands ("tilt_open"): too little to list it, enough not to say that all windows are
    closed. A number is a measurement."""
    text = f"{ref.name} {ref.entity_id}"
    handle = bool(_HANDLE_IN_NAME.search(text))
    return (
        ref.domain == "sensor"
        and ref.device_class is None
        and (handle or bool(_WINDOW_IN_NAME.search(text)))
        and "windows" not in _tokens(ref.name, ref.entity_id)
        and (handle or not _SHADE_IN_NAME.search(ref.name))
        and not _BESIDE_A_WINDOW.search(text)
        and (is_uncertain(state) or not re.fullmatch(r"[\d.,:+TZ -]+", state))
    )


def build_index(states: list, excluded: list[str] | tuple[str, ...] = ()) -> Index:
    """Reduce ``GET /api/states`` to a few fields per entity, hidden cameras dropped.

    Every other attribute (GPS coordinates of a person, media titles) is discarded here:
    nothing needs them in memory.
    """
    raw: dict[str, tuple[str, str | None, frozenset[str]]] = {}
    for s in states:
        if not isinstance(s, dict):
            continue
        eid = s.get("entity_id")
        if not isinstance(eid, str) or "." not in eid:
            continue
        attrs = s.get("attributes") if isinstance(s.get("attributes"), dict) else {}
        name = attrs.get("friendly_name")
        dc = attrs.get("device_class")
        name = name if isinstance(name, str) and name.strip() else _object_id(eid).replace("_", " ")
        dc = dc if isinstance(dc, str) else None
        handle = _handle_class(eid, name, dc, s.get("state"), attrs)
        raw[eid] = (name, handle or dc, _options(attrs) if handle else frozenset())
    index = Index()
    hidden: list[EntityRef] = []
    for eid, (name, dc, options) in raw.items():
        ref = EntityRef(eid, name, _domain(eid), dc, _rank(eid, name, _domain(eid), dc), options)
        if not excluded_by_camera(eid, excluded):
            index[eid] = ref
        elif tells_of_a_door(ref):
            hidden.append(ref)
    index.hidden = tuple(hidden)
    index.started = _started(states)
    return index


def _untyped_contact(domain: str, dc: str | None) -> bool:
    return domain == "binary_sensor" and dc is None


def _named_contact(name: str, entity_id: str, domain: str, dc: str | None) -> bool:
    """A sensor without a type whose name says door, window, garage or gate."""
    return _untyped_contact(domain, dc) and has_any_word(name, entity_id, _OPENING_WORDS)


def _rank(entity_id: str, name: str, domain: str, dc: str | None) -> int:
    if domain in _RANK0_DOMAINS:
        return 0
    if domain == "binary_sensor" and dc in (_POSITION_CLASSES | _SAFETY_CLASSES):
        return 0
    if domain == "sensor" and dc in _HANDLE_CLASSES:
        return 0
    # A sensor or lamp that only carries the word ("Garage humidity") is no door.
    if domain in _SWITCHES and has_word(name, entity_id):
        return 0
    if _named_contact(name, entity_id, domain, dc):
        return 0
    if domain in _RANK1_DOMAINS:
        return 1
    return 2


def rank_of(entity_id: str, index: dict[str, EntityRef], name: str | None = None) -> int:
    """D6 rank of an entity (0 most notable). Unknown ids rank from their id alone."""
    ref = index.get(entity_id)
    if ref is not None:
        return ref.rank
    return _rank(entity_id, name or "", _domain(entity_id), None)


def is_position_entity(ref: EntityRef) -> bool:
    """Something that reports where a door is (lock, alarm, cover, door-class sensor)."""
    return (
        ref.domain in ("lock", "alarm_control_panel", "cover")
        or (ref.domain == "binary_sensor" and ref.device_class in _POSITION_CLASSES)
        or _is_handle(ref)
    )


def is_opener_switch(ref: EntityRef) -> bool:
    """A switch that is in the security set only by the word rule: it opens, it does not report.

    A camera's own switches ("Side Gate detect") open nothing.
    """
    return (
        ref.domain in _SWITCHES
        and has_word(ref.name, ref.entity_id)
        and _object_id(ref.entity_id).rsplit("_", 1)[-1] not in _CAMERA_SWITCHES
    )


def is_active(state: str) -> bool:
    """Something worth hearing first: on, open, tilted, unlocked, moving, jammed or triggered."""
    return state.lower() in _ACTIVE_STATES


def is_open(ref: EntityRef, state: str) -> bool:
    """:func:`is_active` for one thing. A window handle is open unless it says that it is closed:
    each maker has its own words for the rest."""
    if _is_handle(ref):
        return _word(state) not in _CLOSED_WORDS | _LOCKED_WORDS and not is_uncertain(state)
    return is_active(state)


def _is_handle(ref: EntityRef) -> bool:
    return ref.domain == "sensor" and ref.device_class in _HANDLE_CLASSES


def is_free_text(ref: EntityRef, state: object) -> bool:
    """A sensor taken for a handle by what it said once says something else at another time. That
    could be anything, also the title of a program, so it is not told."""
    known = _POSITION_WORDS | _LOCKED_WORDS | _TILTED | _UNCERTAIN_STATES | ref.options
    return _is_handle(ref) and (not isinstance(state, str) or _word(state) not in known)


def is_uncertain(state: str) -> bool:
    """Home Assistant doesn't know it, so nobody may call it closed or locked."""
    return state in _UNCERTAIN_STATES


def is_shade(ref: EntityRef) -> bool:
    return ref.domain == "cover" and ref.device_class in _SHADES


def is_lock(ref: EntityRef) -> bool:
    return ref.domain == "lock" or (ref.domain == "binary_sensor" and ref.device_class == "lock")


def _is_door(ref: EntityRef) -> bool:
    """A lock, or something that reports a door, garage or gate by its type or its name.

    A cover without a type counts too: a blind too many is better than a garage door missed.
    """
    if is_lock(ref) or (ref.domain == "cover" and ref.device_class is None):
        return True
    if ref.device_class in ("door", "garage_door", "opening", "garage", "gate"):
        return tells_of_a_door(ref)
    return tells_of_a_door(ref) and has_any_word(
        ref.name, ref.entity_id, _DOOR_WORDS | _GARAGE_WORDS
    )


def _is_window(ref: EntityRef) -> bool:
    if ref.device_class == "window":
        return True
    return tells_of_a_door(ref) and has_any_word(ref.name, ref.entity_id, _WINDOW_WORDS)


def is_window(ref: EntityRef) -> bool:
    return _is_window(ref) and not is_shade(ref)


def may_be_a_window(ref: EntityRef) -> bool:
    """It may tell of an opening, and neither its type nor its name says that it is a door.

    A sensor without a type counts only when its name speaks of a window or an opening. A home has
    many without one ("Dryer running"), one of them is always on or offline, and then nobody could
    ever say that the windows are closed."""
    if is_lock(ref) or is_shade(ref) or ref.domain == "alarm_control_panel":
        return False
    untyped = _untyped_contact(ref.domain, ref.device_class)
    text = f"{ref.name} {ref.entity_id}"
    if _is_shutter(ref):
        return False
    if _WINDOW_IN_NAME.search(text):  # "Garage Fenster", "Dachfenster", "Velux"
        return tells_of_a_door(ref) or untyped
    if ref.device_class in ("garage_door", "garage", "gate"):
        return False
    # Many contacts are of the type door wherever they sit (Zigbee2MQTT makes every one so).
    # A letter box or a fridge with one is neither door nor window.
    if ref.device_class == "door" and (_WAY_IN.search(text) or _MACHINE_IN_NAME.search(text)):
        return False
    if has_any_word(ref.name, ref.entity_id, _DOOR_WORDS | _GARAGE_WORDS):
        return False
    if untyped:
        named = _OPENING_IN_NAME.search(text) or _HANDLE_IN_NAME.search(text)
        return bool(named) and not _MACHINE_IN_NAME.search(text)
    return tells_of_a_door(ref)


def _is_shutter(ref: EntityRef) -> bool:
    return ref.domain == "cover" and (
        ref.device_class == "shutter"
        or (
            ref.device_class not in ("door", "garage", "garage_door", "gate")
            and bool(_SHADE_IN_NAME.search(ref.name))
        )
    )


def is_open_door(ref: EntityRef, state: str) -> bool:
    """A door, garage or gate that is open now. No lock, no blind, and nothing that may be a
    window."""
    if ref.domain in _SWITCHES or _is_shutter(ref):
        return False
    if _MACHINE_IN_NAME.search(f"{ref.name} {ref.entity_id}"):
        return False
    if ref.domain == "cover" and ref.device_class is None and not has_word(ref.name, ref.entity_id):
        return False  # most likely a blind
    return (
        is_open(ref, state)
        and _is_door(ref)
        and not (is_lock(ref) or is_shade(ref) or is_window(ref) or may_be_a_window(ref))
    )


def asks_for_windows(asked: list[str]) -> bool:
    return any(said and said <= _WINDOW_WORDS for said in (set(_said(name)) for name in asked))


def _locks_first(ref: EntityRef) -> tuple[bool, str]:
    return (not (is_lock(ref) or ref.domain == "alarm_control_panel"), ref.entity_id)


def _is_door_switch(ref: EntityRef) -> bool:
    """A garage or gate opener, often all that Home Assistant knows of that door."""
    words = _tokens(ref.name, ref.entity_id)
    return is_opener_switch(ref) and bool(
        "gate" in words or ("garage" in words and words & {"door", "opener"}) or words == {"garage"}
    )


def may_open_a_garage(ref: EntityRef) -> bool:
    """Any switch with garage or gate in its name; most are plugs, one may be the opener."""
    return is_opener_switch(ref) and bool(_tokens(ref.name, ref.entity_id) & {"garage", "gate"})


def tells_of_a_door(ref: EntityRef) -> bool:
    """What an answer never leaves out without a word: it reports a position, or it is the only
    thing Home Assistant has for a door (an opener switch, a contact without a type)."""
    return (
        is_position_entity(ref)
        or _is_door_switch(ref)
        or _named_contact(ref.name, ref.entity_id, ref.domain, ref.device_class)
    )


def security_set(index: dict[str, EntityRef]) -> list[EntityRef]:
    """Locks and alarms, then covers and door-class sensors, then word-matched openers.

    Not capped: a caller that cuts the list has to say so.
    """
    pos: list[EntityRef] = []
    openers: list[EntityRef] = []
    for ref in index.values():
        if is_position_entity(ref):
            pos.append(ref)
        elif ref.domain in _SWITCHES:
            if is_opener_switch(ref):
                openers.append(ref)
        elif _named_contact(ref.name, ref.entity_id, ref.domain, ref.device_class):
            openers.append(ref)
    pos.sort(key=_locks_first)
    openers.sort(key=lambda r: r.entity_id)
    return pos + openers


def resolve(
    names: list[str], index: dict[str, EntityRef], *, limit: int | None = MAX_PER_NAME
) -> dict[str, list[EntityRef]]:
    """Match each name to at most five entities (D2), or ``limit``; ``None`` is all of them.

    A query matches when every token of it is among the entity's tokens (friendly name
    tokens plus object-id tokens), or when it is exactly the entity id. Order: exact name
    or id first, then rank (0 first), then fewer extra tokens, then entity id.
    """
    out: dict[str, list[EntityRef]] = {}
    for name in names:
        q = normalise(name)
        q_id = (name or "").strip().lower()
        hits: list[tuple[tuple, EntityRef]] = []
        if q:
            for ref in index.values():
                toks = _tokens(ref.name, ref.entity_id)
                exact_id = ref.entity_id.lower() == q_id
                if not exact_id and not set(q) <= toks:
                    continue
                exact = exact_id or normalise(ref.name) == q
                hits.append(((0 if exact else 1, ref.rank, len(toks - set(q)), ref.entity_id), ref))
        hits.sort(key=lambda h: h[0])
        out[name] = [h[1] for h in hits[:limit]]
    return out


def _said(name: str) -> list[str]:
    return [w for w in normalise(name) if w not in _QUESTION_FILLER]


def asks_for_all(asked: list[str]) -> bool:
    """A question about the doors, windows or locks of the house, not about one of them: "doors",
    "front doors", or several doors at once, as a model asks to find out if all is locked up."""
    phrases = [set(_said(name)) for name in asked]
    if any(said and (said <= _KIND_WORDS or said & _SINGULAR.keys()) for said in phrases):
        return True
    return sum(bool(said & (_KIND_WORDS | _GARAGE_WORDS)) for said in phrases) > 1


def asks_of_an_opening(name: str) -> bool:
    """Does it name a door, window, lock, garage, gate, the alarm or the whole house?"""
    return bool(set(_said(name)) & (_KIND_WORDS | _GARAGE_WORDS | _HOUSE_WORDS))


def for_question(name: str, index: dict[str, EntityRef]) -> list[EntityRef]:
    """Everything a *question* about *name* may mean, not capped (commands use ``resolve``).

    What reports a position (lock, door, cover, alarm) comes first, locks before the rest: a
    camera called "Front Door" brings a dozen entities of that name, and they must not crowd
    out the lock. "Locks", "doors" and "windows" mean every one of them, whatever it is called.
    """
    hits = resolve([name], index, limit=None)[name]
    said = _said(name)
    kinds = [
        kind
        for words, kind in (
            (_LOCK_WORDS, is_lock),
            (_DOOR_WORDS, _is_door),
            (_WINDOW_WORDS, _is_window),
        )
        if words & set(said)
    ]
    if said and set(said) <= _KIND_WORDS:
        hits += [r for r in index.values() if any(kind(r) for kind in kinds)]
    else:
        # "the front door", "front doors"
        query = " ".join(_SINGULAR.get(w, w) for w in said)
        if query != " ".join(normalise(name)):
            hits += resolve([query], index, limit=None)[query]
        # A lock called "Front door" is the "front door lock" too, and a cover called "Garage"
        # is one of the "garage doors".
        place = " ".join(_SINGULAR.get(w, w) for w in said if w not in _KIND_WORDS)
        if kinds and place:
            of_kind = {k: r for k, r in index.items() if any(kind(r) for kind in kinds)}
            hits += resolve([place], of_kind, limit=None)[place]
    hits = list(dict.fromkeys(hits))
    reporting = sorted((r for r in hits if is_position_entity(r)), key=_locks_first)
    return reporting + [r for r in hits if not is_position_entity(r)]


def kind_of(ref: EntityRef) -> str:
    return (ref.device_class or ref.domain).replace("_", " ")


_ALARM = {
    "disarmed": "disarmed",
    "armed_home": "armed (home)",
    "armed_away": "armed (away)",
    "armed_night": "armed (night)",
    "armed_vacation": "armed (vacation)",
    "armed_custom_bypass": "armed",
    "arming": "arming",
    "pending": "about to sound",
    "triggered": "triggered",
}


def phrase(domain: str, device_class: str | None, state: str, *, change: bool = False) -> str:
    """The words for a state (``change=False``) or a state change (``change=True``), D22."""
    if state == "unavailable":
        return "went offline" if change else "offline"
    if state == "unknown":
        return "came back" if change else "state unknown"
    on = state == "on"
    off = state == "off"
    if domain == "lock":
        if change:
            return {"locked": "locked", "unlocked": "unlocked", "jammed": "jammed"}.get(
                state, state
            )
        return state
    if domain == "cover":
        if change:
            return {"open": "opened", "closed": "closed"}.get(state, state)
        return state
    if domain == "binary_sensor":
        dc = device_class
        if dc in ("door", "window", "garage_door", "opening"):
            if on or off:
                return ("opened" if on else "closed") if change else ("open" if on else "closed")
        elif dc == "lock":
            if on or off:
                return "unlocked" if on else "locked"
        elif dc == "moisture":
            if on or off:
                if change:
                    return "became wet" if on else "dry again"
                return "wet" if on else "dry"
        elif dc in ("smoke", "gas"):
            if on or off:
                return f"{dc} detected" if on else "clear"
        elif dc == "safety":
            if on or off:
                return "unsafe" if on else "safe"
        elif dc in ("motion", "occupancy", "presence"):
            if on or off:
                if change:
                    return "detected something" if on else "clear"
                return "detecting" if on else "clear"
    if domain == "sensor" and device_class in _HANDLE_CLASSES and _word(state) in _TILTED:
        return "tilted" if change else "tilted open"
    if domain == "alarm_control_panel":
        return _ALARM.get(state, state)
    if domain in ("person", "device_tracker"):
        home = state == "home"
        if change:
            return "got home" if home else "left"
        return "home" if home else "away"
    if domain in ("light", "switch", "input_boolean", "fan"):
        if on or off:
            return ("turned on" if on else "turned off") if change else ("on" if on else "off")
    if domain == "automation":
        if on or off:
            return "enabled" if on else "disabled"
    if domain == "script":
        if on or off:
            if change:
                return "started" if on else "finished"
            return "running" if on else "not running"
    return state if not change else f"→ {state}"
