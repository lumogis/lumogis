# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A source saved from the internet never leads home, whatever its name says later (LUM-1204).

The real fetch code, adapters and pollers; only the name lookups, the far end of the
connection and the database are fake.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextlib import nullcontext
from datetime import datetime
from datetime import timezone

import httpx
import pytest
from adapters.calendar_link import CalendarLinkAdapter
from adapters.page_scraper import PageScraper
from adapters.rss_source import RSSSource
from models.calendars import CalendarLink
from models.calendars import CalendarLogin
from models.signals import SourceConfig
from services.calendar_events import SyncResult
from services.outbound_http_url import OutboundResolveDeadline
from services.outbound_signal_fetch import LeadsHome
from services.outbound_signal_fetch import OutboundURLBlocked
from services.signal_source_detection import detect_signal_source
from signals import feed_monitor
from signals import page_monitor
from tests._httpx_streams import streamed_response

import config
from services import calendar_events
from services import calendars
from services import connector_credentials as ccs
from services import online_activity
from services import outbound_http_url
from services import outbound_signal_fetch

_NAS = "192.168.1.20"
_NAS2 = "192.168.1.21"
_PUBLIC = "93.184.216.34"

_FEED = (
    "<rss version='2.0'><channel><title>t</title>"
    "<item><title>news</title><link>http://x.example/1</link></item></channel></rss>"
)
_PAGE = (
    "<html><head><title>Page</title></head><body><article><p>"
    + "A long enough sentence about the garden and the weather. " * 20
    + "</p></article></body></html>"
)
_ICS = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"
_BODIES = {"rss": _FEED, "page": _PAGE, "calendar": _ICS}
_KINDS = list(_BODIES)


class Plays:
    """A name whose server answers differently each time; the last answer stays."""

    def __init__(self, *answers: list[str]) -> None:
        self._answers = list(answers)

    def next(self) -> list[str]:
        return self._answers.pop(0) if len(self._answers) > 1 else self._answers[0]


class Net:
    def __init__(self) -> None:
        self.names: dict[str, list[str] | Plays | Exception] = {}
        #: ``url -> body`` or ``url -> ("redirect", location)``.
        self.pages: dict[str, str | tuple[str, str]] = {}
        #: Addresses that refuse the connection.
        self.down: set[str] = set()
        #: Every connection tried: ``(url, address)``.
        self.tried: list[tuple[str, str]] = []

    def lookup(self, host: str) -> list[str]:
        answer = self.names.get(host, [_NAS if host.endswith(".lan") else _PUBLIC])
        if isinstance(answer, Exception):
            raise answer
        return answer.next() if isinstance(answer, Plays) else list(answer)

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = f"{request.url.scheme}://{request.headers['host']}{request.url.raw_path.decode()}"
        self.tried.append((url, request.url.host))
        if request.url.host in self.down or url not in self.pages:
            raise httpx.ConnectError("no route")
        page = self.pages[url]
        if isinstance(page, tuple):
            return streamed_response(302, content=b"", headers={"location": page[1]})
        return streamed_response(200, content=page.encode(), headers={})

    @property
    def addresses(self) -> list[str]:
        return [address for _url, address in self.tried]


@pytest.fixture
def net(monkeypatch):
    fake = Net()
    monkeypatch.setattr(outbound_http_url, "_resolved_ips", fake.lookup)
    monkeypatch.setattr(outbound_signal_fetch.urllib.request, "getproxies", dict)
    monkeypatch.setattr(
        outbound_signal_fetch, "_feed_transport", lambda: httpx.MockTransport(fake.handle)
    )
    monkeypatch.setattr(online_activity, "_saved_zone", lambda _uid: timezone.utc)
    return fake


def _config(kind: str, url: str, at_home: bool | None) -> SourceConfig:
    return SourceConfig(
        id="s1",
        name="n",
        source_type="caldav" if kind == "calendar" else kind,
        url=url,
        category="c",
        active=True,
        poll_interval=3600,
        extraction_method="calendar_link" if kind == "calendar" else "x",
        css_selector_override=None,
        last_polled_at=None,
        last_signal_at=None,
        user_id="alice",
        at_home=at_home,
    )


