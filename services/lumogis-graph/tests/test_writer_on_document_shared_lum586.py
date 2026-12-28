# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-586: the KG-side DOCUMENT_SHARED handler (graph.writer.on_document_shared).

Hermetic — ``projection.project_entity_into_graph`` / ``delete_shared_entity_node`` and
the graph-projected-at stamp are stubbed at the port; the handler converges on the shared
row (LUM-1083). Pins: field mapping from the webhook refs, the
skip of malformed refs, and that ``graph_projected_at`` is stamped ONLY on a
successful projection (so a failed sweep is retried by the reconcile backstop).
"""

from __future__ import annotations

import projection
from conftest import MockGraphStore
from graph import writer

import config


class _RowStore:
    """A store with no tombstones (LUM-966) whose shared rows answer the converge read.

    ``rows`` maps ``proj_entity_id`` -> ``{name, entity_type, published_from}``; a ref
    with no entry has no shared row (LUM-1083: the row is the authority).
    """

    def __init__(self, rows: dict[str, dict] | None = None):
        self.rows = rows or {}

    def fetch_one(self, sql, params=None):
        if "FROM entities WHERE entity_id" in sql:
            return self.rows.get(params[0])
        return None  # entity_deletions: nothing deleted


def _row(name, kind, src):
    return {"name": name, "entity_type": kind, "published_from": src}


def _wire(monkeypatch, rows, *, project_result=True):
    monkeypatch.setattr(config, "get_graph_store", lambda: MockGraphStore())
    monkeypatch.setattr(config, "get_metadata_store", lambda: _RowStore(rows))

    calls: list[dict] = []
    deleted: list[str] = []

    def _fake_project(**kw):
        calls.append(kw)
        return project_result

    def _fake_delete(*, proj_entity_id, user_id, target_scope="shared"):
        deleted.append(proj_entity_id)
        return 1

    monkeypatch.setattr(projection, "project_entity_into_graph", _fake_project)
    monkeypatch.setattr(projection, "delete_shared_entity_node", _fake_delete)

    stamped: list[str] = []
    monkeypatch.setattr(
        writer,
        "_stamp_graph_projected_at",
        lambda table, key, val, user_id, ms=None, **kw: stamped.append(val),
    )
    return calls, stamped, deleted


def test_on_document_shared_projects_each_ref_from_its_row(monkeypatch):
    calls, stamped, _ = _wire(
        monkeypatch, {"s1": _row("Ada", "PERSON", "e1"), "s2": _row("Bab", "PERSON", "e2")}
    )
    writer.on_document_shared(
        file_path="/d.pdf",
        user_id="alice",
        entities=[
            {"src_entity_id": "e1", "proj_entity_id": "s1", "name": "Ada", "entity_type": "PERSON"},
            {"src_entity_id": "e2", "proj_entity_id": "s2", "name": "Bab", "entity_type": "PERSON"},
        ],
    )
    assert [c["src_entity_id"] for c in calls] == ["e1", "e2"]
    assert [c["proj_entity_id"] for c in calls] == ["s1", "s2"]
    assert all(c["target_scope"] == "shared" and c["actor_user_id"] == "alice" for c in calls)
    assert stamped == ["s1", "s2"]


def test_on_document_shared_skips_refs_missing_ids(monkeypatch):
    calls, stamped, _ = _wire(monkeypatch, {"s3": _row("Z", "PERSON", "e3")})
    writer.on_document_shared(
        file_path="/d.pdf",
        user_id="alice",
        entities=[
            {"src_entity_id": "e1", "proj_entity_id": "", "name": "X", "entity_type": "PERSON"},
            {"proj_entity_id": "s2", "name": "Y", "entity_type": "PERSON"},
            {"src_entity_id": "e3", "proj_entity_id": "s3", "name": "Z", "entity_type": "PERSON"},
        ],
    )
    assert [c["proj_entity_id"] for c in calls] == ["s3"]
    assert stamped == ["s3"]


def test_on_document_shared_does_not_stamp_on_projection_failure(monkeypatch):
    calls, stamped, _ = _wire(
        monkeypatch, {"s1": _row("Ada", "PERSON", "e1")}, project_result=False
    )
    writer.on_document_shared(
        file_path="/d.pdf",
        user_id="alice",
        entities=[
            {"src_entity_id": "e1", "proj_entity_id": "s1", "name": "Ada", "entity_type": "PERSON"},
        ],
    )
    assert len(calls) == 1
    assert stamped == [], "unstamped rows are retried by reconcile_shared_entities"


def test_on_document_shared_ignores_payload_name(monkeypatch):
    """LUM-1083: a late event carrying a pre-rename name writes the row's name."""
    calls, _, _ = _wire(monkeypatch, {"s1": _row("New", "ORG", "e1")})
    writer.on_document_shared(
        file_path="/d.pdf",
        user_id="alice",
        entities=[
            {"src_entity_id": "e1", "proj_entity_id": "s1", "name": "Old", "entity_type": "PERSON"}
        ],
    )
    assert [(c["name"], c["entity_type"]) for c in calls] == [("New", "ORG")]


def test_on_document_shared_after_unshare_writes_nothing(monkeypatch):
    """LUM-1083: no shared row (unshared meanwhile) -> delete the node, never MERGE one."""
    calls, stamped, deleted = _wire(monkeypatch, {})
    writer.on_document_shared(
        file_path="/d.pdf",
        user_id="alice",
        entities=[
            {"src_entity_id": "e1", "proj_entity_id": "s1", "name": "Ada", "entity_type": "PERSON"}
        ],
    )
    assert calls == [] and stamped == []
    assert deleted == ["s1"]


def test_on_document_shared_noop_without_graph_store(monkeypatch):
    monkeypatch.setattr(config, "get_graph_store", lambda: None)
    called = {"n": 0}

    def _fake_project(**kw):
        called["n"] += 1
        return True

    monkeypatch.setattr(projection, "project_entity_into_graph", _fake_project)
    writer.on_document_shared(
        file_path="/d.pdf",
        user_id="alice",
        entities=[{"src_entity_id": "e1", "proj_entity_id": "s1", "name": "A", "entity_type": "P"}],
    )
    assert called["n"] == 0
