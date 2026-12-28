# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A chat summary is saved only under a chat id the caller owns (LUM-1139).

Both summary jobs refuse another member's id before any work, ``store_session`` refuses
it again before the search index, and the Postgres upsert carries an owner guard. The
fake store here is ``SessionsMemoryMetadataStore``, which answers the owner probe from
its rows and models the guard's ``DO UPDATE ... WHERE``.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from datetime import timezone

import pytest
from models.memory import SessionSummary
from models.sessions import ChatSummaryPayload
from models.sessions import SessionEndPayload
from models.sessions import SessionMessage
from services.batch_handlers import chat_summary
from services.batch_handlers import session_end
from services.conversations import ConversationNotFoundError
from services.point_ids import session_conversation_point_id
from tests.sessions_memory_store import SessionsMemoryMetadataStore

import config
from services import memory

ALICE = "alice"
BOB = "bob"


def _cid() -> str:
    return str(uuid.uuid4())


def _web_row(store: SessionsMemoryMetadataStore, cid: str, user: str) -> None:
    store.web_conversations[f"{cid}:{user}"] = {
        "conversation_id": uuid.UUID(cid),
        "user_id": user,
        "title": "",
        "model": "",
        "message_count": 0,
        "updated_at": datetime.now(timezone.utc),
    }


def _sessions_row(
    store: SessionsMemoryMetadataStore,
    cid: str,
    user: str,
    *,
    scope: str = "personal",
    published_from: str | None = None,
    summary: str = "alice's summary",
) -> dict:
    row = {
        "session_id": uuid.UUID(cid),
        "summary": summary,
        "topics": ["t"],
        "entities": ["e"],
        "entity_ids": ["eid-alice"],
        "user_id": user,
        "scope": scope,
        "published_from": published_from,
        "updated_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
    }
    store.sessions[cid] = row
    return row


@pytest.fixture
def store() -> SessionsMemoryMetadataStore:
    s = SessionsMemoryMetadataStore()
    config._instances["metadata_store"] = s
    return s


