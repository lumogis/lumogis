# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What an automation from Lumogis may be, and how it is added to ``automations.yaml`` (ADR 454).

Pure: it imports nothing from Home Assistant, so Lumogis's own tests load it by path. The
component trusts Core in nothing here: the payload is checked again by these rules and the
Home Assistant configuration is built from its fields, never taken from it.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

#: domain -> service -> data key -> (lo, hi). The same table as Core's ``off_limits.ALLOWED``
#: (a test compares them). No lock, alarm panel, script, scene or automation is in it.
ALLOWED = {
    "light": {"turn_on": {"brightness_pct": (1, 100)}, "turn_off": {}},
    "switch": {"turn_on": {}, "turn_off": {}},
    "fan": {"turn_on": {}, "turn_off": {}, "set_percentage": {"percentage": (0, 100)}},
    "climate": {"set_temperature": {"temperature": (5, 30)}, "turn_on": {}, "turn_off": {}},
    "cover": {"open_cover": {}, "close_cover": {}, "stop_cover": {}},
    "media_player": {"media_play": {}, "media_pause": {}, "volume_set": {"volume_level": (0, 1)}},
    "vacuum": {"start": {}, "return_to_base": {}},
}
FAHRENHEIT_RANGE = (41, 86)
#: A device of one of these classes is never switched.
OFF_LIMITS_CLASSES = frozenset(("garage", "gate", "door"))

