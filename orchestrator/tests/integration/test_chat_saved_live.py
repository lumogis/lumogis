# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Chats saved on the server — everything that needs real Postgres (LUM-994).

``SessionsMemoryMetadataStore`` (``tests/sessions_memory_store.py``) matches SQL strings
against dicts and its ``transaction()`` is a no-op: it cannot run the ``seq`` trigger,
``FOR UPDATE``, the three-arm ``UNION``, keyset paging or the job-table queries, and
extending it to do so would re-implement the SQL in Python and assert on the copy. So
the writer, the list, the summary trigger, the sweep and the web-only purge are proved
here against the real tables (migration 086 applied). Only the model is replaced.

Skips, like the rest of this lane, when no Postgres is reachable
(``LUMOGIS_REQUIRE_INTEGRATION_DB=1`` makes that fatal in CI).
"""

# ruff: noqa: E501  (SQL literals)

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path

import pytest
from auth import UserContext
from fastapi.testclient import TestClient
from models.api_v1 import ChatMessageDTO
from models.sessions import ChatSummaryPayload
from tests.integration._pgguard import require_postgres

import config
from services import conversations as conv

_REPO = Path(__file__).resolve().parents[3]
_BODY_FIXTURE = _REPO / "clients" / "lumogis-web" / "tests" / "fixtures" / "chat-turn-body.json"


@pytest.fixture
def ms(monkeypatch):
    import os

    try:
        from adapters.postgres_store import PostgresStore

        store = PostgresStore(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            user=os.environ.get("POSTGRES_USER", "lumogis"),
            password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
            dbname=os.environ.get("POSTGRES_DB", "lumogis"),
        )
        if not store.ping():
            raise RuntimeError("postgres ping failed")
        store.fetch_one("SELECT summarised_message_count FROM web_conversations LIMIT 1")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres (migration 086 applied)")
    monkeypatch.setitem(config._instances, "metadata_store", store)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    # A summary model exists unless a test says otherwise.
    from services import memory

    monkeypatch.setattr(memory, "session_summary_model", lambda uid: "llama")
    return store


@pytest.fixture(autouse=True)
def _quiet_leftovers(ms):
    """The sweep is global (every member, oldest first, ``LIMIT 50``): chats other tests
    and earlier runs left quiet and unsummarised on a shared database would crowd out the
    ones a test makes. Mark them caught up first; the chats a test makes are newer."""
    ms.execute(
        "UPDATE web_conversations SET summarised_message_count = message_count "
        "WHERE message_count > summarised_message_count "
        "AND last_message_at < NOW() - INTERVAL '25 minutes'"
    )


def _uid() -> str:
    return f"it-{uuid.uuid4().hex[:10]}"


def _id() -> str:
    return str(uuid.uuid4())


def _turn(
    user_id,
    cid,
    question="hello",
    *,
    answer="hi there",
    after=None,
    seed=(),
    finish=True,
    status="complete",
    model="llama",
    mid=None,
):
    ids = conv.begin_turn(
        user_id=user_id,
        conversation_id=cid,
        user_message_id=mid or _id(),
        after_message_id=after,
        question=question,
        seed=list(seed),
        model=model,
    )
    if finish:
        conv.finish_turn(
            user_id=user_id,
            conversation_id=cid,
            assistant_message_id=ids.assistant_message_id,
            content=answer,
            status=status,
        )
    return ids


def _rows(ms, cid):
    return ms.fetch_all(
        "SELECT message_id::text AS id, seq, role, content, status FROM web_messages "
        "WHERE conversation_id = %s::uuid ORDER BY seq",
        (cid,),
    )


def _wc(ms, cid):
    return ms.fetch_one("SELECT * FROM web_conversations WHERE conversation_id = %s::uuid", (cid,))


def _age(ms, cid, minutes):
    """Make a chat look ``minutes`` quiet (rows, last activity)."""
    ms.execute(
        "UPDATE web_conversations SET last_message_at = NOW() - (%s * INTERVAL '1 minute') "
        "WHERE conversation_id = %s::uuid",
        (minutes, cid),
    )


def _session(
    ms, user_id, sid=None, summary="A summary", scope="personal", published_from=None, ahead_min=0
):
    """A ``sessions`` row; ``ahead_min`` sets ``updated_at`` (an UPDATE would be overridden
    by the table's ``set_updated_at`` trigger, an INSERT keeps what it is given)."""
    sid = sid or _id()
    ms.execute(
        "INSERT INTO sessions (session_id, summary, topics, entities, entity_ids, user_id, scope, "
        "published_from, updated_at) "
        "VALUES (%s::uuid, %s, %s, %s, %s, %s, %s, %s, NOW() + (%s * INTERVAL '1 minute'))",
        (sid, summary, [], [], [], user_id, scope, published_from, ahead_min),
    )
    return sid


def _user(user_id) -> UserContext:
    return UserContext(user_id=user_id)


def _jobs(ms, cid, kind="chat_summary"):
    return ms.fetch_all(
        "SELECT id, status, finished_at FROM user_batch_jobs "
        "WHERE kind = %s AND payload->>'session_id' = %s",
        (kind, cid),
    )


# ── the writer ───────────────────────────────────────────────────────────────


def test_begin_turn_new_chat_saves_question_and_reserves_answer(ms):
    u, cid = _uid(), _id()
    ids = _turn(u, cid, "  What is a   heron?  ", finish=False)
    rows = _rows(ms, cid)
    assert [(r["seq"], r["role"], r["status"]) for r in rows] == [
        (1, "user", "complete"),
        (2, "assistant", "streaming"),
    ]
    assert rows[0]["id"] == ids.user_message_id and rows[1]["id"] == ids.assistant_message_id
    wc = _wc(ms, cid)
    assert wc["title"] == "What is a heron?" and wc["model"] == "llama" and wc["message_count"] == 2


def test_seed_saved_only_on_first_turn(ms):
    u, cid = _uid(), _id()
    seed = [ChatMessageDTO(role="user", content=f"s{i}") for i in range(3)]
    _turn(u, cid, "q1", seed=seed)
    assert [r["seq"] for r in _rows(ms, cid)] == [1, 2, 3, 4, 5]
    assert [r["content"] for r in _rows(ms, cid)][:4] == ["s0", "s1", "s2", "q1"]
    _turn(u, cid, "q2", seed=seed)  # a second turn sends history again; nothing is re-saved
    assert len(_rows(ms, cid)) == 7


def test_seed_saved_on_a_legacy_empty_row(ms):
    u, cid = _uid(), _id()
    ms.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, title) VALUES (%s::uuid, %s, 'x')",
        (cid, u),
    )  # a summarised legacy chat whose best-effort appends failed: a row, no messages
    _turn(u, cid, "q", seed=[ChatMessageDTO(role="user", content="[Prior conversation context]")])
    assert [r["content"] for r in _rows(ms, cid)][:2] == ["[Prior conversation context]", "q"]


def test_seed_199_rows_ordered(ms):
    u, cid = _uid(), _id()
    seed = [ChatMessageDTO(role="user", content=f"s{i}") for i in range(199)]
    _turn(u, cid, "the question", seed=seed)
    rows = _rows(ms, cid)
    assert [r["seq"] for r in rows] == list(range(1, 202))
    assert rows[199]["content"] == "the question" and rows[200]["role"] == "assistant"


def test_auto_title_respects_user_title_and_ignores_the_seed(ms):
    u, cid = _uid(), _id()
    _turn(u, cid, "First question")
    conv.update_web_conversation(user_id=u, conversation_id=cid, title="My trip")
    assert _wc(ms, cid)["title_set_by_user"] is True
    _turn(u, cid, "Another question")
    assert _wc(ms, cid)["title"] == "My trip"

    other = _id()  # a seeded new chat is titled from the question, never the seed
    _turn(
        u,
        other,
        "Real question",
        seed=[ChatMessageDTO(role="user", content="[Prior conversation context]\nx")],
    )
    assert _wc(ms, other)["title"] == "Real question"

    legacy = _session(
        ms, u, summary="Garden plans\nmore"
    )  # continued in place: keeps its list title
    _turn(u, legacy, "Q")
    assert _wc(ms, legacy)["title"] == "Garden plans"


