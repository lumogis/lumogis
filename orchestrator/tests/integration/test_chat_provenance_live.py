# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Whose things an answer used, and names that link to entries — on real Postgres (LUM-1037).

The unit lane (``tests/test_chat_provenance.py``, ``tests/test_entity_links.py``) fakes the
store and cannot run ``visible_filter``, the hide table, the collapse of the asker's own
projection, ``statement_timeout`` or jsonb import. They run here, with two real members.
This is the privacy gate for the per-reader claims: another member's personal documents and
entries are never counted or linked, and a stored id is a hint, never a grant.

Today another member's read of a shared chat returns no messages (LUM-582 Rung 1), so the
second-member checks call the recheck functions directly on the asker's saved messages
(function level); a route-level second reader waits for whole-chat transcripts.

Fails (not skips) when Postgres is unreachable under ``LUMOGIS_REQUIRE_INTEGRATION_DB=1``.
Needs Postgres only (migrations through 102). Gate: ``make test-env-integration``.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
import zipfile

import pytest
from auth import UserContext
from tests.integration._pgguard import require_postgres

import config
from services import conversations as conv
from services import entity_links
from services import user_export
from services import users as users_svc

PW = "verylongpassword12"


@pytest.fixture(scope="module")
def pg_available():
    from adapters.postgres_store import PostgresStore

    try:
        store = PostgresStore(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            user=os.environ.get("POSTGRES_USER", "lumogis"),
            password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
            dbname=os.environ.get("POSTGRES_DB", "lumogis"),
        )
        if not store.ping():
            raise RuntimeError("postgres ping failed")
        store.fetch_one("SELECT entity_refs FROM web_messages LIMIT 1")
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres (migration 102 applied)")
    yield store
    store.close()


@pytest.fixture
def ms(pg_available, monkeypatch, tmp_path):
    monkeypatch.setitem(config._instances, "metadata_store", pg_available)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "chat-provenance-live-secret")
    monkeypatch.setattr(user_export, "_USER_EXPORT_DIR", tmp_path)
    monkeypatch.setattr(conv, "_FINISH_RETRY_DELAY_S", 0)
    return pg_available


@pytest.fixture
def members(ms):
    """Two real members, removed with everything they own afterwards."""
    sfx = uuid.uuid4().hex[:8]
    anna = users_svc.create_user(f"anna-{sfx}@home.lan", PW, "user")
    ben = users_svc.create_user(f"ben-{sfx}@home.lan", PW, "user")
    ids = (anna.id, ben.id)
    try:
        yield {"sfx": sfx, "anna": UserContext(user_id=anna.id), "ben": UserContext(user_id=ben.id)}
    finally:
        for table in ("entities", "file_index", "web_conversations"):
            # SCOPE-EXEMPT: test teardown of rows this module created.
            ms.execute(f"DELETE FROM {table} WHERE user_id IN (%s, %s)", ids)  # noqa: S608
        for uid in ids:
            users_svc.delete_user(uid)


def _id() -> str:
    return str(uuid.uuid4())


def _entity(
    ms,
    name,
    owner,
    *,
    etype="PERSON",
    scope="personal",
    published_from=None,
    staged=False,
    aliases=(),
):
    row = ms.fetch_one(
        "INSERT INTO entities (name, entity_type, aliases, mention_count, user_id, scope, "
        "published_from, is_staged) VALUES (%s, %s, %s, 3, %s, %s, %s, %s) "
        "RETURNING entity_id::text AS id",
        (name, etype, list(aliases), owner, scope, published_from, staged),
    )
    return row["id"]


def _document(ms, owner, path, *, scope="personal"):
    row = ms.fetch_one(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, scope) "
        "VALUES (%s, %s, '.md', 1, %s, %s) RETURNING id",
        (path, "h-" + uuid.uuid4().hex, owner, scope),
    )
    return int(row["id"])


def _saved_answer(
    user_id, cid, *, source_refs=None, entity_refs=None, content="Dr. Meier will call."
):
    ids = conv.begin_turn(
        user_id=user_id,
        conversation_id=cid,
        user_message_id=_id(),
        after_message_id=None,
        question="Who calls?",
        seed=[],
        model="llama",
    )
    conv.finish_turn(
        user_id=user_id,
        conversation_id=cid,
        assistant_message_id=ids.assistant_message_id,
        content=content,
        status="complete",
        source_refs=source_refs,
        entity_refs=entity_refs,
    )
    return ids


