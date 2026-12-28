# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Last night of the test house, resolved against the run's clock (LUM-1100).

One source for both halves of the fixture: the Home Assistant seed component
and the Frigate stub import this file, and the unit tests import it too, so the
two halves cannot drift. Standard library only (it runs inside Home Assistant's
Python as well as the test-runner's).

Times in ``house-night.json`` are ``"<day offset> HH:MM:SS"``: 0 is the night
date (the morning side), -1 the evening before. The night date is the local
date once the local hour reaches ``night_switch_hour``, else the day before.
The window (18:00 to 06:00 local) always ends at or before that switch hour,
so the whole window is in the past for every run time.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from datetime import datetime
from datetime import time
from datetime import timedelta
from datetime import timezone
from typing import Any
from typing import Literal
from zoneinfo import ZoneInfo

# Only the hint in local_ts' error text. The one runtime default is in
# scripts/test-env.sh; no caller falls back to this.
DEFAULT_TZ = "Asia/Kolkata"

# Entities the night file may replay. LUM-907 / LUM-908 extend it (additive).
CONTRACT_ENTITIES = (
    "light.porch",
    "light.hallway",
    "light.kitchen",
    "lock.front_door",
    "switch.garage_door_opener",
)

_TOP_KEYS = ("night_switch_hour", "window", "entities", "logbook", "frigate_events")
_FRIGATE_KEYS = ("id_suffix", "camera", "label", "zones", "start", "end", "score", "false_positive")
_SPEC_RE = re.compile(r"(-1|0) (\d{2}):(\d{2}):(\d{2})")


@dataclass(frozen=True)
class Item:
    kind: Literal["state", "logbook", "frigate"]
    ts: float
    data: dict


@dataclass(frozen=True)
class Night:
    date: date
    time_zone: str
    window_start: datetime
    window_end: datetime
    items: list[Item]


def load(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def night_date(now: datetime, tz: ZoneInfo, switch_hour: int) -> date:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local = now.astimezone(tz)
    return local.date() if local.hour >= switch_hour else local.date() - timedelta(days=1)


def _parse_spec(spec: Any) -> tuple[int, time]:
    """Return (day offset, time of day) or raise ValueError (no path)."""
    m = _SPEC_RE.fullmatch(spec) if isinstance(spec, str) else None
    if not m:
        raise ValueError(f"{spec!r} is not '<-1|0> HH:MM:SS'")
    try:
        return int(m.group(1)), time(int(m.group(2)), int(m.group(3)), int(m.group(4)))
    except ValueError as exc:
        raise ValueError(f"{spec!r} is not a valid time: {exc}") from exc


def local_ts(night: date, spec: str, tz: ZoneInfo) -> float:
    """Epoch seconds of a night time spec, refusing a local time that is skipped or repeated."""
    offset, tod = _parse_spec(spec)
    naive = datetime.combine(night + timedelta(days=offset), tod)
    stamps = []
    for fold in (0, 1):
        aware = naive.replace(tzinfo=tz, fold=fold)
        back = aware.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None)
        if back != naive:
            stamps = []
            break
        stamps.append(aware.timestamp())
    if len(stamps) != 2 or stamps[0] != stamps[1]:
        raise ValueError(
            f"{spec} on {night} does not exist exactly once in {tz.key}; "
            f"use a zone without daylight saving (default {DEFAULT_TZ})"
        )
    return stamps[0]


def _check_spec(spec: Any, path: str) -> tuple[int, time]:
    try:
        return _parse_spec(spec)
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def validate(night: dict) -> None:
    """Raise ValueError naming the JSON path of the first problem found."""
    if not isinstance(night, dict):
        raise ValueError("$: not an object")
    for key in night:
        if key not in _TOP_KEYS:
            raise ValueError(f"$.{key}: unknown top-level key")
    for key in _TOP_KEYS:
        if key not in night:
            raise ValueError(f"$.{key}: missing")
    hour = night["night_switch_hour"]
    if not isinstance(hour, int) or isinstance(hour, bool) or not 0 <= hour <= 23:
        raise ValueError("$.night_switch_hour: not an int in 0-23")
    window = night["window"]
    if not isinstance(window, dict) or set(window) != {"start", "end"}:
        raise ValueError("$.window: needs exactly start and end")
    w_start = _check_spec(window["start"], "$.window.start")
    w_end = _check_spec(window["end"], "$.window.end")
    if w_start >= w_end:
        raise ValueError("$.window: start is not before end")
    if w_end[0] != 0 or w_end[1] > time(hour, 0, 0):
        raise ValueError(
            f"$.window.end: {window['end']!r} is after night_switch_hour {hour}:00, "
            "so a run could start inside the window"
        )

    entities = night["entities"]
    if not isinstance(entities, dict):
        raise ValueError("$.entities: not an object")
    for eid, ent in entities.items():
        base = f"$.entities.{eid}"
        if eid not in CONTRACT_ENTITIES:
            raise ValueError(f"{base}: not a contract entity")
        if not isinstance(ent, dict) or "live" not in ent:
            raise ValueError(f"{base}.live: missing")
        steps = ent.get("steps")
        if not isinstance(steps, list) or not steps:
            raise ValueError(f"{base}.steps: missing or empty")
        prev_key = None
        prev_state = None
        for i, step in enumerate(steps):
            sp = f"{base}.steps[{i}]"
            if not isinstance(step, list) or len(step) != 2:
                raise ValueError(f"{sp}: not [time, state]")
            parsed = _check_spec(step[0], sp)
            if prev_key is not None and parsed <= prev_key:
                raise ValueError(f"{sp}: not later than the step before")
            if prev_state is not None and step[1] == prev_state:
                raise ValueError(f"{sp}: same state as the step before (records nothing)")
            prev_key, prev_state = parsed, step[1]
        if prev_state != ent["live"]:
            raise ValueError(
                f"{base}.steps[{len(steps) - 1}]: last state differs from live {ent['live']!r}"
            )

    logbook = night["logbook"]
    if not isinstance(logbook, list):
        raise ValueError("$.logbook: not a list")
    for i, item in enumerate(logbook):
        lp = f"$.logbook[{i}]"
        if not isinstance(item, dict):
            raise ValueError(f"{lp}: not an object")
        for key in ("at", "name", "message"):
            if key not in item:
                raise ValueError(f"{lp}.{key}: missing")
        _check_spec(item["at"], f"{lp}.at")

    events = night["frigate_events"]
    if not isinstance(events, list):
        raise ValueError("$.frigate_events: not a list")
    seen: set[str] = set()
    for i, ev in enumerate(events):
        ep = f"$.frigate_events[{i}]"
        if not isinstance(ev, dict):
            raise ValueError(f"{ep}: not an object")
        for key in _FRIGATE_KEYS:
            if key not in ev:
                raise ValueError(f"{ep}.{key}: missing")
        start = _check_spec(ev["start"], f"{ep}.start")
        end = _check_spec(ev["end"], f"{ep}.end")
        if end <= start:
            raise ValueError(f"{ep}.end: not after start")
        score = ev["score"]
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 1:
            raise ValueError(f"{ep}.score: not a number in 0-1")
        if ev["id_suffix"] in seen:
            raise ValueError(f"{ep}.id_suffix: duplicate {ev['id_suffix']!r}")
        seen.add(ev["id_suffix"])


def resolve(night: dict, tz_name: str, now: datetime) -> Night:
    """Resolve the night file for ``now`` in ``tz_name``; the whole night is in the past."""
    validate(night)
    tz = ZoneInfo(tz_name)
    nd = night_date(now, tz, night["night_switch_hour"])
    w_start = datetime.fromtimestamp(local_ts(nd, night["window"]["start"], tz), tz)
    w_end = datetime.fromtimestamp(local_ts(nd, night["window"]["end"], tz), tz)
    if w_end.timestamp() > now.timestamp():
        raise ValueError(
            f"window end {w_end.isoformat()} is not in the past (now {now.isoformat()})"
        )
    items: list[Item] = []
    for eid, ent in night["entities"].items():
        for spec, state in ent["steps"]:
            items.append(Item("state", local_ts(nd, spec, tz), {"entity_id": eid, "state": state}))
    for entry in night["logbook"]:
        data = {k: v for k, v in entry.items() if k != "at"}
        items.append(Item("logbook", local_ts(nd, entry["at"], tz), data))
    for ev in night["frigate_events"]:
        data = {k: v for k, v in ev.items() if k not in ("start", "end")}
        data["start_ts"] = local_ts(nd, ev["start"], tz)
        data["end_ts"] = local_ts(nd, ev["end"], tz)
        items.append(Item("frigate", data["start_ts"], data))
    items.sort(key=lambda item: item.ts)
    for item in items:
        if not w_start.timestamp() <= item.ts <= w_end.timestamp():
            when = datetime.fromtimestamp(item.ts, tz).isoformat()
            raise ValueError(f"{item.kind} item {item.data} at {when} falls outside the window")
        if item.kind == "frigate" and item.data["end_ts"] > w_end.timestamp():
            raise ValueError("frigate event ends after the window")
    return Night(nd, tz_name, w_start, w_end, items)
