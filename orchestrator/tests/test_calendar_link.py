# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A calendar read by its private link, from a real web server on localhost."""

import logging
import time
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from zoneinfo import ZoneInfo

import httpx
import pytest
from adapters import calendar_link
from adapters.calendar_link import CalendarLinkAdapter
from adapters.calendar_link import normalise
from models.signals import SourceConfig
from services.point_ids import caldav_signal_id
from tests._caldav_server import ics

from services import ical_events
from services import online_activity
from services import outbound_http_url
from services import outbound_signal_fetch
from tests import _ics_server

BRISBANE = ZoneInfo("Australia/Brisbane")
# Monday 2 March 2026, midnight in Brisbane (UTC+10 all year), for one day.
START = datetime(2026, 3, 2, tzinfo=BRISBANE).astimezone(timezone.utc)
END = START + timedelta(days=1)


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(online_activity, "_saved_zone", lambda _uid: BRISBANE)
    with _ics_server.running() as fake:
        yield fake


@pytest.fixture
def debug_logs():
    """The app's own log setup, before pytest attaches the handler of the test itself."""
    import logging_config

    logging_config.configure_logging()


def _source():
    return SourceConfig(
        id="cal-1",
        name="Calendar",
        source_type="caldav",
        url="",
        category="calendar",
        active=True,
        poll_interval=3600,
        extraction_method="calendar_link",
        css_selector_override=None,
        last_polled_at=None,
        last_signal_at=None,
        user_id="alice",
    )


def _adapter(link):
    return CalendarLinkAdapter(_source(), link)


def _local(occ):
    return occ.starts_at.astimezone(BRISBANE).strftime("%d %H:%M")


def _event(uid="dentist", title="Dentist", at="20260302T140000", extra=""):
    return f"UID:{uid}\nSUMMARY:{title}\nDTSTART;TZID=Australia/Brisbane:{at}\n{extra}"


def _read(server, body, start=START, end=END):
    server.publish(ics(body))
    return _adapter(server.link).read(start, end)


def test_an_event_becomes_an_occurrence_and_a_signal(server):
    server.publish(
        ics(_event(extra="LOCATION:12 High St")).replace(
            "VERSION:2.0", "VERSION:2.0\r\nX-WR-CALNAME:Family\\, ours"
        )
    )
    reader = _adapter(server.link)
    snapshot = reader.read(START, END)

    assert snapshot.error_code is None
    assert snapshot.names == ("Family, ours",)
    [occ] = snapshot.occurrences
    assert (occ.title, occ.location, _local(occ), occ.object_url) == (
        "Dentist",
        "12 High St",
        "02 14:00",
        "",
    )
    signal = reader.to_signal(occ, snapshot.zone)
    assert signal.signal_id == caldav_signal_id("alice", "dentist")
    assert signal.source_id == "cal-1" and signal.url == ""


def test_a_series_with_a_moved_date_and_a_cancelled_date(server):
    weekly = _event("standup", "Standup", "20260105T090000", "RRULE:FREQ=WEEKLY;BYDAY=MO")
    moved = _event(
        "standup",
        "Standup later",
        "20260302T110000",
        "RECURRENCE-ID;TZID=Australia/Brisbane:20260302T090000",
    )
    assert [(o.title, _local(o)) for o in _read(server, f"{weekly}\n---\n{moved}").occurrences] == [
        ("Standup later", "02 11:00")
    ]
    cancelled = moved + "\nSTATUS:CANCELLED"
    assert _read(server, f"{weekly}\n---\n{cancelled}").occurrences == ()


def test_a_whole_day_a_floating_time_and_a_windows_zone(server):
    body = "\n---\n".join(
        [
            "UID:day\nSUMMARY:Holiday\nDTSTART;VALUE=DATE:20260302",
            "UID:float\nSUMMARY:Floating\nDTSTART:20260302T080000",
            "UID:win\nSUMMARY:Call\nDTSTART;TZID=W. Europe Standard Time:20260302T100000",
        ]
    )
    found = {o.title: o for o in _read(server, body).occurrences}

    assert found["Holiday"].all_day and _local(found["Holiday"]) == "02 00:00"
    assert _local(found["Floating"]) == "02 08:00"
    assert found["Call"].starts_at == datetime(2026, 3, 2, 9, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("link", "address"),
    [
        ("webcal://cal.example/a.ics", "https://cal.example/a.ics"),
        ("WEBCALS://cal.example/a.ics", "https://cal.example/a.ics"),
        (" https://cal.example/a.ics ", "https://cal.example/a.ics"),
        ("ftp://cal.example/a.ics", None),
        ("cal.example/a.ics", None),
    ],
)
def test_webcal_is_https_and_nothing_else_is_taken(link, address):
    assert normalise(link) == address


def test_an_empty_calendar_is_a_calendar(server):
    server.publish("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n")
    snapshot = _adapter(server.link).read(START, END)
    assert (snapshot.error_code, snapshot.occurrences) == (None, ())


