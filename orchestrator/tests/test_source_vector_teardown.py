# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Removing a source deletes its documents: the parts that need no database.

The listing query and the deletions themselves are proven against Postgres in
``integration/test_source_removal_live.py``. Here: the order in the route, what a
failure does to the other documents, and the existence check that guards the
clean-up after an ingest.
"""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest
from services.memory_purge import PurgeResult

import config
from services import document_purge
from services import external_document_index as ext_index

USER = "alice"
SOURCE = "11111111-1111-1111-1111-111111111111"
PATHS = [f"paperless://{SOURCE}/documents/{n}" for n in range(3)]


def _done(partial=False):
    ok = not partial
    return PurgeResult(
        postgres_deleted=True, qdrant_deleted=ok, graph_deleted=ok, qdrant_entities_deleted=ok
    )


@pytest.fixture
def three(monkeypatch):
    """A source with three listed documents; records what was asked to be deleted."""
    store = MagicMock()
    store.fetch_all.return_value = [{"path": p, "id": n} for n, p in enumerate(PATHS)]
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    calls: list[tuple[int, bool]] = []
    outcomes: dict[int, object] = {}

    def purge(*, user_id, document_id, stores=True):
        calls.append((document_id, stores))
        outcome = outcomes.get(document_id, _done(partial=not stores))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(document_purge, "purge_document", purge)
    return store, calls, outcomes


def test_one_failing_document_does_not_stop_the_others(three):
    _store, calls, outcomes = three
    outcomes[0] = RuntimeError("database gone")
    outcomes[1] = PurgeResult()  # the database part did not happen

    assert document_purge.purge_source_documents(user_id=USER, source_id=SOURCE) == (1, PATHS[:2])

    assert calls == [(0, True), (1, True), (2, True)]


def test_after_a_partial_result_the_rest_get_the_database_part_only(three):
    _store, calls, outcomes = three
    outcomes[0] = _done(partial=True)

    assert document_purge.purge_source_documents(user_id=USER, source_id=SOURCE) == (3, [])

    assert calls == [(0, True), (1, False), (2, False)]


def test_a_failed_listing_is_the_callers_error(three):
    store, calls, _outcomes = three
    store.fetch_all.side_effect = RuntimeError("database gone")

    with pytest.raises(RuntimeError, match="database gone"):
        document_purge.purge_source_documents(user_id=USER, source_id=SOURCE)

    assert calls == []


@pytest.mark.parametrize("outcome", [RuntimeError("database gone"), PurgeResult()])
def test_a_row_made_for_a_failed_delete_is_taken_out_again(three, monkeypatch, outcome):
    store, _calls, outcomes = three
    store.fetch_all.return_value = [{"path": PATHS[0], "id": None}]
    store.fetch_one.return_value = None
    outcomes[7] = outcome
    monkeypatch.setattr(ext_index, "record", lambda **kw: 7)
    removed: list[str] = []
    monkeypatch.setattr(ext_index, "remove", lambda **kw: removed.append(kw["logical_path"]))

    assert document_purge.purge_source_documents(user_id=USER, source_id=SOURCE) == (0, [PATHS[0]])

    assert removed == [PATHS[0]]


@pytest.mark.parametrize(
    ("answer", "removed"),
    [
        (None, False),
        ([], False),
        ({}, False),
        (MagicMock(), False),
        ({"removed": False}, False),
        ({"removed": True}, True),
    ],
)
def test_only_a_positive_answer_means_the_source_is_removed(monkeypatch, answer, removed):
    store = MagicMock()
    store.fetch_one.return_value = answer
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)

    assert document_purge.source_removed(USER, SOURCE) is removed


def test_a_database_that_raises_does_not_mean_removed(monkeypatch):
    store = MagicMock()
    store.fetch_one.side_effect = RuntimeError("database gone")
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)

    assert document_purge.source_removed(USER, SOURCE) is False


@pytest.mark.parametrize("fails", [False, True])
def test_the_route_deletes_documents_before_and_after_the_source_row(monkeypatch, fails):
    """The ledgers cascade with the row, so the first pass has to come before it."""
    from auth import UserContext
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routes import signals as mod

    order: list[str] = []
    passed_on: list[list[str]] = []

    class _RouteStore:
        @contextmanager
        def transaction(self):
            yield

        def fetch_one(self, sql, params=None):
            if sql.strip().upper().startswith("DELETE FROM SOURCES"):
                order.append("delete_source_row")
                return {"id": SOURCE}
            if "FROM sources" in sql:
                return {"id": SOURCE, "source_type": "paperless"}
            return None

        def execute(self, sql, params=None):
            return None

    def purge(**kw):
        order.append("documents")
        passed_on.append(list(kw.get("also", ())))
        if fails and len(order) > 1:
            raise RuntimeError("database gone")
        return 0, ["paperless://failed"]

    monkeypatch.setattr(config, "get_metadata_store", lambda: _RouteStore())
    monkeypatch.setattr(document_purge, "purge_source_documents", purge)

    app = FastAPI()
    app.include_router(mod.router)
    app.dependency_overrides[mod.require_user] = lambda: UserContext(
        user_id=USER, role="member", allows_shared=True
    )
    app.dependency_overrides[mod.require_same_origin] = lambda: None

    response = TestClient(app).delete(f"/sources/{SOURCE}")

    assert response.status_code == 200  # a failed second pass does not fail the removal
    assert order == ["documents", "delete_source_row", "documents"]
    assert passed_on == [[], ["paperless://failed"]]
