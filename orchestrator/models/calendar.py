# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What the calendar adapter reads, before it becomes a signal."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from typing import Optional
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class CalendarOccurrence:
    """One event on one date. Times are aware UTC."""

    uid: str
    # "" for a one-off event. For a repeating one, the slot the series gave this
    # occurrence: it stays the same when that one date is moved.
    occurrence: str
    title: str
    location: str
    description: str
    starts_at: datetime
    ends_at: datetime  # exclusive; for a whole-day event, midnight after the last day
    all_day: bool
    object_url: str


@dataclass(frozen=True)
class CalendarSnapshot:
    """The occurrences that overlap ``[start, end)``, and what went wrong reading them.

    An occurrence that is not in here has not necessarily gone: a calendar may have
    failed, and the library drops objects it cannot parse. Ask ``recheck``.
    """

    start: datetime
    end: datetime
    zone: ZoneInfo
    occurrences: tuple[CalendarOccurrence, ...] = ()
    unreadable: int = 0
    error_code: Optional[str] = None
    # What the calendars call themselves; may be empty.
    names: tuple[str, ...] = ()


@dataclass(frozen=True)
class Recheck:
    """The calendar's answer about one occurrence it no longer listed."""

    state: Literal["found", "gone", "unknown"]
    occurrence: Optional[CalendarOccurrence] = None
