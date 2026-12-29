# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Reminder schedule arithmetic (LUM-1143)."""

from __future__ import annotations

from datetime import date
from datetime import datetime
from datetime import time
from datetime import timedelta
from datetime import timezone
from zoneinfo import ZoneInfo

import pytest
from services.schedule_times import Schedule
from services.schedule_times import moment_words

BRISBANE = ZoneInfo("Australia/Brisbane")
BERLIN = ZoneInfo("Europe/Berlin")
UTC = timezone.utc
#: Wednesday 30 December 2026, 14:20 in Brisbane.
NOW = datetime(2026, 12, 30, 4, 20, tzinfo=UTC)


def _sched(start, at=time(9, 0), zone=BRISBANE, **kw):
    return Schedule(start=start, at=at, zone=zone, **kw)


def _days(schedule, count, after=NOW):
    out = []
    for _ in range(count):
        after = schedule.next_after(after)
        out.append(after.astimezone(schedule.zone).date())
    return out


def test_once_rings_once_and_then_never():
    s = _sched(date(2027, 1, 1))
    first = s.next_after(NOW)
    assert first == datetime(2026, 12, 31, 23, 0, tzinfo=UTC)
    assert s.next_after(first) is None  # strictly later


def test_every_day():
    s = _sched(date(2026, 12, 30), repeat="day")
    assert _days(s, 3) == [date(2026, 12, 31), date(2027, 1, 1), date(2027, 1, 2)]


def test_weekly_on_listed_days():
    s = _sched(date(2026, 12, 28), repeat="week", weekdays=(0, 3))
    assert _days(s, 3) == [date(2026, 12, 31), date(2027, 1, 4), date(2027, 1, 7)]


def test_weekly_without_days_uses_the_start_day():
    s = _sched(date(2027, 1, 5), repeat="week")
    assert _days(s, 2) == [date(2027, 1, 5), date(2027, 1, 12)]


@pytest.mark.parametrize(
    "every, expected",
    [
        (2, [date(2027, 1, 12), date(2027, 1, 26), date(2027, 2, 9)]),
        (3, [date(2027, 1, 19), date(2027, 2, 9), date(2027, 3, 2)]),
    ],
)
def test_every_n_weeks_across_a_year_end(every, expected):
    # Tuesday 29 December 2026 is the first ring, already past at NOW.
    s = _sched(date(2026, 12, 29), repeat="week", every=every, weekdays=(1,))
    assert _days(s, 3) == expected


def test_every_52_weeks_is_found():
    s = _sched(date(2026, 12, 29), repeat="week", every=52, weekdays=(1,))
    assert _days(s, 1) == [date(2027, 12, 28)]


@pytest.mark.parametrize("every", [1, 3])
def test_every_n_days_is_found_right_after_and_right_before_a_ring(every):
    s = _sched(date(2027, 1, 1), repeat="day", every=every)
    ring = s.next_after(datetime(2027, 1, 1, tzinfo=UTC))
    second = s.next_after(ring)
    assert second - ring == timedelta(days=every)
    assert s.latest_until(second - timedelta(seconds=1)) == ring


@pytest.mark.parametrize(
    "start, every, expected",
    [
        (date(2027, 1, 29), 2, [date(2027, 1, 31), date(2027, 2, 2), date(2027, 2, 4)]),
        (date(2026, 12, 27), 3, [date(2027, 1, 2), date(2027, 1, 5), date(2027, 1, 8)]),
    ],
)
def test_every_n_days_across_a_months_and_a_years_end(start, every, expected):
    s = _sched(start, repeat="day", every=every)
    after = datetime.combine(expected[0] - timedelta(days=1), time(12), tzinfo=BRISBANE)
    assert _days(s, 3, after=after) == expected


@pytest.mark.parametrize("every", [2, 3])
def test_every_n_days_keeps_nine_across_the_clock_change(every):
    s = _sched(date(2027, 3, 26), zone=BERLIN, repeat="day", every=every)
    assert _days(s, 3, after=datetime(2027, 3, 25, tzinfo=UTC)) == [
        date(2027, 3, 26) + timedelta(days=every * n) for n in range(3)
    ]
    ring = s.next_after(datetime(2027, 3, 28, 12, tzinfo=UTC))
    assert ring.astimezone(BERLIN).hour == 9


def test_missed_rings_do_not_move_the_rhythm():
    s = _sched(date(2027, 1, 1), repeat="day", every=3)
    back = datetime(2027, 1, 12, tzinfo=UTC)  # ten days after the second ring
    assert s.latest_until(back).astimezone(BRISBANE).date() == date(2027, 1, 10)
    assert s.next_after(back).astimezone(BRISBANE).date() == date(2027, 1, 13)


@pytest.mark.parametrize(
    "start, repeat, every, expected",
    [
        (date(2026, 11, 30), "month", 3, [date(2027, 2, 28), date(2027, 5, 30)]),
        (date(2026, 10, 31), "month", 3, [date(2027, 1, 31), date(2027, 4, 30)]),
        (date(2026, 12, 15), "month", 13, [date(2028, 1, 15), date(2029, 2, 15)]),
        (date(2026, 12, 15), "month", 52, [date(2031, 4, 15), date(2035, 8, 15)]),
        (date(2026, 5, 12), "year", 2, [date(2028, 5, 12), date(2030, 5, 12)]),
        (date(2026, 5, 12), "year", 52, [date(2078, 5, 12), date(2130, 5, 12)]),
        (date(2024, 2, 29), "year", 4, [date(2028, 2, 29), date(2032, 2, 29)]),
        (date(2024, 2, 29), "year", 3, [date(2027, 2, 28), date(2030, 2, 28)]),
    ],
)
def test_long_rhythms_are_found(start, repeat, every, expected):
    s = _sched(start, repeat=repeat, every=every)
    assert _days(s, 2) == expected
    second = s.next_after(s.next_after(NOW))
    assert s.latest_until(second - timedelta(seconds=1)) == s.next_after(NOW)


