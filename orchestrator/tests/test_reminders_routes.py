# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/me/reminders`` (LUM-1143) on an in-memory store."""

from __future__ import annotations

import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from tests.reminders_memory_store import RemindersMemoryStore

from services import reminders as svc

BASE = "/api/v1/me/reminders"


@pytest.fixture(autouse=True)
def _stub_startup_side_effects(monkeypatch):
    monkeypatch.setattr("services.batch_queue.enqueue", lambda **_kwargs: "test-job-id")
    monkeypatch.setattr("services.ingest.enqueue_initial_ingest_scan", lambda: False)


@pytest.fixture
def store(monkeypatch):
    import config

    store = RemindersMemoryStore()
    monkeypatch.setitem(config._instances, "metadata_store", store)
    monkeypatch.setenv("TZ", "UTC")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-reminders-secret-0123456789abcdef")
    return store


@pytest.fixture
def client(store):
    import main

    with TestClient(main.app) as c:
        c.headers.update(_auth("alice"))
        yield c


def _auth(user_id):
    from auth import mint_access_token

    return {"Authorization": f"Bearer {mint_access_token(user_id, 'user')}"}


def _body(**over):
    body = {
        "id": str(uuid.uuid4()),
        "text": "Call the plumber",
        "date": "2999-01-01",
        "time": "09:00",
        "timezone": "Australia/Brisbane",
    }
    body.update(over)
    return body


def _make(client, **over):
    r = client.post(BASE, json=_body(**over))
    assert r.status_code == 201, r.text
    return r.json()


def _come(store, rid):
    """As the sweep leaves a reminder whose time came."""
    row = store.rows[rid]
    row["due_at"] = datetime.now(timezone.utc) - timedelta(minutes=1)
    if row["repeat"] == "none":
        row["next_at"] = None


def _code(r):
    return r.json()["detail"]["code"]


def test_create_answers_the_reminder_in_words(client, store):
    out = _make(client, text="  Call\x00 the plumber  ", time="09:00:45")
    assert out["text"] == "Call the plumber"
    assert (out["date"], out["time"], out["timezone"]) == (
        "2999-01-01",
        "09:00",
        "Australia/Brisbane",
    )
    assert out["state"] == "coming_up" and out["snoozed_until"] is None
    assert out["when"].endswith("2999, 9:00 am, once")
    assert out["rings_at"] == "2998-12-31T23:00:00Z"


def test_double_create_makes_one(client, store):
    body = _body()
    assert client.post(BASE, json=body).status_code == 201
    again = client.post(BASE, json=body)
    assert again.status_code == 200 and again.json()["id"] == body["id"]
    assert len(store.rows) == 1


def test_a_retry_after_the_time_passed_still_answers_200(client, store):
    body = _body()
    client.post(BASE, json=body)
    store.rows[body["id"]].update(start_date=datetime(2000, 1, 1).date(), next_at=None)
    assert client.post(BASE, json={**body, "date": "2000-01-01"}).status_code == 200


_WEEKLY = {"repeat": "week", "every": 2, "weekdays": ["tue"]}


@pytest.mark.parametrize(
    "other",
    [
        {"text": "Call the electrician"},
        {"date": "2999-01-08"},
        {"time": "10:00"},
        {"timezone": "Europe/Berlin"},
        {"repeat": "month"},
        {"every": 3},
        {"weekdays": ["thu"]},
    ],
)
def test_saving_one_id_again_with_other_content_is_refused(client, store, other):
    body = _body(**_WEEKLY)
    assert client.post(BASE, json=body).status_code == 201
    before = dict(store.rows[body["id"]])
    r = client.post(BASE, json={**body, **other})
    assert (r.status_code, _code(r)) == (409, "already_saved")
    assert store.rows == {body["id"]: before}