def test_begin_turn_refuses_foreign_projection_purged_ids(ms):
    alice, bob = _uid(), _uid()
    bobs = _id()
    _turn(bob, bobs)
    with pytest.raises(conv.ConversationNotFoundError):  # another member's chat
        _turn(alice, bobs)
    assert _wc(ms, bobs)["message_count"] == 2  # unchanged

    bobs_session = _session(ms, bob)  # another member's session id with no web row
    with pytest.raises(conv.ConversationNotFoundError):
        _turn(alice, bobs_session)
    assert _wc(ms, bobs_session) is None

    mine = _session(ms, alice)  # the caller's own household projection id
    proj = _id()
    _session(ms, alice, sid=proj, scope="shared", published_from=mine)
    with pytest.raises(conv.ConversationNotFoundError):
        _turn(alice, proj)
    assert _wc(ms, proj) is None

    gone = _id()
    ms.execute(
        "INSERT INTO purged_conversations (user_id, conversation_id) VALUES (%s, %s::uuid)",
        (alice, gone),
    )
    with pytest.raises(conv.ConversationNotFoundError):
        _turn(alice, gone)
    assert _wc(ms, gone) is None  # nothing resurrected


def test_begin_turn_rechecks_tombstone_under_lock(ms, monkeypatch):
    """The first tombstone check finds nothing; the purge commits before the row lock."""
    u, cid = _uid(), _id()
    real = conv.is_conversation_purged
    calls = {"n": 0}

    def racing(**kw):
        calls["n"] += 1
        if calls["n"] == 1:
            ms.execute(
                "INSERT INTO purged_conversations (user_id, conversation_id) VALUES (%s, %s::uuid)",
                (u, cid),
            )
            return False  # as if the purge committed just after this check
        return real(**kw)

    monkeypatch.setattr(conv, "is_conversation_purged", racing)
    with pytest.raises(conv.ConversationNotFoundError):
        _turn(u, cid)
    assert _wc(ms, cid) is None and _rows(ms, cid) == []


def test_stale_history_refused(ms):
    u, cid = _uid(), _id()
    first = _turn(u, cid, "q1")
    _turn(u, cid, "q2", after=first.assistant_message_id)  # the latest row: accepted
    before = len(_rows(ms, cid))
    with pytest.raises(conv.StaleHistoryError):
        _turn(u, cid, "q3", after=first.assistant_message_id)  # no longer the latest
    assert len(_rows(ms, cid)) == before  # nothing saved
    _turn(u, cid, "q4", after=None)  # no guard sent: saved
    with pytest.raises(conv.StaleHistoryError):
        _turn(u, _id(), "q", after=_id())  # a new chat has no latest message


def test_duplicate_message_id_is_distinguished_from_a_seq_violation(ms):
    u, cid = _uid(), _id()
    mid = _id()
    _turn(u, cid, mid=mid)
    with pytest.raises(conv.DuplicateMessageError):
        _turn(u, cid, mid=mid)
    # the other unique index is a different violation and is not "duplicate message"
    try:
        ms.execute(
            "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, seq) "
            "VALUES (%s::uuid, %s::uuid, %s, 'user', 'x', 1)",
            (_id(), cid, u),
        )
    except Exception as exc:
        assert conv._unique_violation_constraint(exc) == "web_messages_conversation_seq_uniq"
    else:  # pragma: no cover
        pytest.fail("the (conversation_id, seq) unique index did not fire")
    try:
        ms.execute(
            "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) "
            "VALUES (%s::uuid, %s::uuid, %s, 'user', 'x')",
            (mid, cid, u),
        )
    except Exception as exc:
        assert conv._unique_violation_constraint(exc) == "web_messages_pkey"


def test_foreign_message_id_409_no_data(ms):
    alice, bob = _uid(), _uid()
    bobs_msg = _turn(bob, _id()).user_message_id
    cid = _id()
    with pytest.raises(conv.DuplicateMessageError):
        _turn(alice, cid, mid=bobs_msg)
    assert _rows(ms, cid) == []  # nothing written for Alice; Bob's row is untouched
    assert (
        ms.fetch_one("SELECT content FROM web_messages WHERE message_id = %s::uuid", (bobs_msg,))[
            "content"
        ]
        == "hello"
    )


def test_concurrent_turns_keep_each_answer_after_its_question(ms):
    u, cid = _uid(), _id()
    _turn(u, cid, "first")
    errors: list[Exception] = []

    def go(n):
        try:
            _turn(u, cid, f"q{n}")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    rows = _rows(ms, cid)
    assert [r["seq"] for r in rows] == [1, 2, 3, 4, 5, 6]
    for i in (2, 4):  # each question is directly followed by its own answer row
        assert rows[i]["role"] == "user" and rows[i + 1]["role"] == "assistant"


def test_finish_turn_moves_last_message_at_and_is_a_noop_twice(ms):
    u, cid = _uid(), _id()
    ids = _turn(u, cid, finish=False)
    ms.execute(
        "UPDATE web_conversations SET last_message_at = NOW() - INTERVAL '20 minutes' WHERE conversation_id = %s::uuid",
        (cid,),
    )
    conv.finish_turn(
        user_id=u,
        conversation_id=cid,
        assistant_message_id=ids.assistant_message_id,
        content="done",
        status="complete",
        source_refs=[
            {"file_path": "/a.pdf", "chunk_index": 0, "score": 0.5, "score_kind": "cosine"}
        ],
    )
    wc = _wc(ms, cid)
    assert wc["last_message_at"] > datetime.now(timezone.utc) - timedelta(seconds=30)
    row = ms.fetch_one(
        "SELECT content, status, source_refs FROM web_messages WHERE message_id = %s::uuid",
        (ids.assistant_message_id,),
    )
    assert row["content"] == "done" and row["source_refs"][0]["file_path"] == "/a.pdf"
    conv.finish_turn(
        user_id=u,
        conversation_id=cid,
        assistant_message_id=ids.assistant_message_id,
        content="OVERWRITE",
        status="error",
    )
    assert (
        ms.fetch_one(
            "SELECT content FROM web_messages WHERE message_id = %s::uuid",
            (ids.assistant_message_id,),
        )["content"]
        == "done"
    )
    # a quiet period counts from the end of the answer: not quiet after a 20-minute answer
    assert conv.sweep_quiet_chats(now=datetime.now(timezone.utc) + timedelta(minutes=15)) >= 0
    assert _jobs(ms, cid) == []


def test_finish_turn_with_a_foreign_user_updates_nothing(ms):
    u, cid = _uid(), _id()
    ids = _turn(u, cid, finish=False)
    conv.finish_turn(
        user_id=_uid(),
        conversation_id=cid,
        assistant_message_id=ids.assistant_message_id,
        content="hijack",
        status="complete",
    )
    assert _rows(ms, cid)[1]["status"] == "streaming"


def test_finish_turn_retries_once_then_gives_up_quietly(ms, monkeypatch):
    u, cid = _uid(), _id()
    ids = _turn(u, cid, finish=False)
    real = config.get_metadata_store
    state = {"fail": 1}

    class Flaky:
        def __init__(self, inner):
            self.inner = inner

        def transaction(self):
            if state["fail"] > 0:
                state["fail"] -= 1
                raise RuntimeError("blip")
            return self.inner.transaction()

        def __getattr__(self, name):
            return getattr(self.inner, name)

    monkeypatch.setattr(conv.config, "get_metadata_store", lambda: Flaky(real()))
    monkeypatch.setattr(conv.time, "sleep", lambda s: None)
    conv.finish_turn(
        user_id=u,
        conversation_id=cid,
        assistant_message_id=ids.assistant_message_id,
        content="ok",
        status="complete",
    )
    assert _rows(ms, cid)[1]["status"] == "complete"  # the second attempt landed

    ids2 = _turn(u, _id(), finish=False)
    state["fail"] = 2  # both attempts fail: logged, never raised
    conv.finish_turn(
        user_id=u,
        conversation_id=cid,
        assistant_message_id=ids2.assistant_message_id,
        content="x",
        status="complete",
    )


# ── reading ──────────────────────────────────────────────────────────────────


