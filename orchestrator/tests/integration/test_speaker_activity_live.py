# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Who sees what a speaker switched, through the real app on real Postgres (LUM-1214)."""

from __future__ import annotations

import asyncio
import json
import os
import uuid

import pytest
from fastapi.testclient import TestClient
from services.speaker import SPEAKER_USER_ID
from services.speaker.activity import Device
from services.speaker.activity import record
from tests.integration._pgguard import require_postgres

import config


@pytest.fixture
def app(monkeypatch):
    try:
        from adapters.postgres_store import PostgresStore

        store = PostgresStore(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            user=os.environ.get("POSTGRES_USER", "lumogis"),
            password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
            dbname=os.environ.get("POSTGRES_DB", "lumogis"),
        )
        if not store.ping():
            raise RuntimeError("postgres ping failed")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-speaker-activity-secret-do-not-use")
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    tag = uuid.uuid4().hex[:8]
    ids = {"admin": f"adm-{tag}", "anna": f"anna-{tag}", "ben": f"ben-{tag}"}
    for key, user_id in ids.items():
        store.execute(
            "INSERT INTO users (id, email, password_hash, role) VALUES (%s, %s, 'x', %s)",
            (user_id, f"{user_id}@home.lan", "admin" if key == "admin" else "user"),
        )
    # Every member sees the speaker rows, so rows other modules left would be counted here.
    store.execute("DELETE FROM audit_log WHERE user_id = %s", (SPEAKER_USER_ID,))
    # Rows of this test only, on a database other modules may have written to.
    since = store.fetch_one("SELECT COALESCE(MAX(id), 0) AS id FROM audit_log")["id"]
    import main
    from auth import mint_access_token

    def as_(who: str) -> dict:
        role = "admin" if who == "admin" else "user"
        return {"Authorization": f"Bearer {mint_access_token(ids[who], role)}"}

    yield type(
        "App", (), {"c": TestClient(main.app), "ids": ids, "as_": staticmethod(as_), "since": since}
    )
    store.execute("DELETE FROM audit_log WHERE id > %s", (since,))
    for user_id in ids.values():
        store.execute("DELETE FROM users WHERE id = %s", (user_id,))


def _switch(speaker: str) -> None:
    record(
        action="turn_off",
        speaker=speaker,
        devices=[Device("light.desk", "Desk lamp", "done", "turned off")],
        approved=False,
    )


def _other_speaker_action() -> None:
    config.get_metadata_store().execute(
        "INSERT INTO audit_log (user_id, action_name, connector, mode) "
        "VALUES (%s, 'speaker_something_else', 'homeassistant', 'DO')",
        (SPEAKER_USER_ID,),
    )


def _list(app, who, **params):
    resp = app.c.get("/api/v1/audit", headers=app.as_(who), params={"limit": 200, **params})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == len(body["audit"])
    return body["audit"]


@pytest.mark.parametrize("event_type", [None, "house.speaker"])
def test_both_members_see_the_row_and_the_count_matches(app, event_type):
    _switch("Office")
    _other_speaker_action()
    params = {"event_type": event_type} if event_type else {}

    for who in ("anna", "ben", "admin"):
        (row,) = _list(app, who, **params)
        assert row["action_name"] == "speaker_device_switched"
        assert row["event_type"] == "house.speaker.switched"
        assert json.loads(row["result_summary"])["devices"][0]["name"] == "Desk lamp"


def test_reading_another_member_does_not_add_the_speaker_row(app):
    _switch("Office")

    assert _list(app, "admin", as_user=app.ids["anna"]) == []
    assert len(_list(app, "admin", as_user=app.ids["admin"])) == 1


def test_the_stream_carries_the_speaker_row_but_no_other_speaker_action(app, monkeypatch):
    import routes.api_v1.audit as v1_audit

    _other_speaker_action()
    _switch("Kitchen")

    async def _stop(_sec):
        raise asyncio.CancelledError()

    monkeypatch.setattr(v1_audit.asyncio, "sleep", _stop)
    seen = ""
    with app.c.stream(
        "GET", "/api/v1/audit/stream", headers=app.as_("ben"), params={"since_id": app.since}
    ) as resp:
        assert resp.status_code == 200
        try:
            for chunk in resp.iter_text():
                seen += chunk
        except Exception:  # the stream is cancelled after its first poll
            pass

    assert "speaker_device_switched" in seen
    assert "speaker_something_else" not in seen
