# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Today's appointments, read live from the calendar (LUM-1201). The mail, note and document
readers run on a real Postgres in ``integration/test_agent_brief_live.py``."""

from __future__ import annotations

import itertools
from datetime import date
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from adapters import calendar_adapter
from services.caldav_credentials import CaldavConnection
from services.connector_credentials import CredentialUnavailable
from services.day_facts import date_needles
from services.day_facts import dates_in
from services.day_facts import events
from services.document_scope import VisibleDocument

import config
from services import calendars
from services import connector_credentials as ccs
from services import day_facts
from services import online_activity
from tests import _caldav_server
from tests import _ics_server

BRISBANE = ZoneInfo("Australia/Brisbane")
BERLIN = ZoneInfo("Europe/Berlin")
START = datetime(2026, 12, 24, 0, 0, tzinfo=BRISBANE)
END = datetime(2026, 12, 26, 0, 0, tzinfo=BRISBANE)


@pytest.fixture
def server():
    with _caldav_server.running() as fake:
        yield fake


@pytest.fixture
def calendar(server, monkeypatch, mock_metadata_store):
    """A member with one calendar source and no saved zone."""
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(online_activity, "_saved_zone", lambda _uid: None)
    monkeypatch.setattr(
        calendar_adapter.caldav_credentials,
        "load_connection",
        lambda _uid: CaldavConnection(base_url=server.url, username="u", password="pw"),
    )
    row = {
        "id": "cal-1",
        "name": "C",
        "url": "",
        "category": "calendar",
        "poll_interval": 60,
        "extraction_method": "caldav",
    }
    sources = [row]
    monkeypatch.setattr(
        mock_metadata_store,
        "fetch_all",
        lambda query, params=None: list(sources) if "FROM sources" in query else [],
    )
    return sources


def _event(uid, start, end="", summary=None, extra=""):
    lines = [f"UID:{uid}", f"SUMMARY:{summary or uid}", f"DTSTART{start}"]
    if end:
        lines.append(f"DTEND{end}")
    return "\n".join([*lines, extra])


def _day(name, day):
    return _event(name, f";VALUE=DATE:202612{day}", f";VALUE=DATE:202612{int(day) + 1}")


def _timed(uid, stamp, **kwargs):
    return _event(uid, f";TZID=Australia/Brisbane:{stamp}", "", **kwargs)


def test_a_whole_day_event_is_on_its_day_in_the_zone_asked_for(server, calendar):
    server.put("holiday", _day("holiday", "24"))

    found, incomplete = events("anna", start=START, end=END, zone=BRISBANE)

    assert [(f.title, f.when, f.text) for f in found] == [
        ("holiday", "Thursday 24 December 2026", "")
    ]
    assert found[0].day == date(2026, 12, 24)
    assert incomplete is False


def test_without_a_zone_the_adapter_still_reads_with_the_members_own(server, calendar):
    server.put("holiday", _day("holiday", "24"))
    adapter = calendar_adapter.CalendarAdapter(calendars.active_sources("anna")[0])
    snapshot = adapter.read(START, END)

    assert snapshot.zone.key == "UTC"
    assert snapshot.occurrences[0].starts_at.isoformat() == "2026-12-24T00:00:00+00:00"


def test_a_timed_event_has_its_time_and_place(server, calendar):
    server.put("dentist", _timed("dentist", "20261225T153000", extra="LOCATION:12 High St"))

    [found], _ = events("anna", start=START, end=END, zone=BRISBANE)

    assert (found.kind, found.when, found.text) == (
        "event",
        "Friday 25 December 2026, 15:30",
        "12 High St",
    )


def test_a_time_on_the_day_the_clocks_change_is_local(server, calendar):
    server.put("lunch", _event("lunch", ":20261025T110000Z"))

    [found], _ = events(
        "anna",
        start=datetime(2026, 10, 25, 0, 0, tzinfo=BERLIN),
        end=datetime(2026, 10, 27, 0, 0, tzinfo=BERLIN),
        zone=BERLIN,
    )

    assert found.when == "Sunday 25 October 2026, 12:00"


def test_several_days_say_from_when_to_when(server, calendar):
    server.put("trip", _event("trip", ";VALUE=DATE:20261224", ";VALUE=DATE:20261227"))
    [found], _ = events("anna", start=START, end=END, zone=BRISBANE)
    assert found.when == "Thursday 24 December 2026 to Saturday 26 December 2026"


def test_two_dates_of_a_weekly_event_are_two_events(server, calendar):
    server.put(
        "swim",
        _event(
            "swim",
            ";TZID=Australia/Brisbane:20261203T170000",
            ";TZID=Australia/Brisbane:20261203T180000",
            extra="RRULE:FREQ=DAILY;COUNT=60",
        ),
    )

    found, _ = events("anna", start=START, end=END, zone=BRISBANE)

    assert len(found) == 2 and len({f.ref for f in found}) == 2


def test_more_than_the_limit_are_counted_on_the_last_one(server, calendar):
    for i in range(5):
        server.put(f"e{i}", _timed(f"e{i}", f"20261225T1{i}0000"))

    found, _ = events("anna", start=START, end=END, zone=BRISBANE, limit=3)

    assert [f.title for f in found] == ["e0", "e1", "e2"]
    assert [f.text for f in found] == ["", "", "(and 2 more)"]


def test_events_and_a_read_error_both_come_back(server, calendar):
    server.put("good", _timed("good", "20261225T100000"))
    server.put("bad", "UID:bad\nSUMMARY:x\nDTSTART:not-a-date")

    found, incomplete = events("anna", start=START, end=END, zone=BRISBANE)

    assert [f.title for f in found] == ["good"] and incomplete is True


def test_a_member_without_a_calendar_has_none(calendar):
    calendar.clear()
    assert events("anna", start=START, end=END, zone=BRISBANE) is None


def test_a_login_that_cannot_be_read_is_not_no_calendar(calendar, monkeypatch):
    def unreadable(_uid):
        raise CredentialUnavailable("sealed")

    monkeypatch.setattr(calendar_adapter.caldav_credentials, "load_connection", unreadable)

    assert events("anna", start=START, end=END, zone=BRISBANE) == ([], True)


def test_the_count_stands_before_the_place(server, calendar):
    server.put("a", _timed("a", "20261225T100000", extra="LOCATION:12 High St"))
    server.put("b", _timed("b", "20261225T110000"))

    [found], _ = events("anna", start=START, end=END, zone=BRISBANE, limit=1)

    assert found.text == "(and 1 more) 12 High St"


@pytest.mark.parametrize(
    "end, when",
    [
        (
            "20261226T020000",
            "Friday 25 December 2026, 22:00 to Saturday 26 December 2026, 02:00",
        ),
        ("20261226T000000", "Friday 25 December 2026, 22:00"),  # ends at midnight
        ("20261225T233000", "Friday 25 December 2026, 22:00"),
    ],
)
def test_a_timed_event_that_ends_on_a_later_day_names_its_end(server, calendar, end, when):
    server.put(
        "party",
        _event(
            "party",
            ";TZID=Australia/Brisbane:20261225T220000",
            f";TZID=Australia/Brisbane:{end}",
        ),
    )

    [found], _ = events("anna", start=START, end=END, zone=BRISBANE)

    assert found.when == when


# ---- several calendars ----


def _second_calendar(calendar, monkeypatch, link):
    """A calendar by link beside the old one; ``link`` None means its credential is gone."""
    calendar.append(dict(calendar[0], id="cal-2", extraction_method="calendar_link"))
    payload = None if link is None else {"kind": "link", "link": link}
    monkeypatch.setattr(ccs, "get_payload", lambda *_a, **_k: payload)


def test_two_calendars_are_joined_sorted_and_cut_after_joining(server, calendar, monkeypatch):
    server.put("late", _timed("late", "20261225T180000"))
    server.put("both", _timed("both", "20261225T100000"))
    with _ics_server.running() as web:
        web.publish(
            _caldav_server.ics(
                f"{_timed('early', '20261225T080000')}\n---\n{_timed('both', '20261225T100000')}"
            )
        )
        _second_calendar(calendar, monkeypatch, web.link)

        found, incomplete = events("anna", start=START, end=END, zone=BRISBANE)
        assert ([f.title for f in found], incomplete) == (["early", "both", "late"], False)

        found, _ = events("anna", start=START, end=END, zone=BRISBANE, limit=2)
        assert [f.title for f in found] == ["early", "both"]
        assert found[-1].text == "(and 1 more)"


def test_one_broken_calendar_makes_the_list_incomplete(server, calendar, monkeypatch):
    server.put("good", _timed("good", "20261225T100000"))
    _second_calendar(calendar, monkeypatch, None)

    found, incomplete = events("anna", start=START, end=END, zone=BRISBANE)

    assert [f.title for f in found] == ["good"] and incomplete is True


def test_a_calendar_that_cannot_be_built_does_not_stop_the_others(server, calendar, monkeypatch):
    server.put("good", _timed("good", "20261225T100000"))
    calendar.append(dict(calendar[0], id="cal-2"))
    real = calendars.reader_for

    def reader_for(source):
        if source.id == "cal-2":
            raise RuntimeError("boom")
        return real(source)

    monkeypatch.setattr(calendars, "reader_for", reader_for)

    found, incomplete = events("anna", start=START, end=END, zone=BRISBANE)

    assert [f.title for f in found] == ["good"] and incomplete is True


# ---- dates in documents and notes ----


def _days(text):
    return [str(when) for when, _start, _end in dates_in(text)]


@pytest.mark.parametrize(
    "written",
    [
        "29 December 2026",
        "29\nDecember\u00a02026",
        "29th of December, 2026",
        "29. Dezember 2026",
        "29 Dec. 2026",
        "29 DEC 2026",
        "December 29, 2026",
        "Dec. 29th 2026",
        "29.12.2026",
        "29.12.26",
        "29/12/2026",
        "29/12/26",
        "29-12-2026",
        "2026-12-29",
        "12/29/2026",
    ],
)
def test_each_way_of_writing_a_date_is_read(written):
    assert _days(f"Due: {written}.") == ["2026-12-29"]


def test_umlauts_and_the_day_comes_first_in_numbers():
    assert _days("3. MÄRZ 2027 und 4. Jänner 2027") == ["2027-03-03", "2027-01-04"]
    assert _days("05/06/2026") == ["2026-06-05"]


@pytest.mark.parametrize(
    "text",
    ["129.12.2026", "29.12.20261", "31.02.2026", "29 December", "29.12.", "20 December 20267"],
)
def test_what_is_no_date(text):
    assert _days(text) == []


@pytest.mark.parametrize("first", [date(2026, 12, 23), date(2026, 12, 28), date(2027, 4, 28)])
def test_every_way_of_writing_a_date_of_the_window_holds_a_needle(first):
    needles = date_needles(first, first + timedelta(days=7))
    for when in (first + timedelta(days=i) for i in range(8)):
        d, m, y = when.day, when.month, when.year
        for written in (
            when.strftime("%d %B %Y"),
            when.strftime("%d %b %Y").upper(),
            when.strftime("%B %d, %Y").lower(),
            f"{d}.{m}.{y}",
            f"{d:02d}.{m:02d}.{y % 100}",
            f"{d}/{m}/{y}",
            f"{d:02d}/{m:02d}/{y}",
            f"{d:02d}-{m:02d}-{y}",
            when.isoformat(),
        ):
            assert any(n in written for n in needles), written


@pytest.mark.parametrize("place", ["start", "middle", "end"])
def test_the_passage_holds_its_date_wherever_it_stands(place):
    words = "Some tariff words of the supplier. " * 40
    due = "Due date: 29 December 2026."
    text = {"start": f"{due} {words}", "middle": f"{words}{due} {words}", "end": f"{words}{due}"}
    today = date(2026, 12, 23)

    _soonest, day, passage = day_facts._passage(
        day_facts._dated(text[place], today, today + timedelta(days=7)), today
    )

    assert day == date(2026, 12, 29)
    assert due.rstrip(".") in passage and 150 < len(passage) <= 280
    # Cut between words.
    assert f" {passage} " in f" {' '.join(text[place].split())} "


def _read(*texts, today=date(2026, 12, 23)):
    hits = [h for t in texts for h in day_facts._dated(t, today, today + timedelta(days=7))]
    return day_facts._passage(hits, today)


def test_several_dates_give_no_day_and_the_passage_shows_them():
    filler = "Words of the supplier. " * 30
    soonest, day, passage = _read(
        f"Letter of 23.12.2026. {filler} Pay by 29.12.2026. {filler} Or see 30.12.2026."
    )

    assert (soonest, day) == (date(2026, 12, 29), None)
    assert all(d in passage for d in ("23.12.2026", "29.12.2026", "30.12.2026"))
    assert len(passage) <= 280


def test_four_days_of_a_document_are_all_shown():
    filler = "Words of the supplier. " * 30
    days = ("24.12.2026", "26.12.2026", "28.12.2026", "30.12.2026")

    _soonest, day, passage = _read(filler.join(f"On {d} we call. " for d in days))

    assert day is None and all(d in passage for d in days) and len(passage) <= 280


def test_a_later_mention_of_the_same_date_is_shown_too():
    filler = "Words of the supplier. " * 30
    head = "Riverbend Water, statement for 29.12.2026."
    due = "Amount due: 184.20 dollars by 29.12.2026."

    soonest, day, passage = _read(f"{head} {filler}", f"{filler} {due} {filler}")

    assert soonest == day == date(2026, 12, 29)
    assert head in passage and due in passage and len(passage) <= 280
    # The same words again (chunks overlap) are not.
    assert _read(f"{filler} {due} {filler}", f"{filler} {due} {filler}")[2].count(due) == 1


def test_the_chunks_of_a_document_are_read_in_their_order(monkeypatch):
    """The store gives points by id."""
    filler = "Words of the supplier. " * 30
    points = [
        {"file_path": "/a.pdf", "chunk_index": i, "text": f"{mark} 29.12.2026. {filler}"}
        for i, mark in ((2, "Third"), (0, "First"), (1, "Second"))
    ]
    doc = VisibleDocument(7, "/a.pdf", "personal", "anna", 3, "a.pdf", "pdf")
    store = SimpleNamespace(find_text=lambda *a, **k: points)
    monkeypatch.setattr(config, "get_vector_store", lambda: store)
    monkeypatch.setattr(
        day_facts, "documents_of", lambda user, keys: (dict.fromkeys(keys, doc), {})
    )
    monkeypatch.setattr(day_facts, "without_mail", list)
    monkeypatch.setattr(day_facts, "visible_qdrant_filter", lambda user: {})

    [(_soonest, found, _updated)] = day_facts._due_documents(
        "anna", [".12."], date(2026, 12, 23), date(2026, 12, 30)
    )

    marks = [found.passage.index(m) for m in ("First", "Second", "Third")]
    assert marks == sorted(marks)


def test_an_appointment_that_began_earlier_is_on_today(server, calendar):
    server.put("trip", _event("trip", ";VALUE=DATE:20261220", ";VALUE=DATE:20261227"))

    [found], _ = events("anna", start=START, end=END, zone=BRISBANE)

    assert found.day == date(2026, 12, 24)


@pytest.mark.parametrize("written", ["29. 12. 2026", "29-Dec-2026", "2026/12/29", "29. 12. 26"])
def test_further_ways_of_writing_a_date_are_read_by_the_reader(written):
    soonest, _day, passage = _read(f"Please pay by {written}.")

    assert soonest == date(2026, 12, 29) and written in passage


def _written(when):
    """``when`` in every way of writing that could be read."""
    d, m, y = when.day, when.month, when.year
    for name in (when.strftime("%B"), when.strftime("%b")):
        yield from (f"{d} {name} {y}", f"{d}-{name}-{y}", f"{name.upper()} {d}, {y}")
    for dd, mm in itertools.product((str(d), f"{d:02d}"), (str(m), f"{m:02d}")):
        for sep in (".", ". ", "/", "-"):
            for year in (str(y), f"{y % 100:02d}"):
                yield f"{dd}{sep}{mm}{sep}{year}"
                yield f"{mm}{sep}{dd}{sep}{year}"
        for sep in ("-", "/"):
            yield f"{y}{sep}{mm}{sep}{dd}"
            yield f"{y}{sep}{dd}{sep}{mm}"


def test_every_date_that_is_read_holds_a_needle_of_its_day():
    read = 0
    for offset in range(365):
        when = date(2027, 1, 1) + timedelta(days=offset)
        needles = date_needles(when, when)
        for written in _written(when):
            if any(found == when for found, _s, _e in dates_in(written)):
                read += 1
                assert any(n in written for n in needles), written
    assert read > 365 * 30


def test_a_store_that_cannot_search_text_fails_the_reader(monkeypatch):
    class NoTextSearch:
        pass

    monkeypatch.setattr(config, "get_vector_store", NoTextSearch)
    with pytest.raises(AttributeError):
        day_facts.due_soon("anna", today=date(2026, 12, 23))


def test_a_due_note_carries_the_days_it_was_written_and_changed(monkeypatch):
    utc = ZoneInfo("UTC")
    detail = SimpleNamespace(
        id="n1",
        title="Plumber",
        created_at=datetime(2026, 12, 21, 9, tzinfo=utc),
        updated_at=datetime(2026, 12, 22, 9, tzinfo=utc),
    )
    monkeypatch.setattr(config, "get_metadata_store", lambda: None)
    monkeypatch.setattr(day_facts, "member_timezone", lambda user_id: (utc, "UTC"))
    monkeypatch.setattr(
        day_facts.captures, "list_captures", lambda ms, **kw: ([SimpleNamespace(id="n1")], 1)
    )
    monkeypatch.setattr(day_facts.captures, "get_capture", lambda ms, **kw: detail)
    monkeypatch.setattr(day_facts, "note_body", lambda d: "Pay by 24 December 2026")

    items = day_facts._due_notes("anna", [], date(2026, 12, 23), date(2026, 12, 30), None)

    (_soonest, found, _updated), *_ = items
    assert (found.when, found.created) == ("Tuesday 22 December 2026", date(2026, 12, 21))
