# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/house/camera-events/*`` through the real app, with sign-in on."""

from __future__ import annotations

import threading
from datetime import datetime
from datetime import timezone

import pytest
import services.house as house
from auth import mint_access_token
from fastapi.testclient import TestClient
from services.house import connection
from services.house import pictures
from services.house.errors import HouseReadError
from services.speaker import tokens as speaker_tokens

from tests import _house_fakes as fakes

EID = "1766455200.000000-per03c"
NOW = datetime(2026, 12, 23, 3, 30, tzinfo=timezone.utc)
BASE = "/api/v1/house/camera-events"
JPEG = fakes.JPEG + f"snapshot-{EID}".encode()
KINDS = ("picture", "link")
SPEAKER = "lspk_" + "a" * 45


def ask(client, kind, eid=EID, headers=None):
    return client.post(f"{BASE}/{kind}", json={"event_id": eid}, headers=headers or {})


def member(user="member-1", role="user"):
    return {"Authorization": f"Bearer {mint_access_token(user, role)}"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-camera-picture-secret-do-not-use")
    monkeypatch.setattr(speaker_tokens, "verify", lambda presented: object())
    import main

    return TestClient(main.app)


@pytest.fixture
def frigate(monkeypatch):
    ev = fakes.event("front_door", "person", NOW, id=EID)
    fake = fakes.FakeFrigate(events=[ev])
    fakes.connect(monkeypatch, frigate=fake)
    return fake


def test_a_member_gets_the_picture_and_nothing_keeps_it(client, frigate):
    r = ask(client, "picture", headers=member())
    assert r.status_code == 200 and r.content == JPEG
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-content-type-options"] == "nosniff"


def test_a_webp_thumbnail_is_served_as_webp(client, frigate):
    frigate.events[0]["has_snapshot"] = False
    frigate.thumbnails[EID] = fakes.WEBP
    r = ask(client, "picture", headers=member())
    assert r.status_code == 200 and r.content == fakes.WEBP
    assert r.headers["content-type"] == "image/webp"
    assert r.headers["x-content-type-options"] == "nosniff"


def test_any_member_may_open_it_not_only_an_admin(client, frigate):
    for user in ("member-1", "member-2"):
        assert ask(client, "picture", headers=member(user)).status_code == 200


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("headers", [{}, {"Authorization": f"Bearer {SPEAKER}"}])
def test_without_a_member_s_session_nothing_is_read(client, frigate, kind, headers):
    assert ask(client, kind, headers=headers).status_code == 401
    assert frigate.requests == []


def test_the_link_and_no_link(client, frigate, monkeypatch):
    def at(base):
        monkeypatch.setattr(connection, "load_frigate", lambda: connection.FrigateConnection(base))
        return ask(client, "link", headers=member())

    r = at("https://10.0.0.6:8971")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json() == {"url": f"https://10.0.0.6:8971/explore?event_id={EID}"}
    assert at("http://localhost:5000").json() == {"url": None}


def _failing(exc):
    def raise_it(*a, **kw):
        raise exc

    return raise_it


def _excluded(monkeypatch):
    monkeypatch.setattr(connection, "load_excluded_cameras", lambda: ("front_door",))


FAILURES = {
    "excluded": (_excluded, 404, "picture_gone"),
    "frigate_404": (
        lambda m: m.setattr(pictures.FrigateClient, "event", _failing(HouseReadError("not_found"))),
        404,
        "picture_gone",
    ),
    "off": (lambda m: m.setattr(connection, "house_available", lambda: False), 404, "house_off"),
    "busy": (
        lambda m: m.setattr(pictures, "_slots", threading.Semaphore(0)),
        503,
        "cameras_busy",
    ),
    "unreachable": (
        lambda m: m.setattr(
            pictures.FrigateClient, "event", _failing(HouseReadError("unreachable"))
        ),
        503,
        "cameras_unavailable",
    ),
}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("name", FAILURES)
def test_each_failure_has_its_own_code_and_tells_nothing_more(
    client, frigate, monkeypatch, caplog, kind, name
):
    arrange, status, code = FAILURES[name]
    monkeypatch.setattr(pictures, "BUSY_WAIT_SEC", 0)
    arrange(monkeypatch)
    caplog.set_level("INFO", logger="routes.api_v1.house_pictures")
    r = ask(client, kind, headers=member())
    assert r.status_code == status and r.json() == {"detail": {"code": code}}
    assert r.headers["cache-control"] == "no-store"
    mine = [r_ for r_ in caplog.records if r_.name == "routes.api_v1.house_pictures"]
    if status == 404:
        assert mine == []  # a chat full of old pictures must not fill the log
    for rec in mine:
        assert EID not in rec.getMessage() and "10.0.0.6" not in rec.getMessage()


def test_no_route_takes_the_event_id_in_its_url():
    """Caddy and uvicorn log URLs: the id travels in the body only."""
    import main

    paths = main.app.openapi()["paths"]
    mine = {path: ops for path, ops in paths.items() if "camera-events" in path}
    assert sorted(mine) == [f"{BASE}/link", f"{BASE}/picture"]
    for ops in mine.values():
        assert list(ops) == ["post"] and not ops["post"].get("parameters")


@pytest.mark.parametrize("kind", KINDS)
def test_a_body_with_anything_else_is_refused_unread(client, frigate, kind):
    for body in ({}, {"event_id": EID, "camera": "front_door"}):
        r = client.post(f"{BASE}/{kind}", json=body, headers=member())
        assert r.status_code == 422
    assert frigate.requests == []


def test_an_encoded_path_as_the_id_makes_no_request(client, frigate):
    for eid in ("%2e%2e%2fconfig", "a%2fb", "a%252fb", ".env", "../config", "a/b", ""):
        r = ask(client, "picture", eid, member())
        assert r.status_code == 404 and r.json() == {"detail": {"code": "picture_gone"}}
    assert frigate.requests == []


def test_a_fifth_picture_waits_then_is_busy_while_the_house_still_answers(
    client, frigate, monkeypatch
):
    four_in = threading.Barrier(5, timeout=10)
    release = threading.Event()

    def slow(req):
        if req.url.path.endswith("snapshot.jpg") and not release.is_set():
            four_in.wait()
            release.wait(10)
        return fakes.FakeFrigate(events=frigate.events)(req)

    fakes.connect(monkeypatch, ha=fakes.FakeHA(), frigate=slow)
    monkeypatch.setattr(pictures, "BUSY_WAIT_SEC", 0)
    got = []
    threads = [threading.Thread(target=lambda: got.append(pictures.picture(EID))) for _ in range(4)]
    for t in threads:
        t.start()
    try:
        four_in.wait()
        r = ask(client, "picture", headers=member())
        assert r.status_code == 503 and r.json() == {"detail": {"code": "cameras_busy"}}
        assert house.read_state(["front door"]).lines
    finally:
        release.set()
        for t in threads:
            t.join()
    assert got == [(JPEG, "image/jpeg")] * 4
    assert ask(client, "picture", headers=member()).status_code == 200
