# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Summarising a saved chat — the unit lane, no database (LUM-994).

The ``chat_summary`` handler's control flow with its collaborators monkeypatched, the
route mapping of ``POST /{id}/summarise`` and the rename rules. Everything that needs the
order trigger, row locks or job queries is in ``tests/integration/test_chat_saved_live.py``.
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from models.memory import SessionSummary
from models.sessions import ChatSummaryPayload
from models.sessions import SessionEndPayload
from pydantic import ValidationError
from services.batch_handlers import chat_summary as handler_mod
from services.batch_handlers import session_end as session_end_mod
from services.memory_purge import PurgeResult

from services import conversations as conv

SID = str(uuid.uuid4())
USER = "alice"


@pytest.fixture
def wired(monkeypatch):
    """The handler with every collaborator replaced by a recorder."""
    calls: dict = {"extract": [], "summarise": [], "store": [], "marked": [], "fired": []}
    transcript = conv.ChatTranscript(
        messages=[
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "q2"},
            {"role": "assistant", "content": "a2"},
            {"role": "user", "content": "q3"},
            {"role": "assistant", "content": "a3"},
        ],
        new_messages=[{"role": "user", "content": "q3"}, {"role": "assistant", "content": "a3"}],
        settled_count=6,
    )
    state = {"summary_text": "a summary", "purged": [False, False], "model": "llama"}

    monkeypatch.setattr(conv, "load_transcript_for_summary", lambda u, s: transcript)
    monkeypatch.setattr(
        conv, "mark_summarised", lambda u, s, n, through_seq=None: calls["marked"].append((u, s, n))
    )
    monkeypatch.setattr(handler_mod, "session_summary_model", lambda uid: state["model"])
    monkeypatch.setattr(handler_mod, "_stored_entity_ids", lambda u, s: ["A"])

    def summarise(messages, session_id=None, *, user_id=None):
        calls["summarise"].append(messages)
        return SessionSummary(session_id=session_id, summary=state["summary_text"], topics=["t"])

    def extract(text, *, user_id=None):
        calls["extract"].append(text)
        return ["E"]

    def store_entities(entities, *, evidence_id, evidence_type, user_id):
        calls["stored_entities"] = list(entities)
        return ["B", "A"]

    def store_session(
        summary, user_id="default", entity_ids=None, *, scope="personal", strict=False
    ):
        calls["store"].append({"entity_ids": entity_ids, "strict": strict})
        if state.get("store_raises"):
            raise RuntimeError("postgres down")

    monkeypatch.setattr(session_end_mod, "summarize_session", summarise)
    monkeypatch.setattr(session_end_mod, "extract_entities", extract)
    monkeypatch.setattr(session_end_mod, "store_entities", store_entities)
    monkeypatch.setattr(session_end_mod, "store_session", store_session)

    import hooks

    monkeypatch.setattr(hooks, "fire_background", lambda event, **kw: calls["fired"].append(kw))

    def purged(*, user_id, session_id):
        return state["purged"].pop(0) if state["purged"] else state["purged_default"]

    state["purged_default"] = False
    monkeypatch.setattr("services.memory_purge.is_conversation_purged", purged)
    calls["state"] = state
    calls["transcript"] = transcript
    return calls


def _run():
    handler_mod.handle(user_id=USER, payload=ChatSummaryPayload(session_id=SID), job_id=1)


def test_chat_summary_summarises_the_whole_settled_chat_and_extracts_from_new_messages_only(wired):
    _run()
    assert wired["summarise"] == [wired["transcript"].messages]  # the summariser sees all six
    assert wired["extract"] == ["user: q3\nassistant: a3"]  # entities: only the new two
    assert wired["marked"] == [(USER, SID, 6)]  # recorded at settled_count, not at finish


def test_chat_summary_keeps_earlier_entity_ids(wired):
    _run()
    # stored [A], new extraction returns [B, A] → the union keeps order and drops the repeat
    assert wired["store"] == [{"entity_ids": ["A", "B"], "strict": True}]
    assert wired["fired"][0]["entity_ids"] == ["A", "B"]


def test_chat_summary_empty_summary_keeps_stored_one(wired):
    wired["state"]["summary_text"] = ""
    with pytest.raises(handler_mod.ChatSummaryUnavailable):
        _run()
    assert wired["store"] == [] and wired["extract"] == [] and wired["marked"] == []


def test_chat_summary_store_failure_not_marked(wired):
    wired["state"]["store_raises"] = True
    with pytest.raises(RuntimeError):
        _run()
    assert wired["marked"] == []  # not marked summarised: the job retries