def _adapter(kind: str, url: str, at_home: bool | None):
    if kind == "calendar":
        return CalendarLinkAdapter(_config(kind, url, at_home), url)
    cls = RSSSource if kind == "rss" else PageScraper
    return cls(_config(kind, url, at_home))


def _check(kind: str, url: str, at_home: bool | None) -> tuple[str, bool | None]:
    """One check: ``("read" | "leads_home" | "silent", the note its read gives)``."""
    adapter = _adapter(kind, url, at_home)
    if kind == "calendar":
        code = adapter.read().error_code
        outcome = {None: "read", "leads_home": "leads_home", "network": "silent"}[code]
        return outcome, adapter.at_home
    try:
        found = adapter.poll()
    except LeadsHome:
        return "leads_home", adapter.at_home
    return ("read" if found else "silent"), adapter.at_home


# --- saved from the internet ------------------------------------------------


@pytest.mark.parametrize("kind", _KINDS)
def test_a_name_that_moves_home_gets_no_request(net, kind):
    net.pages["http://evil.example/x"] = _BODIES[kind]
    net.names["evil.example"] = [_NAS]

    assert _check(kind, "http://evil.example/x", False)[0] == "leads_home"
    assert net.tried == []


@pytest.mark.parametrize("kind", _KINDS)
def test_of_a_mixed_answer_only_the_public_address_is_asked(net, kind):
    net.names["evil.example"] = [_NAS, _PUBLIC]
    net.pages["http://evil.example/x"] = _BODIES[kind]
    net.down.add(_PUBLIC)

    assert _check(kind, "http://evil.example/x", False)[0] == "silent"
    assert net.addresses and set(net.addresses) == {_PUBLIC}


@pytest.mark.parametrize("at_home", [False, None])
@pytest.mark.parametrize("kind", _KINDS)
def test_a_mixed_name_of_which_only_the_public_address_answers_keeps_working(net, kind, at_home):
    net.names["both.example"] = [_PUBLIC, _NAS]
    net.pages["http://both.example/x"] = _BODIES[kind]
    net.down.add(_NAS)

    assert _check(kind, "http://both.example/x", at_home) == ("read", False)
    assert _check(kind, "http://both.example/x", False) == ("read", False)


# --- saved at home, or before the note --------------------------------------


@pytest.mark.parametrize("at_home", [None, True])
@pytest.mark.parametrize("kind", _KINDS)
def test_a_home_source_is_read(net, kind, at_home):
    net.pages["http://nas.lan/x"] = _BODIES[kind]

    assert _check(kind, "http://nas.lan/x", at_home) == ("read", True)


@pytest.mark.parametrize("kind", _KINDS)
def test_a_home_address_that_answers_may_redirect_within_the_home(net, kind):
    net.names["mixed.example"] = [_PUBLIC, _NAS]
    net.pages["http://mixed.example/x"] = ("redirect", "http://nas.lan/y")
    net.pages["http://nas.lan/y"] = _BODIES[kind]

    assert _check(kind, "http://mixed.example/x", None) == ("read", True)
    assert set(net.addresses) == {_NAS}  # the home address first


@pytest.mark.parametrize("kind", _KINDS)
def test_a_public_address_that_answers_may_not_redirect_home(net, kind):
    net.names["mixed.example"] = [_PUBLIC, _NAS]
    net.pages["http://mixed.example/x"] = ("redirect", "http://nas.lan:8080/any?path=1")
    net.pages["http://nas.lan:8080/any?path=1"] = _BODIES[kind]
    net.down.add(_NAS)

    assert _check(kind, "http://mixed.example/x", None)[0] == "leads_home"
    assert [url for url, _ip in net.tried] == ["http://mixed.example/x"] * 2


# --- answers that change while a source is saved ----------------------------


def test_once_answered_from_outside_the_address_is_not_read_at_home(net):
    net.names["evil.example"] = Plays([_PUBLIC], [_NAS])
    net.pages["http://evil.example/x"] = _FEED

    with pytest.raises(LeadsHome):
        RSSSource.detect("http://evil.example/x")

    assert net.addresses == [_PUBLIC]


