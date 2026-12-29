# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The one check that decides whether a Home Assistant service call may be sent (LUM-907).

Pure: no I/O, no clock, no settings. The caller reads the entities' facts fresh from Home
Assistant and the admin's list from ``app_settings``; this module only decides.

``ALLOWED`` is a positive list: a service that is not in it is refused, whatever else is true
(no scripts, scenes, automations, toggles, ``homeassistant.*`` or add-on domains). An entity is
*off limits* when it opens, unlocks or sounds something: every lock and alarm panel, a garage,
gate or door cover, anything whose names or area say so, and the admin's own list. Off-limits
things stay readable; they are never operated.

NOTE: the word rules are English plus a few German words. A switch named in another language
outside a Garage area, or a "Change device type" / template wrapper around an off-limits
switch, cannot be seen from a non-admin token. The admin's list is the remedy for both.

To-do lists (LUM-1198) have a check of their own, :func:`check_list_call`: :func:`check`
refuses the ``todo`` domain, so no device path reaches a list and no list path a device.

Only :func:`check` and :func:`check_list_call` build a :class:`CheckedCall` (:func:`one_of`
narrows one to a single device of it), and the one writer (``services.house.ha_write``) accepts
nothing else.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Mapping
from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from dataclasses import field
from types import MappingProxyType
from typing import Literal

from services.house import names

MAX_TARGETS = 20  # as many as a group may have
MAX_GROUP_MEMBERS = 20
MAX_GROUP_DEPTH = 2

_ENTITY_ID = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")

#: Keys that would widen a call past the entities the check looked at. Never sent, never allowed.
FORBIDDEN_TARGET_KEYS = frozenset(
    ("entity_id", "area_id", "device_id", "floor_id", "label_id", "all")
)

#: domain -> service -> data key -> (lo, hi). A key not listed for its service is refused,
#: so a ``code`` (alarm) or a media URL can never ride along.
ALLOWED: Mapping[str, Mapping[str, Mapping[str, tuple[float, float]]]] = {
    "light": {"turn_on": {"brightness_pct": (1, 100)}, "turn_off": {}},
    "switch": {"turn_on": {}, "turn_off": {}},
    "fan": {"turn_on": {}, "turn_off": {}, "set_percentage": {"percentage": (0, 100)}},
    # The temperature range is the °C one; ``_temperature_range`` swaps it for °F.
    "climate": {"set_temperature": {"temperature": (5, 30)}, "turn_on": {}, "turn_off": {}},
    "cover": {"open_cover": {}, "close_cover": {}, "stop_cover": {}},
    "media_player": {"media_play": {}, "media_pause": {}, "volume_set": {"volume_level": (0, 1)}},
    "vacuum": {"start": {}, "return_to_base": {}},
}

#: The two things a to-do list can be told (LUM-1198), with exactly the data each one carries.
LIST_SERVICES: Mapping[str, frozenset[str]] = {
    "add_item": frozenset({"item"}),
    "update_item": frozenset({"item", "status"}),
}
_ITEM_STATUSES = ("needs_action", "completed")
MAX_LIST_ITEM_CHARS = 255

TEMPERATURE_RANGE = {"°C": (5.0, 30.0), "°F": (41.0, 86.0)}

#: ``house_act`` actions → the domains a name may resolve to (D-E7).
ACTION_DOMAINS: Mapping[str, tuple[str, ...]] = {
    "turn_on": ("light", "switch", "fan", "climate", "media_player"),
    "turn_off": ("light", "switch", "fan", "climate", "media_player"),
    "set_brightness": ("light",),
    "set_fan_speed": ("fan",),
    "set_temperature": ("climate",),
    "open": ("cover",),
    "close": ("cover",),
    "stop": ("cover",),
    "play": ("media_player",),
    "pause": ("media_player",),
    "set_volume": ("media_player",),
    "start_cleaning": ("vacuum",),
    "return_to_base": ("vacuum",),
    # Relative (LUM-1214): ``steps`` turns them into an absolute action; ``call_for`` refuses them.
    "brighter": ("light",),
    "dimmer": ("light",),
    "warmer": ("climate",),
    "cooler": ("climate",),
    "louder": ("media_player",),
    "quieter": ("media_player",),
    "fan_faster": ("fan",),
    "fan_slower": ("fan",),
}

_ALWAYS_OFF_LIMITS_DOMAINS = frozenset(("lock", "alarm_control_panel"))
_OFF_LIMITS_COVER_CLASSES = frozenset(("garage", "gate", "door"))
_ACTUATOR_DOMAINS = frozenset(("switch", "cover"))

