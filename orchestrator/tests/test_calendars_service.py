# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Reading a member's calendar by login or link: real local servers, a fake credential store."""

import logging
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from zoneinfo import ZoneInfo

import pytest
from adapters.calendar_adapter import CalendarAdapter
from adapters.calendar_link import CalendarLinkAdapter
from models.calendars import CalendarLink
from models.calendars import CalendarLogin
from models.signals import SourceConfig
from services.connector_credentials import CredentialUnavailable

from services import calendars
from services import connector_credentials as ccs
from services import online_activity
from tests import _caldav_server
from tests import _ics_server

BRISBANE = ZoneInfo("Australia/Brisbane")
PASSWORD = "pw-S3CRET-77aa"


@pytest.fixture(autouse=True)
def zone(monkeypatch):
    monkeypatch.setattr(online_activity, "_saved_zone", lambda _uid: BRISBANE)


@pytest.fixture
def debug_logs():
    import logging_config

    logging_config.configure_logging()


@pytest.fixture
def caldav():
    with _caldav_server.running() as fake:
        yield fake


@pytest.fixture
def web():
    with _ics_server.running() as fake:
        yield fake


def _source(method):
    return SourceConfig(
        id="cal-1",
        name="Calendar",
        source_type="caldav",
        url="",
        category="calendar",
        active=True,
        poll_interval=3600,
        extraction_method=method,
        css_selector_override=None,
        last_polled_at=None,
        last_signal_at=None,
        user_id="alice",
    )


def _soon(uid, title, hours):
    at = datetime.now(timezone.utc) + timedelta(hours=hours)
    return f"UID:{uid}\nSUMMARY:{title}\nDTSTART:{at:%Y%m%dT%H%M%SZ}"


def _login(url, password=PASSWORD):
    return CalendarLogin(kind="login", base_url=url, username="anna", password=password)


def _link(link):
    return CalendarLink(kind="link", link=link)


def test_the_models_do_not_show_secrets():
    assert PASSWORD not in repr(_login("https://cal.example"))
    assert _ics_server.SECRET not in repr(_link(f"https://cal.example{_ics_server.PATH}"))


def test_check_by_login_gives_names_and_the_next_appointments(caldav):
    for i in range(7):
        caldav.put(f"e{i}", _soon(f"e{i}", f"Event {i}", 2 + i))
    caldav.put("far", _soon("far", "Next month", 24 * 30))

    result = calendars.check("alice", _login(caldav.url))

    assert (result.ok, result.error, result.unreadable) == (True, None, 0)
    assert result.names == ["Calendar"]
    assert [e.title for e in result.events] == [f"Event {i}" for i in range(5)]
    assert str(datetime.now(BRISBANE).year) in result.events[0].when


def test_the_login_that_was_typed_is_the_one_that_is_sent(caldav):
    caldav.login = ("anna", PASSWORD)
    assert calendars.check("alice", _login(caldav.url)).ok
    assert calendars.check("alice", _login(caldav.url, "another")).error == "credential"


@pytest.mark.parametrize(
    "access, at_home, unencrypted",
    [
        (CalendarLink(kind="link", link="http://1.1.1.1/a.ics"), False, True),
        (CalendarLink(kind="link", link="HTTP://1.1.1.1/a.ics"), False, True),
        (CalendarLink(kind="link", link="https://1.1.1.1/a.ics"), False, False),
        (CalendarLink(kind="link", link="webcal://1.1.1.1/a.ics"), False, False),
        (CalendarLink(kind="link", link="http://192.168.1.5/a.ics"), True, False),
        (_login("http://1.1.1.1/dav"), None, True),
        (_login("https://1.1.1.1/dav"), None, False),
        (_login("http://192.168.1.5/dav"), None, False),
    ],
)
def test_plain_http_on_the_internet_is_said(access, at_home, unencrypted):
    assert calendars._unencrypted(access, at_home) is unencrypted


def test_a_check_at_home_over_http_says_nothing(web, caldav):
    web.publish("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n")
    assert calendars.check("alice", _link(web.link)).unencrypted is False
    assert calendars.check("alice", _login(caldav.url)).unencrypted is False


def test_check_by_link_with_nothing_coming_is_ok(web):
    web.publish("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n")
    result = calendars.check("alice", _link(web.link))
    assert (result.ok, result.events, result.names) == (True, [], [])


def _answers(status):
    def break_it(server):
        for path in ("/", "/me/"):
            server.status[path] = status

    return break_it


def _no_calendars(server):
    server.calendars.clear()


