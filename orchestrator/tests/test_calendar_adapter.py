# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The CalDAV adapter against the real ``caldav`` library (LUM-1132)."""

import logging
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from zoneinfo import ZoneInfo

import pytest
from adapters import calendar_adapter
from adapters.calendar_adapter import CalendarAdapter
from models.signals import SourceConfig
from services.caldav_credentials import CaldavConnection
from services.point_ids import caldav_signal_id

from services import ical_events
from services import online_activity
from tests import _caldav_server

BRISBANE = ZoneInfo("Australia/Brisbane")
# Monday 2 March 2026, midnight in Brisbane (UTC+10 all year), for one day.
START = datetime(2026, 3, 2, tzinfo=BRISBANE).astimezone(timezone.utc)
END = START + timedelta(days=1)


@pytest.fixture
def server():
    with _caldav_server.running() as fake:
        yield fake


@pytest.fixture
def adapter(server, monkeypatch):
    monkeypatch.setattr(online_activity, "_saved_zone", lambda _uid: BRISBANE)
    monkeypatch.setattr(
        calendar_adapter.caldav_credentials,
        "load_connection",
        lambda _uid: CaldavConnection(base_url=server.url, username="u", password="pw-secret"),
    )
    return CalendarAdapter(
        SourceConfig(
            id="cal-1",
            name="Calendar",
            source_type="caldav",
            url="",
            category="calendar",
            active=True,
            poll_interval=1800,
            extraction_method="caldav",
            css_selector_override=None,
            last_polled_at=None,
            last_signal_at=None,
            user_id="alice",
        )
    )


def _local(occ):
    return occ.starts_at.astimezone(BRISBANE).strftime("%d %H:%M")


DENTIST = """
    UID:dentist
    SUMMARY:Dentist\\, Zoë
    LOCATION:12 High St
    DESCRIPTION:Bring the form\\nand the card
    DTSTART;TZID=Australia/Brisbane:20260302T140000
    DTEND;TZID=Australia/Brisbane:20260302T150000
"""
STANDUP = """
    UID:standup
    SUMMARY:Standup
    DTSTART;TZID=Australia/Brisbane:20260105T090000
    DTEND;TZID=Australia/Brisbane:20260105T093000
    RRULE:FREQ=WEEKLY;BYDAY=MO
"""


def test_an_event_has_a_plain_title_place_and_description(server, adapter):
    server.put("dentist", DENTIST)
    snapshot = adapter.read(START, END)

    assert snapshot.error_code is None
    [occ] = snapshot.occurrences
    assert occ.title == "Dentist, Zoë"
    assert occ.location == "12 High St"
    assert occ.description == "Bring the form\nand the card"
    assert (_local(occ), occ.ends_at - occ.starts_at) == ("02 14:00", timedelta(hours=1))
    assert occ.occurrence == ""

    signal = adapter.to_signal(occ, snapshot.zone)
    assert signal.signal_id == caldav_signal_id("alice", "dentist")
    assert signal.title == "Upcoming: Dentist, Zoë"
    assert signal.published_at == occ.starts_at
    assert signal.raw_content == (
        "Event: Dentist, Zoë\nLocation: 12 High St\n"
        "Description: Bring the form\nand the card\n"
        "Starts: 2026-03-02T14:00:00+10:00\nEnds: 2026-03-02T15:00:00+10:00"
    )


def test_poll_reads_from_now(server, adapter):
    soon = datetime.now(timezone.utc) + timedelta(hours=2)
    server.put("soon", f"UID:soon\nSUMMARY:Soon\nDTSTART:{soon:%Y%m%dT%H%M%SZ}")
    assert [s.title for s in adapter.poll()] == ["Upcoming: Soon"]
    assert adapter.ping() is True


def test_every_occurrence_of_a_repeating_event_is_found(server, adapter):
    server.put("standup", STANDUP)
    found = adapter.read(START, START + timedelta(days=15)).occurrences
    assert [_local(o) for o in found] == ["02 09:00", "09 09:00", "16 09:00"]
    assert len({(o.uid, o.occurrence) for o in found}) == 3


