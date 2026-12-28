# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/me/online-activity`` and ``/api/v1/admin/online-activity`` (LUM-1038)."""

from __future__ import annotations

from datetime import datetime
from datetime import timezone

import pytest
from fastapi.testclient import TestClient
from models.api_v1 import HouseholdOnlineActivityResponse
from models.api_v1 import OnlineActivityResponse

import config
from services import online_activity as oa

_WEEK = {
    "week_start": datetime(2026, 12, 7, tzinfo=timezone.utc),
    "week_end": datetime(2026, 12, 14, tzinfo=timezone.utc),
    "timezone": "UTC",
    "timezone_source": "utc",
}


def _member_week(week=1):
    return oa.MemberWeek(
        week=week,
        online_questions=2,
        cleaned_questions=1,
        local_questions=3,
        by_model=[oa.ModelCount("claude", 2)],
        kinds=[oa.KindCount("library", 1)],
        chats=[
            oa.ChatEntry(
                "c1", "Lease", 2, ["claude"], datetime(2026, 12, 9, tzinfo=timezone.utc), False
            )
        ],
        more_chats=0,
        other_online=0,
        recorded_since=None,
        lookup_models=["claude"],
        connected_app_last_used_at=None,
        background_online=[],
        checks_failed=[],
        **_WEEK,
    )


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


def _auth(monkeypatch, user_id, role="user"):
    monkeypatch.setenv("AUTH_SECRET", "test-online-activity-secret-do-not-use")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    from auth import mint_access_token

    return {"Authorization": f"Bearer {mint_access_token(user_id, role)}"}


def test_me_online_activity_200_shape(client, monkeypatch):
    seen = {}

    def fake(user_id, week, *, browser_tz=None, now=None):
        seen.update(user_id=user_id, week=week, browser_tz=browser_tz)
        return _member_week(week)

    monkeypatch.setattr(oa, "member_week", fake)
    r = client.get("/api/v1/me/online-activity")
    assert r.status_code == 200, r.text
    assert set(r.json()) == set(OnlineActivityResponse.model_fields)
    assert seen["week"] == 1 and seen["browser_tz"] is None


def test_me_online_activity_passes_browser_tz_and_caps_it(client, monkeypatch):
    seen = {}

    def fake(user_id, week, *, browser_tz=None, now=None):
        seen["tz"] = browser_tz
        return _member_week(week)

    monkeypatch.setattr(oa, "member_week", fake)
    assert client.get("/api/v1/me/online-activity", params={"tz": "Asia/Tokyo"}).status_code == 200
    assert seen["tz"] == "Asia/Tokyo"
    assert client.get("/api/v1/me/online-activity", params={"tz": "A" * 65}).status_code == 422
    assert client.get("/api/v1/me/online-activity", params={"tz": "not/a/zone"}).status_code == 200


@pytest.mark.parametrize("tz", ["leapseconds", "localtime", "../etc/passwd", "zone.tab"])
def test_me_online_activity_hostile_tz_falls_back_to_utc(client, monkeypatch, tz):
    class _Empty:
        def fetch_all(self, *a, **k):
            return []

        def fetch_one(self, *a, **k):
            return None

    monkeypatch.setattr(config, "get_metadata_store", lambda: _Empty())
    monkeypatch.setattr("services.task_models.resolve_task_model", lambda t, user_id=None: "llama")
    monkeypatch.setattr("services.routing.path_of", lambda m, cache: "local")
    r = client.get("/api/v1/me/online-activity", params={"week": 1, "tz": tz})
    assert r.status_code == 200, r.text
    assert r.json()["timezone"] == "UTC"


def test_me_online_activity_uses_the_session_user_not_a_query_value(client, monkeypatch):
    seen = {}

    def fake(user_id, week, *, browser_tz=None, now=None):
        seen["user"] = user_id
        return _member_week(week)

    monkeypatch.setattr(oa, "member_week", fake)
    hdr = _auth(monkeypatch, "alice")
    r = client.get("/api/v1/me/online-activity", params={"user_id": "bob"}, headers=hdr)
    assert r.status_code == 200
    assert seen["user"] == "alice"


@pytest.mark.parametrize("week", ["2", "-1", "x"])
def test_me_online_activity_week_out_of_range_422(client, week):
    assert client.get("/api/v1/me/online-activity", params={"week": week}).status_code == 422


def test_me_online_activity_requires_auth(client, monkeypatch):
    monkeypatch.setenv("AUTH_SECRET", "test-online-activity-secret-do-not-use")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    assert client.get("/api/v1/me/online-activity").status_code == 401


def test_me_online_activity_503_on_read_failure(client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db down SELECT secret")

    monkeypatch.setattr(oa, "member_week", boom)
    r = client.get("/api/v1/me/online-activity")
    assert r.status_code == 503
    assert r.json()["detail"] == {"error": "online_activity_unavailable"}


def test_admin_online_activity_member_forbidden(client, monkeypatch):
    hdr = _auth(monkeypatch, "bob", "user")
    assert client.get("/api/v1/admin/online-activity", headers=hdr).status_code == 403


def test_admin_online_activity_200_counts_only(client, monkeypatch):
    monkeypatch.setattr(
        oa,
        "household_week",
        lambda uid, week, *, browser_tz=None, now=None: oa.HouseholdWeek(
            week=week,
            members=[oa.HouseholdMember("u1", "Amy", 2, 1), oa.HouseholdMember("u2", None, 0, 0)],
            by_model=[oa.ModelCount("claude", 2)],
            **_WEEK,
        ),
    )
    hdr = _auth(monkeypatch, "root", "admin")
    r = client.get("/api/v1/admin/online-activity", headers=hdr)
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {
        "week",
        "week_start",
        "week_end",
        "timezone",
        "timezone_source",
        "members",
        "by_model",
    }
    assert set(body) == set(HouseholdOnlineActivityResponse.model_fields)
    assert set(body["members"][0]) == {
        "user_id",
        "label",
        "online_questions",
        "cleaned_questions",
    }