def test_detail_orders_by_seq_not_created_at(ms):
    u, cid = _uid(), _id()
    _turn(u, cid, "first")
    ms.execute(
        "UPDATE web_messages SET created_at = NOW() - (seq * INTERVAL '1 minute') WHERE conversation_id = %s::uuid",
        (cid,),
    )
    detail = conv.get_conversation(_user(u), cid)
    assert [m.seq for m in detail.messages] == [1, 2]
    assert detail.model == "llama" and detail.read_only is False and detail.can_share is False


def test_stale_streaming_reads_as_stopped(ms):
    u, cid = _uid(), _id()
    ids = _turn(u, cid, finish=False)
    assert conv.get_conversation(_user(u), cid).messages[1].status == "streaming"
    conv._LIVE_ANSWERS.discard(ids.assistant_message_id)  # orphaned: nobody is writing it
    ms.execute(
        "UPDATE web_messages SET created_at = NOW() - INTERVAL '16 minutes' WHERE conversation_id = %s::uuid AND role = 'assistant'",
        (cid,),
    )
    assert conv.get_conversation(_user(u), cid).messages[1].status == "stopped"


def test_long_live_answer_reads_as_streaming(ms):
    u, cid = _uid(), _id()
    ids = _turn(u, cid, finish=False)
    try:
        ms.execute(
            "UPDATE web_messages SET created_at = NOW() - INTERVAL '16 minutes' WHERE message_id = %s::uuid",
            (ids.assistant_message_id,),
        )
        assert conv.get_conversation(_user(u), cid).messages[1].status == "streaming"
    finally:
        conv.finish_turn(
            user_id=u, conversation_id=cid, assistant_message_id=ids.assistant_message_id,
            content="done", status="complete",
        )  # fmt: skip


def test_list_three_arms_newest_first(ms):
    alice, bob = _uid(), _uid()
    saved = _id()
    _turn(alice, saved, "saved chat")
    legacy = _session(ms, alice, summary="Legacy chat", ahead_min=2)
    streaming = _id()
    _turn(alice, streaming, finish=False)  # a streaming chat is listed straight away too
    empty = _id()
    ms.execute(
        "INSERT INTO web_conversations (conversation_id, user_id) VALUES (%s::uuid, %s)",
        (empty, alice),
    )
    shared_src = _session(ms, bob, summary="Bob's chat")
    shared = _id()
    _session(
        ms,
        bob,
        sid=shared,
        summary="Bob's shared chat",
        scope="shared",
        published_from=shared_src,
        ahead_min=1,
    )
    mine = {legacy, shared, saved, streaming, empty, shared_src}
    rows, _ = conv.list_conversations(_user(alice), limit=100)
    ids = [r.conversation_id for r in rows if r.conversation_id in mine]
    assert (
        empty not in ids and shared_src not in ids
    )  # empty chat and Bob's personal one never list
    assert ids[:2] == [legacy, shared] and set(ids[2:]) == {saved, streaming}  # newest first
    by_id = {r.conversation_id: r for r in rows}
    assert by_id[legacy].can_share is True  # a summary exists
    assert by_id[saved].can_share is False and by_id[saved].summary == ""  # not summarised yet
    assert by_id[shared].is_owner is False and by_id[shared].share_status == "shared"
    bobs, _ = conv.list_conversations(_user(bob), limit=100)
    assert saved not in [r.conversation_id for r in bobs]  # another member's saved chat never lists


def test_list_keeps_summarised_chat_with_empty_web_row_and_renames_it(ms):
    u = _uid()
    sid = _session(ms, u, summary="Summary title")
    ms.execute(
        "INSERT INTO web_conversations (conversation_id, user_id) VALUES (%s::uuid, %s)", (sid, u)
    )
    rows, _ = conv.list_conversations(_user(u), scope_filter="personal")
    assert [r.conversation_id for r in rows] == [sid] and rows[0].title == "Summary title"
    conv.update_web_conversation(
        user_id=u, conversation_id=sid, title="Trip"
    )  # rename a legacy chat
    rows, _ = conv.list_conversations(_user(u), scope_filter="personal")
    assert [(r.conversation_id, r.title) for r in rows] == [(sid, "Trip")]  # listed once, renamed


def test_list_paging_keyset_no_gaps_on_ties(ms):
    u = _uid()
    made = []
    for _ in range(5):
        cid = _id()
        _turn(u, cid)
        made.append(cid)
    ms.execute(
        "UPDATE web_conversations SET last_message_at = '2026-01-01 00:00:00+00' WHERE user_id = %s",
        (u,),
    )
    seen, cursor, pages = [], None, 0
    while True:
        # personal only: household-shared rows left by other tests are visible to everyone
        rows, cursor = conv.list_conversations(
            _user(u), limit=2, cursor=cursor, scope_filter="personal"
        )
        seen += [r.conversation_id for r in rows]
        pages += 1
        if cursor is None:
            break
    assert pages == 3 and sorted(seen) == sorted(made) and len(set(seen)) == 5
    with pytest.raises(ValueError):
        conv.list_conversations(_user(u), cursor="garbage", scope_filter="personal")


def test_ended_at_is_last_message_at(ms):
    u, cid = _uid(), _id()
    _turn(u, cid)
    ms.execute(
        "UPDATE web_conversations SET last_message_at = '2026-02-02 10:00:00+00' WHERE conversation_id = %s::uuid",
        (cid,),
    )
    renamed = conv.update_web_conversation(
        user_id=u, conversation_id=cid, title="Renamed"
    )  # bumps updated_at
    expected = datetime(2026, 2, 2, 10, tzinfo=timezone.utc)
    assert renamed.ended_at == expected
    assert conv.get_conversation(_user(u), cid).ended_at == expected
    assert [r.ended_at for r in conv.list_conversations(_user(u), scope_filter="personal")[0]] == [
        expected
    ]


def test_put_refuses_foreign_session_id(ms):
    alice, bob = _uid(), _uid()
    bobs = _session(ms, bob)
    with pytest.raises(conv.ConversationNotFoundError):
        conv.update_web_conversation(user_id=alice, conversation_id=bobs, title="mine")
    assert _wc(ms, bobs) is None
    mine = _session(ms, alice)
    proj = _id()
    _session(ms, alice, sid=proj, scope="shared", published_from=mine)
    with pytest.raises(conv.ConversationNotFoundError):
        conv.update_web_conversation(user_id=alice, conversation_id=proj, title="x")
    assert _wc(ms, proj) is None
    conv.update_web_conversation(
        user_id=alice, conversation_id=mine, title="ok"
    )  # her own personal row


# ── the summary trigger ──────────────────────────────────────────────────────


def test_queue_chat_summary_rules(ms):
    u, cid = _uid(), _id()
    with pytest.raises(conv.ConversationNotFoundError):
        conv.queue_chat_summary(u, cid, respect_retry_backoff=False)
    ms.execute(
        "INSERT INTO web_conversations (conversation_id, user_id) VALUES (%s::uuid, %s)", (cid, u)
    )
    assert conv.queue_chat_summary(u, cid, respect_retry_backoff=False) == "empty"
    _turn(u, cid)
    assert conv.queue_chat_summary(u, cid, respect_retry_backoff=False) == "queued"
    assert conv.queue_chat_summary(u, cid, respect_retry_backoff=False) == "pending"  # job pending
    ms.execute(
        "UPDATE user_batch_jobs SET status = 'done' WHERE kind = 'chat_summary' AND payload->>'session_id' = %s",
        (cid,),
    )
    conv.mark_summarised(u, cid, 2)
    assert conv.queue_chat_summary(u, cid, respect_retry_backoff=False) == "up_to_date"
    _turn(u, cid, "again")
    assert conv.queue_chat_summary(u, cid, respect_retry_backoff=False) == "queued"
    with pytest.raises(
        conv.ConversationNotFoundError
    ):  # another member's chat answers like a missing one
        conv.queue_chat_summary(_uid(), cid, respect_retry_backoff=False)