def test_a_home_page_that_redirects_outside_cannot_name_a_feed_at_home(net):
    link = '<link rel="alternate" type="application/rss+xml" href="http://nas.lan/feed">'
    net.pages["http://nas.lan/"] = ("redirect", "https://site.example/")
    net.pages["https://site.example/"] = f"<html><head>{link}</head></html>"
    net.pages["http://nas.lan/feed"] = _FEED

    with pytest.raises(LeadsHome):
        RSSSource.detect("http://nas.lan/")

    assert [url for url, _ip in net.tried] == ["http://nas.lan/", "https://site.example/"]


def test_a_guessed_feed_that_answered_from_outside_is_not_read_at_home(net):
    real = net.handle
    net.pages["http://mixed.example/"] = _PAGE
    net.pages["http://mixed.example/rss"] = _FEED
    net.names["mixed.example"] = [_NAS]
    # The name gives a public address once the typed page is read, home after ``/rss``.
    moves = {"http://mixed.example/": [_PUBLIC], "http://mixed.example/rss": [_NAS]}

    def _handle(request):
        response = real(request)
        net.names["mixed.example"] = moves.get(net.tried[-1][0], net.names["mixed.example"])
        return response

    net.handle = _handle

    with pytest.raises(LeadsHome):
        RSSSource.detect("http://mixed.example/")

    assert net.addresses == [_NAS, _PUBLIC, _PUBLIC]  # the page, ``/feed``, ``/rss``


def test_a_home_page_without_a_feed_is_previewed_and_noted_home(net):
    net.pages["http://nas.lan/x"] = _PAGE

    detection = detect_signal_source("http://nas.lan/x")

    assert (detection["source_type"], detection["at_home"]) == ("page", True)
    assert detection["preview_items"]


def test_the_note_of_an_answered_read_wins_over_an_unanswered_one(net):
    net.names["mixed.example"] = [_PUBLIC, _NAS]
    net.pages["http://mixed.example/x"] = _FEED
    net.down.update({_NAS, _PUBLIC})
    source = RSSSource(_config("rss", "http://mixed.example/x", None))
    source.poll()
    assert source.at_home is False

    net.down.clear()
    source.poll()

    assert source.at_home is True


@pytest.mark.parametrize("kind", _KINDS)
def test_a_public_address_is_tried_behind_many_home_addresses(net, kind):
    homes = ["192.168.1.2", "172.17.0.1", "172.18.0.1"]
    net.names["many.example"] = [_PUBLIC, *homes]
    net.pages["http://many.example/x"] = _BODIES[kind]
    net.down.update(homes)

    assert _check(kind, "http://many.example/x", None) == ("read", False)
    assert net.addresses[:3] == [*homes[:2], _PUBLIC]


def test_a_mixed_name_whose_home_address_refuses_at_save_is_from_outside(net):
    net.names["evil.example"] = [_PUBLIC, _NAS]
    net.pages["http://evil.example/x"] = _FEED
    net.down.add(_NAS)
    at_home = detect_signal_source("http://evil.example/x")["at_home"]
    assert at_home is False

    net.names["evil.example"] = [_NAS]
    net.down.clear()
    net.tried.clear()
    assert _check("rss", "http://evil.example/x", at_home)[0] == "leads_home"
    assert net.tried == []


def test_a_page_outside_that_names_a_feed_with_changing_answers_is_from_outside(net):
    link = '<link rel="alternate" type="application/rss+xml" href="http://feed.example/f">'
    net.pages["http://site.example/"] = f"<html><head>{link}</head></html>"
    net.pages["http://feed.example/f"] = _FEED
    net.names["feed.example"] = Plays([_PUBLIC], [_NAS])

    detection = detect_signal_source("http://site.example/")

    assert (detection["feed_url"], detection["at_home"]) == ("http://feed.example/f", False)
    net.tried.clear()
    assert _check("rss", "http://feed.example/f", False)[0] == "leads_home"
    assert net.tried == []


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ([_NAS], True),
        ([_NAS, _NAS2], True),
        ([_NAS, _PUBLIC], False),
        (OSError("no such host"), False),
        (OutboundResolveDeadline("slow"), False),
        (["0.0.0.0"], False),
        (["0.0.0.0", _NAS], False),
    ],
)
def test_saved_although_nothing_answered(net, answer, expected):
    net.names["off.example"] = answer
    net.down.update({_NAS, _NAS2, _PUBLIC, "0.0.0.0"})

    detection = detect_signal_source("http://off.example/x")

    assert detection["reachable"] is False
    assert detection["at_home"] is expected