def test_the_31st_in_short_months():
    s = _sched(date(2027, 1, 31), repeat="month")
    assert _days(s, 4) == [
        date(2027, 1, 31),
        date(2027, 2, 28),
        date(2027, 3, 31),
        date(2027, 4, 30),
    ]


def test_29_february():
    s = _sched(date(2028, 2, 29), repeat="year")
    assert _days(s, 5) == [
        date(2028, 2, 29),
        date(2029, 2, 28),
        date(2030, 2, 28),
        date(2031, 2, 28),
        date(2032, 2, 29),
    ]


def test_berlin_skipped_time_rings_after_the_jump():
    s = _sched(date(2027, 3, 28), at=time(2, 30), zone=BERLIN)
    ring = s.next_after(NOW)
    assert ring == datetime(2027, 3, 28, 1, 30, tzinfo=UTC)
    assert ring.astimezone(BERLIN).strftime("%H:%M") == "03:30"


def test_berlin_doubled_time_rings_the_first_time_only():
    s = _sched(date(2027, 10, 31), at=time(2, 30), zone=BERLIN, repeat="day")
    ring = s.next_after(datetime(2027, 10, 30, 12, tzinfo=UTC))
    assert ring == datetime(2027, 10, 31, 0, 30, tzinfo=UTC)  # summer time
    assert s.next_after(ring) == datetime(2027, 11, 1, 1, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    "start, utc_hours",
    [(date(2027, 3, 27), [8, 7, 7]), (date(2027, 10, 30), [7, 8, 8])],
)
def test_berlin_nine_stays_nine_around_the_change(start, utc_hours):
    s = _sched(start, zone=BERLIN, repeat="day")
    after = NOW
    rings = []
    for _ in range(3):
        after = s.next_after(after)
        rings.append(after)
    assert [r.hour for r in rings] == utc_hours
    assert [r.astimezone(BERLIN).hour for r in rings] == [9, 9, 9]


def test_latest_until():
    s = _sched(date(2026, 12, 1), repeat="week", weekdays=(1,))
    assert s.latest_until(NOW).astimezone(BRISBANE).date() == date(2026, 12, 29)
    ring = s.latest_until(NOW)
    assert s.latest_until(ring) == ring  # at or before
    assert _sched(date(2027, 2, 1), repeat="day").latest_until(NOW) is None


def test_latest_until_of_a_very_old_one_time_reminder_is_its_start():
    s = _sched(date(2020, 1, 1))
    assert s.latest_until(NOW) == datetime(2019, 12, 31, 23, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "schedule, expected",
    [
        (_sched(date(2027, 1, 1)), "Friday 1 January 2027, 9:00 am, once"),
        (_sched(date(2026, 12, 31), at=time(12, 0)), "Thursday 31 December, 12:00 pm, once"),
        (_sched(date(2026, 12, 31), at=time(0, 5)), "Thursday 31 December, 12:05 am, once"),
        (
            _sched(date(2026, 12, 31), at=time(7, 0), repeat="day"),
            "every day at 7:00 am, next on Thursday 31 December",
        ),
        (
            _sched(date(2026, 12, 31), at=time(8, 15), repeat="week", weekdays=(0, 1, 2, 3, 4)),
            "every weekday at 8:15 am, next on Thursday 31 December",
        ),
        (
            _sched(date(2026, 12, 28), at=time(17, 0), repeat="week", weekdays=(0, 3)),
            "every Monday and Thursday at 5:00 pm, next on Thursday 31 December",
        ),
        (
            _sched(date(2026, 12, 28), repeat="week", weekdays=(0, 2, 4)),
            "every Monday, Wednesday and Friday at 9:00 am, next on Friday 1 January 2027",
        ),
        (
            _sched(date(2027, 1, 5), at=time(18, 0), repeat="week", every=2, weekdays=(1,)),
            "every 2 weeks on Tuesday at 6:00 pm, next on Tuesday 5 January 2027",
        ),
        (
            _sched(date(2027, 1, 15), at=time(10, 0), repeat="month"),
            "every month on the 15th at 10:00 am, next on Friday 15 January 2027",
        ),
        (
            _sched(date(2026, 12, 31), repeat="month"),
            "every month on the 31st, or the last day at 9:00 am, next on Thursday 31 December",
        ),
        (
            _sched(date(2027, 5, 12), at=time(8, 0), repeat="year"),
            "every year on 12 May at 8:00 am, next on Wednesday 12 May 2027",
        ),
        (
            _sched(date(2026, 12, 31), at=time(8, 0), repeat="day", every=2),
            "every 2 days at 8:00 am, next on Thursday 31 December",
        ),
        (
            _sched(date(2027, 1, 15), at=time(10, 0), repeat="month", every=3),
            "every 3 months on the 15th at 10:00 am, next on Friday 15 January 2027",
        ),
        (
            _sched(date(2026, 12, 31), repeat="month", every=3),
            "every 3 months on the 31st, or the last day at 9:00 am, next on Thursday 31 December",
        ),
        (
            _sched(date(2027, 5, 12), at=time(8, 0), repeat="year", every=2),
            "every 2 years on 12 May at 8:00 am, next on Wednesday 12 May 2027",
        ),
    ],
)
def test_words(schedule, expected):
    assert schedule.words(schedule.next_after(NOW), now=NOW) == expected


def test_moment_words_uses_the_zone():
    assert moment_words(NOW, BRISBANE, now=NOW) == "Wednesday 30 December, 2:20 pm"