def test_a_moved_occurrence_keeps_its_slot_and_shows_the_new_time(server, adapter):
    server.put("standup", STANDUP)
    [before] = adapter.read(START, END).occurrences
    server.put(
        "standup",
        STANDUP
        + """---
    UID:standup
    SUMMARY:Standup (late)
    RECURRENCE-ID;TZID=Australia/Brisbane:20260302T090000
    DTSTART;TZID=Australia/Brisbane:20260302T110000
    DTEND;TZID=Australia/Brisbane:20260302T113000
""",
    )
    [after] = adapter.read(START, END).occurrences
    assert (_local(after), after.title) == ("02 11:00", "Standup (late)")
    assert after.occurrence == before.occurrence


def test_a_changed_date_stored_as_its_own_object_replaces_the_original(server, adapter):
    server.put("standup", STANDUP)
    server.put(
        "standup-changed",
        """
    UID:standup
    SUMMARY:Standup
    RECURRENCE-ID;TZID=Australia/Brisbane:20260302T090000
    DTSTART;TZID=Australia/Brisbane:20260302T110000
""",
    )
    assert [_local(o) for o in adapter.read(START, END).occurrences] == ["02 11:00"]


def test_a_moved_one_off_event_keeps_its_identity(server, adapter):
    server.put("dentist", DENTIST)
    [before] = adapter.read(START, END).occurrences
    server.put("dentist", DENTIST.replace("T14", "T16").replace("T15", "T17"))
    [after] = adapter.read(START, END).occurrences
    assert (before.uid, before.occurrence) == (after.uid, after.occurrence)
    assert _local(after) == "02 16:00"


@pytest.mark.parametrize("extra", ["STATUS:CANCELLED", "STATUS:cancelled"])
def test_a_cancelled_event_is_left_out(server, adapter, extra):
    server.put("dentist", DENTIST.rstrip() + f"\n    {extra}\n")
    assert adapter.read(START, END).occurrences == ()


def test_an_all_day_event_is_the_whole_day_in_the_members_zone(server, adapter):
    server.put("birthday", "UID:b\nSUMMARY:Birthday\nDTSTART;VALUE=DATE:20260302")
    server.put("yesterday", "UID:y\nSUMMARY:Yesterday\nDTSTART;VALUE=DATE:20260301")
    server.put("tomorrow", "UID:t\nSUMMARY:Tomorrow\nDTSTART;VALUE=DATE:20260303")
    snapshot = adapter.read(START, END)
    [occ] = snapshot.occurrences
    assert (occ.title, occ.all_day, occ.starts_at, occ.ends_at) == ("Birthday", True, START, END)
    assert "All day: 2026-03-02" in adapter.to_signal(occ, snapshot.zone).raw_content


def test_a_trip_of_several_days_names_its_last_day(server, adapter):
    server.put(
        "trip", "UID:trip\nSUMMARY:Trip\nDTSTART;VALUE=DATE:20260301\nDTEND;VALUE=DATE:20260304"
    )
    snapshot = adapter.read(START, END)
    text = adapter.to_signal(snapshot.occurrences[0], snapshot.zone).raw_content
    assert "All day: 2026-03-01 to 2026-03-03" in text


def test_a_time_without_a_zone_is_local(server, adapter):
    server.put("alarm", "UID:a\nSUMMARY:Alarm\nDTSTART:20260302T070000")
    assert [_local(o) for o in adapter.read(START, END).occurrences] == ["02 07:00"]


@pytest.mark.parametrize(
    "tz,start",
    [
        ("Australia/Brisbane", START),
        ("UTC", datetime(2026, 3, 2, tzinfo=timezone.utc)),
        (None, datetime(2026, 3, 2, tzinfo=timezone.utc)),
    ],
)
def test_without_a_saved_zone_a_whole_day_is_the_servers_day(
    server, adapter, monkeypatch, tz, start
):
    monkeypatch.setattr(online_activity, "_saved_zone", lambda _uid: None)
    if tz is None:
        monkeypatch.delenv("TZ", raising=False)
    else:
        monkeypatch.setenv("TZ", tz)
    server.put("birthday", "UID:b\nSUMMARY:Birthday\nDTSTART;VALUE=DATE:20260302")
    [occ] = adapter.read(START, END).occurrences
    assert (occ.starts_at, occ.ends_at) == (start, start + timedelta(days=1))