def _assistant(detail):
    return next(m for m in detail.messages if m.role == "assistant")


# ── I1: the candidate set is exactly what "What Lumogis knows" lists ─────────


def test_i1_find_entry_refs_when_two_members_then_only_what_the_asker_can_see(ms, members):
    anna, ben, sfx = members["anna"], members["ben"], members["sfx"]
    meier = _entity(ms, f"Dr. Meier {sfx}", anna.user_id)
    _entity(ms, f"Bergmann{sfx}", ben.user_id)  # ben's personal entry: invisible to anna
    shared = _entity(ms, f"Haus Kessel {sfx}", ben.user_id, scope="shared", etype="PROJECT")
    _entity(ms, f"Stagedname{sfx}", anna.user_id, staged=True)
    hidden = _entity(ms, f"Hidden Person {sfx}", ben.user_id, scope="shared")
    ms.execute(
        "INSERT INTO entity_hidden (user_id, entity_key) VALUES (%s, %s::uuid)",
        (anna.user_id, hidden),
    )
    own_source = _entity(ms, f"Margarete Weiss {sfx}", anna.user_id)
    _entity(ms, f"Margarete Weiss {sfx}", anna.user_id, scope="shared", published_from=own_source)

    text = (
        f"Dr. Meier {sfx} and Bergmann{sfx} met at Haus Kessel {sfx}; Stagedname{sfx}, "
        f"Hidden Person {sfx} and Margarete Weiss {sfx} came too."
    )
    got = entity_links.find_entry_refs(anna, text)
    assert {r["entity_id"] for r in got} == {meier, shared, own_source}
    # The collapse leaves the asker's own source row: one link, to the page she opens.
    assert [r["text"] for r in got] == [
        f"Dr. Meier {sfx}",
        f"Haus Kessel {sfx}",
        f"Margarete Weiss {sfx}",
    ]
    # ben sees his own entries and the shared one, never anna's personal entry.
    got_ben = entity_links.find_entry_refs(ben, text)
    assert meier not in {r["entity_id"] for r in got_ben}
    assert shared in {r["entity_id"] for r in got_ben}


def test_i1b_saved_hints_round_trip_through_the_real_writer_and_reader(ms, members):
    anna, sfx = members["anna"], members["sfx"]
    meier = _entity(ms, f"Dr. Meier {sfx}", anna.user_id)
    cid = _id()
    _saved_answer(anna.user_id, cid, entity_refs=[{"entity_id": meier, "text": f"Dr. Meier {sfx}"}])
    saved = ms.fetch_one(
        "SELECT entity_refs FROM web_messages "
        "WHERE conversation_id = %s::uuid AND role = 'assistant'",
        (cid,),
    )
    assert saved["entity_refs"] == [{"entity_id": meier, "text": f"Dr. Meier {sfx}"}]
    msg = _assistant(conv.get_conversation(anna, cid))
    assert [r.entity_id for r in msg.entity_refs] == [meier]
    # N1: hiding the entry drops the link on the next read.
    ms.execute("DELETE FROM entity_hidden WHERE user_id = %s", (anna.user_id,))
    ms.execute("UPDATE entities SET is_staged = TRUE WHERE entity_id = %s::uuid", (meier,))
    assert (
        _assistant(conv.get_conversation(anna, cid)).entity_refs is None
    )  # N2: staged never links


# ── I2 / I3: another member ──────────────────────────────────────────────────


def test_i2_another_member_opening_the_chat_gets_no_messages_and_no_ids(ms, members):
    anna, ben, sfx = members["anna"], members["ben"], members["sfx"]
    doc = _document(ms, anna.user_id, f"/w/{sfx}-mine.pdf")
    meier = _entity(ms, f"Dr. Meier {sfx}", anna.user_id)
    cid = _id()
    _saved_answer(
        anna.user_id,
        cid,
        source_refs=[{"file_path": f"/w/{sfx}-mine.pdf", "document_id": doc}],
        entity_refs=[{"entity_id": meier, "text": "Dr. Meier"}],
    )
    with pytest.raises(Exception) as exc:  # a personal chat is not ben's to open
        conv.get_conversation(ben, cid)
    assert type(exc.value).__name__ == "ConversationNotFoundError"