def test_queue_chat_summary_concurrent_calls_enqueue_once(ms):
    u, cid = _uid(), _id()
    _turn(u, cid)
    out: list[str] = []
    threads = [
        threading.Thread(
            target=lambda: out.append(conv.queue_chat_summary(u, cid, respect_retry_backoff=False))
        )
        for _ in range(2)
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(out) == ["pending", "queued"] and len(_jobs(ms, cid)) == 1


def test_queue_chat_summary_pending_while_streaming(ms):
    u, cid = _uid(), _id()
    ids = _turn(u, cid, finish=False)
    assert conv.queue_chat_summary(u, cid, respect_retry_backoff=False) == "pending"
    assert _jobs(ms, cid) == []
    ms.execute(
        "UPDATE web_messages SET created_at = NOW() - INTERVAL '16 minutes' WHERE conversation_id = %s::uuid",
        (cid,),
    )
    # Core is still writing it: pending however long it runs (LUM-1050).
    assert conv.queue_chat_summary(u, cid, respect_retry_backoff=False) == "pending"
    assert _jobs(ms, cid) == []
    conv._LIVE_ANSWERS.discard(ids.assistant_message_id)
    assert (
        conv.queue_chat_summary(u, cid, respect_retry_backoff=False) == "queued"
    )  # stale = settled


def test_summary_unavailable_queues_nothing(ms, monkeypatch):
    from services import memory

    a, b = _uid(), _uid()
    ca, cb = _id(), _id()
    for user, cid in ((a, ca), (b, cb)):
        _turn(user, cid)
        _age(ms, cid, 40)
    monkeypatch.setattr(memory, "session_summary_model", lambda uid: None if uid == a else "llama")
    assert conv.queue_chat_summary(a, ca, respect_retry_backoff=False) == "unavailable"
    assert _jobs(ms, ca) == []
    conv.sweep_quiet_chats()
    assert _jobs(ms, ca) == [] and len(_jobs(ms, cb)) == 1  # B's chat only
    monkeypatch.setattr(memory, "session_summary_model", lambda uid: "llama")
    conv.sweep_quiet_chats()
    assert len(_jobs(ms, ca)) == 1  # the model came back: no back-off, picked up


def test_sweep_only_quiet_unsummarised_chats(ms):
    u = _uid()
    quiet, recent, done = _id(), _id(), _id()
    for cid in (quiet, recent, done):
        _turn(u, cid)
    _age(ms, quiet, 40)
    _age(ms, recent, 10)
    _age(ms, done, 40)
    conv.mark_summarised(u, done, 2)
    conv.sweep_quiet_chats()
    assert len(_jobs(ms, quiet)) == 1 and _jobs(ms, recent) == [] and _jobs(ms, done) == []


def test_sweep_backs_off_after_dead_job(ms):
    u = _uid()
    cid = _id()
    _turn(u, cid)
    _age(ms, cid, 40)
    ms.execute(
        "INSERT INTO user_batch_jobs (user_id, kind, payload, status, finished_at) VALUES (%s, 'chat_summary', %s::jsonb, 'dead', NOW() - INTERVAL '1 hour')",
        (u, json.dumps({"session_id": cid})),
    )
    conv.sweep_quiet_chats()
    assert [j["status"] for j in _jobs(ms, cid)] == ["dead"]  # inside the 6 h back-off
    ms.execute(
        "UPDATE user_batch_jobs SET finished_at = NOW() - INTERVAL '7 hours' WHERE kind = 'chat_summary' AND payload->>'session_id' = %s",
        (cid,),
    )
    conv.sweep_quiet_chats()
    assert sorted(j["status"] for j in _jobs(ms, cid)) == ["dead", "pending"]


def test_sweep_not_starved_by_blocked_chats(ms):
    u = _uid()
    blocked = []
    for i in range(51):  # 51 quiet chats with a pending job, 51 with a recent dead job
        for status, finished in (("pending", "NULL"), ("dead", "NOW() - INTERVAL '1 hour'")):
            cid = _id()
            _turn(u, cid)
            _age(ms, cid, 120)
            ms.execute(
                f"INSERT INTO user_batch_jobs (user_id, kind, payload, status, finished_at) VALUES (%s, 'chat_summary', %s::jsonb, %s, {finished})",
                (u, json.dumps({"session_id": cid}), status),
            )
            blocked.append(cid)
    eligible = _id()
    _turn(u, eligible)
    _age(ms, eligible, 35)  # newer than every blocked chat
    conv.sweep_quiet_chats(batch=50)
    assert len(_jobs(ms, eligible)) == 1


def test_sweep_skips_a_chat_with_a_session_end_job_and_a_streaming_answer(ms):
    u = _uid()
    a, b = _id(), _id()
    _turn(u, a)
    _age(ms, a, 40)
    ms.execute(
        "INSERT INTO user_batch_jobs (user_id, kind, payload, status) VALUES (%s, 'session_end', %s::jsonb, 'running')",
        (u, json.dumps({"session_id": a, "messages": []})),
    )
    _turn(u, b, finish=False)
    _age(ms, b, 40)
    conv.sweep_quiet_chats()
    assert _jobs(ms, a) == [] and _jobs(ms, b) == []


def test_load_transcript_settled_prefix_and_new_messages(ms):
    u, cid = _uid(), _id()
    _turn(u, cid, "q1", answer="a1")
    _turn(u, cid, "q2", answer="", status="error")  # an error answer is not memory
    _turn(u, cid, "q3", finish=False)  # an answer still being written
    t = conv.load_transcript_for_summary(u, cid)
    assert (
        t.settled_count == 5
    )  # q1 a1 q2 a2(err) q3: the streaming row is outside the settled prefix
    assert [m["content"] for m in t.messages] == ["q1", "a1", "q2", "q3"]
    conv.mark_summarised(u, cid, t.settled_count, through_seq=t.settled_through_seq)
    assert (
        conv.queue_chat_summary(u, cid, respect_retry_backoff=False) == "pending"
    )  # row 6 still streaming
    ids = [r["id"] for r in _rows(ms, cid)]
    conv.finish_turn(
        user_id=u, conversation_id=cid, assistant_message_id=ids[5], content="a3", status="complete"
    )
    t2 = conv.load_transcript_for_summary(u, cid)
    assert t2.settled_count == 6 and [m["content"] for m in t2.new_messages] == ["a3"]  # delta only
    ms.execute(
        "UPDATE web_messages SET created_at = NOW() - INTERVAL '16 minutes' WHERE message_id = %s::uuid",
        (ids[5],),
    )
    assert conv.load_transcript_for_summary(u, cid).settled_count == 6


def test_mark_summarised_never_moves_backwards(ms):
    u, cid = _uid(), _id()
    _turn(u, cid)
    conv.mark_summarised(u, cid, 2)
    conv.mark_summarised(u, cid, 1)
    assert _wc(ms, cid)["summarised_message_count"] == 2


def test_chat_summary_handler_end_to_end_counts_at_load_not_at_finish(ms, monkeypatch):
    from services.batch_handlers import chat_summary as handler
    from services.batch_handlers import session_end as session_end_mod

    monkeypatch.setenv("LUMOGIS_RC_SESSION_END_STUB", "true")
    monkeypatch.setattr(session_end_mod, "extract_entities", lambda text, *, user_id=None: [])
    u, cid = _uid(), _id()
    _turn(u, cid, "What is a heron?", answer="A bird.")
    _turn(u, cid, "And a stork?", answer="Also a bird.")
    real_load = conv.load_transcript_for_summary

    def load_then_a_turn_lands(user_id, conversation_id):
        t = real_load(user_id, conversation_id)
        _turn(u, cid, "added during the job", answer="late answer")  # a whole turn while it runs
        return t

    monkeypatch.setattr(conv, "load_transcript_for_summary", load_then_a_turn_lands)
    handler.handle(user_id=u, payload=ChatSummaryPayload(session_id=cid), job_id=1)
    wc = _wc(ms, cid)
    assert wc["summarised_message_count"] == 4  # the value at load: the sweep picks the rest up
    assert wc["message_count"] == 6
    sess = ms.fetch_one("SELECT summary FROM sessions WHERE session_id = %s::uuid", (cid,))
    assert sess["summary"] == "What is a heron?"  # the stub summary: the first question
    monkeypatch.setattr(conv, "load_transcript_for_summary", real_load)
    assert conv.queue_chat_summary(u, cid, respect_retry_backoff=False) == "queued"


def test_chat_summary_without_graph(ms, monkeypatch):
    """``GRAPH_MODE=disabled``: the summary is stored and SESSION_ENDED fires, no error."""
    import hooks
    from services.batch_handlers import chat_summary as handler
    from services.batch_handlers import session_end as session_end_mod

    monkeypatch.setenv("LUMOGIS_RC_SESSION_END_STUB", "true")
    monkeypatch.setenv("GRAPH_MODE", "disabled")
    monkeypatch.setattr(session_end_mod, "extract_entities", lambda text, *, user_id=None: [])
    fired: list[dict] = []
    monkeypatch.setattr(hooks, "fire_background", lambda event, **kw: fired.append(kw))
    u, cid = _uid(), _id()
    _turn(u, cid)
    handler.handle(user_id=u, payload=ChatSummaryPayload(session_id=cid), job_id=1)
    assert ms.fetch_one("SELECT 1 AS x FROM sessions WHERE session_id = %s::uuid", (cid,))
    assert fired and fired[0]["session_id"] == cid


def test_legacy_append_counts_as_summarised(ms):
    u, cid = _uid(), _id()
    conv.update_web_conversation(user_id=u, conversation_id=cid, title="Old tab")
    for i, role in enumerate(("user", "assistant")):
        conv.append_web_message(
            user_id=u, conversation_id=cid, message_id=_id(), role=role, content=f"m{i}"
        )
    wc = _wc(ms, cid)
    assert (wc["message_count"], wc["summarised_message_count"]) == (2, 2)
    _age(ms, cid, 60)
    conv.sweep_quiet_chats()
    assert _jobs(ms, cid) == []  # the old tab summarises through POST /session/end
    _turn(u, cid, "from the chat route")
    assert _wc(ms, cid)["message_count"] == 4
    t = conv.load_transcript_for_summary(u, cid)
    assert [m["content"] for m in t.new_messages] == ["from the chat route", "hi there"]
    retry = conv.append_web_message  # an ON CONFLICT re-send adds no row and moves nothing
    mid = _rows(ms, cid)[0]["id"]
    retry(user_id=u, conversation_id=cid, message_id=mid, role="user", content="m0")
    assert _wc(ms, cid)["message_count"] == 4 and _wc(ms, cid)["summarised_message_count"] == 2


def test_legacy_messages_get_the_next_seq(ms):
    u, cid = _uid(), _id()
    _turn(u, cid)
    conv.append_web_message(
        user_id=u, conversation_id=cid, message_id=_id(), role="user", content="x"
    )
    assert [r["seq"] for r in _rows(ms, cid)] == [1, 2, 3]


# ── delete ───────────────────────────────────────────────────────────────────


def test_purge_web_only_chat_really_deletes(ms):
    """The unpatched purge on real PG: a chat with no summary yet (no ``sessions`` row)."""
    u, cid = _uid(), _id()
    _turn(u, cid)
    conv.queue_chat_summary(u, cid, respect_retry_backoff=False)  # a pending job to cancel
    result = conv.delete_conversation(u, cid)
    assert result.postgres_deleted is True and result.partial is False
    assert _wc(ms, cid) is None and _rows(ms, cid) == []
    assert ms.fetch_one(
        "SELECT 1 AS x FROM purged_conversations WHERE user_id = %s AND conversation_id = %s::uuid",
        (u, cid),
    )
    assert [j["status"] for j in _jobs(ms, cid)] == ["dead"]  # the pending summary was cancelled
    with pytest.raises(conv.ConversationNotFoundError):
        _turn(u, cid)  # no write resurrects it


def test_purge_web_only_branch_leaves_other_members_projection(ms):
    alice, bob = _uid(), _uid()
    x = _session(ms, bob, summary="Bob's chat")
    projection = _id()
    _session(ms, bob, sid=projection, summary="shared copy", scope="shared", published_from=x)
    ms.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, message_count) VALUES (%s::uuid, %s, 0)",
        (x, alice),
    )  # a stray row
    from services.memory_purge import purge_session_memory

    result = purge_session_memory(user_id=alice, session_id=x)
    assert (
        result.postgres_deleted is False
    )  # a sessions row with this id exists: the branch does not run
    assert ms.fetch_one("SELECT 1 AS x FROM sessions WHERE session_id = %s::uuid", (projection,))
    assert ms.fetch_one("SELECT 1 AS x FROM sessions WHERE session_id = %s::uuid", (x,))


