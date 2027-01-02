# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``house_state``: the current state of named things, in words rather than raw values."""

from __future__ import annotations

import json
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from zoneinfo import ZoneInfo

from services.house import names
from services.house.compaction import MAX_LINE
from services.house.compaction import clean
from services.house.ha_client import StateRead

OPEN_NOW_NOTE = (
    "open_now lists the doors, windows and locks of the home that are open, unlocked or offline, "
    "asked about or not; name them when the question is if all is closed or locked up"
)
OPENER_NOTE = "an opener switch; it does not show whether the door is open"


@dataclass(frozen=True)
class StateLine:
    name: str
    entity_id: str
    kind: str
    raw_state: str  # kept for later callers; never rendered
    words: str
    since_local: str | None  # None: Home Assistant doesn't know, it was restarted since
    note: str | None = None
    room: str | None = None  # set on room and kind answers


@dataclass
class StateResult:
    lines: list[StateLine] = field(default_factory=list)
    # Every door, window or lock of the house that is open, unlocked or not known, whatever names
    # the model asked for: it asks for "front door, back door" to find out if all is locked up.
    open_now: list[StateLine] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)
    not_read: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    time_zone: str = "UTC"
    # Speaker view only: every thing asked about was personal. Never rendered to the model.
    personal_only: bool = False


def since_local(changed: str | None, tz: ZoneInfo, now: datetime) -> str:
    """``HH:MM`` when the change was today in the house's zone, else ``Mon 22 Dec HH:MM``."""
    if not changed:
        return "an unknown time"
    try:
        at = datetime.fromisoformat(changed).astimezone(tz)
    except (ValueError, OverflowError):
        return "an unknown time"
    if at.date() == now.astimezone(tz).date():
        return f"{at:%H:%M}"
    return f"{at:%a %d %b %H:%M}"


def _known_since(changed: str | None, started: datetime | None) -> bool:
    """A restart of Home Assistant gives everything a new "last changed", so a time from its first
    minutes says nothing about the door."""
    try:
        at = datetime.fromisoformat(changed) if changed else None
    except ValueError:
        return True  # said as "an unknown time"
    return at is None or started is None or at - started > names.RESTART_SETTLES


def state_line(
    ref: names.EntityRef,
    read: StateRead,
    tz: ZoneInfo,
    now: datetime,
    room: str | None = None,
    temperature_unit: str | None = None,
    started: datetime | None = None,
) -> StateLine:
    plain = ref.domain == "sensor" and not names.is_position_entity(ref)
    if plain and read.state not in ("unavailable", "unknown"):
        words = f"{read.state} {read.unit}".strip() if read.unit else read.state
    else:
        unread = names.is_free_text(ref, read.state)
        words = names.phrase(ref.domain, ref.device_class, "unknown" if unread else read.state)
    measured = read.current_temperature
    if (
        ref.domain == "climate"
        and measured is not None
        and read.state not in ("unavailable", "unknown")
    ):
        unit = f" {temperature_unit}" if temperature_unit else "°"
        words = f"{words}, {measured:g}{unit} now"
    return StateLine(
        name=ref.name,
        entity_id=ref.entity_id,
        kind=names.kind_of(ref),
        raw_state=read.state,
        words=words,
        since_local=since_local(read.last_changed, tz, now)
        if _known_since(read.last_changed, started)
        else None,
        note=OPENER_NOTE if names.is_opener_switch(ref) else None,
        room=room,
    )


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(limit - 1, 1)].rstrip() + "…"


def _line(ln: StateLine) -> str:
    """One line. A long one loses the end of the room's and the device's name, never the state."""
    name, room = ln.name, ln.room or ""

    def whole() -> str:
        kind = f"{ln.kind}, {room}" if room else ln.kind
        text = f"{name} ({kind}): {ln.words}"
        if ln.since_local:
            text += f" since {ln.since_local}"
        return f"{text} — {ln.note}" if ln.note else text

    if room and (over := len(whole()) - MAX_LINE) > 0:
        room = _short(room, max(len(room) - over, 30))
    if (over := len(whole()) - MAX_LINE) > 0:
        name = _short(name, len(name) - over)
    return clean(whole())


def render(result: StateResult) -> str:
    """The compact JSON a model reads. Each line is screened on its own (D25)."""
    from services.tool_result_scanner import scan_tool_result

    import config

    notes = list(result.notes)
    withheld = False

    def shown(lines: list[StateLine]) -> list[str]:
        nonlocal withheld
        out = []
        for ln in lines:
            text = _line(ln)
            if config.is_tool_result_scanner_enabled() and scan_tool_result(text)["flagged"]:
                withheld = True
                continue
            out.append(text)
        return out

    open_now, things = shown(result.open_now), shown(result.lines)
    if open_now:
        notes.insert(0, OPEN_NOW_NOTE)
    if withheld:
        notes.append("part of this was withheld because it looked like instructions")
    body: dict = {"open_now": open_now} if open_now else {}
    body |= {
        "things": things,
        "not_found": result.not_found,
        "not_read": result.not_read,
        "time_zone": result.time_zone,
    }
    if notes:
        body["note"] = ". ".join(n.rstrip(".") for n in notes) + "."
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))
