# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Calendar files that are broken, odd or meant to stall the poll (LUM-37).

The ones that could keep Core busy for ever run in a process of their own with a time
limit, so that a regression fails here instead of hanging the whole test run.
"""

import subprocess
import sys
import textwrap
import time
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from adapters import calendar_link
from tests._caldav_server import ics

from services import ical_events

ORCHESTRATOR = Path(__file__).resolve().parents[1]
BRISBANE = ZoneInfo("Australia/Brisbane")
# Monday 2 March 2026, midnight in Brisbane (UTC+10 all year), for one day.
START = datetime(2026, 3, 2, tzinfo=BRISBANE).astimezone(timezone.utc)
END = START + timedelta(days=1)


def _zone(name="Custom", offset="+1000", rule="", part="STANDARD", extra=""):
    return "\r\n".join(
        [
            "BEGIN:VTIMEZONE",
            f"TZID:{name}",
            f"BEGIN:{part}",
            "DTSTART:19700101T000000",
            f"TZOFFSETFROM:{offset}",
            f"TZOFFSETTO:{offset}",
            *([rule] if rule else []),
            *([extra] if extra else []),
            f"END:{part}",
            "END:VTIMEZONE",
            "",
        ]
    )


def _file(*events, zones="", head=""):
    text = ics("\n---\n".join(events))
    return text.replace("BEGIN:VEVENT", f"{head}{zones}BEGIN:VEVENT", 1)


def _in_zone(name="Custom", uid="a", at="20260302T140000"):
    return f"UID:{uid}\nSUMMARY:{uid}\nDTSTART;TZID={name}:{at}"


def _read(text, start=START, end=END):
    file = calendar_link._parse_file(text)
    groups = {uid: [(e, "") for e in events] for uid, events in file.events.items()}
    occurrences, unreadable, _ = ical_events.expand_groups(groups, start, end, BRISBANE)
    return file, occurrences, unreadable


def _alone(code, *, seconds=60):
    """Run ``code`` in a new process; a hang fails the test."""
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        cwd=ORCHESTRATOR,
        capture_output=True,
        text=True,
        timeout=seconds,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout.strip().splitlines()[-1]


_HOSTILE_RULES = [
    "RRULE:FREQ=SECONDLY",
    "RRULE:FREQ=MINUTELY",
    "RRULE:FREQ=YEARLY;INTERVAL=0",
    "RRULE:FREQ=DAILY;INTERVAL=0",
    "RRULE:FREQ=YEARLY;BYHOUR=1,2",
    "RRULE:FREQ=YEARLY;BYMINUTE=1,2",
    "RRULE:FREQ=YEARLY;BYSECOND=1,2",
    "RRULE:FREQ=YEARLY;FREQ=SECONDLY",
    "EXRULE:FREQ=SECONDLY",
    # dateutil splits a line at U+2028, the iCalendar library doesn't.
    "TZNAME:x\u2028RRULE:FREQ=SECONDLY",
]


@pytest.mark.parametrize("rule", _HOSTILE_RULES)
def test_a_time_zone_that_would_never_end_is_refused(rule):
    text = _file(
        _in_zone(),
        zones=_zone(rule=rule),
    )
    out = _alone(
        f"""
        from datetime import timezone
        from services import ical_events
        try:
            for cal in ical_events.parse({text!r}):
                for event in cal.walk("VEVENT"):
                    event.start.astimezone(timezone.utc)
        except ValueError:
            print("refused")
        else:
            print("read")
        """
    )
    assert out == "refused"


def test_the_same_through_a_login():
    text = _file(
        _in_zone(),
        zones=_zone(rule="RRULE:FREQ=SECONDLY"),
    )
    out = _alone(
        f"""
        from datetime import datetime, timedelta, timezone
        from adapters.calendar_adapter import CalendarAdapter
        from models.signals import SourceConfig
        from services.caldav_credentials import CaldavConnection
        from tests import _caldav_server

        source = SourceConfig(id="c", name="c", source_type="caldav", url="", category="calendar",
            active=True, poll_interval=3600, extraction_method="caldav",
            css_selector_override=None, last_polled_at=None, last_signal_at=None, user_id="u")
        with _caldav_server.running() as server:
            server.home["/me/home/a.ics"] = {text!r}
            server.put("fine", "UID:fine\\nSUMMARY:Fine\\nDTSTART:20260302T000000Z")
            reader = CalendarAdapter(source, CaldavConnection(server.url, "u", "p"))
            start = datetime(2026, 3, 1, 12, tzinfo=timezone.utc)
            got = reader.read(start, start + timedelta(days=2), zone=timezone.utc)
            again = reader.recheck(server.url + "/me/home/a.ics", "a", "", start,
                                   start + timedelta(days=2))
        print([o.uid for o in got.occurrences], got.unreadable, again.state)
        """
    )
    assert out == "['fine'] 1 unknown"


def test_a_real_time_zone_definition_is_read():
    rule = "RRULE:FREQ=YEARLY;BYMONTH=4;BYDAY=1SU"
    _, [occ], unreadable = _read(_file(_in_zone(), zones=_zone(rule=rule)))
    assert unreadable == 0 and occ.starts_at == datetime(2026, 3, 2, 4, tzinfo=timezone.utc)


def test_two_files_with_the_same_zone_name_are_each_right():
    name = "Customized Time Zone"
    for offset, hour in (("+1000", 4), ("-0500", 19), ("+1000", 4)):
        _, [occ], _ = _read(
            _file(_in_zone(name), zones=_zone(name, offset)),
            start=START - timedelta(days=1),
            end=END + timedelta(days=1),
        )
        assert occ.starts_at == datetime(2026, 3, 2, hour, tzinfo=timezone.utc), offset


_EVENT = "UID:a\nSUMMARY:A\nDTSTART:20260302T040000Z"


def _alarm(trigger):
    return f"{_EVENT}\nBEGIN:VALARM\nACTION:DISPLAY\n{trigger}\nEND:VALARM"


@pytest.mark.parametrize(
    "text",
    [
        _file(_alarm("TRIGGER:")),
        _file(_alarm("TRIGGER:-PT1.5H")),
        _file(_EVENT, head="BEGIN:VTODO\r\nUID:t\r\nDUE:someday\r\nEND:VTODO\r\n"),
        _file(_EVENT, head="BEGIN:VJOURNAL\r\nDTSTART:no\r\nEND:VJOURNAL\r\n"),
        _file(_EVENT, head="BEGIN:VFREEBUSY\r\nDTSTART:no\r\nEND:VFREEBUSY\r\n"),
        "\ufeff" + _file(_EVENT),
        # A folded line is one line, also when it is the one that opens an alarm.
        _file(_alarm("TRIGGER:")).replace("BEGIN:VALARM", "BEGIN:VA\r\n LARM"),
    ],
    ids=["empty-trigger", "bad-trigger", "bad-task", "journal", "freebusy", "bom", "folded"],
)
def test_a_bad_alarm_or_task_does_not_hide_the_events(text):
    _, occurrences, unreadable = _read(text)
    assert ([o.title for o in occurrences], unreadable) == (["A"], 0)


def test_a_block_that_is_not_closed_takes_nothing_with_it():
    """Dropping only whole blocks: the events around a broken one stay."""
    text = _file(f"{_EVENT}\nBEGIN:VALARM\nACTION:DISPLAY", "UID:b\nSUMMARY:B\nDTSTART:2026")
    assert "UID:a" in ical_events._without_extras(text)
    assert "UID:b" in ical_events._without_extras(text)


def test_an_error_in_another_field_does_not_hide_an_event():
    _, occurrences, unreadable = _read(_file(f"{_EVENT}\nGEO:nowhere\nPRIORITY:high"))
    assert ([o.title for o in occurrences], unreadable) == (["A"], 0)


def test_a_yearly_series_may_start_before_1900():
    text = _file("UID:b\nSUMMARY:Born\nDTSTART;VALUE=DATE:18990302\nRRULE:FREQ=YEARLY")
    _, occurrences, unreadable = _read(text)
    assert ([o.title for o in occurrences], unreadable) == (["Born"], 0)


# ---- different events under one UID ----


def _copy(title, sequence=0, day="02", extra=""):
    return f"UID:x\nSUMMARY:{title}\nSEQUENCE:{sequence}\nDTSTART:202603{day}T040000Z{extra}"


def test_of_two_events_with_one_uid_the_higher_sequence_wins():
    for pair in ((_copy("old", 1), _copy("new", 2)), (_copy("new", 2), _copy("old", 1))):
        _, occurrences, _ = _read(_file(*pair))
        assert [o.title for o in occurrences] == ["new"]


def test_two_events_with_one_uid_and_different_starts_are_two_events():
    end = END + timedelta(days=2)
    first, one, _ = _read(_file(_copy("a"), _copy("b", day="03")), end=end)
    _, two, _ = _read(_file(_copy("b", day="03"), _copy("a")), end=end)

    assert [o.title for o in one] == ["a", "b"]
    # Neither keeps the plain UID: the other would inherit its row once it moves or goes.
    assert "x" not in {o.uid for o in one} and one[0].uid != one[1].uid
    assert [o.uid for o in one] == [o.uid for o in two]


@pytest.mark.parametrize(
    "zone",
    [
        "COMMENT:" + "a" * 70_000 + "\n",
        "".join(
            "BEGIN:STANDARD\nDTSTART:19700101T000000\nTZOFFSETFROM:+1000\nTZOFFSETTO:+1000\n"
            "RRULE:FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=30\nEND:STANDARD\n"
            for _ in range(40)
        ),
    ],
    ids=["long", "many rules"],
)
def test_a_time_zone_no_calendar_app_would_write_is_refused(zone):
    zones = f"BEGIN:VTIMEZONE\nTZID:Custom\n{zone}END:VTIMEZONE\n".replace("\n", "\r\n")
    started = time.monotonic()
    with pytest.raises(ValueError):
        ical_events.parse(_file(_in_zone(), zones=zones))
    assert time.monotonic() - started < 5


# ---- rules that take long ----


def test_a_file_of_empty_lines_is_read_at_once():
    text = _file("UID:a\nSUMMARY:A\nDTSTART:20260302T090000Z").replace("\r\n", "\n")
    started = time.monotonic()
    [cal] = ical_events.parse(text.replace("SUMMARY:A", "SUMMARY:A" + "\n" * 300_000))
    assert [str(e["SUMMARY"]) for e in cal.walk("VEVENT")] == ["A"]
    assert time.monotonic() - started < 5


def test_one_read_expands_for_a_limited_time(monkeypatch):
    """A rule that never matches takes seconds."""
    never = "DTSTART:19000101T000000Z\nRRULE:FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30"
    events = [f"UID:n{i}\nSUMMARY:N\n{never}" for i in range(20)]
    file = calendar_link._parse_file(_file(*events))
    groups = {uid: [(e, "") for e in found] for uid, found in file.events.items()}
    monkeypatch.setattr(ical_events, "EXPAND_SECONDS", 0.5)

    began = time.monotonic()
    occurrences, unreadable, skipped = ical_events.expand_groups(groups, START, END, BRISBANE)

    assert time.monotonic() - began < 15
    assert occurrences == [] and unreadable == len(skipped) >= 15
    assert skipped <= set(groups)


# ---- a calendar server that never finishes (login) ----


_DRIBBLING = """
    import logging, socket, threading, time
    from datetime import datetime, timezone
    from adapters import calendar_adapter
    from models.signals import SourceConfig
    from services.caldav_credentials import CaldavConnection

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()

    def answer(client):
        client.recv(65536)
        try:
            client.sendall({first!r})
            while True:
                client.sendall({then!r})
                time.sleep(0.2)
        except OSError:
            pass

    def accept():
        while True:
            client, _ = server.accept()
            threading.Thread(target=answer, args=(client,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    calendar_adapter._TOTAL_S = 2
    source = SourceConfig(id="c", name="c", source_type="caldav", url="", category="calendar",
        active=True, poll_interval=3600, extraction_method="calendar_login",
        css_selector_override=None, last_polled_at=None, last_signal_at=None, user_id="u")
    url = "http://127.0.0.1:%d/" % server.getsockname()[1]
    reader = calendar_adapter.CalendarAdapter(source, CaldavConnection(url, "u", "p"))
    print(reader.read(zone=timezone.utc).error_code)
"""

_OK = b"HTTP/1.1 207 Multi-Status\r\nContent-Type: application/xml\r\n"


@pytest.mark.parametrize(
    ("first", "then"),
    [
        (b"HTTP/1.1 207 Multi-Status\r\nX-Slow: ", b"a"),
        (_OK + b"Content-Length: 100000\r\n\r\n", b"a"),
    ],
    ids=["headers", "body"],
)
def test_a_login_server_that_dribbles_is_given_up(first, then):
    assert _alone(_DRIBBLING.format(first=first, then=then), seconds=40) == "network"


def test_a_compressed_answer_from_a_login_server_is_not_unpacked():
    first = _OK + b"Content-Encoding: gzip\r\nContent-Length: 100000\r\n\r\n"
    assert _alone(_DRIBBLING.format(first=first, then=b"a"), seconds=40) == "network"


def test_a_doubled_start_under_a_shared_uid_hides_only_that_event():
    doubled = f"{_copy('a')}\nDTSTART:20260302T050000Z"
    other = "UID:y\nSUMMARY:y\nDTSTART:20260302T040000Z"
    _, occurrences, _ = _read(_file(doubled, _copy("b"), other))
    assert "y" in [o.title for o in occurrences]