#: Whole-token words (after folding). ``outdoor``, ``doorbell`` and ``clock`` are single
#: tokens, so they stay allowed.
OFF_LIMITS_WORDS_ANY = frozenset(("garage", "gate"))
OFF_LIMITS_WORDS_ACTUATOR = frozenset(("door", "lock", "unlock", "alarm"))
_WORDS_ACTUATOR_EXTRA = frozenset(("gdo", "tor"))
#: Run-together text (separators removed, then ``in``): ``GarageDoor``, ``switch.garagedoor``.
_RUN_TOGETHER_ANY = ("garage", "gate")
_RUN_TOGETHER_ACTUATOR = (
    "alarm",
    "siren",
    "opener",
    "strike",
    "deadbolt",
    "latch",
    "doorlock",
    "frontdoor",
    "backdoor",
    "garagentor",
    "offner",
)
_AREA_WORDS = ("garage", "gate")

Reason = Literal[
    "off_limits",
    "service_not_allowed",
    "target_not_allowed",
    "data_not_allowed",
    "too_many",
    "unknown_entity",
    "group_unreadable",
    "say_which",
    "offline",
    "is_off",
    "at_limit",
    "no_level",
]


@dataclass(frozen=True)
class EntityFacts:
    """What the check needs to know about one entity, read fresh from Home Assistant.

    ``members`` is the ``entity_id`` list attribute of a group (``None`` for a plain entity).
    ``device_name`` and ``area_name`` come from the registries when they were readable.
    """

    entity_id: str
    domain: str
    name: str
    device_class: str | None = None
    members: tuple[str, ...] | None = None
    device_name: str | None = None
    area_name: str | None = None
    platform: str | None = None  # the integration that made it, when the registry was readable
    state: str = ""
    levels: Mapping[str, float] = field(default_factory=dict)  # see ``EntityDetail.levels``


