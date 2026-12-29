# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/me/today`` (LUM-950): sign-in, the caller's own data, and a house that fails."""

from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from datetime import timezone

import pytest
from fastapi.testclient import TestClient
from models.agent import Found
from models.calendar import CalendarOccurrence
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from services.house.morning import HouseNeeds
from services.house.morning import Need
from tests.reminders_memory_store import RemindersMemoryStore

from services import day_facts
from services import house
from services import triage_surfacing

BASE = "/api/v1/me/today"
_count_needs_you_email = triage_surfacing.count_needs_you_email  # the fixture replaces it


@pytest.fixture(autouse=True)
def _stub_startup_side_effects(monkeypatch):
    monkeypatch.setattr("services.batch_queue.enqueue", lambda **_kwargs: "test-job-id")
    monkeypatch.setattr("services.ingest.enqueue_initial_ingest_scan", lambda: False)


@pytest.fixture
def store(monkeypatch):
    import config

    store = RemindersMemoryStore()
    monkeypatch.setitem(config._instances, "metadata_store", store)
    monkeypatch.setenv("TZ", "Europe/Berlin")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-today-secret-0123456789abcdefgh")
    now = datetime.now(timezone.utc)

    def occurrences(user_id, **_kw):
        if user_id != "alice":
            return None
        occ = CalendarOccurrence(
            "u", "", "Dentist", "High St", "", now, now + timedelta(hours=1), False, ""
        )
        return [occ], True

    def waiting(user_id, **_kw):
        mail = Found(kind="email", ref="s1", title="Rent", when="Monday", text="From Landlord")
        return [mail] if user_id == "alice" else []

    monkeypatch.setattr(day_facts, "occurrences", occurrences)
    monkeypatch.setattr(day_facts, "waiting_email", waiting)
    monkeypatch.setattr(
        triage_surfacing, "count_needs_you_email", lambda u: 7 if u == "alice" else 0
    )
    return store


def _auth(user_id):
    from auth import mint_access_token

    return {"Authorization": f"Bearer {mint_access_token(user_id, 'user')}"}


@pytest.fixture
def client(store):
    import main

    with TestClient(main.app) as c:
        c.headers.update(_auth("alice"))
        yield c


def _reminder(client, text):
    body = {
        "id": "00000000-0000-4000-8000-000000000001",
        "text": text,
        "date": "2999-01-01",
        "time": "09:00",
        "timezone": "Europe/Berlin",
    }
    assert client.post("/api/v1/me/reminders", json=body).status_code == 201


@pytest.mark.parametrize("path", ["", "/appointments", "/house"])
def test_needs_sign_in(client, path):
    assert client.get(BASE + path, headers={"Authorization": ""}).status_code == 401


def test_the_callers_own_day(client, store):
    _reminder(client, "Far away")
    row = next(iter(store.rows.values()))
    row["due_at"], row["next_at"] = datetime.now(timezone.utc), None

    got = client.get(BASE).json()
    assert [r["text"] for r in got["reminders"]] == ["Far away"]
    assert got["email"] == {
        "count": 7,
        "items": [{"id": "s1", "title": "Rent", "sender": "Landlord", "when": "Monday"}],
    }
    events = client.get(f"{BASE}/appointments").json()
    assert (events["connected"], events["incomplete"]) == (True, True)
    assert [(e["title"], e["location"]) for e in events["items"]] == [("Dentist", "High St")]


def test_another_member_sees_none_of_it(client, store):
    _reminder(client, "Far away")
    row = next(iter(store.rows.values()))
    row["due_at"], row["next_at"] = datetime.now(timezone.utc), None
    client.headers.update(_auth("bob"))

    got = client.get(BASE).json()
    assert got["reminders"] == []
    assert got["email"] == {"count": 0, "items": []}
    assert client.get(f"{BASE}/appointments").json() == {
        "connected": False,
        "incomplete": False,
        "items": [],
    }


def test_a_count_that_fails_is_not_shown_as_the_length_of_the_list(client, store, monkeypatch):
    read = store.fetch_one

    def fetch_one(sql, *args):
        if "COUNT(DISTINCT" in sql:
            raise RuntimeError("db")
        return read(sql, *args)

    monkeypatch.setattr(store, "fetch_one", fetch_one)
    monkeypatch.setattr(triage_surfacing, "count_needs_you_email", _count_needs_you_email)
    monkeypatch.setattr(triage_surfacing, "_needs_you_email_where", lambda _u: ("TRUE", []))
    got = client.get(BASE)
    assert got.status_code == 200
    assert got.json()["email"] is None


def test_email_that_cannot_be_read_leaves_the_reminders(client, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("db")

    monkeypatch.setattr(day_facts, "waiting_email", boom)
    got = client.get(BASE)
    assert got.status_code == 200
    assert got.json()["email"] is None


def _house(monkeypatch, answer):
    def read(**_kw):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(house, "morning_needs", read)


def test_the_house(client, monkeypatch):
    facts = HouseNeeds((Need("open", "Window", "open", "Kitchen", "05:00", True),), True)
    _house(monkeypatch, facts)
    assert client.get(f"{BASE}/house").json() == {
        "connected": True,
        "incomplete": True,
        "items": [
            {"kind": "open", "name": "Window", "words": "open", "room": "Kitchen", "since": "05:00"}
        ],
    }


def test_no_home_assistant_is_not_an_error(client, monkeypatch):
    _house(monkeypatch, HouseNotConnected("not_configured"))
    got = client.get(f"{BASE}/house")
    assert (got.status_code, got.json()["connected"]) == (200, False)


@pytest.mark.parametrize("error", [HouseReadError("unreachable"), HouseBusy()])
def test_a_house_that_cannot_be_read_is_a_503(client, monkeypatch, error):
    _house(monkeypatch, error)
    got = client.get(f"{BASE}/house")
    assert got.status_code == 503
    assert got.json()["detail"] == {"code": "house_unavailable"}
