# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""When a reminder rings (LUM-1143). Pure: no I/O.

A schedule keeps wall-clock time (date, time of day, zone) and computes each instant from it,
so 9:00 stays 9:00 when the clocks change. All comparisons are made in UTC.
"""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from datetime import datetime
from datetime import time
from datetime import timedelta
from datetime import timezone
from typing import Literal
from zoneinfo import ZoneInfo

Repeat = Literal["none", "day", "week", "month", "year"]

#: Weekday names in week order; the index is ``date.weekday()``.
WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
# Spelled out here because ``strftime`` follows the server's locale.
_MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

_ONE_DAY = timedelta(days=1)


def _clock(t: time) -> str:
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'am' if t.hour < 12 else 'pm'}"


def _day(day: date, this_year: int) -> str:
    text = f"{_DAY_NAMES[day.weekday()]} {day.day} {_MONTH_NAMES[day.month - 1]}"
    return text if day.year == this_year else f"{text} {day.year}"


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def first_listed_day(start: date, weekdays: tuple[int, ...]) -> date:
    """``start`` moved on to the first of the weekdays, so that "every second Tuesday"
    begins with the next Tuesday. Without weekdays, ``start`` itself."""
    return start + timedelta(days=min(((d - start.weekday()) % 7 for d in weekdays), default=0))


def moment_words(instant: datetime, zone: ZoneInfo, *, now: datetime | None = None) -> str:
    """``Friday 1 January, 9:00 am`` in ``zone``; the year only when it is not this one."""
    local = instant.astimezone(zone)
    this_year = (now or datetime.now(timezone.utc)).astimezone(zone).year
    return f"{_day(local.date(), this_year)}, {_clock(local.time())}"


@dataclass(frozen=True)
class Schedule:
    start: date
    at: time
    zone: ZoneInfo
    repeat: Repeat = "none"
    every: int = 1
    weekdays: tuple[int, ...] = ()  # 0 = Monday; empty means the weekday of ``start``

    def _weekdays(self) -> tuple[int, ...]:
        return self.weekdays or (self.start.weekday(),)

    def falls_on(self, day: date) -> bool:
        start = self.start
        if day < start:
            return False
        if self.repeat == "none":
            return day == start
        # The rhythm counts from ``start``, so missed, paused or snoozed rings don't move it.
        if self.repeat == "day":
            return (day - start).days % self.every == 0
        if self.repeat == "week":
            weeks = (_monday(day) - _monday(start)).days // 7
            return day.weekday() in self._weekdays() and weeks % self.every == 0
        # A month that is too short rings on its last day.
        last = monthrange(day.year, day.month)[1]
        years = day.year - start.year
        if self.repeat == "month":
            months = years * 12 + day.month - start.month
            return months % self.every == 0 and day.day == min(start.day, last)
        same_month = day.month == start.month and years % self.every == 0
        return same_month and day.day == min(start.day, last)

    def _reach(self) -> int:
        """How many days a search walks: the longest gap between two rings, and some spare,
        since both searches begin a day to the side."""
        if self.repeat == "week":
            return 7 * self.every + 7
        if self.repeat == "month":
            return 31 * self.every + 31
        if self.repeat == "year":
            return 366 * self.every + 366
        return self.every + 2

    def _instant(self, day: date) -> datetime:
        # fold=0: a time the clocks skip rings after the jump, a time that comes twice
        # rings the first time.
        return datetime.combine(day, self.at, tzinfo=self.zone).astimezone(timezone.utc)

    def next_after(self, instant: datetime) -> datetime | None:
        """The first ring strictly after ``instant``, aware UTC."""
        day = max(self.start, instant.astimezone(self.zone).date() - _ONE_DAY)
        for _ in range(self._reach()):
            if self.falls_on(day):
                ring = self._instant(day)
                if ring > instant:
                    return ring
            day += _ONE_DAY
        return None

    def latest_until(self, instant: datetime) -> datetime | None:
        """The last ring at or before ``instant``, aware UTC."""
        if self.repeat == "none":  # however old
            ring = self._instant(self.start)
            return ring if ring <= instant else None
        day = instant.astimezone(self.zone).date() + _ONE_DAY
        for _ in range(self._reach()):
            if day < self.start:
                break
            if self.falls_on(day):
                ring = self._instant(day)
                if ring <= instant:
                    return ring
            day -= _ONE_DAY
        return None

    def words(self, first: datetime, *, now: datetime | None = None) -> str:
        """The schedule in words; ``first`` is the ring it starts from."""
        if self.repeat == "none":
            return f"{moment_words(first, self.zone, now=now)}, once"
        this_year = (now or datetime.now(timezone.utc)).astimezone(self.zone).year
        next_day = _day(first.astimezone(self.zone).date(), this_year)
        return f"{self._rule()} at {_clock(self.at)}, next on {next_day}"

    def _rule(self) -> str:
        if self.repeat == "day":
            return "every day" if self.every == 1 else f"every {self.every} days"
        if self.repeat == "week":
            days = sorted(self._weekdays())
            if days == [0, 1, 2, 3, 4] and self.every == 1:
                return "every weekday"
            names = [_DAY_NAMES[d] for d in days]
            listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
            return f"every {listed}" if self.every == 1 else f"every {self.every} weeks on {listed}"
        if self.repeat == "month":
            tail = ", or the last day" if self.start.day >= 29 else ""
            months = "month" if self.every == 1 else f"{self.every} months"
            return f"every {months} on the {_ordinal(self.start.day)}{tail}"
        years = "year" if self.every == 1 else f"{self.every} years"
        return f"every {years} on {self.start.day} {_MONTH_NAMES[self.start.month - 1]}"