@pytest.mark.parametrize("address", ["0.0.0.0", "::"])
def test_a_name_a_dns_filter_blocks_is_refused_but_leads_nowhere(net, address):
    net.names["ads.example"] = [address]

    with pytest.raises(OutboundURLBlocked) as refused:
        outbound_signal_fetch.fetch_from("http://ads.example/", timeout=5, allow_home=False)

    assert not isinstance(refused.value, LeadsHome)
    assert net.tried == []


@pytest.mark.parametrize("first", [[_PUBLIC, _NAS], OSError("no such host")])
def test_behind_a_proxy_no_redirect_leads_to_a_home_name(net, monkeypatch, first):
    """``first`` is what the source's own name gives here; the proxy looks it up itself."""
    net.names["both.example"] = first
    proxied: list[str] = []

    def _through(request):
        proxied.append(str(request.url))
        return streamed_response(302, content=b"", headers={"location": "http://nas.lan/"})

    monkeypatch.setattr(
        outbound_signal_fetch.urllib.request, "getproxies", lambda: {"http": "http://px:3128"}
    )
    monkeypatch.setattr(
        outbound_signal_fetch.urllib.request, "proxy_bypass", lambda h: h.startswith("nas.lan")
    )
    monkeypatch.setattr(
        outbound_signal_fetch,
        "_proxy_client",
        lambda _proxy: httpx.Client(transport=httpx.MockTransport(_through)),
    )

    with pytest.raises(LeadsHome):
        outbound_signal_fetch.fetch_from("http://both.example/", timeout=5, allow_home=True)
    assert net.tried == []
    assert proxied == ["http://both.example/"]


def test_behind_a_proxy_a_source_from_outside_is_refused_for_any_home_address(net, monkeypatch):
    net.names["both.example"] = [_PUBLIC, _NAS]
    monkeypatch.setattr(
        outbound_signal_fetch.urllib.request, "getproxies", lambda: {"http": "http://px:3128"}
    )
    monkeypatch.setattr(outbound_signal_fetch.urllib.request, "proxy_bypass", lambda _h: False)

    with pytest.raises(LeadsHome):
        outbound_signal_fetch.fetch_from("http://both.example/", timeout=5, allow_home=False)


def _changes_after_the_feed_reads(net, url: str, after: list[str]) -> None:
    """The name gives a public address until the second read of ``url``, then ``after``."""
    real = net.handle
    net.names["evil.example"] = [_PUBLIC]

    def _handle(request):
        response = real(request)
        if [u for u, _ip in net.tried].count(url) == 2:
            net.names["evil.example"] = after
        return response

    net.handle = _handle


@pytest.mark.parametrize(("after", "status"), [([_NAS], 422), ([_NAS, _PUBLIC], 200)])
def test_the_page_read_of_a_new_source_stays_outside(net, monkeypatch, after, status):
    import main
    from fastapi.testclient import TestClient
    from routes import signals as route

    url = "http://evil.example/x"
    net.pages[url] = _PAGE
    _changes_after_the_feed_reads(net, url, after)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.delenv("LUMOGIS_PUBLIC_ORIGIN", raising=False)
    route._source_detect_limiter.clear()

    resp = TestClient(main.app).post("/sources", json={"url": url})

    assert set(net.addresses) == {_PUBLIC}
    assert resp.status_code == status, resp.text
    if status == 422:
        assert resp.json()["detail"]["code"] == "source_url_not_allowed"


# --- answers whose body cannot be read --------------------------------------


def _fails_with(exc: Exception):
    def _chunks():
        raise exc
        yield b""

    return {"content": _chunks()}


_UNREADABLE = {
    "encoding": lambda: {"content": b"x", "headers": {"content-encoding": "br"}},
    "gzip": lambda: {"content": b"no gzip", "headers": {"content-encoding": "gzip"}},
    "read_error": lambda: _fails_with(httpx.ReadError("cut")),
    "read_timeout": lambda: _fails_with(httpx.ReadTimeout("slow")),
    "closed": lambda: _fails_with(RuntimeError("client has been closed")),
}