def test_unreadable_events_are_counted_and_the_others_kept(server, adapter):
    server.put("dentist", DENTIST)
    server.put("nostart", "UID:n\nSUMMARY:No start")
    server.put("badrule", "UID:r\nSUMMARY:Bad\nDTSTART:20260302T010000Z\nRRULE:FREQ=NEVER")
    server.put("badstart", "UID:s\nSUMMARY:Bad start\nDTSTART:soon")
    snapshot = adapter.read(START, END)
    assert [o.uid for o in snapshot.occurrences] == ["dentist"]
    assert (snapshot.unreadable, snapshot.error_code) == (3, "events_unreadable")


def test_one_failing_calendar_does_not_hide_the_other(server, adapter):
    server.put("dentist", DENTIST)
    server.calendars["/me/work/"] = {}
    server.status["/me/work/"] = 500
    snapshot = adapter.read(START, END)
    assert [o.uid for o in snapshot.occurrences] == ["dentist"]
    assert snapshot.error_code == "poll_failed"


@pytest.mark.parametrize(
    "rule",
    [
        "RRULE:FREQ=SECONDLY",
        "RRULE:FREQ=MINUTELY",
        "RRULE:FREQ=HOURLY",
        "RRULE:FREQ=DAILY;INTERVAL=0",
        "RRULE:FREQ=DAILY;BYSECOND=0,1,2",
        "RRULE:FREQ=DAILY;BYHOUR=1,2,3,4,5;BYMINUTE=0,10,20,30,40",
        "RRULE:FREQ=DAILY\nRRULE:FREQ=WEEKLY",
        "RRULE:FREQ=DAILY\nDURATION:P36500D",
    ],
)
def test_a_repeat_rule_that_could_hang_the_poll_is_refused(server, adapter, monkeypatch, rule):
    """Anyone can send one in an invitation."""
    monkeypatch.setattr(
        "recurring_ical_events.of", lambda *a, **k: pytest.fail("given to the library")
    )
    server.put("bomb", f"UID:bomb\nSUMMARY:Bomb\nDTSTART:20260301T000000Z\n{rule}")
    server.put("dentist", DENTIST)
    snapshot = adapter.read(START, END)
    assert [o.uid for o in snapshot.occurrences] == ["dentist"]
    assert snapshot.unreadable == 1


def test_a_repeating_event_from_before_1900_is_refused(server, adapter):
    server.put("old", "UID:old\nSUMMARY:Old\nDTSTART:00010101T000000Z\n" + EVERY_HOUR)
    assert adapter.read(START, END).unreadable == 1


def test_an_event_in_two_calendars_is_one_event(server, adapter):
    server.put("dentist", DENTIST)
    server.calendars["/me/work/"] = {"/me/work/d.ics": _caldav_server.ics(DENTIST)}
    assert len(adapter.read(START, END).occurrences) == 1


EVERY_HOUR = "RRULE:FREQ=DAILY;BYHOUR=" + ",".join(map(str, range(24)))


def test_a_flood_of_events_is_capped(server, adapter, monkeypatch):
    monkeypatch.setattr(ical_events, "MAX_OCCURRENCES", 3)
    server.put("often", "UID:o\nSUMMARY:Often\nDTSTART:20260301T000000Z\n" + EVERY_HOUR)
    found = adapter.read(START, END).occurrences
    assert [_local(o) for o in found] == ["02 00:00", "02 01:00", "02 02:00"]


def test_a_refused_login_is_a_credential_problem(server, adapter, caplog):
    for path in ("/", "/me/"):
        server.status[path] = 401
    assert adapter.read(START, END).error_code == "credential"
    assert adapter.ping() is False
    assert "pw-secret" not in caplog.text


def test_an_unreachable_server_is_a_network_problem(adapter, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger="adapters.calendar_adapter")
    monkeypatch.setattr(
        calendar_adapter.caldav_credentials,
        "load_connection",
        lambda _uid: CaldavConnection("http://u:pw-secret@127.0.0.1:9/", "u", "pw-secret"),
    )
    assert adapter.read(START, END).error_code == "network"
    assert adapter.poll() == []
    ours = [r.getMessage() for r in caplog.records if r.name == "adapters.calendar_adapter"]
    assert ours and "pw-secret" not in " ".join(ours)


# ---- recheck: only a clear answer may remove an event ----


def _recheck(adapter, occ):
    return adapter.recheck(occ.object_url, occ.uid, occ.occurrence, START, END)


@pytest.fixture
def dentist(server, adapter):
    server.put("dentist", DENTIST)
    return adapter.read(START, END).occurrences[0]


