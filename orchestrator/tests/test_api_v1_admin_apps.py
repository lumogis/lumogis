# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``GET /api/v1/admin/apps`` — every optional part and its status (LUM-1061).

The member count query runs for real against an in-memory SQLite ``sources``
table (the SQL is plain ANSI: ``CASE``, ``COUNT(DISTINCT)``, ``GROUP BY 1``), so
the distinct-member rule is exercised, not assumed.
"""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import config
from services import admin_apps

URL = "/api/v1/admin/apps"


class SqliteStore:
    def __init__(self) -> None:
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            "CREATE TABLE sources (id INTEGER PRIMARY KEY, user_id TEXT, source_type TEXT)"
        )
        self.fail = False

    def add(self, user_id: str, source_type: str) -> None:
        self.db.execute(
            "INSERT INTO sources (user_id, source_type) VALUES (?, ?)", (user_id, source_type)
        )

    def fetch_all(self, query: str, params: tuple | None = None) -> list[dict]:
        if self.fail:
            raise RuntimeError("password=secret relation sources does not exist")
        assert params is None  # constant SQL, no user input
        return [dict(r) for r in self.db.execute(query).fetchall()]


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def world(monkeypatch):
    store = SqliteStore()
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    monkeypatch.setenv("STT_BACKEND", "none")
    w = SimpleNamespace(store=store, graph_state="off")
    from services import graph_status

    monkeypatch.setattr(
        graph_status, "build_graph_status", lambda *a, **k: SimpleNamespace(state=w.graph_state)
    )
    return w


def _hdr(monkeypatch, role: str = "admin") -> dict[str, str]:
    monkeypatch.setenv("AUTH_SECRET", "test-admin-apps-secret-do-not-use-xx")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    from auth import mint_access_token

    user = "admin-1" if role == "admin" else "bob"
    return {"Authorization": f"Bearer {mint_access_token(user, role)}"}


def _parts(client, monkeypatch) -> dict:
    r = client.get(URL, headers=_hdr(monkeypatch))
    assert r.status_code == 200, r.text
    parts = r.json()["parts"]
    assert [p["id"] for p in parts] == [
        "email",
        "feeds",
        "paperless",
        "knowledge_graph",
        "voice",
        "web_search",
        "home_assistant",
        "text_cleaner",
    ]
    return {p["id"]: p for p in parts}


def test_member_gets_403(client, monkeypatch, world) -> None:
    assert client.get(URL, headers=_hdr(monkeypatch, "user")).status_code == 403


def test_no_session_401(client, monkeypatch) -> None:
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-admin-apps-401-secret-do-not-use")
    assert client.get(URL).status_code == 401


def test_nothing_set_up(client, monkeypatch, world) -> None:
    p = _parts(client, monkeypatch)
    for part in ("email", "feeds", "paperless"):
        assert p[part] == {"id": part, "status": "not_set_up", "members_set_up": 0}
    assert p["knowledge_graph"]["status"] == "not_set_up"
    assert p["voice"]["status"] == "not_installed"
    assert "members_set_up" not in p["voice"] or p["voice"]["members_set_up"] is None


def test_counts_distinct_members_per_part(client, monkeypatch, world) -> None:
    world.store.add("alice", "imap")
    world.store.add("alice", "imap")  # a second mailbox of the same member
    world.store.add("bob", "imap")
    world.store.add("carol", "rss")
    world.store.add("carol", "page")  # a feed and a web page: one member
    world.store.add("dave", "paperless")
    world.store.add("erin", "caldav")  # not a part on this page
    p = _parts(client, monkeypatch)
    assert p["email"] == {"id": "email", "status": "set_up", "members_set_up": 2}
    assert p["feeds"] == {"id": "feeds", "status": "set_up", "members_set_up": 1}
    assert p["paperless"] == {"id": "paperless", "status": "set_up", "members_set_up": 1}


@pytest.mark.parametrize(
    ("state", "status"),
    [
        ("on", "on"),
        ("starting", "changing"),
        ("stopping", "changing"),
        ("start_failed", "needs_attention"),
        ("stop_failed", "needs_attention"),
        ("service_unreachable", "needs_attention"),
        ("service_wiring_failed", "needs_attention"),
        ("unsupported_mode", "needs_attention"),
        ("off", "not_set_up"),
        ("off_low_memory", "not_set_up"),
    ],
)
def test_kg_state_mapping(client, monkeypatch, world, state, status) -> None:
    world.graph_state = state
    assert _parts(client, monkeypatch)["knowledge_graph"]["status"] == status


def test_kg_mapping_covers_every_graph_state() -> None:
    from typing import get_args

    from models.api_v1 import KnowledgeGraphState

    assert set(admin_apps._GRAPH_STATUS) == set(get_args(KnowledgeGraphState))


def test_statuses_voice_on(client, monkeypatch, world) -> None:
    monkeypatch.setenv("STT_BACKEND", "whisper_sidecar")
    assert _parts(client, monkeypatch)["voice"]["status"] == "on"


def test_db_failure_reports_zero_not_500(client, monkeypatch, world, caplog) -> None:
    import logging

    world.store.fail = True
    with caplog.at_level(logging.WARNING, logger="services.admin_apps"):
        p = _parts(client, monkeypatch)
    assert p["email"]["status"] == "not_set_up" and p["email"]["members_set_up"] == 0
    assert any("sources unavailable — RuntimeError" in r.getMessage() for r in caplog.records)
    assert not any("secret" in r.getMessage() for r in caplog.records)


def test_graph_failure_needs_attention_not_500(client, monkeypatch, world) -> None:
    from services import graph_status

    def boom(*a, **k):
        raise RuntimeError("registry down")

    monkeypatch.setattr(graph_status, "build_graph_status", boom)
    assert _parts(client, monkeypatch)["knowledge_graph"]["status"] == "needs_attention"


def test_response_has_no_user_ids(client, monkeypatch, world) -> None:
    for uid in ("alice-7f3e", "bob-91aa"):
        world.store.add(uid, "imap")
        world.store.add(uid, "rss")
    r = client.get(URL, headers=_hdr(monkeypatch))
    assert "alice-7f3e" not in r.text and "bob-91aa" not in r.text


@pytest.mark.parametrize(
    ("state", "status"),
    [
        ("on", "on"),
        ("starting", "changing"),
        ("stopping", "changing"),
        ("start_failed", "needs_attention"),
        ("stop_failed", "needs_attention"),
        ("unreachable", "needs_attention"),
        ("off", "not_set_up"),
    ],
)
def test_web_search_state_mapping(client, monkeypatch, world, state, status) -> None:
    from services import web_search_toggle

    monkeypatch.setattr(web_search_toggle, "status", lambda now=None: {"state": state})
    assert _parts(client, monkeypatch)["web_search"]["status"] == status


def test_home_assistant_part_status(client, monkeypatch, world) -> None:
    """Not connected reads not_set_up; on reads on; a failing read reads needs_attention."""
    from services.house import connection

    from services import credential_tiers

    monkeypatch.setattr(credential_tiers, "household_get_record", lambda c: None)
    assert _parts(client, monkeypatch)["home_assistant"]["status"] == "not_set_up"

    monkeypatch.setattr(credential_tiers, "household_get_record", lambda c: object())
    monkeypatch.setattr(connection, "enabled", lambda kind: True)
    connection.clear_cache()
    assert _parts(client, monkeypatch)["home_assistant"]["status"] == "on"

    monkeypatch.setattr(connection, "enabled", lambda kind: False)
    connection.clear_cache()
    assert _parts(client, monkeypatch)["home_assistant"]["status"] == "not_set_up"

    def boom(connector):
        raise RuntimeError("db down")

    monkeypatch.setattr(credential_tiers, "household_get_record", boom)
    assert _parts(client, monkeypatch)["home_assistant"]["status"] == "needs_attention"