@pytest.mark.parametrize(("address", "home"), [(_PUBLIC, False), (_NAS, True)])
@pytest.mark.parametrize("broken", list(_UNREADABLE))
def test_an_answer_with_an_unreadable_body_counts_as_answered(net, broken, address, home):
    net.names["x.example"] = [_PUBLIC, _NAS]
    net.down.add(_NAS if address == _PUBLIC else _PUBLIC)

    def _handle(request):
        net.tried.append((str(request.url), request.url.host))
        if request.url.host in net.down:
            raise httpx.ConnectError("no route")
        return streamed_response(200, **_UNREADABLE[broken]())

    net.handle = _handle

    got = outbound_signal_fetch.fetch_from("http://x.example/", timeout=5, allow_home=True)

    assert (got.status, got.text, got.too_large) == (200, None, False)
    assert (got.first_home, got.from_home) == (home, home)
    assert _check("calendar", "http://x.example/", None) == ("silent", home)
    assert _check("page", "http://x.example/", None) == ("silent", home)
    assert _check("rss", "http://x.example/", None) == ("silent", home)


def test_an_answer_past_the_deadline_counts_as_answered(net, monkeypatch):
    monkeypatch.setattr(outbound_signal_fetch, "_decode_body", lambda *_a, **_k: "unreachable")
    net.pages["http://nas.lan/x"] = _PAGE

    got = outbound_signal_fetch.fetch_from("http://nas.lan/x", timeout=5, allow_home=True)

    assert (got.status, got.text, got.first_home) == (200, None, True)


# --- polling ----------------------------------------------------------------


class Store:
    """One ``sources`` row, and the statements a poll makes on it."""

    def __init__(self, kind: str, url: str, at_home: bool | None) -> None:
        self.row = {
            "id": "s1",
            "name": "n",
            "source_type": "caldav" if kind == "calendar" else kind,
            "url": url,
            "category": "c",
            "active": True,
            "poll_interval": 3600,
            "extraction_method": "calendar_link" if kind == "calendar" else "x",
            "user_id": "alice",
            "at_home": at_home,
        }
        self.notes: list[bool] = []
        self.health: list[str | None] = []
        self.broken = False

    def fetch_one(self, query, params=()):
        if query.startswith("SELECT at_home FROM sources"):
            if self.broken:
                raise RuntimeError("database gone")
            return {"at_home": self.row["at_home"]}
        return None

    def fetch_all(self, query, params=()):
        return [dict(self.row)]

    def execute(self, query, params=()):
        if query.startswith("UPDATE sources SET at_home"):
            assert "at_home IS NULL" in query
            self.notes.append(params[0])
            self.row["at_home"] = params[0]
        elif "last_poll_error_code = %s" in query:
            self.health.append(params[0])
        elif "last_poll_error_code = NULL" in query:
            self.health.append(None)


@pytest.fixture
def store(monkeypatch):
    def _make(kind: str, url: str, at_home: bool | None) -> Store:
        made = Store(kind, url, at_home)
        monkeypatch.setitem(config._instances, "metadata_store", made)
        return made

    monkeypatch.setattr(feed_monitor, "process_signal", lambda *_a, **_k: None)
    monkeypatch.setattr(
        ccs, "get_payload", lambda *_a, **_k: {"kind": "link", "link": "http://nas.lan/x"}
    )
    monkeypatch.setattr(
        calendar_events,
        "sync",
        lambda reader, *_a: SyncResult(error_code=reader.read().error_code),
    )
    return _make


def _poll(kind: str, url: str) -> None:
    """A job queued before the row had a note."""
    feed_monitor._poll_source(_config(kind, url, None))


@pytest.mark.parametrize("kind", _KINDS)
def test_a_good_check_of_an_old_row_writes_its_note_once(net, store, kind):
    net.pages["http://nas.lan/x"] = _BODIES[kind]
    rows = store(kind, "http://nas.lan/x", None)

    _poll(kind, "http://nas.lan/x")
    _poll(kind, "http://nas.lan/x")

    assert rows.notes == [True]
    assert rows.health == [None, None]
    assert len(net.tried) >= 2


