# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Speaker approvals go to enabled admins only; the role is rechecked on every tap (LUM-1120)."""

from __future__ import annotations

import uuid
from datetime import datetime
from datetime import timezone
from types import SimpleNamespace

import pytest
from services.speaker import requests as requests_mod

import config

REQUEST_ID = str(uuid.uuid4())


def _user(uid, role="user", disabled=False):
    return SimpleNamespace(id=uid, role=role, disabled=disabled)


def test_q1_candidates_are_the_enabled_admins_only(monkeypatch):
    users = [
        _user("A", "admin"),
        _user("B", "admin", disabled=True),
        _user("C", "user"),
    ]
    monkeypatch.setattr(requests_mod.users_service, "list_users", lambda: users)
    assert requests_mod.candidates() == ["A"]


class _Store:
    """Records every write; the one read returns an open request that A can see."""

    def __init__(self):
        self.writes = []
        self.row = {
            "id": uuid.UUID(REQUEST_ID),
            "kind": "action",
            "state": "open",
            "candidates": ["A"],
            "past": False,
            "claimed_by": None,
            "action": None,
            "args_hash": "x",
            "action_words": "turn on the oven",
            "utterance": "turn on the oven",
            "reason": "read_outside",
            "satellite_id": None,
            "area_id": None,
            "created_at": datetime.now(timezone.utc),
            "expires_at": datetime.now(timezone.utc),
        }

    def fetch_one(self, sql, params=()):
        if sql.lstrip().upper().startswith("SELECT"):
            return self.row
        self.writes.append(sql)
        return None

    def execute(self, sql, params=()):
        self.writes.append(sql)


@pytest.fixture
def store(monkeypatch):
    s = _Store()
    monkeypatch.setattr(config, "get_metadata_store", lambda: s)
    return s


def test_q2_a_demoted_admin_can_no_longer_see_or_approve(store, monkeypatch):
    monkeypatch.setattr(
        requests_mod.users_service, "get_user_by_id", lambda uid: _user("A", "admin")
    )
    assert requests_mod.get_for_member(REQUEST_ID, "A") is not None  # still an admin
    monkeypatch.setattr(
        requests_mod.users_service, "get_user_by_id", lambda uid: _user("A", "user")
    )
    assert requests_mod.get_for_member(REQUEST_ID, "A") is None
    assert requests_mod.approve(REQUEST_ID, "A").status == 404
    assert requests_mod.decline(REQUEST_ID, "A").status == 404
    assert store.writes == []  # not one UPDATE ran


def test_q3_only_an_enabled_admin_gets_a_list_and_the_table_is_not_read_for_others(monkeypatch):
    def no_store():
        raise AssertionError("the table was read")

    monkeypatch.setattr(config, "get_metadata_store", no_store)
    for who in (_user("A", "user"), _user("A", "admin", disabled=True), None):
        monkeypatch.setattr(requests_mod.users_service, "get_user_by_id", lambda uid, w=who: w)
        assert requests_mod.open_for("A") == []


def test_q2b_a_disabled_or_missing_admin_gets_404(store, monkeypatch):
    for gone in (_user("A", "admin", disabled=True), None):
        monkeypatch.setattr(requests_mod.users_service, "get_user_by_id", lambda uid, g=gone: g)
        assert requests_mod.decline(REQUEST_ID, "A").status == 404
    assert store.writes == []