def test_one_broken_event_does_not_hide_the_others(server):
    broken = "UID:bad\nSUMMARY:Bad\nDTSTART:garbage"
    no_start = "UID:none\nSUMMARY:No start"
    snapshot = _read(server, f"{broken}\n---\n{no_start}\n---\n{_event()}")

    assert [o.title for o in snapshot.occurrences] == ["Dentist"]
    assert (snapshot.unreadable, snapshot.error_code) == (2, "events_unreadable")


def test_events_without_a_uid_stay_apart(server):
    body = "\n---\n".join(
        f"SUMMARY:{title}\nDTSTART:20260302T0{hour}0000" for title, hour in zip("abc", (1, 2, 3))
    )
    first = _read(server, body).occurrences
    again = _read(server, body).occurrences

    assert [o.title for o in first] == ["a", "b", "c"]
    assert len({o.uid for o in first}) == 3
    assert [o.uid for o in first] == [o.uid for o in again]


# ---- failures, and what must never show ----


def _cut_off(server):
    server.publish(ics(_event())[:80])


def _web_page(server):
    server.publish("<!doctype html><html><body>Sign in</body></html>")


def _status(code):
    return lambda server: server.status.__setitem__(_ics_server.PATH, code)


def _too_large(server):
    server.publish(ics(_event()) + "X" * 5000)


def _nothing_listens(server):
    server.port = 9
    server.url = "http://127.0.0.1:9"


def _loop(server):
    server.location[_ics_server.PATH] = server.link


def _bad_redirect(server):
    server.location[_ics_server.PATH] = f"http://[{_ics_server.SECRET}"


def _metadata(server):
    server.url = "http://169.254.169.254"


def _wrong_scheme(server):
    server.url = f"ftp://{_ics_server.SECRET}.example"


FAILURES = [
    (_cut_off, "not_a_calendar"),
    (_web_page, "not_a_calendar"),
    (_status(401), "link_gone"),
    (_status(403), "link_gone"),
    (_status(404), "link_gone"),
    (_status(410), "link_gone"),
    (_status(500), "network"),
    (_status(204), "network"),
    (_too_large, "too_large"),
    (_nothing_listens, "network"),
    (_loop, "network"),
    (_bad_redirect, "network"),
    (_metadata, "address_refused"),
    (_wrong_scheme, "address_refused"),
]


@pytest.mark.parametrize(("break_it", "code"), FAILURES)
def test_each_failure_has_its_code_and_never_shows_the_link(
    debug_logs, server, monkeypatch, caplog, break_it, code
):
    monkeypatch.setattr(outbound_signal_fetch, "FEED_MAX_BYTES", 2000)
    server.publish(ics(_event()))
    break_it(server)
    reader = _adapter(server.link)

    with caplog.at_level(logging.DEBUG):
        snapshot = reader.read(START, END)

    assert (snapshot.error_code, snapshot.occurrences) == (code, ())
    assert caplog.records
    assert _ics_server.SECRET not in caplog.text
    assert "/calendar/ical" not in caplog.text
    assert reader.recheck("", "dentist", "", START, END).state == "unknown"


@pytest.mark.parametrize(
    ("module", "name"),
    [(calendar_link, "fetch_private"), (outbound_signal_fetch, "_read_checked")],
)
def test_an_unforeseen_download_error_that_quotes_the_link_is_not_repeated(
    debug_logs, server, monkeypatch, caplog, module, name
):
    def fails(url, *args, **kwargs):
        raise ValueError(f"bad address {url}")

    monkeypatch.setattr(module, name, fails)

    with caplog.at_level(logging.DEBUG):
        snapshot = _adapter(server.link).read(START, END)

    assert snapshot.error_code == "network"
    assert caplog.records
    assert _ics_server.SECRET not in caplog.text


def test_a_successful_read_does_not_log_the_link_either(debug_logs, server, caplog):
    with caplog.at_level(logging.DEBUG):
        assert _read(server, _event()).error_code is None
    assert _ics_server.SECRET not in caplog.text


def test_a_refusal_carries_no_address(server):
    with pytest.raises(outbound_signal_fetch.OutboundURLBlocked) as refused:
        outbound_signal_fetch.fetch_private(f"ftp://host/{_ics_server.SECRET}", allow_home=True)
    assert _ics_server.SECRET not in str(refused.value)
    assert refused.value.__cause__ is None and refused.value.__suppress_context__


def test_a_redirect_from_the_internet_to_home_is_refused(server, monkeypatch):
    monkeypatch.setattr(
        outbound_http_url,
        "_resolved_ips",
        lambda host: ["127.0.0.1" if host == "outside.test" else "192.168.1.9"],
    )
    monkeypatch.setattr(outbound_signal_fetch, "_on_the_internet", lambda ip: ip == "127.0.0.1")
    monkeypatch.setattr(outbound_signal_fetch.urllib.request, "getproxies", dict)
    server.location[_ics_server.PATH] = f"http://home.test/{_ics_server.SECRET}"

    link = f"http://outside.test:{server.port}{_ics_server.PATH}"
    assert _adapter(link).read(START, END).error_code == "leads_home"
    assert server.requests == [_ics_server.PATH]


