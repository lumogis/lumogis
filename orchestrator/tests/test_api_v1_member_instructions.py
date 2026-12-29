# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Route tests for ``/api/v1/me/instructions`` (LUM-1018)."""

from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from datetime import datetime
from datetime import timezone

import main
import pytest
from auth import UserContext
from authz import require_user
from fastapi.testclient import TestClient

import config

_URL = "/api/v1/me/instructions"
_ALICE = UserContext(user_id="alice", role="user", is_authenticated=True)
_BOB = UserContext(user_id="bob", role="user", is_authenticated=True)


class _DictStore:
    """Dict-backed store keyed by ``user_id``; handles only the service's SQL."""

    def __init__(self):
        self.rows: dict[str, dict] = {}
        self.executes = 0
        self.raise_on_execute: Exception | None = None

    def fetch_one(self, query, params=None):
        q = " ".join(query.split()).lower()
        if "from member_instructions" in q:
            row = self.rows.get(params[0])
            return dict(row) if row else None
        return None

    def execute(self, query, params=None):
        q = " ".join(query.split()).lower()
        if q.startswith("insert into member_instructions"):
            self.executes += 1
            if self.raise_on_execute:
                raise self.raise_on_execute
            uid, given = params[0], params[-5:]
            stored = self.rows.get(uid) or {
                "about_you": "",
                "answer_style": "",
                "enabled": True,
                "use_facts": True,
                "notice_facts": True,
            }
            # As the statement's COALESCE: a field left out keeps the stored value.
            self.rows[uid] = {
                **stored,
                **{k: v for k, v in zip(stored, given) if v is not None},
                "updated_at": datetime.now(timezone.utc),
            }

    def fetch_all(self, query, params=None):
        return []

    def ping(self):
        return True

    def close(self):
        pass

    @contextmanager
    def transaction(self):
        yield


@pytest.fixture
def store(monkeypatch):
    s = _DictStore()
    monkeypatch.setitem(config._instances, "metadata_store", s)
    return s


@pytest.fixture
def as_user():
    """Pick who the (overridden) ``require_user`` returns; auth stays whatever the test set."""
    current = {"user": _ALICE}
    main.app.dependency_overrides[require_user] = lambda: current["user"]
    yield current
    main.app.dependency_overrides.pop(require_user, None)


@pytest.fixture
def client(monkeypatch, store, as_user):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    with TestClient(main.app) as c:
        yield c


def test_get_defaults(client):
    r = client.get(_URL)
    assert r.status_code == 200
    assert r.json() == {
        "about_you": "",
        "answer_style": "",
        "enabled": True,
        "use_facts": True,
        "notice_facts": True,
        "active": False,
        "limits": {"about_you": 1000, "answer_style": 1000},
        "updated_at": None,
    }


def test_put_then_get_round_trip(client):
    r = client.put(_URL, json={"about_you": "a", "answer_style": "b", "enabled": True})
    assert r.status_code == 200
    body = r.json()
    assert body["active"] is True
    assert client.get(_URL).json() == body
    parsed = datetime.fromisoformat(body["updated_at"])
    assert parsed.tzinfo is not None


def test_put_disabled_keeps_text_inactive(client):
    r = client.put(
        _URL,
        json={"about_you": "a", "answer_style": "b", "enabled": False, "use_facts": False},
    )
    body = r.json()
    assert (body["about_you"], body["answer_style"]) == ("a", "b")
    assert body["enabled"] is False and body["active"] is False


def test_a_page_from_before_the_update_switches_about_you_off_too(client):
    body = client.put(_URL, json={"about_you": "a", "answer_style": "b", "enabled": False}).json()
    assert body["use_facts"] is False and body["active"] is False


def test_put_of_one_page_keeps_the_others_fields(client):
    client.put(_URL, json={"about_you": "a", "use_facts": False, "notice_facts": False})
    body = client.put(_URL, json={"answer_style": "b", "enabled": True}).json()
    assert (body["about_you"], body["answer_style"]) == ("a", "b")
    assert body["use_facts"] is False and body["notice_facts"] is False
    body = client.put(_URL, json={"use_facts": True}).json()
    assert (body["about_you"], body["answer_style"], body["enabled"]) == ("a", "b", True)


def test_active_false_when_blank(client):
    r = client.put(_URL, json={"about_you": "  \n", "answer_style": " ", "enabled": True})
    assert r.status_code == 200 and r.json()["active"] is False