# ── the route, end to end on real rows ───────────────────────────────────────


@pytest.fixture
def web(ms, monkeypatch):
    import services.privacy_mode as privacy_mode
    from routes.api_v1 import chat as v1_chat

    monkeypatch.setattr(privacy_mode, "blocks_remote_models", lambda user_id: False)
    monkeypatch.setattr(
        privacy_mode, "resolve_model_for_request", lambda model, user_id: (model, None)
    )
    monkeypatch.setattr(config, "get_model_config", lambda m: {"tools": False})
    monkeypatch.setattr(
        config, "is_model_enabled", lambda m, *, user_id=None, _privacy_blocks_remote=False: True
    )
    monkeypatch.setattr(config, "get_llm_provider", lambda *a, **kw: object())
    from models.context_injection import ContextInjectionResult
    from models.stream import StreamEvent

    monkeypatch.setattr(
        v1_chat,
        "build_injected_context",
        lambda question, history, model, user_id, *, auto_rag_point_ids=None, **kw: (
            ContextInjectionResult(
                messages=history, citations=[], auto_rag_point_ids=auto_rag_point_ids or set()
            )
        ),
    )
    script = {"events": [("text", "Hel"), ("text", "lo")]}

    def ask_stream(question, **kw):
        for kind, content in script["events"]:
            yield StreamEvent(type=kind, content=content)

    monkeypatch.setattr(v1_chat, "ask_stream", ask_stream)
    import main

    with TestClient(main.app) as client:
        yield client, script


def _sse(resp):
    return [
        json.loads(ln.removeprefix("data: "))
        for ln in resp.text.splitlines()
        if ln.startswith("data: ") and ln != "data: [DONE]"
    ]


def test_web_turn_body_contract(ms, web):
    """Posts the exact body Lumogis Web sends (one shared fixture) through the real route."""
    client, _ = web
    body = json.loads(_BODY_FIXTURE.read_text())
    cid, mid = _id(), _id()
    body.update(conversation_id=cid, user_message_id=mid)
    body["after_message_id"] = None  # a page-minted new chat has no latest message yet
    resp = client.post("/api/v1/chat/completions", json=body)
    assert resp.status_code == 200
    first = _sse(resp)[0]["lumogis"]["conversation"]
    assert first["conversation_id"] == cid and first["user_message_id"] == mid
    rows = _rows(ms, cid)
    # the history in `messages` is saved as the first turn's seed, then the question and the answer
    assert [(r["role"], r["status"]) for r in rows] == [
        ("user", "complete"),
        ("assistant", "complete"),
        ("user", "complete"),
        ("assistant", "complete"),
    ]
    assert rows[-1]["content"] == "Hello" and rows[-1]["id"] == first["assistant_message_id"]
    # a second turn from a stale view is refused with the 409 the page handles
    stale = dict(body, user_message_id=_id(), after_message_id=rows[0]["id"])
    r2 = client.post("/api/v1/chat/completions", json=stale)
    assert r2.status_code == 409 and r2.json()["detail"] == {"error": "stale_history"}
    assert len(_rows(ms, cid)) == 4
    ok = dict(body, user_message_id=_id(), after_message_id=rows[-1]["id"])
    assert client.post("/api/v1/chat/completions", json=ok).status_code == 200
    gone = client.delete(f"/api/v1/conversations/{cid}")
    assert gone.status_code == 200
    again = dict(body, user_message_id=_id(), after_message_id=None)
    r3 = client.post("/api/v1/chat/completions", json=again)
    assert r3.status_code == 404 and r3.json()["detail"] == {"error": "conversation_not_found"}