def test_recheck_a_deleted_event_is_gone(server, adapter, dentist):
    server.remove("dentist")
    assert _recheck(adapter, dentist).state == "gone"


def test_recheck_finds_an_event_that_moved_out_of_the_window(server, adapter, dentist):
    server.put("dentist", DENTIST.replace("20260302", "20260312"))
    assert adapter.read(START, END).occurrences == ()
    answer = _recheck(adapter, dentist)
    assert (answer.state, _local(answer.occurrence)) == ("found", "12 14:00")


def test_recheck_a_cancelled_event_is_gone(server, adapter, dentist):
    server.put("dentist", DENTIST.rstrip() + "\n    STATUS:CANCELLED\n")
    assert _recheck(adapter, dentist).state == "gone"


def test_recheck_a_date_taken_out_of_a_series_is_gone(server, adapter):
    server.put("standup", STANDUP)
    [occ] = adapter.read(START, END).occurrences
    assert _recheck(adapter, occ).state == "found"
    without = STANDUP.rstrip() + "\n    EXDATE;TZID=Australia/Brisbane:20260302T090000\n"
    server.put("standup", without)
    assert adapter.read(START, END).occurrences == ()
    assert _recheck(adapter, occ).state == "gone"


CHANGED = """
    UID:standup
    SUMMARY:Standup
    RECURRENCE-ID;TZID=Australia/Brisbane:20260302T090000
    DTSTART;TZID=Australia/Brisbane:20260312T110000
"""


def _put_changed(server, separate, changed):
    if separate:
        server.put("a-changed-date", changed)  # sorts before the series
    else:
        server.put("standup", STANDUP + "---" + changed)


@pytest.mark.parametrize("separate", [False, True])
def test_recheck_a_date_moved_out_of_the_window_has_its_new_time(server, adapter, separate):
    server.put("standup", STANDUP)
    [occ] = adapter.read(START, END).occurrences
    _put_changed(server, separate, CHANGED)
    assert adapter.read(START, END).occurrences == ()
    answer = _recheck(adapter, occ)
    assert (answer.state, _local(answer.occurrence)) == ("found", "12 11:00")
    assert answer.occurrence.occurrence == occ.occurrence


@pytest.mark.parametrize("separate", [False, True])
def test_recheck_a_cancelled_date_is_gone(server, adapter, separate):
    server.put("standup", STANDUP)
    [occ] = adapter.read(START, END).occurrences
    _put_changed(server, separate, CHANGED.rstrip() + "\n    STATUS:CANCELLED\n")
    assert adapter.read(START, END).occurrences == ()
    assert _recheck(adapter, occ).state == "gone"


def test_an_occurrence_is_asked_for_at_the_series_not_at_a_changed_date(server, adapter):
    server.home["/me/home/a-changed-date.ics"] = _caldav_server.ics(CHANGED)
    server.put("standup", STANDUP)
    found = adapter.read(START, START + timedelta(days=9)).occurrences
    assert {o.object_url for o in found} == {f"{server.url}me/home/standup.ics"}


def test_recheck_needs_an_answer_from_every_object_of_a_series(server, adapter):
    server.put("standup", STANDUP)
    [occ] = adapter.read(START, END).occurrences
    _put_changed(server, True, CHANGED)
    adapter.read(START, END)
    server.status["/me/home/a-changed-date.ics"] = 500
    assert _recheck(adapter, occ).state == "unknown"


@pytest.mark.parametrize("status", [401, 403, 500, 503])
def test_recheck_an_error_is_not_an_answer(server, adapter, dentist, status):
    server.status["/me/home/dentist.ics"] = status
    assert _recheck(adapter, dentist).state == "unknown"


@pytest.mark.parametrize("text", ["<html>Sign in</html>", "", "BEGIN:VCALENDAR\r\nBEGIN:VEV"])
def test_recheck_something_else_than_the_event_is_not_an_answer(server, adapter, dentist, text):
    server.home["/me/home/dentist.ics"] = text
    assert _recheck(adapter, dentist).state == "unknown"


def test_recheck_sends_the_login_only_to_the_calendars_own_server(server, adapter, dentist):
    with _caldav_server.running() as other:
        answer = adapter.recheck(f"{other.url}me/home/x.ics", "dentist", "", START, END)
        assert answer.state == "unknown"
        assert other.requests == []