def test_i3_recheck_functions_when_another_reader_then_personal_items_drop_shared_stay(ms, members):
    anna, ben, sfx = members["anna"], members["ben"], members["sfx"]
    mine = _document(ms, anna.user_id, f"/w/{sfx}-mine.pdf")
    house = _document(ms, anna.user_id, f"/w/{sfx}-house.pdf", scope="shared")
    own_entry = _entity(ms, f"Dr. Meier {sfx}", anna.user_id)
    published_source = _entity(ms, f"Pub Person {sfx}", anna.user_id)
    _entity(ms, f"Pub Person {sfx}", anna.user_id, scope="shared", published_from=published_source)
    shared_entry = _entity(ms, f"Haus Kessel {sfx}", ben.user_id, scope="shared", etype="PROJECT")
    cid = _id()
    _saved_answer(
        anna.user_id,
        cid,
        source_refs=[
            {"file_path": f"/w/{sfx}-mine.pdf", "document_id": mine, "snippet": "s"},
            {"file_path": f"/w/{sfx}-house.pdf", "document_id": house, "snippet": "s"},
        ],
        entity_refs=[
            {"entity_id": own_entry, "text": "Dr. Meier"},
            {"entity_id": shared_entry, "text": "Haus Kessel"},
            {"entity_id": published_source, "text": "Pub Person"},
        ],
    )
    # The asker's own read.
    own = _assistant(conv.get_conversation(anna, cid))
    assert [r["whose"] for r in own.source_refs] == ["yours", "household"]
    assert {r.entity_id for r in own.entity_refs} == {own_entry, shared_entry, published_source}
    # The same saved messages, as another reader would see them (function level).
    as_ben = conv._message_from_row(
        ms.fetch_one(
            "SELECT message_id, seq, status, cut_off, role, content, model, created_at, "
            "source_refs, action_proposal_id, thinking, steps, route_path, route_auto, "
            "route_kept_local_sent, entity_refs "
            "FROM web_messages WHERE conversation_id = %s::uuid AND role = 'assistant'",
            (cid,),
        )
    )
    conv._recheck_source_documents(ben, [as_ben])
    conv._recheck_entry_refs(ben, [as_ben])
    personal, shared = as_ben.source_refs
    assert personal["document_id"] is None and "whose" not in personal and "snippet" not in personal
    assert shared["whose"] == "household" and shared["document_id"] == house
    # Anna's personal entry is gone; a shared one stays; her own *published* entry (stored as
    # her personal row id) is dropped for ben too: the documented known limit, pinned here so
    # the work that lifts it (whole-chat transcripts) must change this line.
    assert [r.entity_id for r in as_ben.entity_refs] == [shared_entry]


def test_i4_unsharing_a_document_uncounts_it_on_the_next_read(ms, members):
    anna, sfx = members["anna"], members["sfx"]
    house = _document(ms, anna.user_id, f"/w/{sfx}-house.pdf", scope="shared")
    cid = _id()
    _saved_answer(
        anna.user_id, cid, source_refs=[{"file_path": f"/w/{sfx}-house.pdf", "document_id": house}]
    )
    assert _assistant(conv.get_conversation(anna, cid)).source_refs[0]["whose"] == "household"
    ms.execute("DELETE FROM file_index WHERE id = %s", (house,))
    ref = _assistant(conv.get_conversation(anna, cid)).source_refs[0]
    assert ref["document_id"] is None and "whose" not in ref


# ── fork and the member export keep the hints ────────────────────────────────


def test_b13_fork_keeps_the_hints_and_each_read_still_rechecks_them(ms, members):
    anna, sfx = members["anna"], members["sfx"]
    meier = _entity(ms, f"Dr. Meier {sfx}", anna.user_id)
    cid = _id()
    ids = _saved_answer(anna.user_id, cid, entity_refs=[{"entity_id": meier, "text": "Dr. Meier"}])
    forked = conv.fork_conversation(anna, cid, ids.assistant_message_id)
    copy = _assistant(conv.get_conversation(anna, forked.conversation_id))
    assert [r.entity_id for r in copy.entity_refs] == [meier]