def test_chat_summary_handler_no_model_returns_quietly(wired):
    wired["state"]["model"] = None
    _run()
    assert wired["store"] == [] and wired["marked"] == [] and wired["summarise"] == []


def test_chat_summary_rechecks_purge_before_entities(wired):
    wired["state"]["purged"] = [False, True]  # live at the start, deleted while summarising
    _run()
    assert wired["summarise"] and wired["extract"] == [] and "stored_entities" not in wired
    assert wired["store"] == [] and wired["marked"] == []


def test_chat_summary_purged_chat_is_cleaned_up_and_not_summarised(wired, monkeypatch):
    purged: list[tuple[str, str]] = []

    def purge(*, user_id, session_id):
        purged.append((user_id, session_id))
        return PurgeResult(
            postgres_deleted=True,
            qdrant_deleted=True,
            graph_deleted=True,
            qdrant_entities_deleted=True,
        )

    monkeypatch.setattr("services.memory_purge.purge_session_memory", purge)
    wired["state"]["purged"] = [True]
    _run()
    assert wired["summarise"] == [] and wired["marked"] == []
    assert purged == [(USER, SID)]  # what an earlier, interrupted run may have saved


def test_chat_summary_of_only_empty_or_error_answers_marks_and_stops(wired, monkeypatch):
    empty = conv.ChatTranscript(messages=[], new_messages=[], settled_count=4)
    monkeypatch.setattr(conv, "load_transcript_for_summary", lambda u, s: empty)
    _run()
    assert wired["marked"] == [(USER, SID, 4)] and wired["summarise"] == []  # no loop


def test_old_payload_shape_rejected_by_session_end():
    """What an old image does with the job if a later change ever reuses the kind."""
    payload = ChatSummaryPayload(session_id=SID).model_dump()
    assert payload == {"session_id": SID}
    with pytest.raises(ValidationError):
        SessionEndPayload.model_validate(payload)


def test_session_end_path_is_unchanged(monkeypatch):
    """The browser path calls the shared helper with exactly its old behaviour."""
    seen = {}
    monkeypatch.setattr(
        session_end_mod,
        "summarise_and_store",
        lambda **kw: seen.update(kw),
    )
    monkeypatch.setattr("services.memory_purge.is_conversation_purged", lambda **kw: False)
    session_end_mod.handle(
        user_id=USER,
        payload=SessionEndPayload(session_id=SID, messages=[{"role": "user", "content": "hi"}]),
        job_id=1,
    )
    assert seen["summary_messages"] == [{"role": "user", "content": "hi"}]
    assert seen["extraction_text"] == "user: hi"
    assert "strict" not in seen and "empty_summary_error" not in seen


# ── store_session(strict=…) on both upsert sites ─────────────────────────────


def test_store_session_strict_on_stub_path(monkeypatch):
    from services import memory

    class Boom:
        def execute(self, *a, **kw):
            raise RuntimeError("postgres down")

        def fetch_one(self, q, p=None):
            # The upsert fails; every other read (the owner probe) finds nothing.
            # ``services.memory_purge.is_conversation_purged`` is patched below, but
            # ``conversations.py`` imported that name at module top, so the owner rule
            # calls the real one, which also reads through here.
            if "INSERT INTO sessions" in q:
                raise RuntimeError("postgres down")
            return None

    import config

    monkeypatch.setenv("LUMOGIS_RC_SESSION_END_STUB", "true")
    monkeypatch.setattr(config, "get_metadata_store", lambda: Boom())
    monkeypatch.setattr("services.memory_purge.is_conversation_purged", lambda **kw: False)
    summary = SessionSummary(session_id=SID, summary="s")
    memory.store_session(summary, user_id=USER)  # default: swallowed
    with pytest.raises(RuntimeError):
        memory.store_session(summary, user_id=USER, strict=True)


def test_store_session_strict_on_real_path(monkeypatch):
    from services import memory

    class Boom:
        def execute(self, *a, **kw):
            raise RuntimeError("postgres down")

        def fetch_one(self, q, p=None):
            # The upsert fails; every other read (the owner probe) finds nothing.
            # ``services.memory_purge.is_conversation_purged`` is patched below, but
            # ``conversations.py`` imported that name at module top, so the owner rule
            # calls the real one, which also reads through here.
            if "INSERT INTO sessions" in q:
                raise RuntimeError("postgres down")
            return None

    class Embedder:
        def embed(self, text):
            return [0.0]

    class Vectors:
        def delete_where(self, *a, **kw):
            pass

        def upsert(self, **kw):
            pass

    import config

    monkeypatch.delenv("LUMOGIS_RC_SESSION_END_STUB", raising=False)
    monkeypatch.setattr(config, "get_metadata_store", lambda: Boom())
    monkeypatch.setattr(config, "get_embedder", lambda: Embedder())
    monkeypatch.setattr(config, "get_vector_store", lambda: Vectors())
    monkeypatch.setattr("services.memory_purge.is_conversation_purged", lambda **kw: False)
    summary = SessionSummary(session_id=SID, summary="s")
    memory.store_session(summary, user_id=USER)
    with pytest.raises(RuntimeError):
        memory.store_session(summary, user_id=USER, strict=True)