def test_stream_complete_saves_answer_and_sources(ms, web, monkeypatch):
    from models.api_v1 import DocumentCitationDTO
    from routes.api_v1 import chat as v1_chat

    client, _ = web
    cite = DocumentCitationDTO(
        chunk_index=2, file_path="/docs/a.pdf", score=0.9, score_kind="cosine"
    )
    from models.context_injection import ContextInjectionResult
    from models.context_injection import DocumentCitation

    monkeypatch.setattr(
        v1_chat,
        "build_injected_context",
        lambda question, history, model, user_id, *, auto_rag_point_ids=None, **kw: (
            ContextInjectionResult(
                messages=history,
                citations=[
                    DocumentCitation(
                        chunk_index=2, file_path="/docs/a.pdf", score=0.9, score_kind="cosine"
                    )
                ],
                auto_rag_point_ids=set(),
            )
        ),
    )
    cid = _id()
    resp = client.post(
        "/api/v1/chat/completions",
        json={
            "model": "llama",
            "stream": True,
            "messages": [{"role": "user", "content": "q"}],
            "conversation_id": cid,
            "user_message_id": _id(),
        },
    )
    assert resp.status_code == 200 and cite
    answer = ms.fetch_one(
        "SELECT content, status, source_refs FROM web_messages WHERE conversation_id = %s::uuid AND role = 'assistant'",
        (cid,),
    )
    assert answer["content"] == "Hello" and answer["status"] == "complete"
    assert answer["source_refs"][0]["file_path"] == "/docs/a.pdf"


def test_stream_error_saves_the_text_the_browser_saw(ms, web):
    client, script = web
    script["events"] = [("text", "Hi"), ("error", "boom")]
    cid = _id()
    client.post(
        "/api/v1/chat/completions",
        json={
            "model": "llama",
            "stream": True,
            "messages": [{"role": "user", "content": "q"}],
            "conversation_id": cid,
            "user_message_id": _id(),
        },
    )
    row = _rows(ms, cid)[1]
    assert (row["content"], row["status"]) == ("Hiboom", "error")


def test_stream_ends_empty_saves_error(ms, web):
    from routes.api_v1.chat import _EMPTY_ANSWER_TEXT

    client, script = web
    for events in ([], [("tool_status", "searching")]):
        script["events"] = events
        cid = _id()
        client.post(
            "/api/v1/chat/completions",
            json={
                "model": "llama",
                "stream": True,
                "messages": [{"role": "user", "content": "q"}],
                "conversation_id": cid,
                "user_message_id": _id(),
            },
        )
        row = _rows(ms, cid)[1]
        assert (row["status"], row["content"]) == ("error", _EMPTY_ANSWER_TEXT)  # never `complete`


def test_two_members_cannot_reach_each_others_chats_through_the_routes(ms, web):
    client, _ = web
    alice, bob = _uid(), _uid()
    cid = _id()
    _turn(alice, cid)
    # the API runs as the single "default" user with auth off: prove the service-level
    # refusals the routes sit on, and the 404 body for a foreign id is that of a missing one
    with pytest.raises(conv.ConversationNotFoundError):
        conv.get_conversation(_user(bob), cid)
    with pytest.raises(conv.ConversationNotFoundError):
        conv.queue_chat_summary(bob, cid, respect_retry_backoff=False)
    with pytest.raises(conv.ConversationNotFoundError):
        conv.delete_conversation(bob, cid)
    assert _wc(ms, cid)["message_count"] == 2
    assert cid not in [r.conversation_id for r in conv.list_conversations(_user(bob), limit=100)[0]]


# ── per-user import ──────────────────────────────────────────────────────────


def test_import_inserts_in_order_and_recounts(ms):
    """A pre-086 archive (rows without ``seq``, unordered) keeps its order and its counts."""
    from services import user_export as ux

    u, cid = _uid(), _id()
    ms.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, title, message_count) "
        "VALUES (%s::uuid, %s, 'imported', 3)",  # the exported count: inserts must not double it
        (cid, u),
    )
    rows = [
        {
            "message_id": _id(),
            "conversation_id": cid,
            "user_id": u,
            "role": role,
            "content": text,
            "created_at": f"2026-01-01T10:00:0{n}+00:00",
        }
        for n, (role, text) in (
            (2, ("user", "third")),
            (0, ("user", "first")),
            (1, ("assistant", "second")),
        )
    ]
    ux._sort_web_messages_for_import(rows)
    ux._insert_rows_for_table(ms, "web_messages", rows)
    ux._recount_imported_chats(ms, u)
    assert [r["content"] for r in _rows(ms, cid)] == ["first", "second", "third"]
    wc = _wc(ms, cid)
    assert (wc["message_count"], wc["summarised_message_count"]) == (3, 3)
    assert wc["last_message_at"].isoformat().startswith("2026-01-01T10:00:02")  # the message's time
    _age(ms, cid, 60)
    conv.sweep_quiet_chats()
    assert _jobs(ms, cid) == []  # the import never runs the model over an archive's chats


# ── LUM-1015: replace (regenerate / edit / Retry), cut-off, citations ────────


def _replace(u, cid, target, after, question="again", mid=None, finish=True, **kw):
    ids = conv.begin_turn(
        user_id=u,
        conversation_id=cid,
        user_message_id=mid or _id(),
        after_message_id=after,
        question=question,
        seed=[],
        model="llama",
        replaces_message_id=target,
    )
    if finish:
        conv.finish_turn(
            user_id=u,
            conversation_id=cid,
            assistant_message_id=ids.assistant_message_id,
            content="new answer",
            status=kw.get("status", "complete"),
        )
    return ids


def _two_turns(u, cid):
    a = _turn(u, cid, "first")
    b = _turn(u, cid, "second", answer="second answer", after=a.assistant_message_id)
    return a, b


def test_replace_adds_a_sibling_and_keeps_the_old_version(ms):
    u, cid = _uid(), _id()
    a, b = _two_turns(u, cid)
    ids = _replace(u, cid, b.user_message_id, b.assistant_message_id, "second, reworded")
    rows = _rows(ms, cid)
    assert [(r["role"], r["content"]) for r in rows] == [
        ("user", "first"),
        ("assistant", "hi there"),
        ("user", "second"),
        ("assistant", "second answer"),
        ("user", "second, reworded"),
        ("assistant", "new answer"),
    ]
    assert rows[4]["id"] == ids.user_message_id
    assert _wc(ms, cid)["message_count"] == 6  # nothing was deleted
    shown = [m.content for m in conv.get_conversation(_user(u), cid).messages]
    assert shown == ["first", "hi there", "second, reworded", "new answer"]


def test_replace_clamps_summarised_count(ms):
    """The error-only delete still clamps the summarised marks (the rows go, seq is reused)."""
    u, cid = _uid(), _id()
    a = _turn(u, cid, "q", answer="", status="error")
    ms.execute(
        "UPDATE web_conversations SET summarised_message_count = 2, summarised_through_seq = 2 "
        "WHERE conversation_id = %s::uuid",
        (cid,),
    )
    _replace(u, cid, a.user_message_id, a.assistant_message_id, finish=False)
    wc = _wc(ms, cid)
    assert wc["message_count"] == 2 and wc["summarised_message_count"] == 0  # min(old, kept)
    assert wc["summarised_through_seq"] == 0


def test_replace_foreign_target_404_and_untouched(ms):
    owner, intruder, cid = _uid(), _uid(), _id()
    a, _b = _two_turns(owner, cid)
    other = _id()
    mine = _turn(intruder, other, "mine")
    before = _rows(ms, cid)
    with pytest.raises(conv.ConversationNotFoundError):  # a foreign chat id is refused first
        _replace(intruder, cid, a.user_message_id, a.assistant_message_id)
    with pytest.raises(conv.ReplaceTargetNotFoundError):  # a foreign message in my own chat
        _replace(intruder, other, a.user_message_id, mine.assistant_message_id)
    assert _rows(ms, cid) == before


def test_replace_assistant_target_404(ms):
    u, cid = _uid(), _id()
    a = _turn(u, cid)
    with pytest.raises(conv.ReplaceTargetNotFoundError):
        _replace(u, cid, a.assistant_message_id, a.assistant_message_id)
    assert len(_rows(ms, cid)) == 2


def test_replace_target_in_another_chat_404(ms):
    u, cid, other = _uid(), _id(), _id()
    a = _turn(u, cid)
    o = _turn(u, other, "elsewhere")
    with pytest.raises(conv.ReplaceTargetNotFoundError):
        _replace(u, cid, o.user_message_id, a.assistant_message_id)
    assert len(_rows(ms, cid)) == 2 and len(_rows(ms, other)) == 2


