# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Wall-clock windows for ``house_timeline``, in Home Assistant's own time zone.

"Overnight" is the household's night, not UTC's: every boundary is computed on the
local wall clock (``zoneinfo``) and converted to UTC for the requests. A wall time that
does not exist (spring forward) or is ambiguous (fall back) uses ``fold=0``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from datetime import time as dtime
from datetime import timedelta
from datetime import timezone
from zoneinfo import ZoneInfo

WINDOWS = (
    "overnight",
    "today",
    "yesterday",
    "this_morning",
    "this_afternoon",
    "this_evening",
    "last_hour",
    "last_24_hours",
)
MAX_WINDOW = timedelta(hours=48)
DEFAULT_WINDOW = "last_24_hours"


class BadWindow(ValueError):
    """The arguments name no usable window; the text is fixed and safe to show."""


@dataclass(frozen=True)
class Window:
    start_utc: datetime
    end_utc: datetime
    label: str
    tz: str


def _wall(day: datetime, hour: int, tz: ZoneInfo) -> datetime:
    """Local wall time *hour*:00 on *day*'s date, as an aware datetime (fold=0)."""
    return datetime.combine(day.date(), dtime(hour, 0), tzinfo=tz).replace(fold=0)


def _label(start: datetime, end: datetime, tz: ZoneInfo) -> str:
    def one(dt: datetime) -> str:
        local = dt.astimezone(tz)
        return f"{local:%a %d %b %H:%M}"

    return f"{one(start)} – {one(end)}"


def _parse_local(text: str, tz: ZoneInfo, what: str) -> datetime:
    if not isinstance(text, str):
        raise BadWindow(f"{what} must be a local date-time like 2026-12-22T18:00")
    try:
        naive = datetime.fromisoformat(text.strip())
    except ValueError as exc:
        raise BadWindow(f"{what} must be a local date-time like 2026-12-22T18:00") from exc
    if naive.tzinfo is not None:
        raise BadWindow(f"{what} must be a local time without an offset")
    return naive.replace(tzinfo=tz, fold=0)


def resolve_window(
    window: str | None,
    start: str | None,
    end: str | None,
    *,
    tz: str,
    now: datetime,
) -> Window:
    """Resolve the tool arguments to a UTC window (D3). Raises :class:`BadWindow`."""
    zone = ZoneInfo(tz)
    now_local = now.astimezone(zone)
    if end and not start:
        raise BadWindow("end needs a start")
    if start:
        lo = _parse_local(start, zone, "start")
        hi = _parse_local(end, zone, "end") if end else now_local
    else:
        name = window or DEFAULT_WINDOW
        if name not in WINDOWS:
            raise BadWindow("window must be one of: " + ", ".join(WINDOWS))
        lo, hi = _named(name, now_local, zone)
    lo_utc = lo.astimezone(timezone.utc)
    hi_utc = hi.astimezone(timezone.utc)
    now_utc = now.astimezone(timezone.utc)
    if hi_utc > now_utc:
        hi_utc = now_utc
    if hi_utc <= lo_utc:
        raise BadWindow("the end must be after the start and not in the future")
    clamped = False
    if hi_utc - lo_utc > MAX_WINDOW:
        lo_utc = hi_utc - MAX_WINDOW
        clamped = True
    label = _label(lo_utc, hi_utc, zone)
    if clamped:
        label += " (limited to the last 48 hours of that period)"
    return Window(start_utc=lo_utc, end_utc=hi_utc, label=label, tz=tz)


def _named(name: str, now: datetime, zone: ZoneInfo) -> tuple[datetime, datetime]:
    today = _wall(now, 0, zone)
    day = timedelta(days=1)
    if name == "overnight":
        return _wall(now - day, 18, zone), (_wall(now, 6, zone) if now.hour >= 6 else now)
    if name == "today":
        return today, now
    if name == "yesterday":
        return _wall(now - day, 0, zone), today
    if name == "this_morning":
        return _wall(now, 6, zone), _wall(now, 12, zone)
    if name == "this_afternoon":
        return _wall(now, 12, zone), _wall(now, 18, zone)
    if name == "this_evening":
        if now.hour >= 18:
            return _wall(now, 18, zone), now
        return _wall(now - day, 18, zone), today
    if name == "last_hour":
        return now - timedelta(hours=1), now
    return now - timedelta(hours=24), now