def test_the_same_content_answers_200_after_it_rang_was_snoozed_and_paused(client, store):
    body = _body(**_WEEKLY)
    client.post(BASE, json=body)
    _come(store, body["id"])
    assert client.post(BASE, json=body).status_code == 200
    client.post(f"{BASE}/{body['id']}/snooze", json={"snooze_for": "one_hour"})
    assert client.post(BASE, json=body).status_code == 200
    client.post(f"{BASE}/{body['id']}/pause")
    assert client.post(BASE, json=body).status_code == 200


def test_a_lost_race_with_other_content_is_refused(client, store, monkeypatch):
    body = _body()
    client.post(BASE, json=body)
    read, first = store.fetch_one, [True]

    def miss_once(query, params=()):
        if query == svc.GET_SQL and first:
            first.clear()
            return None  # the other save lands after this look
        return read(query, params)

    monkeypatch.setattr(store, "fetch_one", miss_once)
    r = client.post(BASE, json={**body, "text": "mine"})
    assert (r.status_code, _code(r)) == (409, "already_saved")
    assert store.rows[body["id"]]["text"] == "Call the plumber"


def test_rings_at_is_the_earlier_of_the_snooze_and_the_next_ring(client, store):
    rid = _make(client, repeat="day")["id"]
    nxt = datetime(2998, 12, 31, 23, tzinfo=timezone.utc)
    later = nxt + timedelta(hours=2)
    store.rows[rid].update(due_at=nxt - timedelta(days=1), snoozed_until=later)
    out = client.get(BASE).json()["coming_up"][0]
    assert (out["rings_at"], out["snoozed_until"]) == (
        "2998-12-31T23:00:00Z",
        "2999-01-01T01:00:00Z",
    )


def test_another_members_id_cannot_be_taken(client, store):
    body = _body()
    client.post(BASE, json=body)
    r = client.post(BASE, json={**body, "text": "mine"}, headers=_auth("bob"))
    assert (r.status_code, _code(r)) == (409, "id_taken")
    assert store.rows[body["id"]]["text"] == "Call the plumber"


def test_in_the_past(client, store):
    r = client.post(BASE, json=_body(date="2020-01-01"))
    assert (r.status_code, _code(r)) == (422, "in_the_past")
    assert store.rows == {}


def test_without_any_zone_it_is_refused_not_utc(client, store):
    r = client.post(BASE, json=_body(timezone=None))
    assert (r.status_code, _code(r)) == (422, "timezone_needed")


def test_the_saved_zone_wins_over_the_browsers(client, store):
    store.zones["alice"] = "Europe/Berlin"
    assert _make(client)["timezone"] == "Europe/Berlin"


def test_weekly_starts_on_the_first_listed_day(client, store):
    # 1 January 2999 is a Tuesday.
    out = _make(client, repeat="week", every=2, weekdays=["thu", "mon", "thu"])
    assert out["weekdays"] == ["mon", "thu"]
    assert out["date"] == "2999-01-03"
    assert "every 2 weeks on Monday and Thursday" in out["when"]


@pytest.mark.parametrize(
    "repeat,words",
    [("day", "every 3 days"), ("month", "every 3 months"), ("year", "every 3 years")],
)
def test_every_is_kept_and_weekdays_are_only_for_weeks(client, store, repeat, words):
    out = _make(client, repeat=repeat, every=3, weekdays=["mon"])
    assert (out["every"], out["weekdays"]) == (3, [])
    assert out["when"].startswith(words)


def test_every_is_dropped_for_a_reminder_that_comes_once(client, store):
    assert _make(client, every=3)["every"] == 1


def test_every_3_days_keeps_its_days_through_done_snooze_and_resume(client, store):
    zone = ZoneInfo("Australia/Brisbane")
    today = svc._now().astimezone(zone).date()
    start = today - timedelta(days=31)  # rang yesterday, rings again in two days
    rid = _make(client, repeat="day", every=3, date=start.isoformat())["id"]

    def next_day():
        return store.rows[rid]["next_at"].astimezone(zone).date()

    expected = today + timedelta(days=2)
    assert next_day() == expected
    client.post(f"{BASE}/{rid}/pause")
    client.post(f"{BASE}/{rid}/resume")
    assert next_day() == expected
    _come(store, rid)
    assert client.post(f"{BASE}/{rid}/snooze", json={"snooze_for": "one_hour"}).status_code == 200
    assert next_day() == expected
    _come(store, rid)
    assert client.post(f"{BASE}/{rid}/done").status_code == 204
    assert next_day() == expected