def test_put_1000_ok_1001_refused(client):
    assert client.put(_URL, json={"about_you": "a" * 1000}).status_code == 200
    assert client.put(_URL, json={"answer_style": "a" * 1000}).status_code == 200
    assert client.put(_URL, json={"about_you": "a" * 1001}).status_code == 422
    assert client.put(_URL, json={"answer_style": "a" * 1001}).status_code == 422
    # Code points, like Postgres char_length: 1,000 emoji are two UTF-16 units each.
    assert client.put(_URL, json={"about_you": "😀" * 1000}).status_code == 200


def test_put_nul_refused(client, store):
    assert client.put(_URL, json={"about_you": "a\x00b"}).status_code == 422
    assert store.executes == 0


def test_put_lone_surrogate_refused(client, store):
    r = client.put(
        _URL,
        content=b'{"about_you": "\\ud800"}',
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422
    assert store.executes == 0


def test_put_unknown_field_refused(client, store):
    r = client.put(_URL, json={"user_id": "other", "about_you": "x"})
    assert r.status_code == 422
    assert store.executes == 0


def test_unauthenticated_401(monkeypatch, store):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-access-secret")
    monkeypatch.setenv("LUMOGIS_JWT_REFRESH_SECRET", "test-refresh-secret")
    with TestClient(main.app) as c:
        assert c.get(_URL).status_code == 401
        assert c.put(_URL, json={"about_you": "x"}).status_code == 401
    assert store.executes == 0


def test_put_cross_site_origin_403(monkeypatch, store):
    """The router fronts PUT with ``require_same_origin``: auth on, cookie-style request
    (no Bearer), a foreign Origin never reaches the write.

    A mini app, because the real app's auth gate answers 401 to a request with no
    Bearer before any route runs; this proves the router's own wiring.
    """
    from fastapi import FastAPI
    from routes.api_v1.member_instructions import router

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.delenv("LUMOGIS_PUBLIC_ORIGIN", raising=False)
    mini = FastAPI()
    mini.include_router(router)
    mini.dependency_overrides[require_user] = lambda: _ALICE
    c = TestClient(mini)
    r = c.put(_URL, json={"about_you": "x"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert store.rows == {}
    ok = c.put(_URL, json={"about_you": "x"}, headers={"Origin": "http://testserver"})
    assert ok.status_code == 200


def test_two_members_isolated(client, as_user, store):
    client.put(_URL, json={"about_you": "ALICE-TEXT"})
    as_user["user"] = _BOB
    assert client.get(_URL).json()["about_you"] == ""
    client.put(_URL, json={"about_you": "BOB-TEXT"})
    as_user["user"] = _ALICE
    assert client.get(_URL).json()["about_you"] == "ALICE-TEXT"
    assert set(store.rows) == {"alice", "bob"}


def test_put_db_error_500_without_text_in_log(client, store, caplog):
    store.raise_on_execute = RuntimeError("db down")
    marker = "MARKER-9c1d-never-log-me"
    with caplog.at_level(logging.DEBUG):
        r = client.put(_URL, json={"about_you": marker})
    assert r.status_code == 500
    assert r.json() == {"detail": "member_instructions_update_failed"}
    assert marker not in caplog.text
    assert "RuntimeError" in caplog.text


def test_put_pool_exhausted_is_503_not_500(client, store):
    from ports.metadata_store import PoolExhaustedError

    store.raise_on_execute = PoolExhaustedError("all busy")
    r = client.put(_URL, json={"about_you": "x"})
    assert r.status_code == 503
    assert r.headers.get("Retry-After") == "1"


def test_auth_off_default_user_round_trip(monkeypatch, store):
    """AUTH_ENABLED=false: no override, the synthetic ``default`` user."""
    monkeypatch.setenv("AUTH_ENABLED", "false")
    with TestClient(main.app) as c:
        assert c.get(_URL).status_code == 200
        r = c.put(_URL, json={"about_you": "hello"})
        assert r.status_code == 200 and r.json()["active"] is True
        assert "default" in store.rows
        from services import member_instructions as svc

        assert svc.system_block("default") is not None  # the chat reads the same row (E3)


def test_response_is_json_serialisable_numbers(client):
    r = client.put(_URL, json={"about_you": "x"})
    assert json.loads(r.text)["limits"] == {"about_you": 1000, "answer_style": 1000}
