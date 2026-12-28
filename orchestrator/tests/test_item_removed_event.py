# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-969 (ADR 412): EVIDENCE_REMOVED tells the graph that an item is gone.

Hermetic: fake metadata stores, ``hooks.fire_background`` is a recorder, and the graph
store is ``None`` as in ``GRAPH_MODE=service``.
"""

from __future__ import annotations

import contextlib
import json
import uuid

import hooks
import httpx
import pytest
from events import Event
from models.api_v1 import CaptureCreateRequest
from models.api_v1 import CapturePatchRequest
from models.memory import SessionSummary
from models.sessions import ChatSummaryPayload
from models.sessions import SessionEndPayload
from models.webhook import _PAYLOAD_BY_EVENT
from models.webhook import EvidenceRemovedPayload
from models.webhook import WebhookEnvelope
from models.webhook import WebhookEvent
from pydantic import ValidationError
from services.batch_handlers import chat_summary
from services.batch_handlers import session_end
from tests.captures_memory_store import CapturesMemoryMetadataStore
from tests.sessions_memory_store import SessionsMemoryMetadataStore
from tests.test_document_purge import _FileIndexStore

import config
from services import capture_recall
from services import captures
from services import conversations as conv
from services import document_purge
from services import graph_webhook_dispatcher as dispatcher
from services import memory_purge
from services import projection

# ── contract ─────────────────────────────────────────────────────────────────


def test_payload_rejects_an_unknown_kind():
    with pytest.raises(ValidationError):
        EvidenceRemovedPayload(
            user_id="alice", refs=[{"evidence_type": "PERSON", "evidence_id": "x"}]
        )


def test_evidence_removed_service_mode_round_trip(monkeypatch):
    """fire kwargs → dispatcher callback → envelope → payload model → real handler."""
    import inspect

    import plugins.graph  # noqa: F401  (puts services/lumogis-graph on sys.path)
    from graph import writer

    sent: list[dict] = []

    class _Client:
        def post(self, url, json=None, headers=None):
            sent.append(json)
            return httpx.Response(202)

    monkeypatch.setattr(dispatcher, "_get_client", lambda: _Client())
    monkeypatch.setattr(config, "get_kg_service_url", lambda: "http://kg.test")
    kw = {"user_id": "alice", "refs": [{"evidence_type": "SESSION", "evidence_id": "s1"}]}
    dispatcher.make_callback(WebhookEvent.EVIDENCE_REMOVED, EvidenceRemovedPayload)(**kw)

    envelope = WebhookEnvelope.model_validate(json.loads(json.dumps(sent[0])))
    assert envelope.event == WebhookEvent.EVIDENCE_REMOVED
    payload = _PAYLOAD_BY_EVENT[envelope.event].model_validate(envelope.payload)
    dumped = payload.model_dump()
    assert dumped == kw
    assert inspect.signature(writer.on_evidence_removed).bind(**dumped).arguments.get("_kw") is None


def test_inprocess_registers_evidence_removed(monkeypatch):
    import plugins.graph as plugin

    registered: list[tuple] = []
    monkeypatch.setattr(hooks, "register", lambda event, fn: registered.append((event, fn)))
    plugin._register_hook_handlers()

    from graph.writer import on_evidence_removed

    assert (Event.EVIDENCE_REMOVED, on_evidence_removed) in registered


# ── fire sites ───────────────────────────────────────────────────────────────


@pytest.fixture
def fired(monkeypatch):
    """Every EVIDENCE_REMOVED as ``(user_id, evidence_type, evidence_id)``; graph store None."""
    seen: list[tuple[str, str, str]] = []

    def _fire(event, **kw):
        if event == Event.EVIDENCE_REMOVED:
            seen.extend((kw["user_id"], r["evidence_type"], r["evidence_id"]) for r in kw["refs"])

    monkeypatch.setattr(hooks, "fire_background", _fire)
    monkeypatch.setitem(config._instances, config._graph_store_cache_key("personal"), None)
    return seen


def _boom_fire(*_a, **_k):
    raise RuntimeError("executor shut down")


def _document_store(monkeypatch, *ids: int, path: str = "/uploads/alice/a.pdf"):
    ms = _FileIndexStore()
    for doc_id in ids:
        ms.rows[doc_id] = {
            "id": doc_id,
            "file_path": path,
            "chunk_count": 1,
            "user_id": "alice",
            "scope": "personal",
        }
    monkeypatch.setitem(config._instances, "metadata_store", ms)
    monkeypatch.setattr(
        "services.share_lock.share_document_lock", lambda _doc_id: contextlib.nullcontext()
    )
    return ms


def test_document_purge_in_service_mode_fires_and_reports_the_graph_done(
    fired, mock_vector_store, monkeypatch
):
    _document_store(monkeypatch, 1)
    result = document_purge.purge_document(user_id="alice", document_id=1)
    assert fired == [("alice", "DOCUMENT", "/uploads/alice/a.pdf")]
    assert result.graph_deleted is True and result.partial is False


def test_document_purge_retry_fires_nothing_for_a_path_in_use_again(
    fired, mock_vector_store, monkeypatch
):
    ms = _document_store(monkeypatch, 2)
    ms.purged_documents[("alice", 1)] = {
        "file_path": "/uploads/alice/a.pdf",
        "chunk_count": 1,
        "qdrant_deleted": False,
        "graph_deleted": False,
        "qdrant_entities_deleted": True,
        "orphan_entity_ids": [],
        "resolved_at": None,
    }
    result = document_purge.purge_document(user_id="alice", document_id=1)
    assert result.graph_deleted is True
    assert fired == []


def test_document_delete_succeeds_when_the_fire_fails(mock_vector_store, monkeypatch):
    monkeypatch.setitem(config._instances, config._graph_store_cache_key("personal"), None)
    monkeypatch.setattr(hooks, "fire_background", _boom_fire)
    _document_store(monkeypatch, 1)
    result = document_purge.purge_document(user_id="alice", document_id=1)
    assert result.partial is False


def test_document_delete_with_the_graph_off_is_unchanged(mock_vector_store, monkeypatch):
    monkeypatch.setitem(config._instances, config._graph_store_cache_key("personal"), None)
    monkeypatch.setattr(hooks, "_listeners", {})
    _document_store(monkeypatch, 1)
    result = document_purge.purge_document(user_id="alice", document_id=1)
    assert result.postgres_deleted and result.graph_deleted and not result.partial


@pytest.fixture
def chats(monkeypatch) -> SessionsMemoryMetadataStore:
    store = SessionsMemoryMetadataStore()
    monkeypatch.setitem(config._instances, "metadata_store", store)
    return store


def _saved_chat(store) -> str:
    sid = str(uuid.uuid4())
    store.sessions[sid] = {
        "session_id": uuid.UUID(sid),
        "summary": "s",
        "topics": [],
        "entities": [],
        "entity_ids": [],
        "user_id": "alice",
        "scope": "personal",
        "updated_at": None,
    }
    return sid


def test_chat_delete_fires(fired, chats, mock_vector_store):
    sid = _saved_chat(chats)
    result = memory_purge.purge_session_memory(user_id="alice", session_id=sid)
    assert fired == [("alice", "SESSION", sid)]
    assert result.graph_deleted is True and result.partial is False


def test_chat_delete_succeeds_when_the_fire_fails(chats, mock_vector_store, monkeypatch):
    monkeypatch.setitem(config._instances, config._graph_store_cache_key("personal"), None)
    monkeypatch.setattr(hooks, "fire_background", _boom_fire)
    result = memory_purge.purge_session_memory(user_id="alice", session_id=_saved_chat(chats))
    assert result.postgres_deleted and not result.partial


def test_purge_sweeper_fires_for_a_pending_graph_arm(fired, chats, mock_vector_store):
    sid = str(uuid.uuid4())
    tombstone = {"qdrant_deleted": True, "graph_deleted": False}
    assert memory_purge._sweep_one(chats, "alice", sid, tombstone) is True
    assert fired == [("alice", "SESSION", sid)]


def test_partial_second_purge_is_swept_again(fired, chats, mock_vector_store, monkeypatch):
    sid = _saved_chat(chats)
    memory_purge.purge_session_memory(user_id="alice", session_id=sid)
    assert chats.purge_tombstone_data[("alice", sid)]["resolved_at"] is not None

    def _down(**_k):
        raise RuntimeError("qdrant down")

    monkeypatch.setattr(mock_vector_store, "delete", _down)
    memory_purge.purge_session_memory(user_id="alice", session_id=sid)
    assert chats.purge_tombstone_data[("alice", sid)]["resolved_at"] is None


class _UnshareStore:
    def __init__(self, deleted, *, in_txn: bool = False):
        self.deleted, self.in_txn = deleted, in_txn

    def in_transaction(self):
        return self.in_txn

    def fetch_one(self, sql, params=None):
        return self.deleted

    def fetch_all(self, sql, params=None):
        return []


@pytest.mark.parametrize(
    ("unproject", "pk_col", "kind"),
    [
        (projection.unproject_note, "note_id", "NOTE"),
        (projection.unproject_audio_memo, "audio_id", "AUDIO"),
        (projection.unproject_session, "session_id", "SESSION"),
    ],
)
def test_unshare_fires_with_owner_and_source_id_only_after_a_real_delete(
    fired, mock_vector_store, monkeypatch, unproject, pk_col, kind
):
    src = str(uuid.uuid4())
    row = {pk_col: str(uuid.uuid4()), "user_id": "alice"}
    monkeypatch.setitem(config._instances, "metadata_store", _UnshareStore(row))
    assert unproject(src) == 1
    assert fired == [("alice", kind, src)]

    fired.clear()
    monkeypatch.setitem(config._instances, "metadata_store", _UnshareStore(None))
    assert unproject(src) == 0
    monkeypatch.setitem(config._instances, "metadata_store", _UnshareStore(row, in_txn=True))
    assert unproject(src) == 1
    assert fired == []


@pytest.mark.parametrize(
    ("unproject", "pk_col", "kind"),
    [
        (projection.unproject_note, "note_id", "NOTE"),
        (projection.unproject_audio_memo, "audio_id", "AUDIO"),
        (projection.unproject_session, "session_id", "SESSION"),
    ],
)
def test_unshare_with_an_unhyphenated_id_fires_the_usual_form(
    fired, mock_vector_store, monkeypatch, unproject, pk_col, kind
):
    src = uuid.uuid4()
    row = {pk_col: str(uuid.uuid4()), "user_id": "alice"}
    monkeypatch.setitem(config._instances, "metadata_store", _UnshareStore(row))
    assert unproject(src.hex) == 1
    assert fired == [("alice", kind, str(src))]


def test_unsharing_a_signal_fires_nothing(fired, mock_vector_store, monkeypatch):
    row = {"signal_id": str(uuid.uuid4()), "user_id": "alice"}
    monkeypatch.setitem(config._instances, "metadata_store", _UnshareStore(row))
    assert projection.unproject_signal(str(uuid.uuid4())) == 1
    assert fired == []


# ── who writes the graph ─────────────────────────────────────────────────────


@pytest.mark.parametrize("mode", ["service", "inprocess"])
def test_a_configured_store_is_written_only_outside_service_mode(
    mode, chats, mock_vector_store, monkeypatch
):
    """``GRAPH_BACKEND=falkordb`` gives Core a store in service mode too."""
    import plugins.graph.writer as writer

    seen: list[str] = []

    def _fire(event, **kw):
        if event == Event.EVIDENCE_REMOVED:
            seen.extend(r["evidence_type"] for r in kw["refs"])

    wrote: list[str] = []
    for name in ("delete_document", "delete_session", "delete_session_projections"):
        monkeypatch.setattr(writer, name, lambda *a, _n=name, **k: wrote.append(_n))
    monkeypatch.setattr(hooks, "fire_background", _fire)
    monkeypatch.setattr(config, "get_graph_mode", lambda: mode)
    monkeypatch.setattr(config, "get_graph_store", lambda *a, **k: object())

    chat = memory_purge.purge_session_memory(user_id="alice", session_id=_saved_chat(chats))
    swept = str(uuid.uuid4())
    tombstone = {"qdrant_deleted": True, "graph_deleted": False}
    assert memory_purge._sweep_one(chats, "alice", swept, tombstone) is True
    _document_store(monkeypatch, 1)
    doc = document_purge.purge_document(user_id="alice", document_id=1)

    assert chat.graph_deleted is True and doc.graph_deleted is True
    chat_writes = ["delete_session", "delete_session_projections"]
    if mode == "service":
        assert wrote == []
        assert seen == ["SESSION", "SESSION", "DOCUMENT"]
    else:
        assert wrote == [*chat_writes, *chat_writes, "delete_document"]
        assert seen == []


# ── a summary saved while the chat is being deleted ──────────────────────────


@pytest.mark.parametrize("path", ["web_only", "tombstone"])
@pytest.mark.parametrize(
    ("owner", "scope", "kept"),
    [("alice", "personal", False), ("bob", "personal", True), ("alice", "shared", True)],
)
def test_delete_removes_own_summary_saved_after_the_first_look(
    path, owner, scope, kept, fired, chats, mock_vector_store, monkeypatch
):
    sid = str(uuid.uuid4())
    if path == "web_only":
        chats.web_conversations[f"{sid}:alice"] = {
            "conversation_id": uuid.UUID(sid),
            "user_id": "alice",
        }
    else:
        chats.purged_conversations.add(("alice", sid))
    copy_id = str(uuid.uuid4())
    inner = chats.transaction
    late = [(sid, owner, scope, None), (copy_id, "alice", "shared", sid)]

    @contextlib.contextmanager
    def _transaction():
        while late:  # once: during the delete's transaction, not a later step's
            key, row_owner, row_scope, source = late.pop(0)
            chats.sessions[key] = {
                "session_id": uuid.UUID(key),
                "user_id": row_owner,
                "scope": row_scope,
                "published_from": source,
            }
        with inner():
            yield

    monkeypatch.setattr(chats, "transaction", _transaction)
    result = memory_purge.purge_session_memory(user_id="alice", session_id=sid)

    assert result.postgres_deleted
    assert (sid in chats.sessions) is kept
    if kept:  # with its source row gone, Postgres removes a copy by cascade; the fake doesn't
        assert copy_id in chats.sessions
    assert (("alice", sid) in chats.purge_tombstone_data) is (path == "web_only")


# ── notes ────────────────────────────────────────────────────────────────────


class _Embedder:
    def embed(self, text):
        return [0.0] * 768


@pytest.fixture
def note_world(mock_vector_store, monkeypatch):
    """A capture store that knows when it is inside a transaction, and a shared note."""
    ms = CapturesMemoryMetadataStore()
    depth = {"n": 0}
    inner = ms.transaction

    @contextlib.contextmanager
    def _transaction():
        with inner():
            depth["n"] += 1
            try:
                yield
            finally:
                depth["n"] -= 1

    ms.transaction = _transaction
    ms.in_transaction = lambda: depth["n"] > 0
    monkeypatch.setitem(config._instances, "metadata_store", ms)
    monkeypatch.setitem(config._instances, "embedder", _Embedder())
    capture_recall.reset_embedder_pause()

    seen: list[tuple[str, str, int]] = []

    def _fire(event, **kw):
        if event == Event.EVIDENCE_REMOVED:
            seen.extend((r["evidence_type"], r["evidence_id"], depth["n"]) for r in kw["refs"])

    monkeypatch.setattr(hooks, "fire_background", _fire)
    created, _ = captures.create_capture(
        ms, user_id="default", body=CaptureCreateRequest(text="private")
    )
    cap_id = created.capture_id
    capture_recall.sync_note_recall(ms, user_id="default", capture_id=cap_id)
    note_id = str(ms.captures[cap_id]["note_id"])
    copy_id = str(uuid.uuid4())
    ms.notes[copy_id] = {
        "note_id": uuid.UUID(copy_id),
        "text": "private",
        "user_id": "default",
        "scope": "shared",
        "published_from": note_id,
    }
    return ms, cap_id, note_id, seen


def test_deleting_a_note_fires_after_the_commit(note_world):
    ms, cap_id, note_id, seen = note_world
    capture_recall.delete_note(ms, user_id="default", capture_id=cap_id)
    assert seen == [("NOTE", cap_id, 0), ("NOTE", note_id, 0)]


def test_taking_a_shared_note_out_of_chat_fires_after_the_commit(note_world):
    ms, cap_id, note_id, seen = note_world
    captures.patch_capture(
        ms, user_id="default", capture_id=cap_id, body=CapturePatchRequest(in_chat=False)
    )
    capture_recall.sync_note_recall(ms, user_id="default", capture_id=cap_id)
    assert seen == [("NOTE", note_id, 0)]


# ── a chat deleted while it is being summarised ──────────────────────────────


@pytest.fixture(params=["session_end", "chat_summary"])
def job(request, monkeypatch):
    """One of the two summary jobs, with every collaborator a recorder.

    ``state["delete_during"]`` names the step in which the member deletes the chat.
    """
    sid = str(uuid.uuid4())
    state = {
        "deleted": False,
        "delete_during": None,
        "purge_fails": False,
        "save_error": None,
        "question_error": None,
    }
    calls: list[str] = []

    def _step(name, result):
        def _run(*_a, **_k):
            calls.append(name)
            if state["delete_during"] == name:
                state["deleted"] = True
            if name == "store_session" and state["save_error"]:
                raise state["save_error"]
            return result

        return _run

    def _purge(*, user_id, session_id):
        calls.append("purge")
        done = not state["purge_fails"]
        return memory_purge.PurgeResult(
            postgres_deleted=done,
            qdrant_deleted=done,
            graph_deleted=done,
            qdrant_entities_deleted=done,
        )

    monkeypatch.setattr(
        session_end,
        "summarize_session",
        _step("summarise", SessionSummary(session_id=sid, summary="a summary")),
    )
    monkeypatch.setattr(session_end, "extract_entities", _step("extract", ["E"]))
    monkeypatch.setattr(session_end, "store_entities", _step("store_entities", ["A"]))
    monkeypatch.setattr(session_end, "store_session", _step("store_session", None))

    def _deleted(**_k):
        if state["question_error"] and "store_session" in calls:
            raise state["question_error"]
        return state["deleted"]

    monkeypatch.setattr(memory_purge, "is_conversation_purged", _deleted)
    monkeypatch.setattr(memory_purge, "purge_session_memory", _purge)
    monkeypatch.setattr(hooks, "fire_background", lambda event, **_k: calls.append(event))

    if request.param == "session_end":
        payload = SessionEndPayload(session_id=sid, messages=[{"role": "user", "content": "hi"}])
        handle = session_end.handle
    else:
        transcript = conv.ChatTranscript(
            messages=[{"role": "user", "content": "hi"}],
            new_messages=[{"role": "user", "content": "hi"}],
            settled_count=1,
        )
        monkeypatch.setattr(conv, "load_transcript_for_summary", lambda u, s: transcript)
        monkeypatch.setattr(conv, "mark_summarised", lambda *a, **k: calls.append("marked"))
        monkeypatch.setattr(chat_summary, "session_summary_model", lambda uid: "m")
        monkeypatch.setattr(chat_summary, "_stored_entity_ids", lambda u, s: [])
        payload = ChatSummaryPayload(session_id=sid)
        handle = chat_summary.handle

    return state, calls, lambda: handle(user_id="alice", payload=payload, job_id=1)


def test_job_for_a_chat_that_is_not_deleted_is_unchanged(job):
    _, calls, run = job
    run()
    assert calls[:5] == [
        "summarise",
        "extract",
        "store_entities",
        "store_session",
        Event.SESSION_ENDED,
    ]
    assert "purge" not in calls


def test_job_deleted_before_extraction_makes_no_entries(job):
    state, calls, run = job
    state["delete_during"] = "summarise"
    run()
    assert calls == ["summarise"]


def test_job_deleted_during_extraction_makes_no_entries(job):
    state, calls, run = job
    state["delete_during"] = "extract"
    run()
    assert calls == ["summarise", "extract"]


def test_job_deleted_while_saving_removes_what_it_saved(job):
    state, calls, run = job
    state["delete_during"] = "store_session"
    run()
    assert calls == ["summarise", "extract", "store_entities", "store_session", "purge"]


def test_job_fails_when_the_clean_up_fails_and_the_next_run_purges(job):
    state, calls, run = job
    state["delete_during"], state["purge_fails"] = "store_session", True
    with pytest.raises(RuntimeError):
        run()

    calls.clear()
    with pytest.raises(RuntimeError):  # still down: it stays in the queue
        run()
    state["purge_fails"] = False
    calls.clear()
    run()
    assert calls == ["purge"]


def test_job_whose_save_fails_for_a_deleted_chat_cleans_up(job):
    state, calls, run = job
    state["delete_during"], state["save_error"] = "store_session", OSError("row not written")
    run()
    assert calls == ["summarise", "extract", "store_entities", "store_session", "purge"]


@pytest.mark.parametrize("question_fails", [False, True])
def test_job_whose_save_fails_raises_the_save_error(job, question_fails):
    state, calls, run = job
    state["save_error"] = OSError("row not written")
    if question_fails:
        state["question_error"] = ValueError("database down")
    with pytest.raises(OSError, match="row not written"):
        run()
    assert calls == ["summarise", "extract", "store_entities", "store_session"]