def test_a_redirect_is_followed(server):
    server.publish(ics(_event()), "/moved.ics")
    server.location[_ics_server.PATH] = "/moved.ics"
    assert [o.title for o in _adapter(server.link).read(START, END).occurrences] == ["Dentist"]


# ---- recheck ----


def test_recheck_answers_from_the_file_of_the_last_read(server):
    reader = _adapter(server.link)
    assert reader.recheck("", "dentist", "", START, END).state == "unknown"

    server.publish(ics(_event(at="20260310T140000")))  # moved out of the window
    assert reader.read(START, END).occurrences == ()
    moved = reader.recheck("", "dentist", "", START, END)
    assert (moved.state, _local(moved.occurrence)) == ("found", "10 14:00")
    assert reader.recheck("", "other", "", START, END).state == "gone"

    server.publish(ics(_event(at="20260302T160000")))
    reader.read(START, END)
    assert _local(reader.recheck("", "dentist", "", START, END).occurrence) == "02 16:00"


def test_recheck_of_an_unreadable_event_is_unknown(server):
    server.publish(ics("UID:dentist\nSUMMARY:x\nDTSTART:garbage"))
    reader = _adapter(server.link)
    reader.read(START, END)
    assert reader.recheck("", "dentist", "", START, END).state == "unknown"


def test_recheck_of_a_cancelled_date_of_a_series_is_gone(server):
    weekly = _event("standup", "Standup", "20260105T090000", "RRULE:FREQ=WEEKLY;BYDAY=MO")
    server.publish(ics(weekly))
    reader = _adapter(server.link)
    [occ] = reader.read(START, END).occurrences
    cancelled = _event(
        "standup",
        "Standup",
        "20260302T090000",
        "RECURRENCE-ID;TZID=Australia/Brisbane:20260302T090000\nSTATUS:CANCELLED",
    )
    server.publish(ics(f"{weekly}\n---\n{cancelled}"))
    reader.read(START, END)
    assert reader.recheck("", "standup", occ.occurrence, START, END).state == "gone"


def test_a_large_calendar_is_read_in_time(server):
    events = [
        f"UID:one{i}\nSUMMARY:One {i}\nDTSTART:2025{1 + i % 12:02d}{1 + i % 28:02d}T100000Z"
        for i in range(3000)
    ] + [
        f"UID:series{i}\nSUMMARY:Series {i}\nDTSTART:20250106T{i % 24:02d}0000Z\n"
        "RRULE:FREQ=WEEKLY;BYDAY=MO"
        for i in range(200)
    ]
    server.publish(ics("\n---\n".join(events)))

    started = time.monotonic()
    snapshot = _adapter(server.link).read(START, END)

    assert time.monotonic() - started < 5
    assert snapshot.error_code is None and len(snapshot.occurrences) == 100


@pytest.mark.parametrize(
    ("charset", "sent_as"),
    [
        ("punycode", "utf-8"),
        ("idna", "utf-8"),
        ("iso-8859-1", "iso-8859-1"),
        ("windows-1252", "cp1252"),
        ("utf-16", "utf-16"),
        ("gb18030", "gb18030"),
    ],
)
def test_the_server_does_not_pick_an_unusual_text_encoding(monkeypatch, charset, sent_as):
    """Some of Python's codecs take for ever on a long body."""
    answer = httpx.Response(
        200,
        headers={"Content-Type": f"text/calendar; charset={charset}"},
        stream=httpx.ByteStream("Café".encode(sent_as)),
    )
    monkeypatch.setattr(
        outbound_signal_fetch, "_feed_transport", lambda: httpx.MockTransport(lambda _r: answer)
    )
    assert (
        outbound_signal_fetch.fetch_from("http://127.0.0.1/x.ics", timeout=5, allow_home=True).text
        == "Café"
    )


def test_events_that_shared_a_uid_are_unknown_while_one_of_them_cannot_be_read(server):
    end = END + timedelta(days=2)
    other = _event(uid="x", at="20260303T140000")
    reader = _adapter(server.link)
    server.publish(ics("\n---\n".join([_event(uid="x"), other])))
    own = [o.uid for o in reader.read(START, end).occurrences]
    server.publish(ics("\n---\n".join([_event(uid="x", extra="DURATION:junk"), other])))

    reader.read(START, end)

    assert [reader.recheck("", uid, "", START, end).state for uid in own] == ["unknown"] * 2


def test_an_event_there_was_no_time_for_is_unknown_not_gone(server, monkeypatch):
    server.publish(ics(_event()))
    monkeypatch.setattr(ical_events, "EXPAND_SECONDS", 0)
    reader = _adapter(server.link)

    snapshot = reader.read(START, END)

    assert (snapshot.occurrences, snapshot.unreadable) == ((), 1)
    assert snapshot.error_code == "events_unreadable"
    assert reader.recheck("", "dentist", "", START, END).state == "unknown"
