# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What "brighter", "a bit warmer" or "turn it up" comes to for each device (LUM-1214).

Pure: the caller reads the present values fresh. What is sent is always an absolute value, so
sending it twice changes nothing (an approval relies on that). A step never switches a device
off, and switches one on only when "brighter" or "faster" finds all of them off.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from collections.abc import Sequence

from services.house.off_limits import TEMPERATURE_RANGE
from services.house.off_limits import EntityFacts

#: relative action -> (the absolute action it becomes, +1 for more / -1 for less)
RELATIVE: Mapping[str, tuple[str, int]] = {
    "brighter": ("set_brightness", 1),
    "dimmer": ("set_brightness", -1),
    "warmer": ("set_temperature", 1),
    "cooler": ("set_temperature", -1),
    "louder": ("set_volume", 1),
    "quieter": ("set_volume", -1),
    "fan_faster": ("set_fan_speed", 1),
    "fan_slower": ("set_fan_speed", -1),
}

#: One device's part of a command: the action and value to send, or why nothing is sent.
Step = tuple[str, float | None] | str


def probe(action: str, value: float | None, unit: str | None) -> tuple[str, float | None]:
    """What to check a device with before its own value is known: the action's service with
    its smallest allowed value. An absolute action is checked as it is."""
    if action not in RELATIVE:
        return action, value
    absolute = RELATIVE[action][0]
    if absolute == "set_temperature":
        return absolute, TEMPERATURE_RANGE.get(unit or "", (5.0, 30.0))[0]
    return absolute, 1 if absolute == "set_brightness" else 0


def _on(f: EntityFacts) -> bool:
    if f.domain == "media_player":
        return f.state == "playing"
    if f.domain == "climate":
        return "temperature" in f.levels
    return f.state == "on"


def only_one(action: str, ids: Sequence[str], facts: Mapping[str, EntityFacts]) -> str | None:
    """ "The light" among several: the only one the action can be meant for, else ``None``."""
    if action == "turn_off" or action in RELATIVE:
        fits = _on
    elif action == "turn_on":

        def fits(f: EntityFacts) -> bool:
            return f.state == "off"

    elif action == "pause":

        def fits(f: EntityFacts) -> bool:
            return f.state == "playing"

    else:
        return None
    hits = [i for i in ids if i in facts and fits(facts[i])]
    return hits[0] if len(hits) == 1 else None


def _size_ok(value: float, lo: float, hi: float) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and lo <= value <= hi


def _half(value: float) -> float:
    return math.floor(value * 2 + 0.5) / 2


def _one(action: str, value: float | None, f: EntityFacts, unit: str | None) -> Step:
    absolute, sign = RELATIVE[action]
    if absolute in ("set_brightness", "set_fan_speed") and f.state != "on":
        return "is_off"
    key = {
        "set_brightness": "brightness",
        "set_fan_speed": "percentage",
        "set_volume": "volume_level",
        "set_temperature": "temperature",
    }[absolute]
    now = f.levels.get(key)
    if now is None:
        return "no_level"
    if absolute == "set_temperature":
        if unit not in TEMPERATURE_RANGE:
            return "data_not_allowed"
        size = value if value is not None else (2.0 if unit == "°F" else 1.0)
        lo, hi = TEMPERATURE_RANGE[unit]
        lo = math.ceil(max(lo, f.levels.get("min_temp", lo)) * 2) / 2
        hi = math.floor(min(hi, f.levels.get("max_temp", hi)) * 2) / 2
        new = min(hi, max(lo, _half(now + sign * _half(size))))
    else:
        lo, hi = 0, 100
        if absolute == "set_brightness":
            size = max(5, now / 2) if now <= 30 else 25
            lo = 5
        elif absolute == "set_volume":
            size = 10
        else:
            own = f.levels.get("percentage_step", 1)
            size = max(25, own)
            lo = max(1, round(own))
        new = min(hi, max(lo, round(now + sign * (value if value is not None else size))))
    # A limit must never turn "dimmer" into brighter.
    if (new - now) * sign <= 0:
        return "at_limit"
    return absolute, new


def values(
    action: str,
    value: float | None,
    ids: Sequence[str],
    facts: Mapping[str, EntityFacts],
    unit: str | None,
) -> dict[str, Step]:
    """For each of *ids*, what to send. An absolute action is the same for all of them."""
    if action not in RELATIVE:
        return {i: (action, value) for i in ids}
    absolute, sign = RELATIVE[action]
    if value is not None:
        lo, hi = (0.5, 10) if absolute == "set_temperature" else (1, 100)
        if not _size_ok(value, lo, hi):
            return {i: "data_not_allowed" for i in ids}
    if (
        sign > 0
        and absolute in ("set_brightness", "set_fan_speed")
        and all(facts[i].state == "off" for i in ids)
    ):
        return {i: ("turn_on", None) for i in ids}
    return {i: _one(action, value, facts[i], unit) for i in ids}
