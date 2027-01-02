# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What the house needs this morning: leaks, open windows, bins, batteries, silent sensors.

One snapshot of Home Assistant, read only. :func:`choose` is pure; :func:`read` does the reads.
``new`` (began in the last 24 hours) is what makes a fact a reason to send a message by
itself, so that a window open for a week does not ring every morning. It comes from Home
Assistant's ``last_changed``; nothing is stored.
"""

from __future__ import annotations

import math
import time as clock
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import replace
from datetime import date
from datetime import datetime
from datetime import time
from datetime import timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from services.house import connection
from services.house import names
from services.house import registry
from services.house import rooms
from services.house import state as state_mod
from services.house.errors import HouseReadError
from services.house.ha_client import HAClient
from services.house.ha_client import StateRead

NeedKind = Literal["alert", "open", "bins", "battery", "offline"]

READ_DEADLINE_SEC = 15.0
#: Someone leaving at 7:05, or a sensor that drops out for a moment, is no news.
SETTLED_AFTER = timedelta(minutes=10)
#: A day, and the wait: what was too fresh yesterday morning is still new today.
NEW_FOR = timedelta(hours=24) + SETTLED_AFTER
LOW_BATTERY_PERCENT = 10.0
#: Integrations whose calendars list waste collections by type.
BIN_PLATFORMS = frozenset(("waste_collection_schedule", "twentemilieu"))
MAX_BIN_CALENDARS = 10

_KINDS = {k.key: k for k in rooms.KINDS}
_OPENING_KINDS = ("window", "door", "lock")
# By class only, never by name: "Gas boiler active" is no smoke alarm.
_ALARM_CLASSES = frozenset(("moisture", "smoke", "gas", "carbon_monoxide"))
_RAIN_STARTS = ("rain", "regen")
# A cover without a class may be a blind, open every morning: only these say it is a way in.
_GATE_WORDS = frozenset(("garage", "gate", "tor"))
_GATE_ENDINGS = ("garagentor", "hoftor")
# Offline: these beside the openings and alarms. TVs, bulbs behind a wall switch and phones are
# "unavailable" every night in every house.
_WATCHED_DOMAINS = ("alarm_control_panel", "camera")


@dataclass(frozen=True)
class Need:
    kind: NeedKind
    name: str  # "Kitchen window"; for bins the waste type
    words: str
    room: str | None
    since: str | None  # None for bins
    new: bool


@dataclass(frozen=True)
class HouseNeeds:
    needs: tuple[Need, ...]  # alert, bins today, open, bins tomorrow, battery, offline; by name
    incomplete: bool  # a bin calendar or the room list could not be read


def _changed(read: StateRead) -> datetime | None:
    try:
        at = datetime.fromisoformat(read.last_changed or "")
    except (ValueError, OverflowError):
        return None
    return at if at.tzinfo is not None else None


def _is_new(at: datetime | None, now: datetime) -> bool:
    return at is not None and now - at < NEW_FOR


def _settled(at: datetime | None, now: datetime) -> bool:
    return at is None or now - at >= SETTLED_AFTER


def _percent(ref: names.EntityRef, read: StateRead) -> float | None:
    if ref.domain != "sensor" or read.unit != "%":
        return None
    try:
        value = float(read.state)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _said(ref: names.EntityRef) -> list[str]:
    object_id = ref.entity_id.split(".", 1)[-1]
    return names.normalise(names.fold(ref.name)) + names.normalise(names.fold(object_id))


def _is_alarm_sensor(ref: names.EntityRef) -> bool:
    if ref.domain != "binary_sensor" or ref.device_class not in _ALARM_CLASSES:
        return False
    rain = ref.device_class == "moisture" and any(w.startswith(_RAIN_STARTS) for w in _said(ref))
    return not rain


def _bare_cover(ref: names.EntityRef) -> bool:
    return ref.domain == "cover" and ref.device_class is None


def _is_gate(ref: names.EntityRef) -> bool:
    return any(w in _GATE_WORDS or w.endswith(_GATE_ENDINGS) for w in _said(ref))


def _order(need: Need) -> tuple:
    bins = 1 if need.words == "today" else 3
    rank = {"alert": 0, "bins": bins, "open": 2, "battery": 4, "offline": 5}[need.kind]
    return rank, need.name.casefold()


def _merged(needs: list[Need]) -> tuple[Need, ...]:
    """One line for a thing that is there twice (a sensor and its cover)."""
    seen: dict[tuple, Need] = {}
    for need in needs:
        # Bins differ by their day; a sensor and a cover may use two words for "open".
        key = (need.kind, need.name.casefold(), need.room)
        if need.kind == "bins":
            key += (need.words,)
        if key not in seen:
            seen[key] = need
        elif need.new:
            seen[key] = replace(seen[key], new=True)
    return tuple(sorted(seen.values(), key=_order))


def choose(
    index: dict[str, names.EntityRef],
    states: dict[str, StateRead],
    reg: registry.Registry | None,
    *,
    now: datetime,
    zone: ZoneInfo,
    bins: list[tuple[str, date]],
    incomplete: bool = False,
    excluded: Sequence[str] = (),
) -> HouseNeeds:
    """The facts of one snapshot. ``index`` is already without hidden entities."""

    def members(key: str) -> list[names.EntityRef]:
        return [r for r in rooms.members(_KINDS[key], index, reg) if r.entity_id in states]

    def need(kind: NeedKind, ref: names.EntityRef, words: str, new: bool, name="") -> Need:
        read = states[ref.entity_id]
        return Need(
            kind=kind,
            name=name or ref.name,
            words=words,
            room=reg.area_name_of(ref.entity_id) if reg is not None else None,
            since=state_mod.since_local(read.last_changed, zone, now),
            new=new,
        )

    def device_of(ref: names.EntityRef) -> str:
        return (reg.entity_device.get(ref.entity_id) if reg else None) or ref.entity_id

    def device_name(ref: names.EntityRef) -> str:
        device = reg.device_name_of(ref.entity_id) if reg else None
        # A device may still carry the name of a camera Lumogis may not read.
        if not device or names._starts_with_camera(device, excluded):
            return ref.name
        return device

    def shown(ref: names.EntityRef) -> bool:
        return ref.entity_id in states and (reg is None or ref.entity_id not in reg.diagnostic)

    out: list[Need] = []

    alarms = [r for r in index.values() if shown(r) and _is_alarm_sensor(r)]
    for ref in alarms:
        read = states[ref.entity_id]
        if read.state == "on":
            words = names.phrase(ref.domain, ref.device_class, read.state)
            out.append(need("alert", ref, words, _is_new(_changed(read), now)))

    openings = dict.fromkeys(r for k in _OPENING_KINDS for r in members(k) if not _bare_cover(r))
    openings.update(
        dict.fromkeys(r for r in index.values() if shown(r) and _bare_cover(r) and _is_gate(r))
    )
    opened: list[tuple[bool, Need]] = []  # (is a group, the line)
    for ref in openings:
        read = states[ref.entity_id]
        if not names.is_open(ref, read.state) or names.is_opener_switch(ref):
            continue
        at = _changed(read)
        if not _settled(at, now):
            continue
        words = names.phrase(ref.domain, ref.device_class, read.state)
        group = reg is not None and reg.entity_platform.get(ref.entity_id) == "group"
        line = need("open", ref, "open" if words == "on" else words, _is_new(at, now))
        opened.append((group, line))
    # A group of windows beside one of them would count it twice.
    single = [line for group, line in opened if not group]
    out += single or [line for _, line in opened]

    # Without the room list the phones can't be told apart, so no batteries at all.
    if reg is not None:
        low: dict[str, list[names.EntityRef]] = {}
        for ref in members("battery"):
            if reg.entity_platform.get(ref.entity_id) == "mobile_app":
                continue
            read = states[ref.entity_id]
            value = _percent(ref, read)
            flat = ref.domain == "binary_sensor" and read.state == "on"
            if flat or (value is not None and value <= LOW_BATTERY_PERCENT):
                low.setdefault(device_of(ref), []).append(ref)
        for refs in low.values():
            numbers = [v for r in refs if (v := _percent(r, states[r.entity_id])) is not None]
            flags = [r for r in refs if r.domain == "binary_sensor"]
            ref = (flags or refs)[0]
            # A percentage moves up and down by a point all the time: never "new" by itself.
            new = any(_is_new(_changed(states[r.entity_id]), now) for r in flags)
            words = f"{min(numbers):g}%" if numbers else "low"
            out.append(need("battery", ref, words, new, device_name(ref)))

    watched = dict.fromkeys([*openings, *alarms])
    watched.update(
        dict.fromkeys(r for r in index.values() if shown(r) and r.domain in _WATCHED_DOMAINS)
    )
    silent: dict[str, names.EntityRef] = {}
    for ref in watched:
        read = states[ref.entity_id]
        if (
            read.state == "unavailable"
            and not read.restored
            and not names.is_opener_switch(ref)
            and _settled(_changed(read), now)
        ):
            silent.setdefault(device_of(ref), ref)
    for ref in silent.values():
        new = _is_new(_changed(states[ref.entity_id]), now)
        out.append(need("offline", ref, "offline", new, device_name(ref)))

    today = now.astimezone(zone).date()
    for summary, day in bins:
        words = "today" if day == today else "tomorrow"
        out.append(Need("bins", summary.strip() or "Collection", words, None, None, True))

    return HouseNeeds(_merged(out), incomplete or reg is None)


def read(*, now: datetime, zone: ZoneInfo) -> HouseNeeds:
    """Read the house and choose. Raises ``HouseNotConnected`` or ``HouseReadError``."""
    conn = connection.load_home_assistant()
    excluded = connection.load_excluded_cameras()
    deadline = clock.monotonic() + READ_DEADLINE_SEC
    reg = registry.load(conn, deadline=deadline)
    client = HAClient(conn)
    index, states = client.states_snapshot(excluded, deadline=deadline)

    bins: list[tuple[str, date]] = []
    incomplete = False
    if reg is not None:
        index = {k: r for k, r in index.items() if k not in reg.skip}
        calendars = sorted(
            k
            for k, r in index.items()
            if r.domain == "calendar" and reg.entity_platform.get(k) in BIN_PLATFORMS
        )
        incomplete = len(calendars) > MAX_BIN_CALENDARS
        start = datetime.combine(now.astimezone(zone).date(), time(0), tzinfo=zone)
        for entity_id in calendars[:MAX_BIN_CALENDARS]:
            try:
                bins += client.calendar_events(
                    entity_id, start, start + timedelta(days=2), deadline=deadline
                )
            except HouseReadError:
                incomplete = True
    return choose(
        index,
        states,
        reg,
        now=now,
        zone=zone,
        bins=bins,
        incomplete=incomplete,
        excluded=excluded,
    )