def test_replace_stale_after_409_nothing_deleted(ms):
    u, cid = _uid(), _id()
    a, b = _two_turns(u, cid)
    with pytest.raises(conv.StaleHistoryError):
        _replace(u, cid, b.user_message_id, a.assistant_message_id)  # not the latest row
    assert len(_rows(ms, cid)) == 4


def test_replace_answer_in_progress_409(ms):
    u, cid = _uid(), _id()
    ids = _turn(u, cid, finish=False)  # begin_turn registered the answer as live
    assert ids.assistant_message_id in conv._LIVE_ANSWERS
    with pytest.raises(conv.AnswerInProgressError):
        _replace(u, cid, ids.user_message_id, ids.assistant_message_id)
    assert len(_rows(ms, cid)) == 2
    conv.finish_turn(
        user_id=u, conversation_id=cid, assistant_message_id=ids.assistant_message_id,
        content="done", status="complete",
    )  # fmt: skip
    assert ids.assistant_message_id not in conv._LIVE_ANSWERS


def test_replace_stale_orphaned_streaming_allowed(ms):
    u, cid = _uid(), _id()
    ids = _turn(u, cid, finish=False)
    conv._LIVE_ANSWERS.discard(ids.assistant_message_id)
    ms.execute(
        "UPDATE web_messages SET created_at = NOW() - INTERVAL '20 minutes' WHERE message_id = %s::uuid",
        (ids.assistant_message_id,),
    )
    _replace(u, cid, ids.user_message_id, ids.assistant_message_id)
    assert [r["content"] for r in _rows(ms, cid)] == ["again", "new answer"]


def test_replace_long_live_answer_409_rows_kept(ms):
    u, cid = _uid(), _id()
    ids = _turn(u, cid, finish=False)
    try:
        ms.execute(
            "UPDATE web_messages SET created_at = NOW() - INTERVAL '20 minutes' WHERE message_id = %s::uuid",
            (ids.assistant_message_id,),
        )
        with pytest.raises(conv.AnswerInProgressError):
            _replace(u, cid, ids.user_message_id, ids.assistant_message_id)
        assert len(_rows(ms, cid)) == 2
    finally:
        conv.finish_turn(
            user_id=u, conversation_id=cid, assistant_message_id=ids.assistant_message_id,
            content="done", status="complete",
        )  # fmt: skip
    answer = _rows(ms, cid)[1]
    assert (answer["content"], answer["status"]) == ("done", "complete")
    assert ids.assistant_message_id not in conv._LIVE_ANSWERS


def test_replace_orphaned_streaming_after_restart_allowed(ms):
    """A fresh ``streaming`` row this process is not writing (a restart) never blocks."""
    u, cid = _uid(), _id()
    ids = _turn(u, cid, finish=False)
    conv._LIVE_ANSWERS.discard(ids.assistant_message_id)
    _replace(u, cid, ids.user_message_id, ids.assistant_message_id)
    assert len(_rows(ms, cid)) == 4  # the orphaned answer is kept as an earlier version


def test_replace_first_question_keeps_seed_rows(ms):
    u, cid = _uid(), _id()
    seed = [ChatMessageDTO(role="user", content="[Prior conversation context]\nx")]
    a = _turn(u, cid, "first", seed=seed)
    _replace(u, cid, a.user_message_id, a.assistant_message_id, "first again")
    shown = [m.content for m in conv.get_conversation(_user(u), cid).messages]
    assert shown == ["[Prior conversation context]\nx", "first again", "new answer"]
    assert len(_rows(ms, cid)) == 5  # the seed is shared, the first version is kept


def test_replace_on_projection_404(ms):
    u, cid = _uid(), _id()
    _turn(u, cid)
    mine = _session(ms, u)
    proj = _session(ms, u, scope="shared", published_from=mine)  # the household projection id
    with pytest.raises(conv.ConversationNotFoundError):
        _replace(u, proj, _id(), _id())
    assert len(_rows(ms, cid)) == 2


def test_replace_on_purged_chat_404(ms):
    u, cid = _uid(), _id()
    a = _turn(u, cid)
    ms.execute(
        "INSERT INTO purged_conversations (user_id, conversation_id) VALUES (%s, %s::uuid)",
        (u, cid),
    )
    with pytest.raises(conv.ConversationNotFoundError):
        _replace(u, cid, a.user_message_id, a.assistant_message_id)


def test_replace_race_one_wins(ms):
    u, cid = _uid(), _id()
    a = _turn(u, cid)
    outcomes: list[str] = []

    def go():
        try:
            _replace(u, cid, a.user_message_id, a.assistant_message_id, finish=False)
            outcomes.append("ok")
        except conv.StaleHistoryError:
            outcomes.append("stale")

    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert sorted(outcomes) == ["ok", "stale"]
    assert len(_rows(ms, cid)) == 4  # one winner: the old pair plus one new pair


def test_regenerate_then_stop_saves_stopped(ms):
    """LUM-1014 keeps both versions: Stop on the new answer leaves the old one a click away
    (the arrows), and the shown path ends in the stopped answer."""
    u, cid = _uid(), _id()
    a, b = _two_turns(u, cid)
    ids = _replace(u, cid, b.user_message_id, b.assistant_message_id, finish=False)
    conv.finish_turn(
        user_id=u, conversation_id=cid, assistant_message_id=ids.assistant_message_id,
        content="partial", status="stopped",
    )  # fmt: skip
    shown = conv.get_conversation(_user(u), cid).messages
    assert [(m.role, m.status) for m in shown] == [
        ("user", "complete"), ("assistant", "complete"), ("user", "complete"), ("assistant", "stopped"),
    ]  # fmt: skip
    assert "second answer" in [r["content"] for r in _rows(ms, cid)]  # the old version is kept


def test_live_replace_keeps_both_versions_and_branch_switch_round_trips(ms):
    u, cid = _uid(), _id()
    a, b = _two_turns(u, cid)
    new = _replace(u, cid, b.user_message_id, b.assistant_message_id, "second, reworded")
    detail = conv.get_conversation(_user(u), cid)
    edited = next(m for m in detail.messages if m.message_id == new.user_message_id)
    assert edited.siblings == [b.user_message_id, new.user_message_id] and edited.siblings_differ
    back = conv.switch_branch(_user(u), cid, b.user_message_id)
    assert [m.content for m in back.messages] == ["first", "hi there", "second", "second answer"]
    forth = conv.switch_branch(_user(u), cid, new.user_message_id)
    assert [m.content for m in forth.messages][-2:] == ["second, reworded", "new answer"]


def test_live_fork_then_delete_original_keeps_fork_readable(ms):
    u, cid = _uid(), _id()
    a, b = _two_turns(u, cid)
    fork = conv.fork_conversation(_user(u), cid, a.assistant_message_id)
    conv.delete_conversation(u, cid)
    detail = conv.get_conversation(_user(u), fork.conversation_id)
    assert [m.content for m in detail.messages] == ["first", "hi there"]
    assert detail.title == "first (fork)"


def test_replace_keeps_action_proposal_row(ms):
    u, cid = _uid(), _id()
    a = _turn(u, cid)
    row = ms.fetch_one(
        "INSERT INTO action_proposals (user_id, action_name) VALUES (%s, 'x') RETURNING id",
        (u,),
    )
    ms.execute(
        "UPDATE web_messages SET action_proposal_id = %s WHERE message_id = %s::uuid",
        (row["id"], a.assistant_message_id),
    )
    _replace(u, cid, a.user_message_id, a.assistant_message_id)
    assert ms.fetch_one("SELECT id FROM action_proposals WHERE id = %s", (row["id"],)) is not None


def test_finish_turn_cut_off_persisted_and_read_back(ms):
    u, cid = _uid(), _id()
    ids = _turn(u, cid, finish=False)
    conv.finish_turn(
        user_id=u, conversation_id=cid, assistant_message_id=ids.assistant_message_id,
        content="part", status="complete", cut_off=True,
    )  # fmt: skip
    msgs = conv.get_conversation(_user(u), cid).messages
    assert [(m.role, m.status, m.cut_off) for m in msgs] == [
        ("user", "complete", False),
        ("assistant", "complete", True),
    ]


