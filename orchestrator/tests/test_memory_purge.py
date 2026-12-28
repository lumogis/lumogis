# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Unit tests for services/memory_purge.py (LUM-162)."""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock

import pytest
from models.memory import SessionSummary
from models.sessions import SessionEndPayload
from services.batch_handlers import session_end
from services.memory_purge import PurgeResult
from services.memory_purge import purge_session_memory
from services.point_ids import note_conversation_point_id
from services.point_ids import session_conversation_point_id
from services.projection import projection_point_id
from tests.sessions_memory_store import SessionsMemoryMetadataStore

import config
from services import memory
from services import memory_purge


@pytest.fixture
def sessions_ms(monkeypatch: pytest.MonkeyPatch) -> SessionsMemoryMetadataStore:
    store = SessionsMemoryMetadataStore()
    config._instances["metadata_store"] = store
    return store


def test_purge_removes_postgres_session_row(
    sessions_ms, mock_vector_store, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setitem(config._instances, config._graph_store_cache_key("personal"), None)
    sid = str(uuid.uuid4())
    sessions_ms.sessions[sid] = {
        "session_id": uuid.UUID(sid),
        "summary": "hello",
        "topics": [],
        "entities": [],
        "entity_ids": [],
        "user_id": "alice",
        "scope": "personal",
        "updated_at": None,
    }
    result = purge_session_memory(user_id="alice", session_id=sid)
    assert result.postgres_deleted is True
    assert sid not in sessions_ms.sessions


def test_purge_deletes_qdrant_point_by_deterministic_id(sessions_ms, mock_vector_store):
    config._instances[config._graph_store_cache_key("personal")] = None
    sid = str(uuid.uuid4())
    uid = "alice"
    pid = session_conversation_point_id(uid, sid)
    mock_vector_store.upsert(
        collection="conversations",
        id=pid,
        vector=[0.0] * 768,
        payload={"session_id": sid, "user_id": uid, "scope": "personal"},
    )
    sessions_ms.sessions[sid] = {
        "session_id": uuid.UUID(sid),
        "summary": "x",
        "topics": [],
        "entities": [],
        "entity_ids": [],
        "user_id": uid,
        "scope": "personal",
        "updated_at": None,
    }
    result = purge_session_memory(user_id=uid, session_id=sid)
    assert result.qdrant_deleted is True
    assert mock_vector_store.count("conversations") == 0


def test_purge_noop_graph_when_disabled(sessions_ms, mock_vector_store, monkeypatch):
    monkeypatch.setitem(config._instances, config._graph_store_cache_key("personal"), None)
    sid = str(uuid.uuid4())
    sessions_ms.sessions[sid] = {
        "session_id": uuid.UUID(sid),
        "summary": "x",
        "topics": [],
        "entities": [],
        "entity_ids": [],
        "user_id": "alice",
        "scope": "personal",
        "updated_at": None,
    }
    result = purge_session_memory(user_id="alice", session_id=sid)
    assert result.graph_deleted is True


def test_purge_does_not_delete_note_conversation_points(
    sessions_ms, mock_vector_store, monkeypatch
):
    monkeypatch.setitem(config._instances, config._graph_store_cache_key("personal"), None)
    sid = str(uuid.uuid4())
    note_pid = note_conversation_point_id("alice", str(uuid.uuid4()))
    mock_vector_store.upsert(
        collection="conversations",
        id=note_pid,
        vector=[0.0] * 768,
        payload={"user_id": "alice"},
    )
    sessions_ms.sessions[sid] = {
        "session_id": uuid.UUID(sid),
        "summary": "x",
        "topics": [],
        "entities": [],
        "entity_ids": [],
        "user_id": "alice",
        "scope": "personal",
        "updated_at": None,
    }
    purge_session_memory(user_id="alice", session_id=sid)
    assert mock_vector_store.count("conversations") == 1
    assert mock_vector_store._collections["conversations"][0]["id"] == note_pid


def test_purge_wrong_user_no_delete(sessions_ms, mock_vector_store, monkeypatch):
    monkeypatch.setitem(config._instances, config._graph_store_cache_key("personal"), None)
    sid = str(uuid.uuid4())
    sessions_ms.sessions[sid] = {
        "session_id": uuid.UUID(sid),
        "summary": "x",
        "topics": [],
        "entities": [],
        "entity_ids": [],
        "user_id": "alice",
        "scope": "personal",
        "updated_at": None,
    }
    result = purge_session_memory(user_id="bob", session_id=sid)
    assert result.postgres_deleted is False
    assert sid in sessions_ms.sessions


def test_purge_deletes_shared_and_system_projection_qdrant_points(
    sessions_ms, mock_vector_store, monkeypatch
):
    monkeypatch.setitem(config._instances, config._graph_store_cache_key("personal"), None)
    sid = str(uuid.uuid4())
    uid = "alice"
    for scope in ("shared", "system"):
        pid = projection_point_id("conversations", sid, scope)
        mock_vector_store.upsert(
            collection="conversations",
            id=pid,
            vector=[0.0] * 768,
            payload={"scope": scope},
        )
    sessions_ms.sessions[sid] = {
        "session_id": uuid.UUID(sid),
        "summary": "x",
        "topics": [],
        "entities": [],
        "entity_ids": [],
        "user_id": uid,
        "scope": "personal",
        "updated_at": None,
    }
    result = purge_session_memory(user_id=uid, session_id=sid)
    assert result.qdrant_deleted is True
    assert mock_vector_store.count("conversations") == 0


def test_purge_postgres_transaction_rolls_back_on_failure(
    sessions_ms, mock_vector_store, monkeypatch
):
    monkeypatch.setitem(config._instances, config._graph_store_cache_key("personal"), None)
    sid = str(uuid.uuid4())
    sessions_ms.sessions[sid] = {
        "session_id": uuid.UUID(sid),
        "summary": "x",
        "topics": [],
        "entities": [],
        "entity_ids": [],
        "user_id": "alice",
        "scope": "personal",
        "updated_at": None,
    }
    sessions_ms._fail_next_postgres = True
    result = purge_session_memory(user_id="alice", session_id=sid)
    assert result.postgres_deleted is False
    assert sid in sessions_ms.sessions


def test_purge_qdrant_retries_before_partial(sessions_ms, mock_vector_store, monkeypatch):
    monkeypatch.setitem(config._instances, config._graph_store_cache_key("personal"), None)
    sid = str(uuid.uuid4())
    sessions_ms.sessions[sid] = {
        "session_id": uuid.UUID(sid),
        "summary": "x",
        "topics": [],
        "entities": [],
        "entity_ids": [],
        "user_id": "alice",
        "scope": "personal",
        "updated_at": None,
    }
    calls = {"n": 0}
    real_delete = mock_vector_store.delete

    def flaky_delete(collection, id):  # noqa: A002
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("qdrant flake")
        return real_delete(collection, id)

    monkeypatch.setattr(mock_vector_store, "delete", flaky_delete)
    result = purge_session_memory(user_id="alice", session_id=sid)
    assert result.postgres_deleted is True
    assert result.qdrant_deleted is True


# ── Chats from before sign-in: the point keeps the id of the ``default`` user (LUM-31) ──


def _summary_from_before_sign_in(
    vs, sid: str, uid: str = "alice", point_id: str | None = None
) -> None:
    vs.upsert(
        collection="conversations",
        id=point_id or session_conversation_point_id("default", sid),
        vector=[0.0] * 768,
        payload={"session_id": sid, "summary": "old", "user_id": uid, "scope": "personal"},
    )


def test_deleting_a_chat_from_before_sign_in_removes_its_summary(sessions_ms, mock_vector_store):
    config._instances[config._graph_store_cache_key("personal")] = None
    sid = str(uuid.uuid4())
    _summary_from_before_sign_in(mock_vector_store, sid)
    _summary_from_before_sign_in(mock_vector_store, str(uuid.uuid4()))
    _summary_from_before_sign_in(mock_vector_store, sid, uid="bob", point_id=str(uuid.uuid4()))
    sessions_ms.sessions[sid] = {
        "session_id": uuid.UUID(sid),
        "summary": "old",
        "topics": [],
        "entities": [],
        "entity_ids": [],
        "user_id": "alice",
        "scope": "personal",
        "updated_at": None,
    }
    assert purge_session_memory(user_id="alice", session_id=sid).qdrant_deleted is True
    assert mock_vector_store.count("conversations") == 2  # another chat, another member


def test_the_retry_of_a_chat_delete_removes_a_summary_from_before_sign_in(mock_vector_store):
    from services import memory_purge

    sid = str(uuid.uuid4())
    _summary_from_before_sign_in(mock_vector_store, sid)
    tombstone = {"qdrant_deleted": False, "graph_deleted": True}

    memory_purge._sweep_one(MagicMock(), "alice", sid, tombstone)

    assert mock_vector_store.count("conversations") == 0


def test_summarising_a_chat_from_before_sign_in_again_leaves_one_summary(
    mock_vector_store, monkeypatch
):
    sid = str(uuid.uuid4())
    _summary_from_before_sign_in(mock_vector_store, sid)
    ms = MagicMock()
    # No tombstone and no other owner; an accepted upsert answers with its row (LUM-1139).
    ms.fetch_one.side_effect = lambda q, p=None: (
        {"session_id": p[0]} if "INSERT INTO sessions" in q else None
    )
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)

    memory.store_session(
        SessionSummary(session_id=sid, summary="new", topics=[], entities=[]), user_id="alice"
    )

    found = mock_vector_store._collections["conversations"]
    assert [p["payload"]["summary"] for p in found] == ["new"]