# The word rules of Core's ``off_limits.is_off_limits``, copied (a test compares them), so that
# the component refuses such a device on its own. The admin's own list ("Also off limits") is in
# Lumogis and can't be known here.
OFF_LIMITS_WORDS_ACTUATOR = frozenset(("door", "lock", "unlock", "alarm", "gdo", "tor"))
RUN_TOGETHER_ANY = ("garage", "gate")
RUN_TOGETHER_ACTUATOR = (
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
AREA_WORDS = ("garage", "gate")
_ACTUATORS = ("switch", "cover")

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MAX_ACTIONS = 10
MAX_DEVICES = 20

_ID = re.compile(r"lumogis_[0-9a-f]{32}")
_ENTITY_ID = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
_AT = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
#: A start that reads a device: the states it may wait for, and the domains that have them.
_STARTS = {
    "on": ("binary_sensor", "light", "switch", "fan"),
    "off": ("binary_sensor", "light", "switch", "fan"),
    "open": ("cover",),
    "closed": ("cover",),
    "locked": ("lock",),
    "unlocked": ("lock",),
}


class Refused(Exception):
    """This payload is not saved."""


class NotEditable(Exception):
    """Text that nothing can be added to without rewriting what is there."""


@dataclass(frozen=True)
class Device:
    """What the house says of one entity now."""

    device_class: str | None = None
    group: bool = False  # it has members: what it switches can change later
    name: str = ""  # its friendly name
    device_name: str = ""  # of its device, and of its room, from Home Assistant's registries
    area_name: str = ""
    offline: bool = False  # unavailable: an offline group says nothing of its members


def _words(text: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", text or "")
    folded = "".join(c for c in decomposed if not unicodedata.combining(c)).lower()
    return [w for w in re.split(r"[^a-z0-9]+", folded) if w]


def off_limits(entity_id: str, device: Device) -> bool:
    """Does it open, unlock or sound something, by its class or its names?"""
    domain, obj = entity_id.split(".", 1)
    if device.device_class in OFF_LIMITS_CLASSES:
        return True
    if domain == "switch" and obj.endswith("_enrollment"):  # voice enrolment
        return True
    texts = [t for t in (device.name, obj, device.device_name) if t]
    runs = ["".join(_words(t)) for t in texts]
    if any(w in r for r in runs for w in RUN_TOGETHER_ANY):
        return True
    if domain not in _ACTUATORS:
        return False
    if any(w in r for r in runs for w in RUN_TOGETHER_ACTUATOR):
        return True
    if any(OFF_LIMITS_WORDS_ACTUATOR & set(_words(t)) for t in texts):
        return True
    return any(w in "".join(_words(device.area_name)) for w in AREA_WORDS)


def _need(ok: bool) -> None:
    if not ok:
        raise Refused


def _keys(value: object, *names: str) -> dict:
    _need(isinstance(value, dict) and set(value) == set(names))
    return value  # type: ignore[return-value]


def _text(value: object, limit: int) -> str:
    """One plain line that Home Assistant can never read as a template."""
    _need(isinstance(value, str) and 0 < len(value) <= limit and value.isprintable())
    _need(not any(mark in value for mark in ("{{", "{%", "{#")))  # type: ignore[operator]
    return value  # type: ignore[return-value]


def _number(value: object, lo: float, hi: float) -> float:
    _need(type(value) in (int, float))
    # No NaN or infinity passes a range, and a huge integer is only out of it.
    _need(lo <= value <= hi)  # type: ignore[operator]
    return value  # type: ignore[return-value]


def _whole(value: object, lo: int, hi: int) -> int:
    _need(type(value) is int and lo <= value <= hi)
    return value  # type: ignore[return-value]


def _entity(value: object) -> str:
    _need(isinstance(value, str) and _ENTITY_ID.fullmatch(value) is not None)
    return value  # type: ignore[return-value]


def _trigger(start: object, device: Callable[[str], Device | None]) -> dict:
    _need(isinstance(start, dict))
    kind = start.get("kind")  # type: ignore[union-attr]
    if kind == "time":
        at = _keys(start, "kind", "at")["at"]
        _need(isinstance(at, str) and _AT.fullmatch(at) is not None)
        return {"trigger": "time", "at": f"{at}:00"}
    if kind in ("sunset", "sunrise"):
        offset = _whole(_keys(start, "kind", "offset_minutes")["offset_minutes"], -180, 180)
        trigger: dict = {"trigger": "sun", "event": kind}
        if offset:
            sign = "-" if offset < 0 else ""
            trigger["offset"] = f"{sign}{abs(offset) // 60:02d}:{abs(offset) % 60:02d}:00"
        return trigger
    _need(kind == "device")
    got = _keys(start, "kind", "entity_id", "to", "for_minutes")
    entity_id, to = _entity(got["entity_id"]), got["to"]
    _need(isinstance(to, str) and to in _STARTS)
    _need(entity_id.split(".", 1)[0] in _STARTS[to] and device(entity_id) is not None)
    minutes = _whole(got["for_minutes"], 0, 1440)
    trigger = {
        "trigger": "state",
        "entity_id": [entity_id],
        "to": to,
        # Coming back after a restart or a lost connection is not the change waited for.
        "not_from": ["unavailable", "unknown"],
    }
    if minutes:
        trigger["for"] = {"minutes": minutes}
    return trigger


def _action(raw: object, device: Callable[[str], Device | None], fahrenheit: bool) -> dict:
    got = _keys(raw, "domain", "service", "entity_ids", "data")
    domain, service = got["domain"], got["service"]
    _need(isinstance(domain, str) and isinstance(service, str))
    _need(service in ALLOWED.get(domain, {}))
    ids = got["entity_ids"]
    _need(isinstance(ids, list) and 0 < len(ids) <= MAX_DEVICES)
    for value in ids:
        entity_id = _entity(value)
        _need(entity_id.split(".", 1)[0] == domain)
        facts = device(entity_id)
        _need(facts is not None and not facts.group and not facts.offline)
        _need(not off_limits(entity_id, facts))  # type: ignore[arg-type]
    data = got["data"]
    _need(isinstance(data, dict))
    allowed = ALLOWED[domain][service]
    for key, value in data.items():
        _need(key in allowed)
        lo, hi = allowed[key]
        if key == "temperature" and fahrenheit:
            lo, hi = FAHRENHEIT_RANGE
        _number(value, lo, hi)
    out: dict = {"action": f"{domain}.{service}", "target": {"entity_id": list(ids)}}
    if data:
        out["data"] = dict(data)
    return out


def build(
    payload: object, device: Callable[[str], Device | None], *, fahrenheit: bool = False
) -> dict:
    """The Home Assistant configuration for *payload*, or :class:`Refused`.

    ``device`` answers what the house says of an entity now, ``None`` when there is none.
    """
    got = _keys(payload, "v", "id", "alias", "description", "start", "weekdays", "actions")
    _need(got["v"] == 1 and type(got["v"]) is int)
    _need(isinstance(got["id"], str) and _ID.fullmatch(got["id"]) is not None)
    alias = _text(got["alias"], 120)
    description = _text(got["description"], 200)
    days = got["weekdays"]
    _need(isinstance(days, list) and all(d in DAYS for d in days))
    _need(len(set(days)) == len(days))
    actions = got["actions"]
    _need(isinstance(actions, list) and 0 < len(actions) <= MAX_ACTIONS)
    built = [_action(a, device, fahrenheit) for a in actions]
    named = [i for a in built for i in set(a["target"]["entity_id"])]
    _need(len(named) == len(set(named)))  # one device in two actions
    trigger = _trigger(got["start"], device)
    if trigger["trigger"] == "state":
        # The device that starts it may only be switched back ("on for 30 minutes, then off"):
        # that ends what was waited for, so the automation can't start itself again.
        ends = {"on": "turn_off", "open": "close_cover"}.get(trigger["to"])
        for a in built:
            if set(a["target"]["entity_id"]) & set(trigger["entity_id"]):
                _need(a["action"].split(".", 1)[1] == ends)
    conditions = [{"condition": "time", "weekday": list(days)}] if days else []
    return {
        "id": got["id"],
        "alias": alias,
        "description": description,
        "triggers": [trigger],
        "conditions": conditions,
        "actions": built,
        "mode": "single",
    }


def append(old: bytes, block: bytes, *, empty: bool) -> bytes:
    """*old* with *block* (one automation as a list item) after it. Every byte of *old* stays.

    ``empty``: Home Assistant reads no automation from *old*. Then the one line ``[]``, which
    nothing can follow, is taken out; comments stay.
    """
    if empty:
        lines = old.splitlines(keepends=True)
        brackets = []
        for at, line in enumerate(lines):
            said = line.strip().removeprefix(b"\xef\xbb\xbf")
            if said == b"[]":
                brackets.append(at)
            elif said and said != b"---" and not said.startswith(b"#"):
                raise NotEditable  # "[] # note", "[ ]" over two lines and the like
        if len(brackets) > 1:
            raise NotEditable
        if brackets:
            old = b"".join(lines[: brackets[0]] + lines[brackets[0] + 1 :])
    if old and not old.endswith(b"\n"):
        old += b"\n"
    return old + block


def take_back(current: bytes, before: bytes, after: bytes) -> bytes | None:
    """The file without what was added, or ``None`` when it can't be taken out safely.

    ``before`` and ``after`` are the file as it was and as it was written.
    """
    if current == after:
        return before
    kept = before if not before or before.endswith(b"\n") else before + b"\n"
    block = after[len(kept) :] if after.startswith(kept) else None
    if block and current.endswith(block):
        return current[: -len(block)]
    return None