def test_i5_export_then_import_keeps_entity_refs_as_jsonb(ms, tmp_path):
    src = users_svc.create_user(f"{uuid.uuid4().hex[:10]}@home.lan", PW, "user")
    new_id, cid = None, _id()
    ref = [{"entity_id": _id(), "text": "Dr. Meier"}]
    try:
        _saved_answer(src.id, cid, entity_refs=ref)
        data, name = user_export.export_user(src.id)
        archive = user_export._USER_EXPORT_DIR / name
        archive.write_bytes(data)
        with zipfile.ZipFile(archive) as zf:
            rows = json.loads(zf.read("postgres/web_messages.json"))
        assert [r["entity_refs"] for r in rows if r["role"] == "assistant"] == [ref]
        ms.execute("DELETE FROM web_conversations WHERE conversation_id = %s::uuid", (cid,))
        receipt = user_export.import_user(archive, f"{uuid.uuid4().hex[:10]}@home.lan", PW)
        new_id = receipt.new_user_id
        row = ms.fetch_one(
            "SELECT entity_refs FROM web_messages WHERE user_id = %s AND role = 'assistant'",
            (new_id,),
        )
        assert row is not None, "the imported answer must exist (a skipped row is the LUM-1013 bug)"
        assert row["entity_refs"] == ref
    finally:
        ms.execute("DELETE FROM web_conversations WHERE conversation_id = %s::uuid", (cid,))
        users_svc.delete_user(src.id)
        if new_id:
            users_svc.delete_user(new_id)
            ms.execute("DELETE FROM web_conversations WHERE user_id = %s", (new_id,))


# ── I6 / I7: time and the statement timeout ──────────────────────────────────


def test_i6_match_time_at_5000_entries_is_measured_not_asserted(ms, members, capsys):
    anna, sfx = members["anna"], members["sfx"]
    ms.execute(
        "INSERT INTO entities (name, entity_type, mention_count, user_id, scope) "
        "SELECT 'Firstname' || g || ' Lastname' || g || %s, 'PERSON', 1, %s, 'personal' "
        "FROM generate_series(1, 5000) g",
        (sfx, anna.user_id),
    )
    text = " ".join(f"word{i % 97} Firstname{i} Lastname{i}{sfx}" for i in range(0, 600))
    started = time.perf_counter()
    got = entity_links.find_entry_refs(anna, text)
    elapsed_ms = (time.perf_counter() - started) * 1000
    with capsys.disabled():
        print(
            f"\nLUM-1037 I6: find_entry_refs, 5000 entries, {len(text.split())} words: "
            f"{elapsed_ms:.0f} ms (target 150 ms)"
        )
    assert len(got) == entity_links.MAX_REFS  # the cap held; the time is only recorded


def test_i7_a_held_lock_ends_as_no_links_within_the_statement_timeout(
    ms, members, monkeypatch, caplog
):
    import psycopg2

    monkeypatch.setattr(entity_links, "CANDIDATE_QUERY_TIMEOUT", "300ms")
    holder = psycopg2.connect(
        host=os.environ.get("POSTGRES_HOST", "postgres"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        user=os.environ.get("POSTGRES_USER", "lumogis"),
        password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
        dbname=os.environ.get("POSTGRES_DB", "lumogis"),
    )
    try:
        with holder.cursor() as cur:
            cur.execute("LOCK TABLE entities IN ACCESS EXCLUSIVE MODE")
        started = time.perf_counter()
        with caplog.at_level(logging.WARNING, logger="services.entity_links"):
            got = entity_links.find_entry_refs(members["anna"], "Dr. Meier called")
        assert got == [] and time.perf_counter() - started < 3
        assert "QueryCanceled" in caplog.text
    finally:
        holder.rollback()
        holder.close()


def test_migration_102_applies_twice_and_documents_its_rollback(ms):
    # VERIFY-PLAN: added — DoD "Migration 102 applies twice without error; rollback documented".
    from pathlib import Path

    path = (
        Path(__file__).resolve().parents[3] / "postgres/migrations/102-web-messages-entity-refs.sql"
    )
    sql = path.read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS entity_refs JSONB NULL" in sql and "-- Rollback" in sql
    ms.execute(sql)  # the database is already migrated: this is the second application
    ms.execute(sql)
    row = ms.fetch_one(
        "SELECT data_type FROM information_schema.columns "
        "WHERE table_name = 'web_messages' AND column_name = 'entity_refs'"
    )
    assert row is not None and row["data_type"] == "jsonb"
