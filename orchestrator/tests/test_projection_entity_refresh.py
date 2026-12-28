# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``refresh_entity_projection`` is update-only and re-checks the row (LUM-1023).

An edit refreshes the entry's shared/system projections after commit. The refresh
must never re-create a projection an unshare removed in between, must copy its
values from the live personal row (never the caller's snapshot), and must write
the Qdrant point **then** re-check the row, deleting the point if the row is gone.
"""

from __future__ import annotations

import logging
import re
from unittest.mock import MagicMock

import pytest
from auth import UserContext
from services.projection import projection_pk
from services.projection import projection_point_id

from services import projection

SRC = "11111111-1111-4111-8111-111111111111"
MOVED = "22222222-2222-4222-8222-222222222222"
ACTOR = UserContext(user_id="alice", is_authenticated=True)
POINT = projection_point_id("entities", SRC, "shared")


def _src() -> dict:
    # Deliberately different from the store's live values: anything read from the
    # payload must have come from the UPDATE's RETURNING, not from this snapshot.
    return {
        "entity_id": SRC,
        "name": "Hans Meier (stale)",
        "entity_type": "ORG",
        "aliases": ["Meier"],
        "context_tags": ["clinic"],
        "mention_count": 3,
    }


class _RefreshStore:
    """Dispatches the two statements ``refresh_entity_projection`` issues."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.row_id = projection_pk("entities", SRC, "shared")
        self.live_name = "Hans Meier (live)"
        self.live_type = "PERSON"
        self.row_at_update = True
        self.row_at_recheck = True
        self.recheck_error: Exception | None = None
        self.log: list[str] | None = None

    def fetch_one(self, sql, params=None):
        s = " ".join(sql.split())
        self.calls.append((s, params))
        if s.startswith("UPDATE entities p"):
            if self.log is not None:
                self.log.append("update")
            if not self.row_at_update:
                return None
            return {
                "entity_id": self.row_id,
                "name": self.live_name,
                "entity_type": self.live_type,
            }
        if s.startswith("SELECT 1 AS present FROM entities"):
            if self.recheck_error is not None:
                raise self.recheck_error
            return {"present": 1} if self.row_at_recheck else None
        raise AssertionError(f"unexpected SQL: {s}")

    def sql_starting(self, prefix: str) -> list[tuple[str, tuple]]:
        return [c for c in self.calls if c[0].startswith(prefix)]


@pytest.fixture(autouse=True)
def wired(monkeypatch):
    store = _RefreshStore()
    vs = MagicMock()
    embed = MagicMock(return_value=[0.1, 0.2])
    monkeypatch.setattr(projection.config, "get_metadata_store", lambda: store)
    monkeypatch.setattr(projection.config, "get_vector_store", lambda: vs)
    monkeypatch.setattr(projection, "_embed_for_projection", embed)
    return store, vs, embed


def _refresh(scope: str = "shared"):
    return projection.refresh_entity_projection(_src(), target_scope=scope, actor=ACTOR)


def _call_names(vs) -> list[str]:
    return [c[0] for c in vs.mock_calls]


def test_R1_row_gone_before_refresh_writes_nothing(wired):
    store, vs, embed = wired
    store.row_at_update = False

    assert _refresh() is False

    embed.assert_not_called()
    vs.upsert.assert_not_called()
    vs.delete.assert_not_called()
    assert len(store.calls) == 1
    assert store.calls[0][0].startswith("UPDATE entities p")
    assert not [c for c in store.calls if "INSERT" in c[0]]


def test_R2_row_gone_at_recheck_deletes_the_point(wired, caplog):
    store, vs, _ = wired
    store.row_at_recheck = False

    with caplog.at_level(logging.WARNING, logger="services.projection"):
        assert _refresh() is False

    assert _call_names(vs) == ["upsert", "delete"]
    assert vs.upsert.call_args.kwargs["collection"] == "entities"
    assert vs.upsert.call_args.kwargs["id"] == POINT
    vs.delete.assert_called_once_with(collection="entities", id=POINT)
    assert any("removed during refresh" in r.getMessage() for r in caplog.records)


def test_R3_recheck_error_fails_closed_and_raises(wired, caplog):
    store, vs, _ = wired
    store.recheck_error = RuntimeError("pg down")

    with caplog.at_level(logging.WARNING, logger="services.projection"):
        with pytest.raises(RuntimeError, match="pg down"):
            _refresh()

    vs.delete.assert_called_once_with(collection="entities", id=POINT)
    assert _call_names(vs) == ["upsert", "delete"]
    assert any("point removed (fail closed)" in r.getMessage() for r in caplog.records)


def test_R4_happy_path_copies_the_live_row_and_upserts_with_the_returned_id(wired):
    store, vs, embed = wired
    store.row_id = MOVED

    assert _refresh() is True

    ((update_sql, update_params),) = store.sql_starting("UPDATE entities p")
    assert update_params == (SRC, "alice", "shared")
    for needle in (
        "FROM entities s",
        "s.scope = 'personal'",
        "s.published_from IS NULL",
        "graph_projected_at = NULL",
        "RETURNING",
    ):
        assert needle in update_sql, needle
    # Read as p.share_origin (LUM-891), never written.
    assert not re.search(r"[\s,]share_origin\s*=", update_sql)
    assert "INSERT" not in update_sql

    embed.assert_called_once_with("Hans Meier (live) PERSON")
    vs.upsert.assert_called_once()
    assert vs.upsert.call_args.kwargs["id"] == POINT
    assert vs.upsert.call_args.kwargs["payload"] == {
        "entity_id": MOVED,
        "name": "Hans Meier (live)",
        "entity_type": "PERSON",
        "user_id": "alice",
        "scope": "shared",
        "published_from": SRC,
    }
    ((_, recheck_params),) = store.sql_starting("SELECT 1 AS present")
    assert recheck_params == (MOVED, SRC, "shared")
    vs.delete.assert_not_called()


def test_R5_embedder_failure_updates_row_but_writes_no_point(wired):
    store, vs, embed = wired
    embed.return_value = None

    assert _refresh() is True

    assert len(store.sql_starting("UPDATE entities p")) == 1
    assert store.sql_starting("SELECT 1 AS present") == []
    vs.upsert.assert_not_called()
    vs.delete.assert_not_called()


def test_R6_updates_before_it_embeds(wired):
    store, _, embed = wired
    log: list[str] = []
    store.log = log
    embed.side_effect = lambda text: log.append("embed") or [0.1, 0.2]

    assert _refresh() is True

    assert log == ["update", "embed"]


def test_R7_upsert_error_with_row_present_reraises_after_recheck(wired):
    store, vs, _ = wired
    vs.upsert.side_effect = RuntimeError("qdrant down")

    with pytest.raises(RuntimeError, match="qdrant down"):
        _refresh()

    assert len(store.sql_starting("SELECT 1 AS present")) == 1
    vs.delete.assert_not_called()


def test_R8_upsert_error_with_row_gone_deletes_and_returns_false(wired):
    store, vs, _ = wired
    vs.upsert.side_effect = RuntimeError("qdrant down")
    store.row_at_recheck = False

    assert _refresh() is False

    vs.delete.assert_called_once_with(collection="entities", id=POINT)


def test_R9_rejects_personal_scope_before_io(wired):
    store, vs, embed = wired

    with pytest.raises(ValueError):
        _refresh("personal")

    assert store.calls == []
    embed.assert_not_called()
    assert vs.mock_calls == []


def test_R10_exported():
    assert "refresh_entity_projection" in projection.__all__


def test_R11_upsert_and_recheck_errors_raise_the_recheck_error(wired):
    store, vs, _ = wired
    vs.upsert.side_effect = RuntimeError("qdrant down")
    store.recheck_error = RuntimeError("pg down")

    with pytest.raises(RuntimeError, match="pg down"):
        _refresh()

    vs.delete.assert_called_once_with(collection="entities", id=POINT)