@pytest.mark.parametrize(
    ("break_it", "code"),
    [
        (_answers(401), "credential"),
        (_answers(403), "credential"),
        (_answers(404), "not_a_calendar"),
        (_answers(500), "poll_failed"),
        (_answers(405), "poll_failed"),
        (_no_calendars, "not_a_calendar"),
    ],
)
def test_each_failed_login_has_its_code_and_never_shows_the_password(
    debug_logs, caldav, caplog, break_it, code
):
    break_it(caldav)
    with caplog.at_level(logging.DEBUG):
        result = calendars.check("alice", _login(caldav.url))

    assert (result.ok, result.error, result.events) == (False, code, [])
    assert caplog.records
    assert PASSWORD not in caplog.text
    assert PASSWORD not in result.model_dump_json()


@pytest.mark.parametrize(
    ("url", "password", "code"),
    [
        ("http://127.0.0.1:9/", PASSWORD, "network"),
        ("cal.example/dav", PASSWORD, "address_refused"),
        ("ftp://cal.example/dav", PASSWORD, "address_refused"),
        ("http://169.254.169.254/", PASSWORD, "address_refused"),
        ("http://anna:pw@127.0.0.1/", PASSWORD, "address_refused"),
        ("http://127.0.0.1:9/", f"{PASSWORD} ", "credential"),
    ],
)
def test_a_login_that_is_not_tried_or_not_answered(debug_logs, caplog, url, password, code):
    with caplog.at_level(logging.DEBUG):
        result = calendars.check("alice", _login(url, password))
    assert result.error == code
    assert PASSWORD not in caplog.text


def test_a_slow_name_lookup_is_a_network_problem(monkeypatch):
    from adapters import calendar_adapter
    from services.outbound_http_url import OutboundResolveDeadline

    def slow(_deadline):
        def resolve(_host):
            raise OutboundResolveDeadline("slow")

        return resolve

    monkeypatch.setattr(calendar_adapter, "bounded_resolver", slow)
    assert calendars.check("alice", _login("https://cal.example/")).error == "network"


def test_the_address_column_is_the_host_and_a_hash():
    link = f"webcal://Cal.Example{_ics_server.PATH}"
    url = calendars.source_url(_link(link))
    assert url.startswith("https://cal.example/#") and len(url.split("#")[1]) == 16
    assert _ics_server.SECRET not in url
    # the same calendar, however the link was written
    assert url == calendars.source_url(_link(link.replace("webcal", "https")))
    assert url != calendars.source_url(_link(link + "x"))

    login = calendars.source_url(_login("https://cal.example/dav"))
    other = CalendarLogin(
        kind="login", base_url="https://cal.example/dav", username="bob", password="x"
    )
    assert login != calendars.source_url(other)
    assert login == calendars.source_url(_login("https://cal.example/dav", "new password"))


# ---- reader_for ----


def _stored(monkeypatch, outcome):
    asked = []

    def get_payload(user_id, connector, *, instance=""):
        asked.append((user_id, connector, instance))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(ccs, "get_payload", get_payload)
    return asked


def test_a_calendar_is_read_with_its_own_credential(monkeypatch, web, caldav):
    asked = _stored(monkeypatch, {"kind": "link", "link": web.link})
    assert isinstance(calendars.reader_for(_source("calendar_link")), CalendarLinkAdapter)
    assert asked == [("alice", "calendar", "cal-1")]

    caldav.put("a", _soon("a", "Mine", 1))
    _stored(
        monkeypatch,
        {"kind": "login", "base_url": caldav.url, "username": "anna", "password": "p"},
    )
    snapshot = calendars.reader_for(_source("calendar_login")).read()
    assert [o.title for o in snapshot.occurrences] == ["Mine"]


def test_a_row_added_by_sql_keeps_the_old_login(monkeypatch):
    asked = _stored(monkeypatch, None)
    assert isinstance(calendars.reader_for(_source("caldav")), CalendarAdapter)
    assert asked == []


@pytest.mark.parametrize(
    "outcome",
    [
        None,  # no row, or a disabled one
        CredentialUnavailable("cannot decrypt"),
        {"kind": "link"},
        {"kind": "other", "link": "x"},
    ],
)
def test_a_missing_or_unreadable_login_is_a_credential_problem(monkeypatch, caplog, outcome):
    _stored(monkeypatch, outcome)
    reader = calendars.reader_for(_source("calendar_link"))
    assert reader.read().error_code == "credential"
    assert reader.recheck("", "a", "", None, None).state == "unknown"