@pytest.mark.parametrize(
    "bad",
    [
        {"text": "   "},
        {"text": "x" * 501},
        {"every": 53},
        {"weekdays": ["funday"]},
        {"time": "09:00+10:00"},
        {"date": "9999-12-31"},
        {"extra": 1},
    ],
)
def test_bad_fields(client, store, bad):
    assert client.post(BASE, json=_body(**bad)).status_code == 422
    assert store.rows == {}


def test_list_sections_and_can_ring(client, store, monkeypatch):
    due = _make(client, text="due")
    later = _make(client, text="later")
    paused = _make(client, text="paused")
    _come(store, due["id"])
    client.post(f"{BASE}/{paused['id']}/pause")
    monkeypatch.setattr(svc, "can_ring", lambda _u: False)
    out = client.get(BASE).json()
    assert [x["id"] for x in out["due"]] == [due["id"]]
    assert [x["id"] for x in out["coming_up"]] == [later["id"]]
    assert [x["id"] for x in out["paused"]] == [paused["id"]]
    assert out["can_ring"] is False
    assert out["due"][0]["when"].endswith("m")  # a day and a time, no "once"
    assert "once" not in out["due"][0]["when"]


def test_a_broken_row_is_still_listed(client, store):
    rid = _make(client)["id"]
    store.rows[rid].update(timezone="Mars/Olympus", paused=True, next_at=None)
    assert client.get(BASE).json()["paused"][0]["when"] == "2999-01-01 09:00"
    r = client.post(f"{BASE}/{rid}/resume")
    assert (r.status_code, _code(r)) == (422, "in_the_past")


def test_change(client, store):
    rid = _make(client)["id"]
    _come(store, rid)
    fields = _body(text="Ring the electrician", time="10:30")
    fields.pop("id")
    r = client.put(f"{BASE}/{rid}", json=fields)
    assert r.status_code == 200
    out = r.json()
    assert (out["text"], out["time"], out["state"]) == (
        "Ring the electrician",
        "10:30",
        "coming_up",
    )
    r = client.put(f"{BASE}/{rid}", json={**fields, "date": "2020-01-01"})
    assert (r.status_code, _code(r)) == (422, "in_the_past")


def test_change_while_paused_stays_paused(client, store):
    rid = _make(client)["id"]
    client.post(f"{BASE}/{rid}/pause")
    fields = _body(date="2020-01-01")
    fields.pop("id")
    r = client.put(f"{BASE}/{rid}", json=fields)
    assert r.status_code == 200 and r.json()["state"] == "paused"
    assert store.rows[rid]["next_at"] is None


def test_pause_and_resume(client, store):
    rid = _make(client)["id"]
    out = client.post(f"{BASE}/{rid}/pause").json()
    assert (out["state"], out["rings_at"]) == ("paused", None)
    out = client.post(f"{BASE}/{rid}/resume").json()
    assert out["state"] == "coming_up" and out["rings_at"]
    client.post(f"{BASE}/{rid}/pause")
    store.rows[rid]["start_date"] = datetime(2020, 1, 1).date()
    r = client.post(f"{BASE}/{rid}/resume")
    assert (r.status_code, _code(r)) == (422, "in_the_past")


def test_done_deletes_a_one_time_reminder_that_came(client, store):
    rid = _make(client)["id"]
    assert client.post(f"{BASE}/{rid}/done").status_code == 204
    assert rid in store.rows  # not due: nothing changes
    _come(store, rid)
    assert client.post(f"{BASE}/{rid}/done").status_code == 204
    assert rid not in store.rows