@dataclass(frozen=True)
class CallSpec:
    """One service call as plain data: what ``speaker_requests.action`` stores."""

    domain: str
    service: str
    entity_ids: tuple[str, ...]
    data: Mapping[str, float | int | str] = field(default_factory=dict)

    @property
    def args_hash(self) -> str:
        blob = json.dumps(
            {
                "domain": self.domain,
                "service": self.service,
                "entity_ids": list(self.entity_ids),
                "data": dict(self.data),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(blob.encode()).hexdigest()


#: What a caller hands :func:`check`; the same shape as what is stored.
Call = CallSpec

_building: ContextVar[bool] = ContextVar("off_limits_building", default=False)


@dataclass(frozen=True)
class CheckedCall:
    """A call :func:`check` or :func:`check_list_call` accepted, or one device of it
    (:func:`one_of`). Building one anywhere else raises ``TypeError``."""

    domain: str
    service: str
    entity_ids: tuple[str, ...]
    data: Mapping[str, float | int | str]

    def __post_init__(self) -> None:
        # Only this module sets the flag, so ``CheckedCall(...)`` and ``dataclasses.replace``
        # on one both raise anywhere else.
        if not _building.get():
            raise TypeError("CheckedCall is built only by off_limits")

    @property
    def spec(self) -> CallSpec:
        return CallSpec(self.domain, self.service, self.entity_ids, dict(self.data))

    @property
    def args_hash(self) -> str:
        return self.spec.args_hash


@dataclass(frozen=True)
class Refusal:
    reason: Reason
    entity_id: str | None = None


# -- off-limits entities --------------------------------------------------------------------


def _run_together(text: str | None) -> str:
    return "".join(names.normalise(names.fold(text or "")))


def is_voice_identity(entity_id: str, platform: str | None) -> bool:
    """A voice-ID or phone-tracking entity (LUM-1111): switching voice enrolment on would add
    whoever is talking to a member's voiceprint. The name rule covers an unreadable registry."""
    return platform in ("voxprint", "bermuda") or (
        entity_id.startswith("switch.") and entity_id.endswith("_enrollment")
    )


def is_off_limits(f: EntityFacts, admin_ids: frozenset[str]) -> bool:
    """True when this entity may be read but never operated."""
    if f.entity_id in admin_ids or f.domain in _ALWAYS_OFF_LIMITS_DOMAINS:
        return True
    if is_voice_identity(f.entity_id, f.platform):
        return True
    if f.domain == "cover" and (f.device_class or "") in _OFF_LIMITS_COVER_CLASSES:
        return True
    obj = f.entity_id.split(".", 1)[1] if "." in f.entity_id else f.entity_id
    texts = [t for t in (f.name, obj, f.device_name) if t]
    runs = [_run_together(t) for t in texts]
    if any(w in r for r in runs for w in _RUN_TOGETHER_ANY):
        return True
    if f.domain not in _ACTUATOR_DOMAINS:
        return False
    if any(w in r for r in runs for w in _RUN_TOGETHER_ACTUATOR):
        return True
    words = OFF_LIMITS_WORDS_ACTUATOR | _WORDS_ACTUATOR_EXTRA
    if names.has_any_word(f.name, f.entity_id, words, fold_text=True):
        return True
    if f.device_name and names.has_any_word(f.device_name, "", words, fold_text=True):
        return True
    if f.area_name:
        area = _run_together(f.area_name)
        if any(w in area for w in _AREA_WORDS):
            return True
    return False


# -- the check ------------------------------------------------------------------------------


def _number_ok(value: object, lo: float, hi: float) -> bool:
    if type(value) not in (int, float):  # a bool, a string and a Decimal are all refused
        return False
    try:
        return math.isfinite(value) and lo <= value <= hi  # type: ignore[operator]
    except OverflowError:  # an int too large for a float is out of range, not a crash
        return False


def _temperature_range(unit: str | None) -> tuple[float, float] | None:
    return TEMPERATURE_RANGE.get(unit or "")


def _data_ok(
    domain: str, service: str, data: Mapping[str, object], temperature_unit: str | None
) -> bool:
    allowed = ALLOWED[domain][service]
    for key, value in data.items():
        if key not in allowed:
            return False
        bounds: tuple[float, float] | None = allowed[key]
        if domain == "climate" and key == "temperature":
            bounds = _temperature_range(temperature_unit)  # unknown unit: refuse
        if bounds is None or not _number_ok(value, *bounds):
            return False
    return True


def _expand(
    entity_id: str,
    facts: Mapping[str, EntityFacts],
    depth: int,
    seen: set[str],
) -> tuple[list[EntityFacts], Refusal | None]:
    """The entity and (for a group) every member, depth ≤ 2 and ≤ 20 members in all."""
    f = facts.get(entity_id)
    if f is None:
        return [], Refusal("unknown_entity" if depth == 0 else "group_unreadable", entity_id)
    out = [f]
    if f.members is None:
        return out, None
    if depth >= MAX_GROUP_DEPTH:
        return [], Refusal("group_unreadable", entity_id)
    for member in f.members:
        if member in seen:
            continue
        seen.add(member)
        if len(seen) > MAX_GROUP_MEMBERS + 1:  # ``seen`` holds the group itself too
            return [], Refusal("group_unreadable", entity_id)
        sub, refusal = _expand(member, facts, depth + 1, seen)
        if refusal is not None:
            return [], refusal
        out.extend(sub)
    return out, None


def check(
    call: CallSpec,
    facts: Mapping[str, EntityFacts],
    admin_ids: frozenset[str] = frozenset(),
    *,
    temperature_unit: str | None = None,
) -> CheckedCall | Refusal:
    """Accept the call as a :class:`CheckedCall`, or say why not. Never raises on bad input."""
    data = dict(call.data or {})
    # 1. nothing may widen the target past the ids we look at
    for key in data:
        if key in FORBIDDEN_TARGET_KEYS:
            return Refusal("target_not_allowed")
    # 2. explicit, well-formed, de-duplicated ids
    ids: list[str] = []
    for eid in call.entity_ids:
        if not isinstance(eid, str) or _ENTITY_ID.fullmatch(eid) is None:
            return Refusal("target_not_allowed", eid if isinstance(eid, str) else None)
        if eid not in ids:
            ids.append(eid)
    if not ids:
        return Refusal("target_not_allowed")
    if len(ids) > MAX_TARGETS:
        return Refusal("too_many")
    # 3. a lock or alarm is off limits whatever service names it, with no lookup needed
    for eid in ids:
        if eid.split(".", 1)[0] in _ALWAYS_OFF_LIMITS_DOMAINS:
            return Refusal("off_limits", eid)
    # 4. the positive service list, and the entities must be of the service's domain
    if call.service not in ALLOWED.get(call.domain, {}):
        return Refusal("service_not_allowed")
    for eid in ids:
        if eid.split(".", 1)[0] != call.domain:
            return Refusal("service_not_allowed", eid)
    # 5. data keys and ranges
    if not _data_ok(call.domain, call.service, data, temperature_unit):
        return Refusal("data_not_allowed")
    # 6. fresh facts for every entity and every group member
    for eid in ids:
        expanded, refusal = _expand(eid, facts, 0, {eid})
        if refusal is not None:
            return refusal
        for f in expanded:
            if is_off_limits(f, admin_ids):
                return Refusal("off_limits", f.entity_id)
            if f.domain != call.domain:
                return Refusal("service_not_allowed", f.entity_id)
    return _checked(call.domain, call.service, tuple(ids), data)


def _checked(
    domain: str, service: str, entity_ids: tuple[str, ...], data: Mapping[str, object]
) -> CheckedCall:
    flag = _building.set(True)
    try:
        return CheckedCall(domain, service, entity_ids, MappingProxyType(dict(data)))  # type: ignore[arg-type]
    finally:
        _building.reset(flag)


def one_of(checked: CheckedCall, entity_id: str) -> CheckedCall:
    """The checked call for only one of its devices, to find which one a failed call was about."""
    if entity_id not in checked.entity_ids:
        raise ValueError("not a device of this call")
    return _checked(checked.domain, checked.service, (entity_id,), checked.data)


# -- to-do lists (LUM-1198) -----------------------------------------------------------------


def _item_ok(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= MAX_LIST_ITEM_CHARS
        and not any(unicodedata.category(c) in ("Cc", "Cs") for c in value)
    )


def check_list_call(
    call: CallSpec, known_ids: frozenset[str], admin_ids: frozenset[str]
) -> CheckedCall | Refusal:
    """Accept a write to one to-do list, or say why not. Never raises on bad input.

    ``known_ids`` are the lists just read from Home Assistant. The device word rules are not
    applied (a list called "Garage" is only a list); the admin's own list is.
    """
    if call.domain != "todo" or call.service not in LIST_SERVICES:
        return Refusal("service_not_allowed")
    ids = tuple(call.entity_ids)
    if len(ids) != 1 or not isinstance(ids[0], str) or _ENTITY_ID.fullmatch(ids[0]) is None:
        return Refusal("target_not_allowed")
    (eid,) = ids
    if eid.split(".", 1)[0] != "todo":
        return Refusal("service_not_allowed", eid)
    if eid not in known_ids:
        return Refusal("unknown_entity", eid)
    if eid in admin_ids:
        return Refusal("off_limits", eid)
    data = dict(call.data or {})
    if set(data) != LIST_SERVICES[call.service]:
        return Refusal("data_not_allowed")
    if not _item_ok(data["item"]) or ("status" in data and data["status"] not in _ITEM_STATUSES):
        return Refusal("data_not_allowed")
    return _checked(call.domain, call.service, ids, data)


# -- the ``house_act`` action map (D-E7) ----------------------------------------------------

_FIXED = {
    "open": ("cover", "open_cover"),
    "close": ("cover", "close_cover"),
    "stop": ("cover", "stop_cover"),
    "play": ("media_player", "media_play"),
    "pause": ("media_player", "media_pause"),
    "start_cleaning": ("vacuum", "start"),
    "return_to_base": ("vacuum", "return_to_base"),
}
_WITH_VALUE = {
    "set_brightness": ("light", "turn_on", "brightness_pct"),
    "set_fan_speed": ("fan", "set_percentage", "percentage"),
    "set_temperature": ("climate", "set_temperature", "temperature"),
    "set_volume": ("media_player", "volume_set", "volume_level"),
}


def call_for(
    action: str, entity_ids: Sequence[str], value: float | int | None = None
) -> CallSpec | Refusal:
    """The service call a ``house_act`` action means for these entities, or why there is none."""
    ids = tuple(entity_ids)
    if not ids:
        return Refusal("target_not_allowed")
    domains = {e.split(".", 1)[0] for e in ids}
    if len(domains) != 1:
        return Refusal("service_not_allowed")
    (domain,) = domains
    if action in ("turn_on", "turn_off"):
        if action not in ALLOWED.get(domain, {}):
            return Refusal("service_not_allowed")
        return CallSpec(domain, action, ids, {})
    if action in _FIXED:
        want, service = _FIXED[action]
        if domain != want:
            return Refusal("service_not_allowed")
        return CallSpec(domain, service, ids, {})
    if action in _WITH_VALUE:
        want, service, key = _WITH_VALUE[action]
        if domain != want:
            return Refusal("service_not_allowed")
        if value is None:
            return Refusal("data_not_allowed")
        if action == "set_volume":
            if type(value) not in (int, float) or not math.isfinite(value):
                return Refusal("data_not_allowed")
            value = value / 100
        return CallSpec(domain, service, ids, {key: value})
    return Refusal("service_not_allowed")  # includes ``toggle`` and anything not in the enum
