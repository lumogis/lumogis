# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``refresh_note_projection`` is update-only and never leaves old text (LUM-977).

Same pattern as the entry refresh (LUM-1023), with one difference that matters:
recall shows a note hit's text straight from the Qdrant point, so a point that
cannot be rewritten is deleted instead of being left with the old words.
"""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

import pytest
from auth import UserContext
from services.projection import projection_pk
from services.projection import projection_point_id

from services import projection

SRC = "11111111-1111-4111-8111-111111111111"
ACTOR = UserContext(user_id="alice", is_authenticated=True)
ROW = projection_pk("notes", SRC, "shared")
POINT = projection_point_id("conversations", SRC, "shared")


class _RefreshStore:
    """Dispatches the two statements ``refresh_note_projection`` issues."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.live_text = "new words (live)"
        self.row_at_update = True
        self.row_at_recheck = True
        self.recheck_error: Exception | None = None
        self.update_error: Exception | None = None
        self.log: list[str] | None = None

    def fetch_one(self, sql, params=None):
        s = " ".join(sql.split())
        self.calls.append((s, params))
        if s.startswith("UPDATE notes p"):
            if self.log is not None:
                self.log.append("update")
            if self.update_error is not None:
                raise self.update_error
            if not self.row_at_update:
                return None
            return {"note_id": ROW, "text": self.live_text, "source": "lumogis_web_capture"}
        if s.startswith("SELECT 1 AS present FROM notes"):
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
    # The embedder port, not ``_embed_for_projection``: the real adapter raises,
    # and the helper is what turns that into "no vector".
    embedder = MagicMock()
    embedder.embed.return_value = [0.1, 0.2]
    monkeypatch.setattr(projection.config, "get_metadata_store", lambda: store)
    monkeypatch.setattr(projection.config, "get_vector_store", lambda: vs)
    monkeypatch.setattr(projection.config, "get_embedder", lambda: embedder)
    return store, vs, embedder.embed


def _refresh(scope: str = "shared"):
    # The caller passes the id only; a stale "text" here must never be used.
    return projection.refresh_note_projection(
        {"note_id": SRC, "text": "old words (stale)"}, target_scope=scope, actor=ACTOR
    )


def _call_names(vs) -> list[str]:
    return [c[0] for c in vs.mock_calls]


def test_N1_row_gone_before_refresh_writes_nothing(wired):
    store, vs, embed = wired
    store.row_at_update = False

    assert _refresh() is False

    embed.assert_not_called()
    assert vs.mock_calls == []
    assert len(store.calls) == 1
    assert not [c for c in store.calls if "INSERT" in c[0]]


def test_N2_row_gone_at_recheck_deletes_the_point(wired, caplog):
    store, vs, _ = wired
    store.row_at_recheck = False

    with caplog.at_level(logging.WARNING, logger="services.projection"):
        assert _refresh() is False

    assert _call_names(vs) == ["upsert", "delete"]
    vs.delete.assert_called_once_with(collection="conversations", id=POINT)
    assert any("removed during refresh" in r.getMessage() for r in caplog.records)


def test_N3_recheck_error_fails_closed_and_raises(wired):
    store, vs, _ = wired
    store.recheck_error = RuntimeError("pg down")

    with pytest.raises(RuntimeError, match="pg down"):
        _refresh()

    assert _call_names(vs) == ["upsert", "delete"]
    vs.delete.assert_called_once_with(collection="conversations", id=POINT)


def test_N4_happy_path_writes_the_live_text_from_returning(wired):
    store, vs, embed = wired

    assert _refresh() is True

    ((update_sql, update_params),) = store.sql_starting("UPDATE notes p")
    assert update_params == (SRC, "alice", "shared")
    for needle in (
        "FROM notes s",
        "s.scope = 'personal'",
        "s.published_from IS NULL",
        "p.user_id = s.user_id",
        "graph_projected_at = NULL",
        "RETURNING",
    ):
        assert needle in update_sql, needle
    assert "INSERT" not in update_sql

    embed.assert_called_once_with("new words (live)")
    vs.upsert.assert_called_once()
    assert vs.upsert.call_args.kwargs["collection"] == "conversations"
    assert vs.upsert.call_args.kwargs["id"] == POINT
    assert vs.upsert.call_args.kwargs["payload"] == {
        "session_id": ROW,
        "summary": "new words (live)",
        "user_id": "alice",
        "scope": "shared",
        "note_id": ROW,
        "source": "lumogis_web_capture",
        "published_from": SRC,
    }
    ((_, recheck_params),) = store.sql_starting("SELECT 1 AS present")
    assert recheck_params == (ROW, SRC, "shared")
    vs.delete.assert_not_called()


def test_N5_embedder_down_deletes_the_point_instead_of_keeping_old_text(wired):
    store, vs, embed = wired
    embed.side_effect = RuntimeError("ollama down")

    with pytest.raises(projection.NoteProjectionStale):
        _refresh()

    assert len(store.sql_starting("UPDATE notes p")) == 1
    vs.upsert.assert_not_called()
    vs.delete.assert_called_once_with(collection="conversations", id=POINT)


def test_N6_updates_before_it_embeds(wired):
    store, _, embed = wired
    log: list[str] = []
    store.log = log
    embed.side_effect = lambda text: log.append("embed") or [0.1, 0.2]

    assert _refresh() is True

    assert log == ["update", "embed"]


def test_N7_upsert_error_deletes_the_point_then_reraises_after_recheck(wired):
    store, vs, _ = wired
    vs.upsert.side_effect = RuntimeError("qdrant timeout")

    with pytest.raises(RuntimeError, match="qdrant timeout"):
        _refresh()

    assert _call_names(vs) == ["upsert", "delete"]
    vs.delete.assert_called_once_with(collection="conversations", id=POINT)
    assert len(store.sql_starting("SELECT 1 AS present")) == 1


def test_N8_upsert_and_recheck_errors_raise_the_recheck_error(wired):
    store, vs, _ = wired
    vs.upsert.side_effect = RuntimeError("qdrant down")
    store.recheck_error = RuntimeError("pg down")

    with pytest.raises(RuntimeError, match="pg down"):
        _refresh()

    vs.delete.assert_called_with(collection="conversations", id=POINT)


def test_N10_update_error_deletes_the_point_so_old_text_is_not_recalled(wired):
    store, vs, embed = wired
    store.update_error = RuntimeError("statement timeout")

    with pytest.raises(RuntimeError, match="statement timeout"):
        _refresh()

    embed.assert_not_called()
    assert _call_names(vs) == ["delete"]
    vs.delete.assert_called_once_with(collection="conversations", id=POINT)


def test_N9_rejects_personal_scope_before_io_and_is_exported(wired):
    store, vs, embed = wired

    with pytest.raises(ValueError):
        _refresh("personal")

    assert store.calls == []
    embed.assert_not_called()
    assert vs.mock_calls == []
    assert "refresh_note_projection" in projection.__all__


def test_N9_a_note_with_no_words_gets_no_point(wired):
    store, vs, embed = wired
    store.live_text = ""

    assert _refresh() is True

    embed.assert_not_called()
    vs.upsert.assert_not_called()
    vs.delete.assert_called_once_with(collection="conversations", id=POINT)