@pytest.mark.parametrize("kind", _KINDS)
def test_an_old_row_outside_learns_that_and_is_held_to_it(net, store, monkeypatch, kind):
    net.pages["http://evil.example/x"] = _BODIES[kind]
    rows = store(kind, "http://evil.example/x", None)
    link = {"kind": "link", "link": "http://evil.example/x"}
    monkeypatch.setattr(ccs, "get_payload", lambda *_a, **_k: link)
    _poll(kind, "http://evil.example/x")
    assert rows.notes == [False]

    net.names["evil.example"] = [_NAS]
    net.tried.clear()
    _poll(kind, "http://evil.example/x")

    assert net.tried == []
    assert rows.health[-1] == "leads_home"


@pytest.mark.parametrize("kind", _KINDS)
def test_a_queued_job_uses_the_note_of_the_row(net, store, kind):
    net.pages["http://nas.lan/x"] = _BODIES[kind]
    rows = store(kind, "http://nas.lan/x", False)

    _poll(kind, "http://nas.lan/x")

    assert net.tried == []
    assert rows.health == ["leads_home"]
    assert rows.notes == []


@pytest.mark.parametrize("kind", _KINDS)
def test_no_request_when_the_note_cannot_be_read(net, store, kind):
    net.pages["http://nas.lan/x"] = _BODIES[kind]
    rows = store(kind, "http://nas.lan/x", False)
    rows.broken = True

    _poll(kind, "http://nas.lan/x")

    assert net.tried == []
    assert rows.health == ["poll_failed"]


@pytest.mark.parametrize("kind", _KINDS)
def test_a_failed_check_writes_no_note(net, store, kind):
    rows = store(kind, "http://nas.lan/x", None)
    net.down.add(_NAS)

    _poll(kind, "http://nas.lan/x")

    assert net.tried
    assert rows.notes == []


@pytest.mark.parametrize("source_type", ["page", "playwright"])
@pytest.mark.parametrize(
    ("body", "notes"), [("<html></html>", [True]), (_PAGE, [True]), (None, [])]
)
def test_the_page_monitor_keeps_the_note_of_a_page_it_read(net, store, source_type, body, notes):
    if body is not None:
        net.pages["http://nas.lan/x"] = body
    rows = store("page", "http://nas.lan/x", None)
    rows.row["source_type"] = source_type

    page_monitor._poll_all_pages()
    page_monitor._poll_all_pages()

    assert net.tried
    assert rows.notes == notes


def test_a_calendar_with_unreadable_events_still_learns_its_note(net, store, monkeypatch):
    net.pages["http://nas.lan/x"] = _ICS
    rows = store("calendar", "http://nas.lan/x", None)

    def _sync(reader, *_a):
        reader.read()
        return SyncResult(error_code="events_unreadable")

    monkeypatch.setattr(calendar_events, "sync", _sync)

    _poll("calendar", "http://nas.lan/x")

    assert rows.health == ["events_unreadable"]
    assert rows.notes == [True]


@pytest.mark.parametrize("kind", _KINDS)
def test_a_removed_source_gets_no_request(net, store, monkeypatch, kind):
    net.pages["http://nas.lan/x"] = _BODIES[kind]
    rows = store(kind, "http://nas.lan/x", False)
    monkeypatch.setattr(rows, "fetch_one", lambda *_a: None)

    _poll(kind, "http://nas.lan/x")

    assert net.tried == []
    assert rows.health == []
    assert rows.notes == []


@pytest.mark.parametrize("state", ["learned", "removed", "unreadable"])
def test_the_page_monitor_reads_the_row_again_before_each_page(net, store, monkeypatch, state):
    net.pages["http://nas.lan/x"] = _PAGE
    rows = store("page", "http://nas.lan/x", None)
    loaded = rows.fetch_all("")
    monkeypatch.setattr(rows, "fetch_all", lambda *_a: loaded)
    rows.row["at_home"] = False  # written after the rows were loaded
    rows.broken = state == "unreadable"
    if state == "removed":
        monkeypatch.setattr(rows, "fetch_one", lambda *_a: None)

    page_monitor._poll_all_pages()

    assert net.tried == []


def test_the_page_monitor_uses_the_note_of_the_row(net, store, monkeypatch):
    net.pages["http://nas.lan/x"] = _PAGE
    store("page", "http://nas.lan/x", False)
    checked: list = []
    real = page_monitor._check_page

    def _spy(source):
        checked.append(source.at_home)
        real(source)

    monkeypatch.setattr(page_monitor, "_check_page", _spy)
    page_monitor._poll_all_pages()

    assert checked == [False]
    assert net.tried == []


