# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1048 — the chat list's two sections (``section=mine|household``) and ``shared_by``.

Runs on ``SessionsMemoryMetadataStore`` (a string-matching emulation: arm A and the
keyset bound are real-Postgres only), so this file proves **shapes and routing**: the
section → arm mapping, pinned per section, ``shared_by`` and its failure path, the 422.
Cross-user isolation and keyset paging on real Postgres live in
``tests/integration/test_two_user_conversation_isolation_live.py`` and
``tests/integration/test_conversation_share_live.py``.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from types import SimpleNamespace

import pytest
from auth import UserContext
from fastapi.testclient import TestClient
from tests.sessions_memory_store import SessionsMemoryMetadataStore

import config
from services import conversations as conv
from services import projection as proj
from services import users

ANNA = "anna-uid"
BOB = "bob-uid"


@pytest.fixture
def store():
    s = SessionsMemoryMetadataStore()
    config._instances["metadata_store"] = s
    return s


@pytest.fixture
def people(monkeypatch):
    """The users table, as ``list_users()`` returns it; mutable per test."""
    rows = {
        ANNA: SimpleNamespace(id=ANNA, email="anna@home.lan", display_name="Anna"),
        BOB: SimpleNamespace(id=BOB, email="bob@home.lan", display_name=None),
    }
    calls = {"n": 0}

    def _list_users():
        calls["n"] += 1
        return list(rows.values())

    monkeypatch.setattr(users, "list_users", _list_users)
    monkeypatch.setattr(users, "get_user_by_id", lambda uid: rows.get(uid))
    return SimpleNamespace(rows=rows, calls=calls)


def _user(uid):
    return UserContext(user_id=uid, is_authenticated=True, role="user", allows_shared=True)


def _source(store, uid, summary="A summary", age_min=0):
    sid = str(uuid.uuid4())
    store.sessions[sid] = {
        "session_id": uuid.UUID(sid),
        "summary": summary,
        "topics": ["t"],
        "entities": [],
        "entity_ids": [],
        "user_id": uid,
        "scope": "personal",
        "published_from": None,
        "updated_at": datetime.now(timezone.utc) - timedelta(minutes=age_min),
    }
    return sid


def _share(store, sid, owner):
    r = store.sessions[sid]
    proj.project_session(
        {k: r[k] for k in ("session_id", "summary", "topics", "entities", "entity_ids")},
        target_scope="shared",
        actor=_user(owner),
    )
    return str(proj.projection_pk("sessions", sid, "shared"))


def _ids(rows):
    return [r.conversation_id for r in rows]


# --- service: section → arms ---------------------------------------------------


def test_section_absent_is_unchanged(store, people):
    shared = _share(store, _source(store, ANNA), ANNA)
    own = _source(store, BOB)  # summarised after the share, so newer
    rows, _ = conv.list_conversations(_user(BOB))
    mine, _ = conv.list_conversations(_user(BOB), scope_filter="personal")
    household, _ = conv.list_conversations(_user(BOB), scope_filter="household")
    # The union is exactly both sections, newest first.
    assert _ids(rows) == [own, shared]
    assert set(_ids(rows)) == set(_ids(mine)) | set(_ids(household))


def test_section_mine_has_only_own_rows(store, people):
    own = _source(store, BOB)
    _share(store, _source(store, ANNA), ANNA)
    rows, _ = conv.list_conversations(_user(BOB), scope_filter="personal")
    assert _ids(rows) == [own]
    assert all(r.is_owner for r in rows)
    assert all(r.shared_by is None for r in rows)


def test_section_household_has_only_others_shared_rows(store, people):
    _source(store, BOB)
    shared = _share(store, _source(store, ANNA), ANNA)
    rows, _ = conv.list_conversations(_user(BOB), scope_filter="household")
    assert _ids(rows) == [shared]
    assert rows[0].is_owner is False
    assert rows[0].share_status == "shared"
    assert rows[0].shared_by == "Anna"


def test_household_never_holds_other_members_personal_chats(store, people):
    personal = _source(store, ANNA)
    for section in ("personal", "household"):
        rows, _ = conv.list_conversations(_user(BOB), scope_filter=section)
        assert personal not in _ids(rows)


