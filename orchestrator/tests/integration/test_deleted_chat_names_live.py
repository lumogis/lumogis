# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Deleting a chat forgets what was learned only from it (LUM-969).

Real Postgres; the in-memory vector store of the source-removal suite, which fails the way
Qdrant does (by raising). The model is faked.
"""

# ruff: noqa: F811  (fixtures imported from other suites are used as test parameters)

from __future__ import annotations

import json
import os
import threading
import uuid

import pytest
from auth import UserContext
from models.entities import ExtractedEntity
from models.sessions import ChatSummaryPayload
from routes.admin import DecideRequest
from routes.admin import review_queue_decide
from services.batch_handlers import chat_summary
from services.batch_handlers import entities_extract
from services.batch_handlers import session_end
from tests.conftest import MockEmbedder
from tests.integration._kg_live import _doc
from tests.integration._kg_live import _rel
from tests.integration._kg_live import _session
from tests.integration._kg_live import _version
from tests.integration._kg_live import live_pg  # noqa: F401 - fixture
from tests.integration.test_chat_saved_live import _turn
from tests.integration.test_source_removal_live import env as source_env  # noqa: F401 - fixture

import config
from services import batch_queue
from services import conversations as conv
from services import document_purge
from services import entities as entity_service
from services import entity_deletions
from services import entity_edit
from services import memory
from services import memory_purge

NAMES = ["Ada Lovelace", "Grace Hopper"]
# Taken at import: conftest replaces ``batch_queue.enqueue`` for every test.
_ENQUEUE = batch_queue.enqueue


@pytest.fixture
def env(source_env, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(memory_purge, "_copies_marked", set())
    monkeypatch.setattr(config, "get_graph_mode", lambda: "disabled")
    monkeypatch.setattr(memory, "session_summary_model", lambda uid: "llama")
    yield source_env
    for uid in source_env.users:
        for table in (
            "web_messages",
            "web_conversations",
            "purged_conversations",
            "entity_edges",
            "entity_merges",
            "known_distinct_entity_pairs",
            "review_decisions",
        ):
            source_env.ms.execute(f"DELETE FROM {table} WHERE user_id = %s", (uid,))  # noqa: S608


# ── helpers ──────────────────────────────────────────────────────────────────


def _new_chat(owner: str, question: str = "Ada Lovelace wrote to Grace Hopper.") -> str:
    cid = str(uuid.uuid4())
    _turn(owner, cid, question, answer="Noted.")
    return cid


def _named(env, owner: str, *chats: str) -> str:
    """An entry with a search point, mentioned by these chats."""
    entry = env.entry(owner)
    for chat in chats:
        _rel(env.ms, owner, entry, chat, etype="SESSION")
    return entry


def _delete(owner: str, chat: str):
    return memory_purge.purge_session_memory(user_id=owner, session_id=chat)


def _links(env, owner: str, entry: str) -> set:
    rows = env.ms.fetch_all(
        "SELECT evidence_id FROM entity_relations WHERE user_id = %s AND source_id = %s",
        (owner, entry),
    )
    return {r["evidence_id"] for r in rows}


def _points(env, entry: str) -> int:
    return env.vs.count_where(
        "entities", {"must": [{"key": "entity_id", "match": {"value": entry}}]}
    )


def _record(env, owner: str, chat: str) -> None:
    """The deletion record of a finished deletion."""
    env.ms.execute(
        "INSERT INTO purged_conversations (user_id, conversation_id, qdrant_deleted, "
        "graph_deleted, resolved_at) VALUES (%s, %s::uuid, TRUE, TRUE, NOW())",
        (owner, chat),
    )


def _delete_as_before(env, owner: str, chat: str) -> None:
    """What an earlier version did: the chat, its summary and its record, names left alone."""
    env.ms.execute("DELETE FROM web_conversations WHERE conversation_id = %s::uuid", (chat,))
    env.ms.execute("DELETE FROM sessions WHERE session_id = %s::uuid", (chat,))
    _record(env, owner, chat)


def _due(env, chat: str) -> bool:
    row = env.ms.fetch_one(
        "SELECT summarised_message_count AS n, summarised_through_seq AS s "
        "FROM web_conversations WHERE conversation_id = %s::uuid",
        (chat,),
    )
    return row["n"] == 0 and row["s"] == 0


def _caught_up(env, *chats: str) -> None:
    for chat in chats:
        env.ms.execute(
            "UPDATE web_conversations SET summarised_message_count = message_count, "
            "summarised_through_seq = (SELECT MAX(seq) FROM web_messages "
            "WHERE conversation_id = %s::uuid) WHERE conversation_id = %s::uuid",
            (chat, chat),
        )


def _fork(env, owner: str, chat: str) -> str:
    answer = env.ms.fetch_one(
        "SELECT message_id::text AS id FROM web_messages "
        "WHERE conversation_id = %s::uuid AND role = 'assistant' ORDER BY seq DESC LIMIT 1",
        (chat,),
    )
    return conv.fork_conversation(UserContext(user_id=owner), chat, answer["id"]).conversation_id


@pytest.fixture
def model(env, monkeypatch):
    """The summary job with a faked model that finds both names."""
    monkeypatch.setenv("LUMOGIS_RC_SESSION_END_STUB", "true")
    monkeypatch.setattr(
        session_end,
        "extract_entities",
        lambda text, *, user_id=None: [
            ExtractedEntity(name=n, entity_type="PERSON") for n in NAMES if n in text
        ],
    )

    def run(owner: str, chat: str) -> None:
        chat_summary.handle(user_id=owner, payload=ChatSummaryPayload(session_id=chat), job_id=1)

    return run


def _names_of(env, owner: str, chat: str) -> list:
    rows = env.ms.fetch_all(
        "SELECT e.name FROM entities e JOIN entity_relations r ON r.source_id = e.entity_id "
        "WHERE r.user_id = %s AND r.evidence_id = %s ORDER BY e.name",
        (owner, chat),
    )
    return [r["name"] for r in rows]


def _entries(env, owner: str) -> list:
    return env.ms.fetch_all("SELECT entity_id FROM entities WHERE user_id = %s", (owner,))


# ── the delete ───────────────────────────────────────────────────────────────


def test_delete_removes_what_only_the_chat_named(env):
    alice = env.user("alice")
    chat = _new_chat(alice)
    path = f"/lib/{uuid.uuid4().hex}.md"
    _doc(env.ms, alice, path)
    ada = _named(env, alice, chat)
    _rel(env.ms, alice, ada, path)
    grace = _named(env, alice, chat)

    result = _delete(alice, chat)

    assert not result.partial and result.errors == []
    assert not env.entry_exists(grace) and _points(env, grace) == 0
    assert _links(env, alice, grace) == set()
    assert env.entry_exists(ada) and _links(env, alice, ada) == {path}
    assert _points(env, ada) == 1


@pytest.mark.parametrize(
    "why",
    [
        "copy user",
        "copy multiple",
        "copy unknown",
        "typed link",
        "renamed",
        "split off",
        "merged into",
        "kept by hand",
        "kept by hand, id in upper case",
        "second chat",
        "summary of a second chat",
        "note",
        "memory",
    ],
)
def test_an_entry_something_else_holds_stays_without_the_link(env, why):
    alice = env.user("alice")
    user = UserContext(user_id=alice)
    chat = _new_chat(alice)
    entry = _named(env, alice, chat)
    left: set = set()
    copy = None
    if why.startswith("copy"):
        copy = env.household_copy(alice, entry, "user")
        origin = {"copy user": "user", "copy multiple": "multiple", "copy unknown": None}[why]
        env.ms.execute("UPDATE entities SET share_origin = %s WHERE entity_id = %s", (origin, copy))
    elif why == "typed link":
        friend = env.entry(alice)
        env.ms.execute(
            "INSERT INTO entity_edges (id, user_id, src_entity_id, dst_entity_id, relation_type) "
            "VALUES (%s, %s, %s, %s, 'KNOWS')",
            (str(uuid.uuid4()), alice, friend, entry),
        )
    elif why == "renamed":
        entity_edit.rename_entity(
            user,
            entry,
            name=f"Renamed {env.sfx}",
            aliases_add=[],
            aliases_remove=[],
            version=_version(env.ms, entry),
        )
    elif why == "split off":
        path = f"/lib/{uuid.uuid4().hex}.md"
        _doc(env.ms, alice, path)
        original = env.entry(alice, path)
        moved = env.ms.fetch_one(
            "UPDATE entity_relations SET source_id = %s WHERE source_id = %s RETURNING id",
            (original, entry),
        )
        outcome = entity_edit.split_entry(
            user,
            original,
            version=_version(env.ms, original),
            name=f"Split {env.sfx}",
            relation_ids=[moved["id"]],
            other_names=[],
            remove_from_original=[],
        )
        (row,) = env.ms.fetch_all(
            "SELECT source_id::text AS id FROM entity_relations WHERE evidence_id = %s", (chat,)
        )
        assert outcome and row["id"] != original
        entry = row["id"]
        env.entry_point(alice, entry)
    elif why == "merged into":
        other = env.entry(alice)
        entity_edit.merge_entries(
            user,
            entry,
            other,
            version=_version(env.ms, entry),
            other_version=_version(env.ms, other),
        )
    elif why.startswith("kept by hand"):
        env.ms.execute("UPDATE entities SET is_staged = TRUE WHERE entity_id = %s", (entry,))
        item_id = entry.upper() if "upper" in why else entry
        keep = DecideRequest(item_type="staged_entity", item_id=item_id, action="promote")
        review_queue_decide(keep, ctx=user)
    elif why == "second chat":
        second = _new_chat(alice)
        _rel(env.ms, alice, entry, second, etype="SESSION")
        left = {second}
    elif why == "summary of a second chat":
        second = _session(env.ms, alice)
        _rel(env.ms, alice, entry, second, etype="SESSION")
        left = {second}
    else:
        other_id = str(uuid.uuid4())
        _rel(env.ms, alice, entry, other_id, etype=why.upper())
        left = {other_id}

    assert not _delete(alice, chat).partial

    assert env.entry_exists(entry)
    assert _links(env, alice, entry) == left
    assert _points(env, entry) >= 1
    if copy:
        assert env.entry_exists(copy)


def test_a_copy_only_a_shared_document_caused_goes_with_the_entry(env):
    alice = env.user("alice")
    chat = _new_chat(alice)
    entry = _named(env, alice, chat)
    copy = env.household_copy(alice, entry, "document")

    assert not _delete(alice, chat).partial

    assert not env.entry_exists(entry) and not env.entry_exists(copy)
    assert _points(env, entry) == 0
    assert (
        env.vs.count_where(
            "entities", {"must": [{"key": "published_from", "match": {"value": entry}}]}
        )
        == 0
    )


def test_an_unsure_entry_nobody_decided_about_goes(env):
    alice = env.user("alice")
    chat = _new_chat(alice)
    entry = _named(env, alice, chat)
    env.ms.execute("UPDATE entities SET is_staged = TRUE WHERE entity_id = %s", (entry,))

    assert not _delete(alice, chat).partial

    assert not env.entry_exists(entry) and _points(env, entry) == 0


def test_an_entry_two_chats_named_goes_with_the_second(env):
    alice = env.user("alice")
    first, second = _new_chat(alice), _new_chat(alice)
    grace = _named(env, alice, first, second)

    _delete(alice, first)
    assert env.entry_exists(grace) and _links(env, alice, grace) == {second}
    _delete(alice, second)
    assert not env.entry_exists(grace)


def test_only_the_owners_links_go(env):
    alice, bob = env.user("alice"), env.user("bob")
    chat = _new_chat(alice)
    mine = _named(env, alice, chat)
    theirs = _named(env, bob, chat)

    _delete(alice, chat)

    assert not env.entry_exists(mine)
    assert env.entry_exists(theirs) and _links(env, bob, theirs) == {chat}


def test_an_id_in_upper_case_is_the_same_chat(env):
    alice = env.user("alice")
    chat = _new_chat(alice)
    entry = _named(env, alice, chat)

    assert not _delete(alice, chat.upper()).partial

    assert not env.entry_exists(entry)


def test_a_busy_entry_lock_leaves_the_names_to_the_sweep(env):
    from adapters.postgres_store import PostgresStore

    alice = env.user("alice")
    chat = _new_chat(alice)
    entry = _named(env, alice, chat)
    other = PostgresStore(
        host=os.environ.get("POSTGRES_HOST", "postgres"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        user=os.environ.get("POSTGRES_USER", "lumogis"),
        password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        dbname=os.environ.get("POSTGRES_DB", "lumogis"),
    )
    try:
        with other.transaction():
            other.fetch_one(entity_edit._LOCK_SQL, (entity_edit.ENTITY_NAMES_ADVISORY_KEY1, alice))
            result = _delete(alice, chat)
    finally:
        other.close()

    assert result.postgres_deleted and result.partial
    assert (
        env.ms.fetch_one(
            "SELECT 1 AS x FROM web_conversations WHERE conversation_id = %s::uuid", (chat,)
        )
        is None
    )
    assert env.entry_exists(entry)

    memory_purge.sweep_partial_purges()

    assert not env.entry_exists(entry) and _points(env, entry) == 0


# ── the sweep ────────────────────────────────────────────────────────────────


def test_the_sweep_removes_old_leftovers_and_nothing_else(env):
    alice, gone_member = env.user("alice"), env.user("gone")
    old = str(uuid.uuid4())
    _record(env, alice, old)
    leftover = _named(env, alice, old)
    unrecorded = str(uuid.uuid4())
    no_record = _named(env, alice, unrecorded)
    living = _new_chat(alice)
    _record(env, alice, living)
    alive = _named(env, alice, living)
    summary = _session(env.ms, alice)
    _record(env, alice, summary)
    summarised = _named(env, alice, summary)
    kept = str(uuid.uuid4())
    _record(env, gone_member, kept)
    theirs = _named(env, gone_member, kept)
    env.ms.execute("DELETE FROM users WHERE id = %s", (gone_member,))

    memory_purge.sweep_partial_purges()

    assert not env.entry_exists(leftover) and _points(env, leftover) == 0
    for entry, chat, owner in (
        (no_record, unrecorded, alice),
        (alive, living, alice),
        (summarised, summary, alice),
        (theirs, kept, gone_member),
    ):
        assert env.entry_exists(entry) and _links(env, owner, entry) == {chat}


def test_a_summary_job_that_stores_names_during_the_delete_leaves_nothing(env, model, monkeypatch):
    alice = env.user("alice")
    chat = _new_chat(alice)
    deleted: list = []

    class _Embedder(MockEmbedder):
        def embed(self, text):
            if not deleted:
                deleted.append(True)
                _delete(alice, chat)
            return super().embed(text)

    monkeypatch.setitem(config._instances, "embedder", _Embedder())

    model(alice, chat)

    assert deleted
    assert _entries(env, alice) == []
    assert env.linked_paths(alice) == set()


# ── copies of a chat ─────────────────────────────────────────────────────────


def _same_messages_for(env, owner: str, chat: str) -> str:
    """A newer chat of ``owner`` with messages equal to those of ``chat``."""
    cid = str(uuid.uuid4())
    env.ms.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, title, model, scope) "
        "VALUES (%s::uuid, %s, 't', '', 'personal')",
        (cid, owner),
    )
    for m in env.ms.fetch_all(
        "SELECT role, content, created_at FROM web_messages "
        "WHERE conversation_id = %s::uuid ORDER BY seq",
        (chat,),
    ):
        env.ms.execute(
            "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content, "
            "created_at) VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s)",
            (str(uuid.uuid4()), cid, owner, m["role"], m["content"], m["created_at"]),
        )
    return cid


def test_a_copy_learns_the_names_again_when_the_original_goes(env, model):
    alice, bob = env.user("alice"), env.user("bob")
    original = _new_chat(alice)
    model(alice, original)
    assert _names_of(env, alice, original) == NAMES
    copy = _fork(env, alice, original)
    theirs = _same_messages_for(env, bob, original)
    unrelated = _new_chat(alice, "Something else.")
    _caught_up(env, theirs, unrelated)

    assert not _delete(alice, original).partial

    assert _due(env, copy)
    assert not _due(env, theirs) and not _due(env, unrelated)
    assert _entries(env, alice) == []
    model(alice, copy)
    assert _names_of(env, alice, copy) == NAMES


def test_deleting_a_copy_leaves_the_original_alone(env):
    alice = env.user("alice")
    original = _new_chat(alice)
    _caught_up(env, original)
    copy = _fork(env, alice, original)

    _delete(alice, copy)

    assert not _due(env, original)


def test_the_sweep_marks_a_copy_whose_original_went_earlier(env, model):
    alice = env.user("alice")
    original = _new_chat(alice)
    model(alice, original)
    copy = _fork(env, alice, original)
    ordinary = _new_chat(alice, "Something else.")
    _caught_up(env, ordinary)
    _delete_as_before(env, alice, original)
    assert not _due(env, copy)

    memory_purge.sweep_partial_purges()

    assert _due(env, copy) and not _due(env, ordinary)
    assert _entries(env, alice) == []
    model(alice, copy)
    assert _names_of(env, alice, copy) == NAMES

    _caught_up(env, copy)
    memory_purge.sweep_partial_purges()
    assert not _due(env, copy) and _names_of(env, alice, copy) == NAMES


def test_the_sweep_marks_a_members_copies_once_while_a_leftover_remains(env, monkeypatch):
    alice = env.user("alice")
    original = _new_chat(alice)
    copy = _fork(env, alice, original)
    leftover = _named(env, alice, original)
    _delete_as_before(env, alice, original)
    marks: list = []
    tried: list = []
    real = env.ms.execute

    def counts_the_marks(query, params=None):
        if query.startswith("UPDATE web_conversations c ") and params == (alice,):
            marks.append(True)
            if len(marks) == 1:
                raise RuntimeError("went away")
        return real(query, params)

    def keeps_failing(**kwargs):
        if kwargs["user_id"] == alice:
            tried.append(True)
        raise RuntimeError("still busy")

    monkeypatch.setattr(env.ms, "execute", counts_the_marks)
    monkeypatch.setattr(entity_deletions, "forget_item", keeps_failing)

    memory_purge.sweep_partial_purges()
    assert len(marks) == 1 and not tried and not _due(env, copy)  # the links wait

    memory_purge.sweep_partial_purges()
    assert len(marks) == 2 and len(tried) == 1 and _due(env, copy)

    _caught_up(env, copy)
    memory_purge.sweep_partial_purges()
    assert len(marks) == 2 and len(tried) == 2 and not _due(env, copy)
    assert env.entry_exists(leftover)


def test_when_the_copies_cannot_be_marked_nothing_is_deleted(env, monkeypatch):
    alice = env.user("alice")
    chat = _new_chat(alice)
    entry = _named(env, alice, chat)
    real = env.ms.execute

    def fails_on_the_mark(query, params=None):
        if query.startswith("UPDATE web_conversations c "):
            raise RuntimeError("went away")
        return real(query, params)

    monkeypatch.setattr(env.ms, "execute", fails_on_the_mark)

    result = _delete(alice, chat)

    assert not result.postgres_deleted  # the route answers 503
    assert env.ms.fetch_one(
        "SELECT 1 AS x FROM web_messages WHERE conversation_id = %s::uuid LIMIT 1", (chat,)
    )
    assert (
        env.ms.fetch_one("SELECT 1 AS x FROM purged_conversations WHERE user_id = %s", (alice,))
        is None
    )
    assert _links(env, alice, entry) == {chat}


# ── job texts ────────────────────────────────────────────────────────────────


def _job(env, owner: str, kind: str, chat: str, status: str = "done") -> int:
    payload = (
        {"session_id": chat.upper(), "messages": [{"role": "user", "content": "private"}]}
        if kind == "session_end"
        else {"evidence_type": "SESSION", "evidence_id": chat, "text": "private"}
    )
    row = env.ms.fetch_one(
        "INSERT INTO user_batch_jobs (user_id, kind, payload, status) "
        "VALUES (%s, %s, %s::jsonb, %s) RETURNING id",
        (owner, kind, json.dumps(payload), status),
    )
    return row["id"]


def _jobs_of(env, *owners: str) -> set:
    rows = env.ms.fetch_all("SELECT id FROM user_batch_jobs WHERE user_id IN %s", (owners,))
    return {r["id"] for r in rows}


def test_finished_job_texts_of_the_chat_go(env):
    alice, bob = env.user("alice"), env.user("bob")
    chat, other = _new_chat(alice), _new_chat(alice)
    _job(env, alice, "session_end", chat)
    _job(env, alice, "entities_extract", chat, "dead")
    stay = {
        _job(env, alice, "session_end", other),
        _job(env, alice, "entities_extract", other, "pending"),
        _job(env, bob, "session_end", chat),
        _job(env, bob, "entities_extract", chat),
    }

    assert not _delete(alice, chat).partial
    assert _jobs_of(env, alice, bob) == stay

    # One that finishes after the delete goes with the sweep, of either kind.
    _job(env, alice, "session_end", chat)
    _job(env, alice, "entities_extract", chat)
    memory_purge.sweep_partial_purges()
    assert _jobs_of(env, alice, bob) == stay


def test_waiting_extraction_jobs_of_the_chat_go(env):
    alice = env.user("alice")
    chat, other = _new_chat(alice), _new_chat(alice)
    _job(env, alice, "entities_extract", chat, "pending")
    stay = {
        _job(env, alice, "entities_extract", other, "pending"),
        _job(env, alice, "entities_extract", chat, "running"),
    }

    assert not _delete(alice, chat).partial
    assert _jobs_of(env, alice) == stay

    # One queued after the delete is found by the sweep on its own.
    _job(env, alice, "entities_extract", chat.upper(), "pending")
    memory_purge.sweep_partial_purges()
    assert _jobs_of(env, alice) == stay


def test_an_id_posted_in_upper_case_is_forgotten_with_the_chat(env, monkeypatch):
    alice = env.user("alice")
    chat = _new_chat(alice)
    monkeypatch.setattr(
        entities_extract,
        "extract_entities",
        lambda text, *, user_id=None: [ExtractedEntity(name=NAMES[0], entity_type="PERSON")],
    )
    job = _ENQUEUE(
        user_id=alice,
        kind="entities_extract",
        payload={"text": NAMES[0], "evidence_id": chat.upper(), "evidence_type": "SESSION"},
    )
    row = env.ms.fetch_one("SELECT payload FROM user_batch_jobs WHERE id = %s", (job,))
    payload = entities_extract.EntitiesExtractPayload.model_validate(row["payload"])
    entities_extract.handle(user_id=alice, payload=payload, job_id=job)
    assert len(_entries(env, alice)) == 1

    assert not _delete(alice, chat).partial

    assert _entries(env, alice) == []
    assert env.linked_paths(alice) == set()


# ── the document sweep, same rule ────────────────────────────────────────────


def test_the_document_sweep_follows_the_same_rule_for_household_copies(env):
    alice = env.user("alice")
    paths = [f"/lib/{uuid.uuid4().hex}.md" for _ in range(2)]
    unknown, by_document = env.entry(alice, paths[0]), env.entry(alice, paths[1])
    copy = env.household_copy(alice, unknown, "user")
    env.ms.execute("UPDATE entities SET share_origin = NULL WHERE entity_id = %s", (copy,))
    gone_copy = env.household_copy(alice, by_document, "document")

    for path in paths:
        assert document_purge._remove_leftover_links(alice, path)

    assert env.entry_exists(unknown) and env.entry_exists(copy)
    assert env.linked_paths(alice) == set()
    assert not env.entry_exists(by_document) and not env.entry_exists(gone_copy)


# ── a link added while the step runs ─────────────────────────────────────────


def test_a_link_added_after_the_lock_stays_with_its_entry_until_the_next_pass(env, monkeypatch):
    alice = env.user("alice")
    chat = str(uuid.uuid4())
    _record(env, alice, chat)
    first = _named(env, alice, chat)
    late: list = []
    real = entity_service.orphan_entry_ids

    def a_job_adds_one(ms, **kwargs):
        if not late:
            job = threading.Thread(target=lambda: late.append(_named(env, alice, chat)))
            job.start()
            job.join(10)
        return real(ms, **kwargs)

    monkeypatch.setattr(entity_service, "orphan_entry_ids", a_job_adds_one)

    assert memory_purge._forget_learned(alice, chat)

    assert not env.entry_exists(first)
    assert env.entry_exists(late[0]) and _links(env, alice, late[0]) == {chat}

    memory_purge.sweep_partial_purges()
    assert not env.entry_exists(late[0]) and _links(env, alice, late[0]) == set()