def test_done_keeps_a_repeating_reminder(client, store):
    rid = _make(client, repeat="day")["id"]
    _come(store, rid)
    assert client.post(f"{BASE}/{rid}/done").status_code == 204
    assert store.rows[rid]["due_at"] is None and store.rows[rid]["next_at"]


@pytest.mark.parametrize("snooze_for, minutes", [("ten_minutes", 10), ("one_hour", 60)])
def test_snooze(client, store, snooze_for, minutes):
    rid = _make(client)["id"]
    r = client.post(f"{BASE}/{rid}/snooze", json={"snooze_for": snooze_for})
    assert (r.status_code, _code(r)) == (409, "not_due")
    _come(store, rid)
    before = datetime.now(timezone.utc)
    out = client.post(f"{BASE}/{rid}/snooze", json={"snooze_for": snooze_for}).json()
    assert out["state"] == "coming_up" and out["snoozed_until"]
    wait = store.rows[rid]["snoozed_until"] - before
    assert timedelta(minutes=minutes) <= wait < timedelta(minutes=minutes, seconds=10)
    # A snoozed reminder can be marked done.
    assert client.post(f"{BASE}/{rid}/done").status_code == 204
    assert rid not in store.rows


def test_snooze_until_tomorrow_is_nine_in_the_reminders_zone(client, store):
    from zoneinfo import ZoneInfo

    rid = _make(client)["id"]
    _come(store, rid)
    client.post(f"{BASE}/{rid}/snooze", json={"snooze_for": "tomorrow"})
    zone = ZoneInfo("Australia/Brisbane")
    local = store.rows[rid]["snoozed_until"].astimezone(zone)
    assert (local.hour, local.minute) == (9, 0)
    assert local.date() == datetime.now(zone).date() + timedelta(days=1)


def test_delete(client, store):
    rid = _make(client)["id"]
    assert client.delete(f"{BASE}/{rid}").status_code == 204
    assert client.delete(f"{BASE}/{rid}").status_code == 404
    assert store.rows == {}


@pytest.mark.parametrize(
    "method, suffix, body",
    [
        ("put", "", {"text": "x", "date": "2999-01-01", "time": "09:00"}),
        ("post", "/pause", None),
        ("post", "/resume", None),
        ("post", "/done", None),
        ("post", "/snooze", {"snooze_for": "one_hour"}),
        ("delete", "", None),
    ],
)
def test_another_members_reminder_is_404_on_every_route(client, store, method, suffix, body):
    rid = _make(client)["id"]
    _come(store, rid)
    before = dict(store.rows[rid])
    kwargs = {"headers": _auth("bob")}
    if body is not None:
        kwargs["json"] = body
    r = client.request(method, f"{BASE}/{rid}{suffix}", **kwargs)
    assert (r.status_code, _code(r)) == (404, "not_found")
    assert store.rows[rid] == before
    assert client.get(BASE, headers=_auth("bob")).json()["due"] == []


def test_needs_sign_in(client, store):
    del client.headers["Authorization"]
    assert client.get(BASE).status_code == 401
    assert client.post(BASE, json=_body()).status_code == 401


def test_reminder_text_is_never_logged(client, store, caplog):
    caplog.set_level("DEBUG")
    rid = _make(client, text="zebra-secret")["id"]
    client.get(BASE)
    client.delete(f"{BASE}/{rid}")
    assert "zebra-secret" not in caplog.text


def test_a_paused_repeating_reminder_names_the_next_time_ahead(client, store):
    rid = _make(client, repeat="day", date="2020-01-01")["id"]
    client.post(f"{BASE}/{rid}/pause")
    store.rows[rid]["start_date"] = store.rows[rid]["start_date"].replace(year=2020)

    when = client.get(BASE).json()["paused"][0]["when"]

    tomorrow_or_today = {svc._now().astimezone(ZoneInfo(store.rows[rid]["timezone"])).date()}
    tomorrow_or_today.add(min(tomorrow_or_today) + timedelta(days=1))
    assert any("next on" in when and f" {d.day} {d:%B}" in when for d in tomorrow_or_today), when
