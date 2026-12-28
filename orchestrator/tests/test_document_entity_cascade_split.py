# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``share_entry_via_documents`` and ``retract_split_original`` (LUM-968)."""

from __future__ import annotations

import pytest
from auth import UserContext
from events import Event

import config
from services import document_entity_cascade as cascade
from services import projection

USER = UserContext(user_id="alice", is_authenticated=True)
ROW = {"entity_id": "new-1", "name": "Peter K", "entity_type": "PERSON"}


class MS:
    def __init__(self, shared=(), still=False, boom=False):
        self.shared = list(shared)
        self.still = still
        self.boom = boom
        self.log: list[tuple[str, tuple]] = []

    def fetch_all(self, sql, params=None):
        if self.boom:
            raise RuntimeError("store down")
        self.log.append((sql, tuple(params or ())))
        if "FROM file_index" in sql:
            return [{"file_path": p} for p in self.shared if p in params[1]]
        return []

    def fetch_one(self, sql, params=None):
        if self.boom:
            raise RuntimeError("store down")
        self.log.append((sql, tuple(params or ())))
        return {"present": 1} if self.still else None


@pytest.fixture
def env(monkeypatch):
    rec = {"project": [], "fired": [], "retract": []}
    monkeypatch.setattr(cascade, "_graph_feature_enabled", lambda: rec.get("graph", True))
    monkeypatch.setattr(
        projection,
        "project_entity",
        lambda row, **kw: rec["project"].append((row["entity_id"], kw)) or {"entity_id": "proj-1"},
    )
    monkeypatch.setattr(
        cascade.hooks,
        "fire_background",
        lambda ev, **kw: rec["fired"].append((ev, kw)),
    )
    monkeypatch.setattr(
        cascade,
        "retract_removed_entities_on_reingest",
        lambda **kw: rec["retract"].append(kw) or 1,
    )

    def use(ms):
        monkeypatch.setattr(config, "get_metadata_store", lambda: ms)
        return ms

    rec["use"] = use
    return rec


def test_C1_share_entry_via_documents_graph_off_or_no_paths_is_a_no_op(env):
    env["use"](MS(shared=["/d/1.md"]))
    assert cascade.share_entry_via_documents(ROW, actor=USER, file_paths=[]) == (False, [])
    env["graph"] = False
    assert cascade.share_entry_via_documents(ROW, actor=USER, file_paths=["/d/1.md"]) == (False, [])
    assert env["project"] == []


def test_C2_share_entry_via_documents_unshared_paths_only(env):
    env["use"](MS(shared=[]))
    assert cascade.share_entry_via_documents(ROW, actor=USER, file_paths=["/d/1.md"]) == (False, [])
    assert env["project"] == [] and env["fired"] == []


def test_C3_share_entry_via_documents_projects_once_and_fires_one_batch(env):
    env["use"](MS(shared=["/d/1.md", "/d/2.md"]))
    got = cascade.share_entry_via_documents(
        ROW, actor=USER, file_paths=["/d/2.md", "/d/1.md", "/d/3.md"]
    )
    assert got == (True, ["/d/1.md", "/d/2.md"])
    ((eid, kw),) = env["project"]
    assert eid == "new-1" and kw["share_origin"] == "document" and kw["target_scope"] == "shared"
    ((ev, payload),) = env["fired"]
    assert ev == Event.DOCUMENT_SHARED and payload["file_path"] == "/d/1.md"
    assert [e["src_entity_id"] for e in payload["entities"]] == ["new-1"]


def test_C4_retract_split_original_skips_when_original_still_has_a_shared_path(env):
    env["use"](MS(still=True))
    assert (
        cascade.retract_split_original(
            original_id="o1", owner_user_id="alice", shared_paths=["/d/1.md"]
        )
        == 0
    )
    assert env["retract"] == []


def test_C5_retract_split_original_calls_reingest_retraction_with_first_path(env):
    env["use"](MS(still=False))
    n = cascade.retract_split_original(
        original_id="o1", owner_user_id="alice", shared_paths=["/d/1.md", "/d/2.md"]
    )
    assert n == 1
    assert env["retract"] == [
        {"file_path": "/d/1.md", "owner_user_id": "alice", "removed_entity_ids": ["o1"]}
    ]
    assert cascade.retract_split_original(original_id="o1", owner_user_id="a", shared_paths=[]) == 0


def test_C6_neither_helper_raises(env, monkeypatch):
    env["use"](MS(boom=True))
    assert cascade.share_entry_via_documents(ROW, actor=USER, file_paths=["/d/1.md"]) == (False, [])
    assert (
        cascade.retract_split_original(
            original_id="o1", owner_user_id="alice", shared_paths=["/d/1.md"]
        )
        == 0
    )
    env["use"](MS(shared=["/d/1.md"]))
    monkeypatch.setattr(
        projection, "project_entity", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
    )
    assert cascade.share_entry_via_documents(ROW, actor=USER, file_paths=["/d/1.md"]) == (
        False,
        ["/d/1.md"],
    )