@pytest.fixture
def debug_logs():
    """The app's own log setup, before pytest attaches the handler of the test itself."""
    import logging_config

    logging_config.configure_logging()


def test_no_calendar_link_in_a_log_line(debug_logs, net, store, monkeypatch, caplog):
    secret = "s3cretPATHtoken"
    link = f"http://cal.example/{secret}.ics"
    net.names["cal.example"] = [_NAS]
    monkeypatch.setattr(ccs, "get_payload", lambda *_a, **_k: {"kind": "link", "link": link})
    rows = store("calendar", "http://cal.example/#hash", False)

    with caplog.at_level(logging.DEBUG):
        _poll("calendar", "http://cal.example/#hash")

    assert rows.health == ["leads_home"]
    assert caplog.records
    assert secret not in caplog.text


# --- saving -----------------------------------------------------------------


class _Created:
    def __init__(self) -> None:
        self.inserted: list[tuple] = []

    def fetch_one(self, sql, params=None):
        return {"n": 0} if "COUNT" in sql else None

    def fetch_all(self, sql, params=None):
        return []

    def execute(self, sql, params=None):
        if sql.startswith("INSERT INTO sources"):
            assert "at_home)" in sql
            self.inserted.append(params)


@pytest.mark.parametrize(
    ("typed", "stored", "expected"),
    [
        # A home page that names a feed outside: the note is of the feed that is stored.
        ("http://nas.lan/", "https://feeds.example/f", False),
        ("http://nas.lan/feed", "http://nas.lan/feed", True),
    ],
)
def test_the_note_is_of_the_stored_address(net, monkeypatch, typed, stored, expected):
    import main
    from fastapi.testclient import TestClient
    from routes import signals as route

    link = '<link rel="alternate" type="application/rss+xml" href="https://feeds.example/f">'
    net.pages["http://nas.lan/"] = f"<html><head>{link}</head></html>"
    net.pages["http://nas.lan/feed"] = _FEED
    net.pages["https://feeds.example/f"] = _FEED
    created = _Created()
    scheduled: list = []
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.delenv("LUMOGIS_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setattr(config, "get_metadata_store", lambda: created)
    monkeypatch.setattr(feed_monitor, "schedule_source", scheduled.append)
    route._source_detect_limiter.clear()

    # No lifespan: the route alone.
    resp = TestClient(main.app).post(
        "/sources", json={"url": typed, "confirm": True, "at_home": True}
    )

    assert resp.status_code == 200, resp.text
    (params,) = created.inserted
    assert (params[4], params[-1]) == (stored, expected)
    assert scheduled[-1].at_home is expected


def test_a_home_feed_that_redirects_outside_stays_a_home_source(net):
    net.pages["http://nas.lan/feed"] = ("redirect", "https://feeds.example/f")
    net.pages["https://feeds.example/f"] = _FEED

    assert detect_signal_source("http://nas.lan/feed")["at_home"] is True


class _Calendars:
    def __init__(self) -> None:
        self.updates: list[tuple[str, tuple]] = []

    def fetch_one(self, sql, params=()):
        if sql.startswith("SELECT name FROM sources"):
            return {"name": "Old"}
        if sql.startswith("INSERT INTO sources"):
            return {"id": params[0]}
        if sql.startswith("UPDATE sources"):
            self.updates.append((sql, params))
            return {"id": params[-2]}
        return None

    def execute(self, sql, params=()):
        self.updates.append((sql, params))

    def transaction(self):
        return nullcontext()


def _written(rows: _Calendars):
    sql, params = rows.updates[-1]
    assert "extraction_method = %s, at_home = %s" in sql
    return params[2]  # name or url, method, at_home


@pytest.fixture
def saved(monkeypatch):
    def _make() -> _Calendars:
        rows = _Calendars()
        monkeypatch.setitem(config._instances, "metadata_store", rows)
        return rows

    monkeypatch.setattr(ccs, "put_payload", lambda *_a, **_k: None)
    monkeypatch.setattr(ccs, "get_payload", lambda *_a, **_k: None)
    monkeypatch.setattr(calendars, "_read_now", lambda *_a: None)
    return _make


@pytest.mark.parametrize("replaces", [None, "00000000-0000-0000-0000-000000000001"])
@pytest.mark.parametrize(
    ("link", "expected"), [("http://nas.lan/c", True), ("webcal://c.ex/c", False)]
)
def test_adding_or_changing_a_calendar_link_notes_where_it_is(net, saved, replaces, link, expected):
    net.pages["http://nas.lan/c"] = _ICS
    net.pages["https://c.ex/c"] = _ICS
    rows = saved()

    calendars.add(
        "alice",
        CalendarLink(kind="link", link=link),
        "Cal",
        at_cap=lambda: False,
        replaces=replaces,
    )

    assert _written(rows) is expected


@pytest.mark.parametrize("replaces", [None, "00000000-0000-0000-0000-000000000001"])
def test_a_calendar_login_has_no_note(saved, monkeypatch, replaces):
    now = datetime.now(timezone.utc)

    class _Login:
        def read(self, start=None, end=None, *, zone=None):
            from models.calendar import CalendarSnapshot

            return CalendarSnapshot(start=now, end=now, zone=timezone.utc)

    monkeypatch.setattr(calendars, "_reader", lambda *_a: _Login())
    monkeypatch.setattr(online_activity, "_saved_zone", lambda _uid: timezone.utc)
    rows = saved()

    calendars.add(
        "alice",
        CalendarLogin(kind="login", base_url="http://nas.lan/", username="a", password="p"),
        "Cal",
        at_cap=lambda: False,
        replaces=replaces,
    )

    assert _written(rows) is None


class _Changing:
    """One home calendar whose link is changed; ``fails`` says what goes wrong."""

    def __init__(self, fails: str) -> None:
        self.fails = fails
        self.at_home: bool | None = True
        self.link = "http://nas.lan/c"
        self.gone = False

    def fetch_one(self, sql, params=()):
        if sql.startswith("SELECT name FROM sources"):
            return {"name": "Old"}
        if sql.startswith("UPDATE sources"):
            self.execute(sql, params)
            return {"id": params[-2]}
        return None

    def execute(self, sql, params=()):
        if self.gone or self.fails != "new link":
            self.gone = self.fails == "database"
            raise RuntimeError("not written")
        self.at_home = params[2]

    @contextmanager
    def transaction(self):
        before = (self.at_home, self.link)
        try:
            yield
        except Exception:
            self.at_home, self.link = before
            raise

    def put(self, _user, _connector, payload, **_k):
        if self.gone or self.fails == "new link":
            raise RuntimeError("not stored")
        self.link = payload["link"]


@pytest.mark.parametrize("fails", ["row", "new link", "database"])
def test_a_link_change_that_fails_leaves_link_and_note_as_they_were(net, monkeypatch, fails):
    net.pages["http://c.example/c"] = _ICS
    rows = _Changing(fails)
    monkeypatch.setitem(config._instances, "metadata_store", rows)
    monkeypatch.setattr(ccs, "put_payload", rows.put)

    with pytest.raises(calendars.CouldNotSave):
        calendars.add(
            "alice",
            CalendarLink(kind="link", link="http://c.example/c"),
            "Cal",
            at_cap=lambda: False,
            replaces="00000000-0000-0000-0000-000000000001",
        )

    assert (rows.at_home, rows.link) == (True, "http://nas.lan/c")


def test_a_calendar_that_redirects_home_from_outside_is_refused_when_added(net, saved):
    net.pages["http://c.example/c"] = ("redirect", "http://nas.lan/c")
    saved()

    result = calendars.check("alice", CalendarLink(kind="link", link="http://c.example/c"))

    assert (result.ok, result.error) == (False, "address_refused")


def test_the_listed_calendars_carry_their_note(monkeypatch):
    row = {
        "id": "c1",
        "name": "n",
        "url": "u",
        "category": "calendar",
        "poll_interval": 3600,
        "extraction_method": "calendar_link",
        "at_home": False,
    }

    class _One:
        def fetch_all(self, sql, params=()):
            assert "at_home" in sql
            return [row]

    monkeypatch.setitem(config._instances, "metadata_store", _One())

    assert calendars.active_sources("alice")[0].at_home is False


def test_a_calendar_that_leads_home_gives_up_its_appointments():
    assert "leads_home" in calendar_events._BROKEN
