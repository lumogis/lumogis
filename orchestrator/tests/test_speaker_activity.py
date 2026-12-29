# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What a speaker switched, on Activity (LUM-1214): the row, its event type and who gets it."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from services.audit_taxonomy import action_names_for_event_type
from services.audit_taxonomy import derive_event_type
from services.audit_taxonomy import enrich_audit_row
from services.speaker.activity import Device
from services.speaker.activity import record

import config

_ROW = ("ha-speakers", "speaker_device_switched")


class _Store:
    def __init__(self):
        self.sent: list[tuple[str, tuple]] = []

    def fetch_one(self, sql, params=()):
        self.sent.append((sql, params))
        return {"id": 1, "cnt": 0}

    def fetch_all(self, sql, params=()):
        self.sent.append((sql, params))
        return []


@pytest.fixture
def store(monkeypatch):
    store = _Store()
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    return store


def _record(devices, **kw):
    record(**{"action": "dimmer", "speaker": "Office", "approved": False, **kw}, devices=devices)


def test_record_writes_one_row_for_the_speakers(store):
    _record(
        [
            Device("light.desk", "Desk lamp", "done", "brightness to 50 percent"),
            Device("switch.relay", "Front relay", "left_out"),
        ],
        approved=True,
    )

    ((sql, params),) = store.sent
    assert sql.startswith("INSERT INTO audit_log")
    assert params[:4] == (*_ROW, "homeassistant", "DO")
    assert json.loads(params[4]) == {"action": "dimmer", "speaker": "Office"}
    assert json.loads(params[5]) == {
        "devices": [
            {
                "id": "light.desk",
                "name": "Desk lamp",
                "result": "done",
                "change": "brightness to 50 percent",
            },
            {"id": "switch.relay", "name": "Front relay", "result": "left_out", "change": None},
        ],
        "approved": True,
    }


def test_record_cleans_names(store):
    _record(
        [
            Device("light.a", "Desk\nlamp\x00\u202e", "done"),
            Device("light.b", "x" * 200, "failed"),
            Device("light.c", "\x07", "unsure"),
        ],
        speaker="Off\x1bice",
    )

    params = store.sent[0][1]
    assert json.loads(params[4])["speaker"] == "Office"
    names = [d["name"] for d in json.loads(params[5])["devices"]]
    assert names == ["Desk lamp", "x" * 80, "light.c"]


@pytest.mark.parametrize("devices", [[], [Device("lock.front", "Front door", "left_out")]])
def test_record_writes_nothing_when_nothing_was_sent(store, devices):
    _record(devices)
    assert store.sent == []


def test_record_never_raises(monkeypatch):
    def _down():
        raise RuntimeError("database down")

    monkeypatch.setattr(config, "get_metadata_store", _down)
    _record([Device("light.a", "Lamp", "done")])
    _record([Device("light.a", None, "done")])  # a caller's mistake
    _record(None)


def test_speaker_rows_have_their_own_event_type():
    assert derive_event_type(_ROW[1], "homeassistant") == "house.speaker.switched"
    for key in ("house.speaker.switched", "house.speaker"):
        assert action_names_for_event_type(key).action_names == (_ROW[1],)


def test_only_speaker_rows_say_shared():
    row = {"connector": "homeassistant", "mode": "DO", "scope": "personal"}
    assert enrich_audit_row({**row, "action_name": _ROW[1]})["scope"] == "shared"
    assert enrich_audit_row({**row, "action_name": "send_email"})["scope"] == "personal"


def test_speaker_rows_are_not_counted_as_executed_actions(store):
    from actions.audit import count_audit

    count_audit(user_id="anna", event_type="action.executed")
    sql, params = store.sent[0]
    assert "action_name NOT IN" in sql and _ROW[1] in params


def test_audit_readers_add_the_speaker_rows_only_when_asked(store):
    from actions import audit

    for household in (False, True):
        store.sent.clear()
        audit.get_audit(user_id="anna", household=household)
        audit.get_audit_after_id(user_id="anna", household=household)
        audit.count_audit(user_id="anna", household=household)
        assert len(store.sent) == 3
        for sql, params in store.sent:
            if household:
                assert "(user_id = %s OR (user_id = %s AND action_name = %s))" in sql
                assert params[:3] == ("anna", *_ROW)
            else:
                assert "WHERE user_id = %s" in sql and " OR " not in sql
                assert "ha-speakers" not in params


@pytest.fixture
def calls(monkeypatch):
    """The keywords the two Activity routes pass to the readers, as an admin called ``root``."""
    import auth
    import main
    import routes.api_v1.audit as v1_audit
    from actions import audit

    seen: list[dict] = []

    async def _stop(_sec):
        raise asyncio.CancelledError()

    monkeypatch.setattr(audit, "get_audit", lambda **kw: seen.append(kw) or [])
    monkeypatch.setattr(audit, "count_audit", lambda **kw: seen.append(kw) or 0)
    monkeypatch.setattr(audit, "get_audit_after_id", lambda **kw: seen.append(kw) or [])
    monkeypatch.setattr(v1_audit.asyncio, "sleep", _stop)
    monkeypatch.setattr(
        v1_audit,
        "get_user",
        lambda req: auth.UserContext(user_id="root", role="admin", is_authenticated=True),
    )

    def _get(params):
        seen.clear()
        with TestClient(main.app) as client:
            assert client.get("/api/v1/audit", params=params).status_code == 200
            with client.stream("GET", "/api/v1/audit/stream", params=params) as resp:
                assert resp.status_code == 200
                try:
                    next(resp.iter_text())
                except Exception:  # the stream is cancelled after its first poll
                    pass
        assert len(seen) == 3
        return [kw["household"] for kw in seen]

    return _get


@pytest.mark.parametrize("params", [{}, {"as_user": "root"}])
def test_own_activity_includes_the_speaker_rows(calls, params):
    assert calls(params) == [True, True, True]


def test_another_members_activity_does_not_add_the_speaker_rows(calls):
    assert calls({"as_user": "bob"}) == [False, False, False]
