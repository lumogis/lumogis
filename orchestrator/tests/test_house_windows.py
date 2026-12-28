# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``resolve_window``: wall-clock windows in Home Assistant's time zone (D3)."""

from datetime import datetime
from datetime import timezone
from zoneinfo import ZoneInfo

import pytest
from services.house.windows import BadWindow
from services.house.windows import resolve_window

IST = ZoneInfo("Asia/Kolkata")


def _now(y, mo, d, h, mi, tz=IST):
    return datetime(y, mo, d, h, mi, tzinfo=tz).astimezone(timezone.utc)


def _local(dt, tz=IST):
    return dt.astimezone(tz).strftime("%Y-%m-%d %H:%M")


def test_overnight_after_six_is_last_night():
    w = resolve_window("overnight", None, None, tz="Asia/Kolkata", now=_now(2026, 12, 23, 9, 0))
    assert _local(w.start_utc) == "2026-12-22 18:00"
    assert _local(w.end_utc) == "2026-12-23 06:00"
    assert w.start_utc.strftime("%Y-%m-%dT%H:%MZ") == "2026-12-22T12:30Z"


def test_overnight_before_six_ends_now():
    w = resolve_window("overnight", None, None, tz="Asia/Kolkata", now=_now(2026, 12, 23, 2, 30))
    assert _local(w.start_utc) == "2026-12-22 18:00"
    assert _local(w.end_utc) == "2026-12-23 02:30"


def test_today_and_yesterday():
    now = _now(2026, 12, 23, 9, 0)
    t = resolve_window("today", None, None, tz="Asia/Kolkata", now=now)
    y = resolve_window("yesterday", None, None, tz="Asia/Kolkata", now=now)
    assert (_local(t.start_utc), _local(t.end_utc)) == ("2026-12-23 00:00", "2026-12-23 09:00")
    assert (_local(y.start_utc), _local(y.end_utc)) == ("2026-12-22 00:00", "2026-12-23 00:00")


def test_this_evening_before_six_pm_is_previous_evening():
    w = resolve_window("this_evening", None, None, tz="Asia/Kolkata", now=_now(2026, 12, 23, 9, 0))
    assert (_local(w.start_utc), _local(w.end_utc)) == ("2026-12-22 18:00", "2026-12-23 00:00")


def test_no_arguments_means_last_24_hours():
    now = _now(2026, 12, 23, 9, 0)
    w = resolve_window(None, None, None, tz="Asia/Kolkata", now=now)
    assert w.end_utc - w.start_utc == (now - now.replace(day=22))


def test_explicit_start_end_override_window_and_clamp_to_48h():
    now = _now(2026, 12, 23, 9, 0)
    w = resolve_window("today", "2026-12-20T09:00", "2026-12-23T09:00", tz="Asia/Kolkata", now=now)
    assert _local(w.start_utc) == "2026-12-21 09:00"
    assert "48" in w.label


def test_end_in_future_clamped_to_now():
    now = _now(2026, 12, 23, 9, 0)
    w = resolve_window(None, "2026-12-23T08:00", "2026-12-24T08:00", tz="Asia/Kolkata", now=now)
    assert w.end_utc == now


@pytest.mark.parametrize(
    "args",
    [
        ("next_week", None, None),
        (None, "not a time", None),
        (None, "2026-12-23T08:00", "2026-12-23T07:00"),
        (None, None, "2026-12-23T07:00"),
        (None, "2026-12-23T08:00+05:30", None),
    ],
)
def test_bad_arguments_raise(args):
    with pytest.raises(BadWindow):
        resolve_window(*args, tz="Asia/Kolkata", now=_now(2026, 12, 23, 9, 0))


def test_dst_gap_and_overlap_europe_london():
    london = ZoneInfo("Europe/London")
    now = datetime(2026, 11, 1, 12, 0, tzinfo=london).astimezone(timezone.utc)
    gap = resolve_window(None, "2026-03-29T01:30", "2026-03-29T03:30", tz="Europe/London", now=now)
    assert gap.start_utc.strftime("%H:%M") == "01:30"  # fold=0: the offset before the jump
    over = resolve_window(None, "2026-10-25T01:30", "2026-10-25T03:00", tz="Europe/London", now=now)
    assert over.start_utc.strftime("%H:%M") == "00:30"  # first of the two 01:30s (BST)


def test_half_hour_offset_crosses_utc_date():
    w = resolve_window(
        None,
        "2026-12-23T02:14",
        "2026-12-23T03:00",
        tz="Asia/Kolkata",
        now=_now(2026, 12, 23, 9, 0),
    )
    assert w.start_utc.strftime("%Y-%m-%dT%H:%MZ") == "2026-12-22T20:44Z"