_DONE = dict(
    postgres_deleted=True, qdrant_deleted=True, graph_deleted=True, qdrant_entities_deleted=True
)


@pytest.mark.parametrize(
    "parts, partial",
    [
        ({}, True),
        (_DONE | {"postgres_deleted": False}, True),
        (_DONE | {"qdrant_deleted": False}, True),
        (_DONE, False),
    ],
)
def test_partial_is_true_while_any_part_is_not_done(parts, partial):
    assert PurgeResult(**parts).partial is partial


@pytest.mark.parametrize("marked_finished", [False, True])
def test_summary_job_runs_again_until_the_late_summary_is_gone(
    sessions_ms, mock_vector_store, monkeypatch: pytest.MonkeyPatch, marked_finished
):
    """The chat is deleted, a late summary is saved, and search is down for the clean-up."""
    monkeypatch.setitem(config._instances, config._graph_store_cache_key("personal"), None)
    monkeypatch.setattr(memory_purge, "_RETRY_BACKOFF_S", 0)
    sid = str(uuid.uuid4())
    assert not purge_session_memory(user_id="alice", session_id=sid).postgres_deleted
    sessions_ms.purged_conversations.add(("alice", sid))
    mock_vector_store.upsert(
        collection="conversations",
        id=session_conversation_point_id("alice", sid),
        vector=[0.0] * 768,
        payload={"session_id": sid, "user_id": "alice", "scope": "personal"},
    )

    def _down(**_k):
        raise RuntimeError("qdrant down")

    def _run_job():
        session_end.handle(
            user_id="alice",
            payload=SessionEndPayload(session_id=sid, messages=[{"role": "user", "content": "x"}]),
            job_id=1,
        )

    with monkeypatch.context() as down:
        down.setattr(mock_vector_store, "delete", _down)
        if marked_finished:  # the retry record can't be reopened
            down.setattr(memory_purge, "_tombstone_update", lambda *a: _down())
        with pytest.raises(RuntimeError, match="deleted chat"):
            _run_job()
    assert mock_vector_store.count("conversations") == 1
    _run_job()
    assert mock_vector_store.count("conversations") == 0