def _file(ms, user_id, path, scope="personal", published_from=None):
    return ms.fetch_one(
        "INSERT INTO file_index (file_path, file_hash, file_type, user_id, scope, published_from) "
        "VALUES (%s, 'h', 'pdf', %s, %s, %s) RETURNING id",
        (path, user_id, scope, published_from),
    )["id"]


def test_resolve_citation_documents_same_path_two_owners(ms):
    from services.document_scope import resolve_citation_documents
    from services.document_scope import visible_document_ids

    a, b, c = _uid(), _uid(), _uid()
    path = f"/lib/{uuid.uuid4().hex}/report.pdf"
    notes = f"/lib/{uuid.uuid4().hex}/notes.md"
    src_a, src_b = _file(ms, a, path), _file(ms, b, path)
    proj_a = _file(ms, a, path, "shared", src_a)
    proj_b = _file(ms, b, path, "shared", src_b)
    notes_a, notes_c = _file(ms, a, notes), _file(ms, c, notes)

    got = resolve_citation_documents(
        _user(c),
        [(path, "shared", b), (path, "shared", a), (notes, "personal", c), (notes, "personal", a)],
    )
    assert (
        got[(path, "shared", b)] == proj_b and got[(path, "shared", a)] == proj_a
    )  # never crossed
    assert got[(notes, "personal", c)] == notes_c
    assert (notes, "personal", a) not in got  # A's personal file is not C's to open
    assert resolve_citation_documents(_user(c), [(path, "shared", "")]) == {}  # no owner: never
    assert resolve_citation_documents(_user(c), []) == {}
    assert visible_document_ids(_user(c), [proj_a, notes_a, notes_c]) == {proj_a, notes_c}
    ms.execute("DELETE FROM file_index WHERE id = %s", (src_a,))  # unshare: the projection goes
    assert visible_document_ids(_user(c), [proj_a, proj_b]) == {proj_b}


def test_citation_document_id_scoped_per_member(ms):
    """A saved ref's ``document_id`` is a hint re-checked per reader on every read."""
    owner = _uid()
    path = f"/lib/{uuid.uuid4().hex}/mine.pdf"
    doc = _file(ms, owner, path)
    cid = _id()
    ids = _turn(owner, cid, finish=False)
    conv.finish_turn(
        user_id=owner, conversation_id=cid, assistant_message_id=ids.assistant_message_id,
        content="a", status="complete",
        source_refs=[
            {"file_path": path, "score": 0.5, "score_kind": "rerank", "document_id": doc, "snippet": "s"},
            {"file_path": "/legacy.pdf", "score": 0.1, "score_kind": "rerank"},
        ],
    )  # fmt: skip

    def refs(user):
        return conv.get_conversation(_user(user), cid).messages[-1].source_refs

    mine = refs(owner)
    assert mine[0]["document_id"] == doc and mine[0]["snippet"] == "s"
    assert "document_id" not in mine[1]  # a legacy ref is returned unchanged
    # the owner's own check after the file is gone: no link, no snippet
    ms.execute("DELETE FROM file_index WHERE id = %s", (doc,))
    gone = refs(owner)
    assert gone[0]["document_id"] is None and "snippet" not in gone[0]


def test_replace_target_row_of_another_member_in_my_chat_is_refused(ms):
    """Defence in depth: a chat holds only its owner's rows by construction, so the
    ``user_id`` filter on the target and on the delete is only reachable on corrupt data.
    Plant such a row and prove it is neither a target nor deleted."""
    u, intruder, cid = _uid(), _uid(), _id()
    a = _turn(u, cid)
    planted = _id()
    ms.execute(
        "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, status) "
        "VALUES (%s::uuid, %s::uuid, %s, 'user', 'planted', 'complete')",
        (planted, cid, intruder),
    )
    latest = ms.fetch_one(
        "SELECT message_id::text AS id FROM web_messages WHERE conversation_id = %s::uuid "
        "AND user_id = %s ORDER BY seq DESC LIMIT 1",
        (cid, u),
    )["id"]
    with pytest.raises(conv.ReplaceTargetNotFoundError):
        _replace(u, cid, planted, latest)
    assert ms.fetch_one("SELECT 1 AS x FROM web_messages WHERE message_id = %s::uuid", (planted,))
    # and a real replace never deletes the planted row
    _replace(u, cid, a.user_message_id, latest)
    assert ms.fetch_one("SELECT 1 AS x FROM web_messages WHERE message_id = %s::uuid", (planted,))


def test_replacing_the_first_question_retitles_the_chat_but_a_later_one_does_not(ms):
    u, cid = _uid(), _id()
    a, b = _two_turns(u, cid)
    assert _wc(ms, cid)["title"] == "first"
    _replace(u, cid, b.user_message_id, b.assistant_message_id, "second, reworded")
    assert _wc(ms, cid)["title"] == "first"  # something before the target stays: title kept
    latest = ms.fetch_one(
        "SELECT message_id::text AS id FROM web_messages WHERE conversation_id = %s::uuid "
        "ORDER BY seq DESC LIMIT 1",
        (cid,),
    )["id"]
    _replace(u, cid, a.user_message_id, latest, "a different first question")
    assert _wc(ms, cid)["title"] == "a different first question"
    ms.execute(
        "UPDATE web_conversations SET title = 'Mine', title_set_by_user = TRUE WHERE conversation_id = %s::uuid",
        (cid,),
    )
    latest = ms.fetch_one(
        "SELECT message_id::text AS id FROM web_messages WHERE conversation_id = %s::uuid "
        "ORDER BY seq DESC LIMIT 1",
        (cid,),
    )["id"]
    first = ms.fetch_one(  # the root question on the shown path (the newest root)
        "SELECT message_id::text AS id FROM web_messages WHERE conversation_id = %s::uuid "
        "AND parent_message_id IS NULL ORDER BY seq DESC LIMIT 1",
        (cid,),
    )["id"]
    _replace(u, cid, first, latest, "yet another")
    assert _wc(ms, cid)["title"] == "Mine"  # a member's own title is never overwritten


# ── characters Postgres refuses (LUM-1188) ───────────────────────────────────


def test_answer_with_unstorable_characters_is_saved(ms):
    u, cid = _uid(), _id()
    ids = _turn(u, cid, finish=False)
    conv.finish_turn(
        user_id=u,
        conversation_id=cid,
        assistant_message_id=ids.assistant_message_id,
        content="Garage\x00 code \ud83d",
        status="complete",
        source_refs=[
            {"file_path": "/a.txt", "chunk_index": 0, "score": 0.5, "snippet": "G\x00a\ud83d"}
        ],
        steps=[{"kind": "tool", "tool": "search_files", "label": "Sea\x00rch\ud83d"}],
    )
    row = ms.fetch_one(
        "SELECT status, content, source_refs, steps FROM web_messages WHERE message_id = %s::uuid",
        (ids.assistant_message_id,),
    )
    assert (row["status"], row["content"]) == ("complete", "Garage code \ufffd")
    assert row["source_refs"][0]["snippet"] == "Ga\ufffd"
    assert row["steps"][0]["label"] == "Search\ufffd"


def test_question_with_a_zero_character_is_saved(ms):
    u, cid = _uid(), _id()
    _turn(u, cid, "What is\x00 the code?")
    assert _rows(ms, cid)[0]["content"] == "What is the code?"
    assert _wc(ms, cid)["title"] == "What is the code?"


def test_appended_message_with_unstorable_characters_is_saved(ms):
    u, cid = _uid(), _id()
    conv.update_web_conversation(user_id=u, conversation_id=cid, title="Old tab")
    message = conv.append_web_message(
        user_id=u,
        conversation_id=cid,
        message_id=_id(),
        role="assistant",
        content="a\x00b\ud83d",
        source_refs=[{"file_path": "/a\x00.txt", "chunk_index": 0, "score": 0.5}],
    )
    assert message.content == "ab\ufffd"
    row = ms.fetch_one(
        "SELECT source_refs FROM web_messages WHERE conversation_id = %s::uuid", (cid,)
    )
    assert row["source_refs"][0]["file_path"] == "/a.txt"
