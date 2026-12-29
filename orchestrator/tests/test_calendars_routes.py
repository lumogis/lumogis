# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/me/calendars`` and removing a calendar, over the app, with real local servers.

The metadata and credential stores are fakes; the SQL itself runs in
``integration/test_calendars_live.py``.
"""

import logging
from contextlib import contextmanager

import pytest
from auth import UserContext
from authz import require_user
from fastapi import FastAPI
from fastapi.testclient import TestClient
from rate_limit import RequestRateLimiter
from routes.api_v1 import calendars as route
from services.connector_credentials import CredentialUnavailable
from signals import feed_monitor
from tests._caldav_server import ics

import config
from services import calendar_events
from services import calendars
from services import connector_credentials as ccs
from services import online_activity
from tests import _caldav_server
from tests import _ics_server

PASSWORD = "pw-S3CRET-77aa"
BASE = "/api/v1/me/calendars"


class Store:
    """The statements adding and removing a calendar make."""

    def __init__(self):
        self.sources: dict[str, dict] = {}

    def fetch_one(self, query, params=()):
        q = " ".join(query.split())
        if q.startswith("SELECT name FROM sources"):
            source_id, user_id = params
            row = self.sources.get(source_id)
            if not row or row["user_id"] != user_id:
                return None
            return {"name": row["name"]}
        if q.startswith("SELECT COUNT(*)"):
            return {"n": sum(s["user_id"] == params[0] for s in self.sources.values())}
        if q.startswith("SELECT id::text AS id FROM sources"):
            user_id, url = params
            found = [
                i for i, s in self.sources.items() if (s["user_id"], s["url"]) == (user_id, url)
            ]
            return {"id": found[0]} if found else None
        if q.startswith("INSERT INTO sources"):
            source_id, user_id, name, url, _interval, method = params
            self.sources[source_id] = dict(
                user_id=user_id, name=name, url=url, extraction_method=method, active=False
            )
            return {"id": source_id}
        if q.startswith("SELECT id::text AS id, source_type"):
            source_id, user_id = params
            row = self.sources.get(source_id)
            return (
                {"id": source_id, "source_type": "caldav"}
                if row and row["user_id"] == user_id
                else None
            )
        if q.startswith("DELETE FROM sources"):
            return {"id": params[0]} if self.sources.pop(params[0], None) else None
        if q.startswith("UPDATE sources SET url"):
            url, method, at_home, source_id, _user = params
            if source_id not in self.sources:
                return None
            self.sources[source_id].update(
                url=url, extraction_method=method, at_home=at_home, active=True
            )
            return {"id": source_id}
        return None

    def fetch_all(self, query, params=()):
        q = " ".join(query.split())
        if "FROM sources" in q and "source_type = 'caldav' AND active" in q:
            return [
                dict(s, id=i, category="calendar", poll_interval=3600)
                for i, s in self.sources.items()
                if s["user_id"] == params[0] and s["active"]
            ]
        if q.endswith("FROM sources WHERE user_id = %s ORDER BY name"):
            return [
                dict(
                    s,
                    id=i,
                    source_type="caldav",
                    category="calendar",
                    poll_interval=3600,
                    last_polled_at=None,
                    last_signal_at=None,
                )
                for i, s in self.sources.items()
                if s["user_id"] == params[0]
            ]
        return []

    def execute(self, query, params=()):
        q = " ".join(query.split())
        if q.startswith("UPDATE sources SET name"):
            name, method, at_home, source_id, _user = params
            self.sources[source_id].update(
                name=name, extraction_method=method, at_home=at_home, active=True
            )
        elif q.startswith("UPDATE sources SET active = FALSE"):
            self.sources[params[0]]["active"] = False
        elif q.startswith("DELETE FROM sources"):
            self.sources.pop(params[0], None)

    def transaction(self):
        from contextlib import nullcontext

        return nullcontext()


@pytest.fixture
def world(monkeypatch):
    import main

    store = Store()
    logins: dict[tuple, dict] = {}
    queued: list[tuple] = []
    who = {"user": "alice"}
    monkeypatch.setitem(config._instances, "metadata_store", store)
    monkeypatch.setattr(online_activity, "_saved_zone", lambda _uid: None)
    monkeypatch.setattr(route, "_limiter", RequestRateLimiter(max_requests=50, window_seconds=60))

    def put(user_id, connector, payload, *, actor, instance=""):
        logins[(user_id, connector, instance)] = payload

    monkeypatch.setattr(ccs, "put_payload", put)
    monkeypatch.setattr(
        ccs, "get_payload", lambda u, c, *, instance="": logins.get((u, c, instance))
    )
    monkeypatch.setattr(
        ccs,
        "delete_payload",
        lambda u, c, *, actor, instance="": logins.pop((u, c, instance), None),
    )
    monkeypatch.setattr(
        feed_monitor,
        "reconcile_source_schedule",
        lambda source_id, user_id, **kw: queued.append((source_id, kw.get("run_now", False))),
    )
    monkeypatch.setattr(
        feed_monitor,
        "enqueue_sync_now",
        lambda source_id, user_id: queued.append((source_id, True)),
    )
    main.app.dependency_overrides[require_user] = lambda: UserContext(
        user_id=who["user"], is_authenticated=True
    )

    class World:
        pass

    w = World()
    w.client = TestClient(main.app)
    w.store, w.logins, w.queued, w.who = store, logins, queued, who
    yield w
    main.app.dependency_overrides.pop(require_user, None)


@pytest.fixture
def debug_logs():
    import logging_config

    logging_config.configure_logging()


@pytest.fixture
def web():
    with _ics_server.running() as fake:
        fake.publish(ics("UID:a\nSUMMARY:Dentist\nDTSTART:20990101T100000Z"))
        yield fake


@pytest.fixture
def caldav():
    with _caldav_server.running() as fake:
        yield fake


def _link(web):
    return {"kind": "link", "link": web.link}


def _login(url):
    return {"kind": "login", "base_url": url, "username": "anna", "password": PASSWORD}


def test_check_answers_and_stores_nothing(world, web):
    answer = world.client.post(f"{BASE}/check", json={"access": _link(web)})

    assert answer.status_code == 200
    assert answer.json() == {
        "ok": True,
        "error": None,
        "names": [],
        "events": [],
        "unreadable": 0,
        "unencrypted": False,
    }
    assert (world.store.sources, world.logins, world.queued) == ({}, {}, [])


def test_create_saves_queues_and_says_no_secret(world, web, caplog):
    made = world.client.post(BASE, json={"access": _link(web), "name": " Family "})

    assert made.status_code == 201
    source_id = made.json()["source_id"]
    assert made.json() == {"source_id": source_id, "name": "Family", "replaced": False}
    row = world.store.sources[source_id]
    assert (row["active"], row["extraction_method"]) == (True, "calendar_link")
    assert world.queued == [(source_id, True)]
    assert world.logins[("alice", "calendar", source_id)]["link"] == web.link
    listing = world.client.get("/sources")
    assert [s["name"] for s in listing.json()["sources"]] == ["Family"]
    for text in (made.text, listing.text, caplog.text, str(row)):
        assert _ics_server.SECRET not in text


def test_adding_it_twice_replaces_the_login_and_passes_the_cap(world, web, monkeypatch):
    first = world.client.post(BASE, json={"access": _link(web), "name": "A"}).json()
    monkeypatch.setenv("LUMOGIS_MAX_SOURCES_PER_USER", "1")

    again = world.client.post(BASE, json={"access": _link(web), "name": "B"})

    assert again.status_code == 200
    assert again.json() == {"source_id": first["source_id"], "name": "B", "replaced": True}
    assert len(world.store.sources) == 1

    web.publish(ics("UID:b\nSUMMARY:x\nDTSTART:20990101T100000Z"), "/other.ics")
    other = {"kind": "link", "link": f"{web.url}/other.ics"}
    refused = world.client.post(BASE, json={"access": other, "name": "C"})
    assert (refused.status_code, refused.json()["detail"]) == (422, {"code": "source_cap_reached"})


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "credential"), (404, "not_a_calendar"), (500, "poll_failed")],
)
def test_a_calendar_that_cannot_be_read_is_not_added(
    debug_logs, world, caldav, caplog, status, code
):
    for path in ("/", "/me/"):
        caldav.status[path] = status
    with caplog.at_level(logging.DEBUG):
        check = world.client.post(f"{BASE}/check", json={"access": _login(caldav.url)})
        made = world.client.post(BASE, json={"access": _login(caldav.url), "name": "A"})

    assert (check.status_code, check.json()["ok"], check.json()["error"]) == (200, False, code)
    assert (made.status_code, made.json()["detail"]) == (422, {"code": code})
    assert (world.store.sources, world.logins) == ({}, {})
    for text in (check.text, made.text, caplog.text):
        assert PASSWORD not in text


def test_a_link_that_opens_nothing_says_so(world, web):
    web.files.clear()
    check = world.client.post(f"{BASE}/check", json={"access": _link(web)})
    assert check.json()["error"] == "link_gone"


@pytest.mark.parametrize(
    "body",
    [
        {
            "access": {
                "kind": "login",
                "base_url": "https://c.example",
                "username": "a",
                "password": PASSWORD + "x" * 500,
            }
        },
        {"access": {"kind": "link", "link": "https://c.example/" + _ics_server.SECRET * 200}},
        {
            "access": {
                "kind": "link",
                "link": f"https://c.example/{_ics_server.SECRET}",
                "password": PASSWORD,
            }
        },
        {"access": {"kind": "login", "password": PASSWORD}},
        {"access": _ics_server.SECRET},
        {"access": {"kind": "link", "link": _ics_server.SECRET}, "extra": PASSWORD},
    ],
)
@pytest.mark.parametrize("path", [BASE, f"{BASE}/check"])
def test_a_refused_request_repeats_nothing_that_was_sent(world, caplog, path, body):
    with caplog.at_level(logging.DEBUG):
        answer = world.client.post(path, json=body)

    assert answer.status_code == 422
    for text in (answer.text, caplog.text):
        assert PASSWORD not in text and _ics_server.SECRET not in text


def test_a_body_that_is_not_json_repeats_nothing(world):
    answer = world.client.post(
        f"{BASE}/check",
        content=f'{{"access": "{PASSWORD}"',
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code == 422 and PASSWORD not in answer.text


def test_when_the_login_cannot_be_stored_no_calendar_is_left(world, web, monkeypatch, caplog):
    def down(*_a, **_k):
        raise CredentialUnavailable(f"no key for {web.link}")

    monkeypatch.setattr(ccs, "put_payload", down)
    made = world.client.post(BASE, json={"access": _link(web), "name": "A"})

    assert (made.status_code, made.json()["detail"]) == (500, {"code": "could_not_save"})
    assert world.store.sources == {} and world.queued == []
    assert _ics_server.SECRET not in made.text + caplog.text


def test_changing_a_calendar_answers_200_404_or_409(world, web):
    first = world.client.post(BASE, json={"access": _link(web), "name": "A"}).json()["source_id"]
    web.publish(ics("UID:b\nSUMMARY:x\nDTSTART:20990101T100000Z"), "/other.ics")
    other = {"kind": "link", "link": f"{web.url}/other.ics"}
    body = {"access": other, "name": "B", "replaces": first}

    changed = world.client.post(BASE, json=body)
    assert changed.status_code == 200
    assert changed.json() == {"source_id": first, "name": "A", "replaced": True}

    second = world.client.post(BASE, json={"access": _link(web), "name": "C"}).json()["source_id"]
    taken = world.client.post(BASE, json={**body, "replaces": second})
    assert (taken.status_code, taken.json()["detail"]) == (409, {"code": "already_added"})

    world.who["user"] = "bob"
    missing = world.client.post(BASE, json=body)
    assert (missing.status_code, missing.json()["detail"]) == (404, {"code": "not_found"})
    assert _ics_server.SECRET not in changed.text + taken.text + missing.text


def test_a_calendar_removed_during_its_check_is_404_and_rolled_back(world, web, monkeypatch):
    first = world.client.post(BASE, json={"access": _link(web), "name": "A"}).json()["source_id"]
    logins = dict(ccs.get_payload("alice", "calendar", instance=first))
    stored: list[dict] = []
    rolled_back: list[type] = []
    real_check, real_put = calendars._check, ccs.put_payload

    def check_then_remove(*args):
        result = real_check(*args)
        assert world.client.delete(f"/sources/{first}").status_code == 200
        return result

    def put(user_id, connector, payload, **kwargs):
        stored.append(payload)
        real_put(user_id, connector, payload, **kwargs)

    @contextmanager
    def transaction():
        try:
            yield
        except Exception as exc:
            rolled_back.append(type(exc))
            raise

    monkeypatch.setattr(calendars, "_check", check_then_remove)
    monkeypatch.setattr(ccs, "put_payload", put)
    monkeypatch.setattr(world.store, "transaction", transaction)

    answer = world.client.post(BASE, json={"access": _link(web), "name": "A", "replaces": first})

    assert (answer.status_code, answer.json()["detail"]) == (404, {"code": "not_found"})
    assert stored == [logins]  # the login was written, so the transaction has to take it back
    assert rolled_back == [calendars.NoSuchCalendar]
    assert world.store.sources == {}


def test_the_two_routes_share_one_limit(world, web, monkeypatch):
    monkeypatch.setattr(route, "_limiter", RequestRateLimiter(max_requests=1, window_seconds=60))
    assert world.client.post(f"{BASE}/check", json={"access": _link(web)}).status_code == 200
    made = world.client.post(BASE, json={"access": _link(web), "name": "A"})
    assert (made.status_code, made.json()["detail"]) == (429, {"code": "rate_limited"})


@pytest.mark.parametrize("path", [BASE, f"{BASE}/check"])
def test_another_site_may_not_post(monkeypatch, path):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[require_user] = lambda: UserContext(user_id="a", is_authenticated=True)

    answer = TestClient(app).post(path, json={}, headers={"Origin": "https://evil.example"})

    assert answer.status_code == 403


def test_another_member_cannot_remove_it(world, web):
    source_id = world.client.post(BASE, json={"access": _link(web), "name": "A"}).json()[
        "source_id"
    ]
    world.who["user"] = "bob"

    assert world.client.delete(f"/sources/{source_id}").status_code == 404
    assert source_id in world.store.sources and len(world.logins) == 1


def test_removing_forgets_events_and_login_and_reads_the_others(world, web, monkeypatch):
    first = world.client.post(BASE, json={"access": _link(web), "name": "A"}).json()["source_id"]
    web.publish(ics("UID:b\nSUMMARY:x\nDTSTART:20990101T100000Z"), "/other.ics")
    other = {"kind": "link", "link": f"{web.url}/other.ics"}
    second = world.client.post(BASE, json={"access": other, "name": "B"}).json()["source_id"]
    forgotten = []
    monkeypatch.setattr(
        calendar_events,
        "forget_source",
        lambda user_id, source_id: forgotten.append((source_id, source_id in world.store.sources)),
    )
    world.queued.clear()

    answer = world.client.delete(f"/sources/{first}")

    assert answer.status_code == 200
    # before the row goes, and again after it
    assert forgotten == [(first, True), (first, False)]
    assert list(world.logins) == [("alice", "calendar", second)]
    assert (second, True) in world.queued


def test_when_the_events_cannot_be_forgotten_the_calendar_stays(world, web, monkeypatch):
    source_id = world.client.post(BASE, json={"access": _link(web), "name": "A"}).json()[
        "source_id"
    ]

    def down(*_a):
        raise ConnectionError

    monkeypatch.setattr(calendar_events, "forget_source", down)
    client = TestClient(world.client.app, raise_server_exceptions=False)

    assert client.delete(f"/sources/{source_id}").status_code == 500
    assert world.store.sources[source_id]["active"] is False
    assert len(world.logins) == 1