def test_own_shared_chat_stays_in_mine(store, people):
    sid = _source(store, BOB)
    proj_id = _share(store, sid, BOB)
    mine, _ = conv.list_conversations(_user(BOB), scope_filter="personal")
    household, _ = conv.list_conversations(_user(BOB), scope_filter="household")
    assert _ids(mine) == [sid]
    assert mine[0].share_status == "shared"
    assert mine[0].shared_by is None
    assert sid not in _ids(household) and proj_id not in _ids(household)


def test_shared_by_uses_display_name_then_local_part(store, people):
    _share(store, _source(store, ANNA), ANNA)
    rows, _ = conv.list_conversations(_user(BOB), scope_filter="household")
    assert rows[0].shared_by == "Anna"
    people.rows[ANNA].display_name = None
    rows, _ = conv.list_conversations(_user(BOB), scope_filter="household")
    assert rows[0].shared_by == "anna"
    assert "@" not in rows[0].shared_by


def test_system_row_has_no_shared_by(store, people):
    sid = _source(store, ANNA)
    store.sessions[sid]["scope"] = "system"
    rows, _ = conv.list_conversations(_user(BOB), scope_filter="household")
    assert _ids(rows) == [sid]
    assert rows[0].shared_by is None
    assert people.calls["n"] == 0  # no label lookup without a shared row


def test_own_rows_make_no_label_lookup(store, people):
    _source(store, BOB)
    conv.list_conversations(_user(BOB), scope_filter="personal")
    assert people.calls["n"] == 0


def test_shared_by_none_when_lookup_fails(store, people, monkeypatch, caplog):
    shared = _share(store, _source(store, ANNA), ANNA)

    def boom(_ids):
        raise RuntimeError("SELECT * FROM users -- secret detail")

    monkeypatch.setattr(users, "display_labels_for", boom)
    with caplog.at_level(logging.WARNING, logger="services.conversations"):
        rows, _ = conv.list_conversations(_user(BOB), scope_filter="household")
    assert _ids(rows) == [shared]
    assert rows[0].shared_by is None
    msgs = [r.getMessage() for r in caplog.records if "shared_by lookup failed" in r.getMessage()]
    assert msgs == ["list_conversations: shared_by lookup failed — RuntimeError"]


# --- users.display_labels_for ---------------------------------------------------


def test_display_labels_for_empty_makes_no_query(people):
    assert users.display_labels_for([]) == {}
    assert people.calls["n"] == 0


def test_display_labels_for_default_and_unknown_are_none(people):
    out = users.display_labels_for(["default", "nobody", ANNA])
    assert out == {"default": None, "nobody": None, ANNA: "Anna"}
    assert people.calls["n"] == 1


def test_display_labels_for_matches_display_label_for(people):
    out = users.display_labels_for([ANNA, BOB])
    assert out == {ANNA: users.display_label_for(ANNA), BOB: users.display_label_for(BOB)}
    assert out[BOB] == "bob"


# --- route: section parameter ---------------------------------------------------


@pytest.fixture
def client(store):
    import main

    with TestClient(main.app) as c:
        yield c


def test_section_invalid_is_422(client):
    assert client.get("/api/v1/conversations?section=all").status_code == 422


@pytest.mark.parametrize(
    ("section", "expected"),
    [(None, None), ("mine", "personal"), ("household", "household")],
)
def test_route_maps_section_to_scope_filter(client, monkeypatch, section, expected):
    seen: dict = {}

    def fake_list(user, *, limit, cursor, scope_filter):
        seen["scope_filter"] = scope_filter
        return [], None

    pinned_calls = {"n": 0}

    def fake_pinned(user):
        pinned_calls["n"] += 1
        return []

    monkeypatch.setattr(conv, "list_conversations", fake_list)
    monkeypatch.setattr(conv, "list_pinned_conversations", fake_pinned)
    url = "/api/v1/conversations" + (f"?section={section}" if section else "")
    resp = client.get(url)
    assert resp.status_code == 200
    assert seen["scope_filter"] == expected
    # Pinned rides on the first page of every section except household.
    assert pinned_calls["n"] == (0 if section == "household" else 1)
    assert resp.json()["pinned"] == []


def test_route_rows_carry_shared_by(client, store, people, monkeypatch):
    # The TestClient caller is the single-user "default"; Anna's shared chat is household.
    shared = _share(store, _source(store, ANNA), ANNA)
    body = client.get("/api/v1/conversations?section=household").json()
    assert [c["conversation_id"] for c in body["conversations"]] == [shared]
    assert body["conversations"][0]["shared_by"] == "Anna"
    assert body["pinned"] == []