class _Calls:
    """Spies for everything ``session_end.summarise_and_store`` reaches."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.summarize: list = []
        self.extract: list = []
        self.entities: list = []
        self.store: list = []
        self.hooks: list = []

        def summarize(messages, session_id=None, *, user_id=None):
            self.summarize.append(session_id)
            return SessionSummary(session_id=session_id, summary="s", topics=[], entities=[])

        def extract(text, *, user_id):
            self.extract.append(text)
            return []

        def store_entities(entities, **kw):
            self.entities.append(kw)
            return []

        def store_session(summary, **kw):
            self.store.append((summary.session_id, kw))

        monkeypatch.setattr(session_end, "summarize_session", summarize)
        monkeypatch.setattr(session_end, "extract_entities", extract)
        monkeypatch.setattr(session_end, "store_entities", store_entities)
        monkeypatch.setattr(session_end, "store_session", store_session)
        import hooks

        monkeypatch.setattr(
            hooks, "fire_background", lambda event, **kw: self.hooks.append((event, kw))
        )

    @property
    def total(self) -> int:
        return (
            len(self.summarize)
            + len(self.extract)
            + len(self.entities)
            + len(self.store)
            + len(self.hooks)
        )


def _payload(cid: str) -> SessionEndPayload:
    return SessionEndPayload(session_id=cid, messages=[SessionMessage(role="user", content="hi")])


# ---------------------------------------------------------------------------
# session_end.handle
# ---------------------------------------------------------------------------


def test_another_members_saved_chat_is_not_summarised(store, monkeypatch):
    cid = _cid()
    _web_row(store, cid, ALICE)
    calls = _Calls(monkeypatch)
    session_end.handle(user_id=BOB, payload=_payload(cid), job_id=1)
    assert calls.total == 0


def test_another_members_summary_is_not_summarised(store, monkeypatch):
    cid = _cid()
    _sessions_row(store, cid, ALICE)
    calls = _Calls(monkeypatch)
    session_end.handle(user_id=BOB, payload=_payload(cid), job_id=1)
    assert calls.total == 0


def test_a_shared_copy_is_not_a_target(store, monkeypatch):
    cid = _cid()
    _sessions_row(store, cid, BOB, scope="shared", published_from=_cid())
    calls = _Calls(monkeypatch)
    session_end.handle(user_id=BOB, payload=_payload(cid), job_id=1)
    assert calls.total == 0


def test_own_chat_is_still_summarised(store, monkeypatch):
    cid = _cid()
    _web_row(store, cid, BOB)
    calls = _Calls(monkeypatch)
    session_end.handle(user_id=BOB, payload=_payload(cid), job_id=1)
    assert calls.summarize == [cid]
    assert len(calls.store) == 1
    assert len(calls.hooks) == 1
    assert calls.hooks[0][1]["session_id"] == cid
    assert calls.hooks[0][1]["user_id"] == BOB


def test_a_new_id_is_still_summarised(store, monkeypatch):
    cid = _cid()
    calls = _Calls(monkeypatch)
    session_end.handle(user_id=BOB, payload=_payload(cid), job_id=1)
    assert calls.summarize == [cid]
    assert len(calls.store) == 1
    assert len(calls.hooks) == 1


# ---------------------------------------------------------------------------
# chat_summary.handle
# ---------------------------------------------------------------------------


def test_chat_summary_does_not_run_for_a_squatted_chat_id(store, monkeypatch):
    cid = _cid()
    _web_row(store, cid, BOB)
    _sessions_row(store, cid, ALICE)
    loaded: list = []
    stored: list = []

    def load(user_id, sid):
        loaded.append(sid)
        raise RuntimeError("stop after the load: the control only needs to reach it")

    monkeypatch.setattr(chat_summary.conv, "load_transcript_for_summary", load)
    monkeypatch.setattr(chat_summary, "summarise_and_store", lambda **kw: stored.append(kw))

    with pytest.raises(ConversationNotFoundError):
        chat_summary.handle(user_id=BOB, payload=ChatSummaryPayload(session_id=cid), job_id=1)
    assert loaded == []
    assert stored == []

    # Positive control: without alice's row the job gets as far as the transcript.
    del store.sessions[cid]
    with pytest.raises(RuntimeError, match="stop after the load"):
        chat_summary.handle(user_id=BOB, payload=ChatSummaryPayload(session_id=cid), job_id=1)
    assert loaded == [cid]


# ---------------------------------------------------------------------------
# store_session
# ---------------------------------------------------------------------------


class _EmbedSpy:
    def __init__(self) -> None:
        self.calls = 0

    def embed(self, text):
        self.calls += 1
        return [0.0] * 8


@pytest.fixture
def embedder() -> _EmbedSpy:
    spy = _EmbedSpy()
    config._instances["embedder"] = spy
    return spy


def _conversation_points(vs) -> list[dict]:
    return vs._collections.get("conversations", [])


def test_store_session_refuses_a_foreign_id_before_qdrant(store, mock_vector_store, embedder):
    cid = _cid()
    _web_row(store, cid, ALICE)
    summary = SessionSummary(session_id=cid, summary="bob")

    memory.store_session(summary, user_id=BOB)
    assert embedder.calls == 0
    assert _conversation_points(mock_vector_store) == []
    assert cid not in store.sessions

    with pytest.raises(ConversationNotFoundError):
        memory.store_session(summary, user_id=BOB, strict=True)
    assert embedder.calls == 0


def test_store_session_refusal_applies_on_the_rc_stub_path(store, mock_vector_store, monkeypatch):
    monkeypatch.setenv("LUMOGIS_RC_SESSION_END_STUB", "true")
    cid = _cid()
    before = dict(_sessions_row(store, cid, ALICE))
    memory.store_session(SessionSummary(session_id=cid, summary="bob", topics=["x"]), user_id=BOB)
    assert store.sessions[cid] == before


def test_the_rc_stub_upsert_guard_holds_when_the_probe_misses(store, monkeypatch):
    monkeypatch.setenv("LUMOGIS_RC_SESSION_END_STUB", "true")
    monkeypatch.setattr("services.conversations.assert_writable_conversation_id", lambda u, c: None)
    cid = _cid()
    before = dict(_sessions_row(store, cid, ALICE))
    summary = SessionSummary(session_id=cid, summary="bob")
    memory.store_session(summary, user_id=BOB)
    assert store.sessions[cid] == before
    with pytest.raises(ConversationNotFoundError):
        memory.store_session(summary, user_id=BOB, strict=True)


class _PostgresDownOnUpsert(SessionsMemoryMetadataStore):
    def fetch_one(self, query, params=None):
        if "INSERT INTO sessions" in query:
            raise RuntimeError("postgres down")
        return super().fetch_one(query, params)


def test_a_postgres_error_keeps_the_point_and_warns(mock_vector_store, embedder, caplog):
    config._instances["metadata_store"] = _PostgresDownOnUpsert()
    cid = _cid()
    deletes: list = []
    real_delete = mock_vector_store.delete_where
    mock_vector_store.delete_where = lambda c, f: (deletes.append(f), real_delete(c, f))[1]

    with caplog.at_level(logging.WARNING, logger="services.memory"):
        memory.store_session(SessionSummary(session_id=cid, summary="bob"), user_id=BOB)

    points = _conversation_points(mock_vector_store)
    assert [p["id"] for p in points] == [session_conversation_point_id(BOB, cid)]
    assert any("Qdrant write succeeded" in r.getMessage() for r in caplog.records)
    # Exactly the clean-up before the upsert; none after it.
    assert len(deletes) == 1


class _ProbeDown(SessionsMemoryMetadataStore):
    def fetch_one(self, query, params=None):
        if "SELECT user_id FROM web_conversations" in query:
            raise RuntimeError("postgres down")
        return super().fetch_one(query, params)


def test_the_store_session_owner_probe_error_propagates(mock_vector_store, embedder):
    config._instances["metadata_store"] = _ProbeDown()
    with pytest.raises(RuntimeError, match="postgres down"):
        memory.store_session(
            SessionSummary(session_id=_cid(), summary="bob"), user_id=BOB, strict=False
        )
    assert embedder.calls == 0


def test_a_skipped_upsert_removes_the_point_just_written(
    store, mock_vector_store, embedder, monkeypatch, caplog
):
    cid = _cid()
    # The probe "missed" (the race): alice's row is there but the check says yes.
    monkeypatch.setattr("services.conversations.assert_writable_conversation_id", lambda u, c: None)
    before = dict(_sessions_row(store, cid, ALICE))
    seen: list[str] = []
    real_fetch_one = store.fetch_one

    def recording_fetch_one(query, params=None):
        seen.append(" ".join(query.split()))
        return real_fetch_one(query, params)

    store.fetch_one = recording_fetch_one
    summary = SessionSummary(session_id=cid, summary="secret bob text")

    with caplog.at_level(logging.WARNING, logger="services.memory"):
        memory.store_session(summary, user_id=BOB)

    assert store.sessions[cid] == before
    assert _conversation_points(mock_vector_store) == []
    # The statement the fake saw carried the guard: a reformatted upsert cannot leave this
    # test passing on an unguarded one.
    assert any(
        memory._SESSIONS_OWNER_GUARD in q for q in seen if q.startswith("INSERT INTO sessions")
    )
    warned = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any(cid in r.getMessage() for r in warned)
    assert not any("secret bob text" in r.getMessage() for r in caplog.records)

    with pytest.raises(ConversationNotFoundError):
        memory.store_session(summary, user_id=BOB, strict=True)
    assert _conversation_points(mock_vector_store) == []


def test_own_summary_is_still_updated(store, mock_vector_store, embedder):
    cid = _cid()
    _sessions_row(store, cid, ALICE, summary="old")
    memory.store_session(SessionSummary(session_id=cid, summary="new"), user_id=ALICE)
    assert store.sessions[cid]["summary"] == "new"
    assert [p["payload"]["summary"] for p in _conversation_points(mock_vector_store)] == ["new"]
