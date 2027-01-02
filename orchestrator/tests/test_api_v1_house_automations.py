# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/house/automations`` and the component's ``/api/v1/house/automation`` (ADR 454):
status codes, who may call, origin, limits."""

from __future__ import annotations

import time
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from rate_limit import RequestRateLimiter
from routes.api_v1 import house_automations as route
from routes.api_v1 import house_conversation
from services.house import automations
from services.house import connection
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.speaker import tokens as speaker_tokens
from tests._automation_house import house
from tests.test_speaker_route import GOOD
from tests.test_speaker_route import TOKEN

SAVE = "/api/v1/house/automations"
FETCH = "/api/v1/house/automation"
COMP = Path(__file__).resolve().parents[2] / "clients/home-assistant/custom_components/lumogis"


@pytest.fixture
def client(monkeypatch):
    import main

    for module, name in ((route, "_save_limiter"), (house_conversation, "_automation_limiter")):
        limit = 10 if module is route else 30
        monkeypatch.setattr(module, name, RequestRateLimiter(max_requests=limit, window_seconds=60))
    monkeypatch.setattr(automations, "write_audit", lambda entry: None)
    connection.clear_cache()
    automations._tickets.clear()
    with TestClient(main.app) as c:
        yield c
    connection.clear_cache()


def request_body(monkeypatch=None):
    from models.house_automations import Automation

    a = Automation(
        start={"kind": "time", "at": "23:00"},
        weekdays=[],
        actions=[
            {"domain": "light", "service": "turn_off", "entity_ids": ["light.kitchen"], "data": {}}
        ],
    )
    lines = automations.lines(a, automations._load_house(time.monotonic() + 12, fresh=True))
    return {"id": str(uuid4()), "automation": a.model_dump(), "lines": lines.model_dump()}


def code(response):
    return response.status_code, response.json()["detail"]["code"]


def test_save(client, monkeypatch):
    fake = house(monkeypatch)
    r = client.post(SAVE, json=request_body())
    assert r.status_code == 200 and r.json() == {"result": "saved"} and len(fake.tickets) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"extra": 1},
        {"id": "not-a-uuid"},
        {"lines": {"when": "x", "does": []}},
        {"automation": {"start": {"kind": "time", "at": "25:00"}, "weekdays": [], "actions": []}},
    ],
)
def test_bad_bodies_are_422(client, monkeypatch, change):
    fake = house(monkeypatch)
    assert client.post(SAVE, json=request_body() | change).status_code == 422
    assert fake.posts == []


def test_refusals_carry_a_code_and_nothing_else(client, monkeypatch):
    house(monkeypatch)
    body = request_body()
    body["lines"]["when"] = "Every day at 01:00"
    r = client.post(SAVE, json=body)
    assert code(r) == (409, "changed") and set(r.json()["detail"]) == {"code"}


@pytest.mark.parametrize(
    ("error", "want"),
    [
        (HouseNotConnected("home_assistant"), (409, "house_not_connected")),
        (HouseBusy(), (503, "house_busy")),
        (automations.SaveError(504, "save_unknown"), (504, "save_unknown")),
    ],
)
def test_errors(client, monkeypatch, error, want):
    house(monkeypatch)
    body = request_body()

    def fail(*a, **k):
        raise error

    monkeypatch.setattr(automations, "save", fail)
    assert code(client.post(SAVE, json=body)) == want


def test_unreachable(client, monkeypatch):
    fake = house(monkeypatch)
    body = request_body()
    fake.fail = {"/api/states": 500}
    assert code(client.post(SAVE, json=body)) == (503, "home_assistant_unreachable")


def test_limit_is_ten_a_minute(client, monkeypatch):
    house(monkeypatch)
    body = request_body()
    codes = [client.post(SAVE, json=body).status_code for _ in range(11)]
    assert codes[:10] == [200] * 10 and codes[10] == 429


def test_the_press_checks_the_origin():
    from csrf import require_same_origin

    [press] = [r for r in route.router.routes if r.path == SAVE]
    assert require_same_origin in [d.call for d in press.dependant.dependencies]


# -- the component's fetch --------------------------------------------------------------------


@pytest.fixture
def speaker(client, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-speaker-route-secret-do-not-use")
    monkeypatch.setattr(
        speaker_tokens, "verify", lambda presented: TOKEN if presented == GOOD else None
    )
    return client


def fetch(client, ticket, token=GOOD, **kw):
    headers = {"Authorization": f"Bearer {token}"}
    return client.post(FETCH, json={"ticket": ticket}, headers=headers, **kw)


def test_the_component_fetches_it_once(speaker):
    ticket = automations._issue({"v": 1, "id": "lumogis_x"})
    r = fetch(speaker, ticket)
    assert r.status_code == 200 and r.json() == {"v": 1, "id": "lumogis_x"}
    r = fetch(speaker, ticket)
    assert r.status_code == 404 and r.json() == {"error": "unknown_ticket"}


def test_fetch_needs_the_speaker_token(speaker):
    ticket = automations._issue({"v": 1})
    assert fetch(speaker, ticket, token="lspk_nope").status_code == 401
    from auth import mint_access_token

    assert fetch(speaker, ticket, token=mint_access_token("member-1", "user")).status_code == 401
    assert automations.redeem(ticket) == {"v": 1}  # still there


@pytest.mark.parametrize("body", [{}, {"ticket": "short"}, {"ticket": "a" * 43, "x": 1}, [1]])
def test_fetch_bad_bodies(speaker, body):
    headers = {"Authorization": f"Bearer {GOOD}"}
    assert speaker.post(FETCH, json=body, headers=headers).status_code == 422


def test_the_component_uses_cores_path():
    from auth import SPEAKER_PATHS

    const = (COMP / "const.py").read_text()
    assert f'AUTOMATION_PATH = "{FETCH}"' in const
    assert FETCH in SPEAKER_PATHS and len(SPEAKER_PATHS) == 4


def test_the_press_to_the_component_and_back(speaker, monkeypatch):
    """The whole way: the press, the service call with the number, the fetch over HTTP."""
    got = []
    house(monkeypatch, component=lambda t: got.append(fetch(speaker, t).json()))
    body = request_body()
    from auth import mint_access_token

    member = {"Authorization": f"Bearer {mint_access_token('member-1', 'user')}"}
    r = speaker.post(SAVE, json=body, headers=member)
    assert r.status_code == 200 and got[0]["id"] == f"lumogis_{body['id'].replace('-', '')}"