def test_session_summary_model_is_a_sentinel_under_the_rc_stub(monkeypatch):
    from services import memory

    monkeypatch.setenv("LUMOGIS_RC_SESSION_END_STUB", "true")
    assert memory.session_summary_model("anyone")


# ── routes ───────────────────────────────────────────────────────────────────


@pytest.fixture
def client(monkeypatch):
    import main

    monkeypatch.setenv("AUTH_ENABLED", "false")
    with TestClient(main.app) as c:
        yield c


def test_summarise_route(client, monkeypatch):
    seen = {}

    def fake(user_id, cid, *, respect_retry_backoff):
        seen.update(user_id=user_id, cid=cid, backoff=respect_retry_backoff)
        if cid == MISSING:
            raise conv.ConversationNotFoundError(cid)
        return "queued"

    MISSING = str(uuid.uuid4())
    monkeypatch.setattr(conv, "queue_chat_summary", fake)
    ok = client.post(f"/api/v1/conversations/{SID}/summarise")
    assert ok.status_code == 202 and ok.json() == {"status": "queued"}
    assert seen["backoff"] is False  # a member's own request ignores the 6 h back-off
    assert client.post(f"/api/v1/conversations/{MISSING}/summarise").status_code == 404
    assert client.post("/api/v1/conversations/not-a-uuid/summarise").status_code == 422


def test_rename_validation(client, monkeypatch):
    saved = {}
    monkeypatch.setattr(
        conv,
        "update_web_conversation",
        lambda **kw: saved.update(kw) or SimpleNamespace(**kw),
    )
    cid = str(uuid.uuid4())
    for bad in ("", "   ", "x" * 201):
        resp = client.put(f"/api/v1/conversations/{cid}", json={"title": bad})
        assert resp.status_code == 422 and resp.json()["detail"]["error"] == "invalid_title"
    assert saved == {}


def test_list_route_pages_and_rejects_a_bad_cursor(client, monkeypatch):
    monkeypatch.setattr(
        conv,
        "list_conversations",
        lambda user, *, limit, cursor=None, scope_filter=None: ([], "next|x"),
    )
    monkeypatch.setattr(conv, "list_pinned_conversations", lambda user: [])
    monkeypatch.setattr(conv, "has_archived_conversations", lambda user: False)
    body = client.get("/api/v1/conversations?limit=5").json()
    assert body == {
        "conversations": [],
        "next_cursor": "next|x",
        "pinned": [],
        "has_archived": False,
    }

    def bad(user, *, limit, cursor=None, scope_filter=None):
        raise ValueError("invalid cursor")

    monkeypatch.setattr(conv, "list_conversations", bad)
    resp = client.get("/api/v1/conversations?cursor=garbage")
    assert resp.status_code == 422 and resp.json()["detail"]["error"] == "invalid_cursor"
    assert client.get("/api/v1/conversations?limit=500").status_code == 422


# ── scheduler wiring ─────────────────────────────────────────────────────────


def test_sweep_not_registered_without_batch_queue():
    """``chat_summary_sweep`` is registered inside ``if scheduler and _batch_queue_enabled``.

    With ``BATCH_QUEUE_ENABLED=false`` no worker drains ``chat_summary`` jobs, so the sweep
    would only pile up pending rows. A structural check: booting the full lifespan with a
    capturing scheduler would drag in every other startup dependency.
    """
    main_py = Path(__file__).resolve().parent.parent / "main.py"
    tree = ast.parse(main_py.read_text())

    def mentions_sweep(node: ast.AST) -> bool:
        return any(
            isinstance(n, ast.Constant) and n.value == "chat_summary_sweep" for n in ast.walk(node)
        )

    gated = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.If)
        and ast.unparse(n.test) == "scheduler and _batch_queue_enabled"
        and mentions_sweep(n)
    ]
    assert gated, "chat_summary_sweep must be registered under the batch-queue gate"
    # and nowhere outside it
    outside = [
        n for n in ast.walk(tree) if isinstance(n, ast.Constant) and n.value == "chat_summary_sweep"
    ]
    inside = [
        n
        for g in gated
        for n in ast.walk(g)
        if isinstance(n, ast.Constant) and n.value == "chat_summary_sweep"
    ]
    assert len(outside) == len(inside)
