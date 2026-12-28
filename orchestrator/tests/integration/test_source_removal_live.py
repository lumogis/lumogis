# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Removing a source forgets its documents, and a deletion always finishes.

Real Postgres; an in-memory vector store that can be made to fail the way Qdrant
does (by raising). One test uses a real Qdrant; the others need Postgres only.
"""

# ruff: noqa: F811  (fixtures imported from _kg_live are used as test parameters)

from __future__ import annotations

import contextlib
import os
import uuid

import hooks
import pytest
from auth import UserContext
from events import Event
from psycopg2.errors import ForeignKeyViolation
from tests._fakes import MockVectorStore
from tests.conftest import MockEmbedder
from tests.integration._kg_live import _chat
from tests.integration._kg_live import _doc
from tests.integration._kg_live import _ent
from tests.integration._kg_live import _rel
from tests.integration._kg_live import live_pg  # noqa: F401 - fixture
from tests.integration._pgguard import require_postgres

import config
from services import document_purge
from services import entity_deletions


class _Vectors(MockVectorStore):
    def __init__(self):
        super().__init__()
        self.down = False
        self.attempts: list[tuple[str, dict]] = []
        self.scans = 0

    def iter_points(self, name, *, payload_fields, batch_size=256):
        self.scans += 1
        if self.down:
            raise RuntimeError("qdrant unreachable")
        for p in list(self._collections.get(name, [])):
            payload = {k: v for k, v in p["payload"].items() if k in payload_fields}
            yield {"id": p["id"], "payload": payload}

    def delete_where(self, collection, filter):  # noqa: A002 - the port's name
        self.attempts.append((collection, filter))
        if self.down:
            raise RuntimeError("qdrant unreachable")
        super().delete_where(collection, filter)

    def delete(self, collection, id):  # noqa: A002 - the port's name
        if self.down:
            raise RuntimeError("qdrant unreachable")
        super().delete(collection, id)

    def paths(self, collection="documents") -> set:
        return {p["payload"].get("file_path") for p in self._collections.get(collection, [])}

    def tried_paths(self) -> set:
        return {
            c["match"]["value"]
            for name, flt in self.attempts
            if name == "documents"
            for c in flt["must"]
            if c["key"] == "file_path"
        }


class Env:
    def __init__(self, ms, vs):
        self.ms, self.vs = ms, vs
        self.sfx = uuid.uuid4().hex[:8]
        self.users: list[str] = []

    def user(self, name: str) -> str:
        uid = f"lum1170-{name}-{self.sfx}"
        self.ms.execute(
            "INSERT INTO users (id, email, password_hash, role, disabled, allows_shared) "
            "VALUES (%s, %s, 'not-a-real-hash', 'user', FALSE, TRUE)",
            (uid, f"{uid}@home.lan"),
        )
        self.users.append(uid)
        return uid

    def source(self, owner: str, kind: str = "paperless") -> str:
        sid = str(uuid.uuid4())
        self.ms.execute(
            "INSERT INTO sources (id, user_id, name, source_type, url) VALUES (%s, %s, %s, %s, %s)",
            (sid, owner, kind, kind, f"{kind}://{sid}"),
        )
        return sid

    def point(self, owner: str, path: str, **extra) -> None:
        self.vs.upsert(
            "documents",
            str(uuid.uuid4()),
            [0.0],
            {"user_id": owner, "file_path": path, "scope": "personal", **extra},
        )

    def entry_point(self, owner: str, entity_id: str, **extra) -> None:
        self.vs.upsert(
            "entities",
            str(uuid.uuid4()),
            [0.0],
            {"user_id": owner, "entity_id": entity_id, "scope": "personal", **extra},
        )

    def entry(self, owner: str, *paths: str, **extra) -> str:
        eid = _ent(self.ms, f"E {uuid.uuid4().hex[:10]}", owner, **extra)
        for path in paths:
            _rel(self.ms, owner, eid, path)
        self.entry_point(owner, eid)
        return eid

    def household_copy(self, owner: str, entity_id: str, origin: str) -> str:
        cid = _ent(
            self.ms,
            f"Copy {uuid.uuid4().hex[:10]}",
            owner,
            scope="shared",
            published_from=entity_id,
        )
        self.ms.execute("UPDATE entities SET share_origin = %s WHERE entity_id = %s", (origin, cid))
        self.entry_point(owner, cid, published_from=entity_id, scope="shared")
        return cid

    def paperless(self, owner: str, source: str, number, *, library=True, points=True) -> str:
        path = f"paperless://{source}/documents/{number}"
        self.ms.execute(
            "INSERT INTO external_documents (user_id, source_id, external_kind, external_id, "
            "content_hash, chunk_count, logical_path) VALUES (%s, %s, 'paperless', %s, 'h', 1, %s)",
            (owner, source, str(number), path),
        )
        if library:
            _doc(self.ms, owner, path)
        if points:
            self.point(owner, path)
        return path

    def attachment(
        self,
        owner: str,
        source: str,
        part: int,
        *,
        library=True,
        points=True,
        skipped=None,
        reversed_=False,
    ) -> str:
        signal = str(uuid.uuid4())
        path = f"email-attachment://{source}/{signal}/{part}"
        self.ms.execute(
            "INSERT INTO email_attachment_ingest_log (user_id, source_id, signal_id, part_index, "
            "filename, content_sha256, logical_path, skipped_reason, reversed_at) "
            "VALUES (%s, %s, %s, %s, 'a.pdf', %s, %s, %s, CASE WHEN %s THEN NOW() END)",
            (owner, source, signal, part, uuid.uuid4().hex, path, skipped, reversed_),
        )
        if library:
            _doc(self.ms, owner, path)
        if points:
            self.point(owner, path)
        return path

    def file_id(self, owner: str, path: str):
        row = self.ms.fetch_one(
            "SELECT id FROM file_index WHERE user_id = %s AND file_path = %s "
            "AND scope = 'personal'",
            (owner, path),
        )
        return None if row is None else int(row["id"])

    def linked_paths(self, owner: str) -> set:
        rows = self.ms.fetch_all(
            "SELECT evidence_id FROM entity_relations WHERE user_id = %s", (owner,)
        )
        return {r["evidence_id"] for r in rows}

    def entry_exists(self, entity_id: str) -> bool:
        return (
            self.ms.fetch_one("SELECT 1 AS x FROM entities WHERE entity_id = %s", (entity_id,))
            is not None
        )

    def tombstones(self, owner: str, *, open_only=False) -> list[dict]:
        rows = self.ms.fetch_all(
            "SELECT * FROM purged_documents WHERE user_id = %s ORDER BY document_id", (owner,)
        )
        return [r for r in rows if not open_only or r["resolved_at"] is None]

    def age_tombstones(self, owner: str, hours: int = 1) -> None:
        self.ms.execute(
            "UPDATE purged_documents SET purged_at = NOW() - make_interval(hours => %s) "
            "WHERE user_id = %s",
            (hours, owner),
        )

    def cleanup(self) -> None:
        for uid in self.users:
            for table in (
                "entity_relations",
                "entities",
                "file_index",
                "sessions",
                "purged_documents",
                "entity_deletions",
                "signals",
                "sources",
                "user_batch_jobs",
            ):
                self.ms.execute(f"DELETE FROM {table} WHERE user_id = %s", (uid,))  # noqa: S608
            self.ms.execute("DELETE FROM users WHERE id = %s", (uid,))


@pytest.fixture
def env(live_pg, monkeypatch):
    vs = _Vectors()
    monkeypatch.setitem(config._instances, "vector_store", vs)
    monkeypatch.setitem(config._instances, "embedder", MockEmbedder())
    monkeypatch.setattr(config, "get_graph_store", lambda bank=None: None)

    def fire(event, **kwargs):
        # The one listener these tests depend on: a deleted entry's search points go.
        if event == Event.ENTITY_DELETED:
            entity_deletions.on_entity_deleted_points(**kwargs)

    monkeypatch.setattr(hooks, "fire_background", fire)
    monkeypatch.setattr("services.memory_purge._RETRY_BACKOFF_S", 0)
    # As after a start of Lumogis.
    monkeypatch.setattr(document_purge, "_look_at_points", True)
    # The sweep looks at every member's rows: what others left open is set aside.
    aside = live_pg.fetch_all(
        "UPDATE purged_documents SET resolved_at = NOW() WHERE resolved_at IS NULL "
        "RETURNING user_id, document_id"
    )
    e = Env(live_pg, vs)
    try:
        yield e
    finally:
        e.cleanup()
        for row in aside:
            live_pg.execute(
                "UPDATE purged_documents SET resolved_at = NULL "
                "WHERE user_id = %s AND document_id = %s",
                (row["user_id"], row["document_id"]),
            )


# ── tombstone, search arm, database part only ────────────────────────────────


def _shared_by_document(env, alice):
    """A shared document and a second, private one that name the same entry."""
    src = env.source(alice)
    shared = env.paperless(alice, src, 1)
    other = env.paperless(alice, src, 2)
    _doc(env.ms, alice, shared, scope="shared", published_from=env.file_id(alice, shared))
    entry = env.entry(alice, shared, other)
    copy = env.household_copy(alice, entry, "document")
    return env.file_id(alice, shared), entry, copy


def _copy_points(env, entry) -> int:
    return sum(
        1
        for p in env.vs._collections.get("entities", [])
        if p["payload"].get("published_from") == entry
    )


def test_a_retracted_household_point_is_deleted_by_the_retry(env):
    alice = env.user("alice")
    doc, entry, copy = _shared_by_document(env, alice)
    env.vs.down = True

    result = document_purge.purge_document(user_id=alice, document_id=doc)

    assert result.partial and not result.qdrant_entities_deleted
    assert not env.entry_exists(copy) and env.entry_exists(entry)
    (stone,) = env.tombstones(alice, open_only=True)
    assert stone["shared_entity_ids"] == [entry]

    env.vs.down = False
    assert document_purge.purge_document(user_id=alice, document_id=doc).partial is False
    assert _copy_points(env, entry) == 0
    assert env.tombstones(alice, open_only=True) == []


def test_a_retracted_point_stays_when_the_entry_was_shared_again(env):
    alice = env.user("alice")
    doc, entry, copy = _shared_by_document(env, alice)
    env.vs.down = True
    document_purge.purge_document(user_id=alice, document_id=doc)
    env.household_copy(alice, entry, "user")

    env.vs.down = False
    assert document_purge.purge_document(user_id=alice, document_id=doc).partial is False

    assert _copy_points(env, entry) >= 1


def test_the_database_part_alone_leaves_the_tombstone_open(env):
    alice = env.user("alice")
    path = env.paperless(alice, env.source(alice), 1)

    result = document_purge.purge_document(
        user_id=alice, document_id=env.file_id(alice, path), stores=False
    )

    assert result.postgres_deleted and result.partial
    assert env.file_id(alice, path) is None
    assert env.vs.attempts == [] and env.vs.paths() == {path}
    assert len(env.tombstones(alice, open_only=True)) == 1


def _entry_points(env) -> int:
    return len(env.vs._collections.get("entities", []))


# ── removing a source ────────────────────────────────────────────────────────


def _user_ctx(uid):
    return UserContext(user_id=uid, is_authenticated=True, role="user", allows_shared=True)


def _remove(owner, source):
    from routes.signals import delete_source

    return delete_source(source, user=_user_ctx(owner))


def _source_exists(env, source) -> bool:
    return env.ms.fetch_one("SELECT 1 AS x FROM sources WHERE id::text = %s", (source,)) is not None


def test_removing_paperless_forgets_its_documents(env):
    alice, bob = env.user("alice"), env.user("bob")
    src, other_src = env.source(alice), env.source(alice)
    path = env.paperless(alice, src, 1)
    elsewhere = env.paperless(alice, other_src, 9)
    _doc(env.ms, bob, path)
    env.point(bob, path)
    theirs = env.entry(bob, path)

    lonely = env.entry(alice, path)
    in_chat = env.entry(alice, path)
    _rel(env.ms, alice, in_chat, _chat(env.ms, alice, "s"), etype="SESSION")
    in_note = env.entry(alice, path)
    _rel(env.ms, alice, in_note, str(uuid.uuid4()), etype="NOTE")
    in_other = env.entry(alice, path, elsewhere)
    hand_shared = env.entry(alice, path)
    hand_copy = env.household_copy(alice, hand_shared, "user")

    _remove(alice, src)

    assert not _source_exists(env, src)
    assert env.file_id(alice, path) is None
    assert path not in env.linked_paths(alice)
    assert not env.entry_exists(lonely)
    for kept in (in_chat, in_note, in_other, hand_shared, hand_copy):
        assert env.entry_exists(kept)
    assert elsewhere in env.linked_paths(alice)
    assert env.file_id(alice, elsewhere) is not None
    assert env.file_id(bob, path) is not None and env.entry_exists(theirs)
    assert {
        p["payload"]["user_id"]
        for p in env.vs._collections["documents"]
        if p["payload"]["file_path"] == path
    } == {bob}
    assert env.tombstones(alice, open_only=True) == []


def test_removing_a_mailbox_forgets_its_attachments(env):
    alice = env.user("alice")
    src = env.source(alice, "imap")
    filed = env.attachment(alice, src, 0)
    undone = env.attachment(alice, src, 1, library=False, points=False, reversed_=True)
    skipped = env.attachment(alice, src, 2, library=False, points=False, skipped="declined")
    unlisted = env.paperless(alice, src, "1:7", library=False)
    gone_before = env.attachment(alice, src, 3, library=False, points=False)
    env.ms.execute(
        "UPDATE email_attachment_ingest_log SET purged_at = NOW(), reversed_at = NOW() "
        "WHERE logical_path = %s",
        (gone_before,),
    )
    entries = [env.entry(alice, p) for p in (filed, undone, unlisted)]

    from services import document_purge as dp

    dp.purge_source_documents(user_id=alice, source_id=src)

    assert env.vs.paths() == set()
    assert env.linked_paths(alice) == set()
    assert not any(env.entry_exists(e) for e in entries)
    paths = {t["file_path"] for t in env.tombstones(alice)}
    assert paths == {filed, undone, unlisted} and skipped not in paths
    assert env.tombstones(alice, open_only=True) == []


def test_documents_left_by_search_down_get_their_database_part(env):
    alice = env.user("alice")
    src = env.source(alice)
    paths = [env.paperless(alice, src, n) for n in range(4)]
    entries = [env.entry(alice, p) for p in paths]
    env.vs.down = True

    _remove(alice, src)

    assert not _source_exists(env, src)
    assert all(env.file_id(alice, p) is None for p in paths)
    assert not any(env.entry_exists(e) for e in entries)
    assert len(env.tombstones(alice, open_only=True)) == 4
    assert len(env.vs.tried_paths()) == 1

    env.vs.down = False
    env.age_tombstones(alice)
    assert document_purge.sweep_document_purges() == 4
    assert env.vs.paths() == set() and _entry_points(env) == 0
    assert env.tombstones(alice, open_only=True) == []


def test_the_search_part_is_deferred_when_the_time_is_used_up(env, monkeypatch):
    monkeypatch.setattr(document_purge, "_SOURCE_STORES_BUDGET_S", 0)
    alice = env.user("alice")
    src = env.source(alice)
    paths = [env.paperless(alice, src, n) for n in range(3)]

    assert document_purge.purge_source_documents(user_id=alice, source_id=src) == (3, [])

    assert env.vs.attempts == [] and env.vs.paths() == set(paths)
    assert len(env.tombstones(alice, open_only=True)) == 3


def test_a_document_that_arrives_during_the_first_pass_goes_in_the_second(env, monkeypatch):
    alice = env.user("alice")
    src = env.source(alice)
    env.paperless(alice, src, 1)
    late: list[str] = []
    real = document_purge.purge_document

    def purge(**kw):
        if not late:
            late.append(env.paperless(alice, src, 2))
            late.append(env.entry(alice, late[0]))
        return real(**kw)

    monkeypatch.setattr(document_purge, "purge_document", purge)

    _remove(alice, src)

    assert env.file_id(alice, late[0]) is None
    assert not env.entry_exists(late[1])
    assert env.vs.paths() == set()


def test_a_ledger_only_document_that_fails_once_goes_in_the_second_pass(env, monkeypatch):
    from services import external_document_index

    alice = env.user("alice")
    src = env.source(alice)
    env.paperless(alice, src, 1, library=False)
    real = external_document_index.record
    failed: list[bool] = []

    def record(**kw):
        if not failed:
            failed.append(True)
            raise RuntimeError("database gone")
        return real(**kw)

    monkeypatch.setattr(external_document_index, "record", record)

    _remove(alice, src)

    assert failed and not _source_exists(env, src)
    assert env.vs.paths() == set()


def test_a_partly_held_back_document_goes_with_its_source(env, monkeypatch):
    from services import ingest

    alice = env.user("alice")
    src = env.source(alice)
    path = f"paperless://{src}/documents/1"
    real = ingest._ingest_chunked_text
    reads: list[int] = []

    def held_back(**kw):
        written, _ = real(**kw)
        reads.append(written)
        return written, 1

    monkeypatch.setattr(ingest, "_ingest_chunked_text", held_back)
    monkeypatch.setattr("services.entities.extract_entities", lambda *a, **k: [])

    for _ in range(2):
        assert _ingest("paperless", alice, src, 1).advance_external_poll_cursor is False

    assert len(reads) == 2  # the next poll reads it again
    row = env.ms.fetch_one(
        "SELECT content_hash, chunk_count, logical_path FROM external_documents WHERE user_id = %s",
        (alice,),
    )
    assert (row["content_hash"], row["chunk_count"], row["logical_path"]) == ("", 1, path)
    assert env.file_id(alice, path) is None
    cursor = env.ms.fetch_one("SELECT poll_cursor FROM sources WHERE id::text = %s", (src,))
    assert cursor["poll_cursor"] is None
    assert env.vs.paths() == {path} and env.linked_paths(alice) == set()

    _remove(alice, src)

    assert env.vs.paths() == set()


def test_documents_that_cannot_be_listed_keep_the_source(env, monkeypatch):
    alice = env.user("alice")
    src = env.source(alice, "imap")
    path = env.attachment(alice, src, 0)
    entry = env.entry(alice, path)
    real = env.ms.fetch_all

    def fetch_all(sql, params=None):
        if "external_documents" in sql:
            raise RuntimeError("database gone")
        return real(sql, params)

    monkeypatch.setattr(env.ms, "fetch_all", fetch_all)

    with pytest.raises(RuntimeError, match="database gone"):
        _remove(alice, src)

    monkeypatch.undo()
    row = env.ms.fetch_one("SELECT active FROM sources WHERE id::text = %s", (src,))
    assert row["active"] is True
    assert env.entry_exists(entry) and env.linked_paths(alice) == {path}


# ── a document that is being read in while its source is removed ─────────────


def _ingest(kind, owner, source, number, content="A letter about the roof."):
    from services import ingest

    if kind == "paperless":
        return ingest.ingest_external_document(
            user_id=owner,
            source_id=source,
            external_kind="paperless",
            external_document_id=str(number),
            content=content,
            poll_watermark="2026-01-01T00:00:00Z",
            stored_source_poll_cursor=None,
        )
    return ingest.ingest_email_attachment(
        user_id=owner,
        source_id=source,
        signal_id="11111111-2222-3333-4444-555555555555",
        part_index=number,
        filename="roof.txt",
        content=content,
    )


@pytest.mark.parametrize("when", ["embedding", "points", "entries", "entry"])
@pytest.mark.parametrize("kind", ["paperless", "attachment"])
def test_an_ingest_that_outlives_its_source_leaves_nothing(env, monkeypatch, kind, when):
    from models.entities import ExtractedEntity

    alice = env.user("alice")
    src = env.source(alice, "paperless" if kind == "paperless" else "imap")
    name = f"Roofer {env.sfx}"
    removed: list[bool] = []

    def remove_now():
        if not removed:
            removed.append(True)
            _remove(alice, src)

    class _Embedder(MockEmbedder):
        calls = 0

        def embed_batch(self, texts):
            _Embedder.calls += 1
            if when == "embedding":
                remove_now()
            return super().embed_batch(texts)

        def embed(self, text):
            _Embedder.calls += 1
            if when in ("embedding", "entry"):  # "entry": an entry is embedded
                remove_now()
            return super().embed(text)

    def extract(text, **kw):
        if when == "entries":
            remove_now()
        return [ExtractedEntity(name=name, entity_type="PERSON")]

    monkeypatch.setitem(config._instances, "embedder", _Embedder())
    monkeypatch.setattr("services.entities.extract_entities", extract)
    if when == "points":
        upsert = env.vs.upsert

        def upsert_then_remove(collection, *a, **k):
            upsert(collection, *a, **k)
            if collection == "documents":
                remove_now()

        monkeypatch.setattr(env.vs, "upsert", upsert_then_remove)

    # the paperless ledger row has a foreign key on the source that is gone
    fails = kind == "paperless" and when in ("embedding", "points")
    with pytest.raises(ForeignKeyViolation) if fails else contextlib.nullcontext():
        _ingest(kind, alice, src, 1)

    assert removed and not _source_exists(env, src)
    assert env.vs.paths() == set()
    assert env.linked_paths(alice) == set()
    assert env.ms.fetch_all("SELECT 1 AS x FROM entities WHERE user_id = %s", (alice,)) == []
    assert env.ms.fetch_all("SELECT 1 AS x FROM file_index WHERE user_id = %s", (alice,)) == []
    assert _entry_points(env) == 0

    before = _Embedder.calls
    from services.ingest import SourceRemovedError

    with pytest.raises(SourceRemovedError):
        _ingest(kind, alice, src, 2)
    assert _Embedder.calls == before


def test_an_attachment_whose_source_goes_before_its_ledger_row_is_deleted(env, monkeypatch):
    from services import email_attachment_ingest as filing
    from services import ingest

    alice = env.user("alice")
    src = env.source(alice, "imap")
    real_ingest = ingest.ingest_email_attachment
    real_purge = document_purge.purge_source_documents
    passes: list[int] = []

    def purge(**kw):
        passes.append(1)
        # the first pass listed before the document existed
        return (0, []) if len(passes) == 1 else real_purge(**kw)

    def read_then_remove(**kw):
        result = real_ingest(**kw)
        assert env.vs.paths() == {result.file_path}
        _remove(alice, src)
        return result

    monkeypatch.setattr(document_purge, "purge_source_documents", purge)
    monkeypatch.setattr(ingest, "ingest_email_attachment", read_then_remove)
    monkeypatch.setattr(filing, "_extract_text", lambda **kw: "A letter about the roof.")
    monkeypatch.setattr("services.entities.extract_entities", lambda *a, **k: [])
    att = filing.PendingAttachment(
        signal_id=str(uuid.uuid4()),
        part_index=0,
        filename="roof.txt",
        mime_type="text/plain",
        size_bytes=4,
        signal_url="imap://x/1/2",
    )

    with pytest.raises(ForeignKeyViolation):
        filing._file_one(user_id=alice, source_id=src, att=att, data=b"roof")

    assert len(passes) == 2
    assert env.vs.paths() == set()
    assert env.ms.fetch_all("SELECT 1 AS x FROM file_index WHERE user_id = %s", (alice,)) == []


# ── the sweep ────────────────────────────────────────────────────────────────


def _open_tombstones(env, owner, count: int) -> list[str]:
    """``count`` documents deleted in the database only, old enough for the sweep."""
    src = env.source(owner)
    paths = [env.paperless(owner, src, n) for n in range(count)]
    for path in paths:
        document_purge.purge_document(
            user_id=owner, document_id=env.file_id(owner, path), stores=False
        )
    env.age_tombstones(owner)
    return paths


def _attempts(env, owner) -> list[int]:
    return [t["sweep_attempts"] for t in env.tombstones(owner)]


def test_the_sweep_waits_and_leaves_a_live_document_alone(env):
    alice = env.user("alice")
    young_path, live_path = _open_tombstones(env, alice, 2)
    env.ms.execute(
        "UPDATE purged_documents SET purged_at = NOW() WHERE user_id = %s AND file_path = %s",
        (alice, young_path),
    )
    (live,) = [t for t in env.tombstones(alice) if t["file_path"] == live_path]
    env.ms.execute(
        "INSERT INTO file_index (id, file_path, file_hash, file_type, user_id) "
        "VALUES (%s, %s, 'h', '', %s)",
        (live["document_id"], live_path, alice),
    )

    assert document_purge.sweep_document_purges() == 0

    assert env.vs.attempts == []
    assert len(env.tombstones(alice, open_only=True)) == 2


def test_the_sweep_stops_after_three_failures_and_tries_the_untried_first(env):
    alice = env.user("alice")
    _open_tombstones(env, alice, 5)
    env.vs.down = True

    assert document_purge.sweep_document_purges() == 0
    assert sorted(_attempts(env, alice)) == [0, 0, 1, 1, 1]
    untried = [t["document_id"] for t in env.tombstones(alice) if t["sweep_attempts"] == 0]

    document_purge.sweep_document_purges()

    after = {t["document_id"]: t["sweep_attempts"] for t in env.tombstones(alice)}
    assert [after[i] for i in untried] == [1, 1]
    assert sorted(after.values()) == [1, 1, 1, 1, 2]


def test_the_sweep_leaves_an_uploaded_file_alone(env, monkeypatch, tmp_path):
    monkeypatch.setenv("WORKSPACE_PATH", str(tmp_path))
    monkeypatch.delenv("LUMOGIS_UPLOADS_PATH", raising=False)
    alice = env.user("alice")
    upload = tmp_path / "uploads" / alice / "letter.txt"
    upload.parent.mkdir(parents=True)
    upload.write_text("the only copy")
    doc = _doc(env.ms, alice, str(upload))
    document_purge.purge_document(user_id=alice, document_id=doc, stores=False)
    env.age_tombstones(alice)

    assert document_purge.sweep_document_purges() == 1

    assert upload.read_text() == "the only copy"
    assert env.tombstones(alice, open_only=True) == []


# ── leftovers of sources removed by older versions ───────────────────────────


def test_links_of_a_removed_source_go_with_their_entries(env):
    alice = env.user("alice")
    path = f"paperless://{uuid.uuid4()}/documents/1"
    mail = f"email-attachment://{uuid.uuid4()}/sig/0"
    entries = [env.entry(alice, path), env.entry(alice, mail)]
    env.point(alice, path)

    assert document_purge.sweep_document_purges() == 2

    assert env.linked_paths(alice) == set() and env.vs.paths() == set()
    assert not any(env.entry_exists(e) for e in entries)
    assert env.ms.fetch_all("SELECT 1 AS x FROM file_index WHERE user_id = %s", (alice,)) == []


def test_links_that_are_not_leftovers_stay(env):
    alice = env.user("alice")
    live = env.paperless(alice, env.source(alice), 1, library=False)
    upload = f"/data/{env.sfx}.txt"
    handed_over = f"paperless://{uuid.uuid4()}/documents/2"
    _doc(env.ms, alice, handed_over)
    # its entries could not be read, which empties the hash
    env.ms.execute("UPDATE file_index SET file_hash = '' WHERE file_path = %s", (handed_over,))
    entries = [env.entry(alice, p) for p in (live, upload, handed_over)]

    assert document_purge.sweep_document_purges() == 0

    assert env.linked_paths(alice) == {live, upload, handed_over}
    assert all(env.entry_exists(e) for e in entries)


def test_a_deleted_members_kept_entry_is_not_a_leftover(env):
    gone = f"lum1170-erased-{env.sfx}"
    env.users.append(gone)
    path = f"paperless://{uuid.uuid4()}/documents/1"
    kept = _ent(env.ms, f"Kept {env.sfx}", gone, scope="shared")
    env.ms.execute("UPDATE entities SET published_from = entity_id WHERE entity_id = %s", (kept,))
    _rel(env.ms, gone, kept, path)

    assert document_purge.sweep_document_purges() == 0

    assert env.entry_exists(kept) and env.linked_paths(gone) == {path}


def test_a_leftover_whose_database_part_fails_is_found_again(env, monkeypatch):
    from services import entities

    alice = env.user("alice")
    path = f"paperless://{uuid.uuid4()}/documents/1"
    entry = env.entry(alice, path)
    real = entities.orphan_entry_ids

    def fail(*a, **k):
        raise RuntimeError("database gone")

    monkeypatch.setattr(entities, "orphan_entry_ids", fail)
    assert document_purge.sweep_document_purges() == 0
    assert env.linked_paths(alice) == {path}
    assert env.file_id(alice, path) is None

    monkeypatch.setattr(entities, "orphan_entry_ids", real)
    assert document_purge.sweep_document_purges() == 1
    assert not env.entry_exists(entry)


def test_a_row_left_by_a_stopped_deletion_does_not_block_the_sweep(env, monkeypatch):
    from services import external_document_index

    alice = env.user("alice")
    path = f"paperless://{uuid.uuid4()}/documents/1"
    entry = env.entry(alice, path)

    def stop(**kw):
        raise KeyboardInterrupt

    with monkeypatch.context() as stopped:
        stopped.setattr(document_purge, "purge_document", stop)
        stopped.setattr(external_document_index, "remove", lambda **kw: False)
        with pytest.raises(KeyboardInterrupt):
            document_purge.sweep_document_purges()
    assert env.file_id(alice, path) is not None

    assert document_purge.sweep_document_purges() == 1
    assert env.file_id(alice, path) is None and not env.entry_exists(entry)


def test_a_source_is_removed_only_for_a_member_who_exists(env):
    alice = env.user("alice")
    src = env.source(alice)

    assert document_purge.source_removed(alice, src) is False
    assert document_purge.source_removed(alice, str(uuid.uuid4())) is True
    assert document_purge.source_removed(f"nobody-{env.sfx}", str(uuid.uuid4())) is False


# ── a tombstone that is already there ────────────────────────────────────────


def test_a_second_deletion_of_the_same_id_reopens_its_tombstone(env):
    alice = env.user("alice")
    path = env.paperless(alice, env.source(alice), 1)
    entry = env.entry(alice, path)
    doc = env.file_id(alice, path)
    env.ms.execute(
        "INSERT INTO purged_documents (user_id, document_id, file_path, chunk_count, "
        "qdrant_deleted, graph_deleted, qdrant_entities_deleted, resolved_at, purged_at, "
        "sweep_attempts, errors) VALUES (%s, %s, '/old', 7, TRUE, TRUE, TRUE, NOW(), "
        "NOW() - INTERVAL '1 day', 9, '[\"old\"]')",
        (alice, doc),
    )

    result = document_purge.purge_document(user_id=alice, document_id=doc, stores=False)

    assert result.partial
    (stone,) = env.tombstones(alice, open_only=True)
    assert (stone["file_path"], stone["chunk_count"], stone["sweep_attempts"]) == (path, 1, 0)
    assert stone["orphan_entity_ids"] == [entry] and stone["errors"] == []
    assert not (
        stone["qdrant_deleted"] or stone["graph_deleted"] or stone["qdrant_entities_deleted"]
    )
    assert env.ms.fetch_one(
        "SELECT purged_at > NOW() - INTERVAL '1 hour' AS fresh FROM purged_documents "
        "WHERE user_id = %s",
        (alice,),
    )["fresh"]


def test_a_deletion_that_waited_keeps_the_first_ones_tombstone(env, monkeypatch):
    from services import share_lock

    alice = env.user("alice")
    path = env.paperless(alice, env.source(alice), 1)
    entry = env.entry(alice, path)
    doc = env.file_id(alice, path)
    real = share_lock.share_document_lock
    first: list[bool] = []

    @contextlib.contextmanager
    def lock_after_another_deletion(document_id, **kw):
        if not first:
            first.append(True)
            env.vs.down = True
            document_purge.purge_document(user_id=alice, document_id=document_id)
            env.vs.down = False
        with real(document_id, **kw):
            yield

    monkeypatch.setattr(share_lock, "share_document_lock", lock_after_another_deletion)

    result = document_purge.purge_document(user_id=alice, document_id=doc)

    assert not result.partial and result.orphan_entity_ids == [entry]
    (stone,) = env.tombstones(alice)
    assert stone["orphan_entity_ids"] == [entry]
    assert _entry_points(env) == 0


# ── an entry given from a deleted member ─────────────────────────────────────


@pytest.mark.parametrize("evidence", ["DOCUMENT", "NOTE"])
def test_an_entry_a_kept_document_names_is_not_an_orphan(env, evidence):
    from services import note_learn

    alice = env.user("alice")
    gone = f"lum1170-erased-{env.sfx}"
    env.users.append(gone)
    kept_path = f"/data/{env.sfx}-kept.txt"
    entry = env.entry(alice)
    _rel(env.ms, gone, entry, kept_path)

    if evidence == "DOCUMENT":
        own = env.paperless(alice, env.source(alice), 1)
        _rel(env.ms, alice, entry, own)
        document_purge.purge_document(user_id=alice, document_id=env.file_id(alice, own))
    else:
        note = str(uuid.uuid4())
        _rel(env.ms, alice, entry, note, etype="NOTE")
        with env.ms.transaction():
            note_learn.remove_note_entries(
                env.ms, user_id=alice, capture_id=note, graph_enabled=False
            )

    assert env.entry_exists(entry)
    assert env.linked_paths(gone) == {kept_path} and env.linked_paths(alice) == set()


# ── guards ───────────────────────────────────────────────────────────────────


def test_a_document_known_only_by_its_links_goes_with_its_source(env):
    alice = env.user("alice")
    src = env.source(alice)
    path = f"paperless://{src}/documents/1"
    entry = env.entry(alice, path)
    env.point(alice, path)

    assert document_purge.purge_source_documents(user_id=alice, source_id=src) == (1, [])

    assert env.linked_paths(alice) == set() and env.vs.paths() == set()
    assert not env.entry_exists(entry)


def test_leftovers_wait_when_the_tombstones_fail_three_times(env):
    alice = env.user("alice")
    _open_tombstones(env, alice, 3)
    leftover = f"paperless://{uuid.uuid4()}/documents/1"
    env.entry(alice, leftover)
    env.vs.down = True

    assert document_purge.sweep_document_purges() == 0

    assert env.linked_paths(alice) == {leftover}


def test_leftovers_stop_at_the_first_store_that_does_not_answer(env):
    alice = env.user("alice")
    paths = [f"paperless://{uuid.uuid4()}/documents/{n}" for n in range(2)]
    for path in paths:
        env.entry(alice, path)
    env.vs.down = True

    document_purge.sweep_document_purges()

    assert len(env.linked_paths(alice)) == 1


def test_only_household_points_of_a_retracted_entry_go(env):
    alice = env.user("alice")
    entry = str(uuid.uuid4())
    for scope in ("shared", "personal"):
        env.entry_point(alice, str(uuid.uuid4()), published_from=entry, scope=scope)

    assert document_purge._run_qdrant_entity_arm(alice, [], [entry]) == (True, [])

    left = [p["payload"]["scope"] for p in env.vs._collections["entities"]]
    assert left == ["personal"]


# ── text that no record names ────────────────────────────────────────────────


def _gone_path(number: int = 1) -> str:
    return f"paperless://{uuid.uuid4()}/documents/{number}"


def test_a_partly_blocked_restore_goes_with_its_source(env, monkeypatch):
    from services import ingest

    alice = env.user("alice")
    src = env.source(alice)
    path = env.paperless(alice, src, 1, library=False, points=False)
    # deleted by the upstream check, then listed by Paperless again
    env.ms.execute(
        "UPDATE external_documents SET purged_at = NOW(), removed_upstream_at = NOW() "
        "WHERE user_id = %s",
        (alice,),
    )
    real = ingest._ingest_chunked_text
    monkeypatch.setattr(ingest, "_ingest_chunked_text", lambda **kw: (real(**kw)[0], 1))
    monkeypatch.setattr("services.entities.extract_entities", lambda *a, **k: [])
    _ingest("paperless", alice, src, 1)
    assert env.vs.paths() == {path}

    _remove(alice, src)
    document_purge.sweep_document_purges()

    assert env.vs.paths() == set()


@pytest.mark.parametrize("kind", ["paperless", "attachment"])
def test_a_first_read_that_stops_after_a_point_goes_with_its_source(env, monkeypatch, kind):
    alice = env.user("alice")
    src = env.source(alice, "paperless" if kind == "paperless" else "imap")
    upsert = env.vs.upsert
    calls: list[int] = []

    def second_fails(*a, **k):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("qdrant unreachable")
        upsert(*a, **k)

    with monkeypatch.context() as broken:
        broken.setattr(env.vs, "upsert", second_fails)
        with pytest.raises(RuntimeError, match="qdrant unreachable"):
            _ingest(kind, alice, src, 1, content="A letter about the roof. " * 2000)
    assert len(env.vs.paths()) == 1

    _remove(alice, src)
    document_purge.sweep_document_purges()

    assert env.vs.paths() == set()


def test_a_ledger_only_document_that_fails_twice_goes_in_the_sweep(env, monkeypatch):
    from services import external_document_index

    alice = env.user("alice")
    src = env.source(alice)
    path = env.paperless(alice, src, 1, library=False)

    with monkeypatch.context() as broken:

        def record(**kw):
            raise RuntimeError("database gone")

        broken.setattr(external_document_index, "record", record)
        _remove(alice, src)
    assert not _source_exists(env, src) and env.vs.paths() == {path}

    assert document_purge.sweep_document_purges() == 1
    assert env.vs.paths() == set()


def test_the_look_at_the_index_leaves_alone_what_should_stay(env):
    alice = env.user("alice")
    live = env.paperless(alice, env.source(alice), 1, library=False)
    nobody, theirs = f"lum1170-nobody-{env.sfx}", _gone_path()
    env.point(nobody, theirs)
    listed = _gone_path()
    _doc(env.ms, alice, listed)
    env.point(alice, listed)
    # an ordinary file, in a folder that happens to be named like a source id
    upload = f"/data/{uuid.uuid4()}/letter.txt"
    env.point(alice, upload)
    unreadable = "paperless://not-an-id/documents/1"
    env.point(alice, unreadable)
    linked = "email-attachment://not-an-id/sig/0"
    entry = env.entry(alice, linked)
    deleting = _gone_path()
    env.point(alice, deleting)
    document_purge.purge_document(
        user_id=alice, document_id=_doc(env.ms, alice, deleting), stores=False
    )
    left = _gone_path()
    env.point(alice, left)

    assert document_purge.sweep_document_purges() == 1

    assert env.vs.paths() == {live, theirs, listed, upload, unreadable, deleting}
    assert env.entry_exists(entry) and env.linked_paths(alice) == {linked}
    assert env.file_id(alice, listed) is not None
    assert {t["file_path"] for t in env.tombstones(alice)} == {deleting, left}


def test_another_members_row_and_tombstone_keep_nothing_of_mine(env):
    alice, bob = env.user("alice"), env.user("bob")
    path = _gone_path()
    env.point(alice, path)
    document_purge.purge_document(user_id=bob, document_id=_doc(env.ms, bob, path), stores=False)
    _doc(env.ms, bob, path)

    assert document_purge.sweep_document_purges() == 1

    assert env.vs.paths() == set()


def test_a_point_written_after_its_search_part_was_done_is_found(env):
    alice = env.user("alice")
    path = _gone_path()
    document_purge.purge_document(
        user_id=alice, document_id=_doc(env.ms, alice, path), stores=False
    )
    # the graph store has not answered yet
    env.ms.execute("UPDATE purged_documents SET qdrant_deleted = TRUE WHERE user_id = %s", (alice,))
    env.point(alice, path)

    assert document_purge.sweep_document_purges() == 1

    assert env.vs.paths() == set()


def test_the_index_is_looked_at_once_after_a_start(env):
    document_purge.sweep_document_purges()
    document_purge.sweep_document_purges()

    assert env.vs.scans == 1


def test_a_look_that_fails_or_finds_something_is_repeated(env):
    alice = env.user("alice")
    env.vs.down = True
    document_purge.sweep_document_purges()
    env.vs.down = False
    env.point(alice, _gone_path())

    assert document_purge.sweep_document_purges() == 1
    document_purge.sweep_document_purges()
    document_purge.sweep_document_purges()

    assert env.vs.scans == 3


def test_a_look_that_fails_is_logged_in_one_line(env, caplog):
    env.vs.down = True

    document_purge.sweep_document_purges()

    (record,) = [r for r in caplog.records if r.name == document_purge.__name__]
    assert "RuntimeError" in record.getMessage() and record.exc_info is None


@pytest.mark.parametrize("listed", [True, False])
def test_a_removal_asks_for_a_look(env, monkeypatch, listed):
    alice = env.user("alice")
    src = env.source(alice)
    document_purge.sweep_document_purges()

    if listed:
        document_purge.purge_source_documents(user_id=alice, source_id=src)
    else:
        with monkeypatch.context() as broken:

            def fetch_all(sql, params=None):
                raise RuntimeError("database gone")

            broken.setattr(env.ms, "fetch_all", fetch_all)
            with pytest.raises(RuntimeError):
                document_purge.purge_source_documents(user_id=alice, source_id=src)
    document_purge.sweep_document_purges()

    assert env.vs.scans == 2


def test_a_removal_during_a_look_asks_for_another(env, monkeypatch):
    alice = env.user("alice")
    src = env.source(alice)
    real = env.vs.iter_points

    def remove_meanwhile(name, **kw):
        if env.vs.scans == 0:
            document_purge.purge_source_documents(user_id=alice, source_id=src)
        return real(name, **kw)

    monkeypatch.setattr(env.vs, "iter_points", remove_meanwhile)

    document_purge.sweep_document_purges()
    document_purge.sweep_document_purges()

    assert env.vs.scans == 2


def test_a_source_check_that_fails_asks_for_a_look(env, monkeypatch):
    alice = env.user("alice")
    document_purge.sweep_document_purges()

    with monkeypatch.context() as broken:

        def fetch_one(sql, params=None):
            raise RuntimeError("database gone")

        broken.setattr(env.ms, "fetch_one", fetch_one)
        assert document_purge.source_removed(alice, str(uuid.uuid4())) is False
    document_purge.sweep_document_purges()

    assert env.vs.scans == 2


@pytest.mark.parametrize("how", ["raises", "database part fails"])
def test_a_late_deletion_that_fails_asks_for_a_look(env, monkeypatch, how):
    from services.memory_purge import PurgeResult

    alice = env.user("alice")
    document_purge.sweep_document_purges()

    def purge(user_id, path):
        if how == "raises":
            raise RuntimeError("database gone")
        return PurgeResult()

    monkeypatch.setattr(document_purge, "_purge_external", purge)
    document_purge.forget_if_source_removed(
        user_id=alice, source_id=str(uuid.uuid4()), logical_path=_gone_path()
    )
    document_purge.sweep_document_purges()

    assert env.vs.scans == 2


def test_more_than_one_passes_worth_goes_on_in_the_next(env, monkeypatch):
    monkeypatch.setattr(document_purge, "_SWEEP_LEFTOVERS", 1)
    alice = env.user("alice")
    env.entry(alice, _gone_path())  # one known by its link, one by its point
    env.point(alice, _gone_path())

    assert document_purge.sweep_document_purges() == 1
    assert document_purge.sweep_document_purges() == 1

    assert env.vs.paths() == set()


def test_a_document_that_keeps_failing_gets_one_tombstone(env, monkeypatch):
    alice = env.user("alice")
    # sorted first, so it is the one a pass stops at
    bad = f"email-attachment://{uuid.uuid4()}/sig/0"
    good = _gone_path()
    env.point(alice, bad)
    env.point(alice, good)
    delete_where = env.vs.delete_where

    def fail_for_bad(collection, filter):  # noqa: A002 - the port's name
        if any(c["match"].get("value") == bad for c in filter["must"]):
            raise RuntimeError("qdrant unreachable")
        delete_where(collection, filter)

    monkeypatch.setattr(env.vs, "delete_where", fail_for_bad)

    for _ in range(3):
        env.age_tombstones(alice)
        document_purge.sweep_document_purges()

    assert env.vs.paths() == {bad}
    assert [t["file_path"] for t in env.tombstones(alice, open_only=True)] == [bad]
    assert len(env.tombstones(alice)) == 2


def test_the_sweep_goes_on_when_the_look_fails(env, monkeypatch):
    alice = env.user("alice")
    _open_tombstones(env, alice, 1)
    env.entry(alice, _gone_path())

    def fail(name, **kw):
        raise RuntimeError("scroll failed")

    monkeypatch.setattr(env.vs, "iter_points", fail)

    assert document_purge.sweep_document_purges() == 2


def test_a_store_that_cannot_be_read_through_is_not_looked_at(env, monkeypatch, caplog):
    monkeypatch.setitem(config._instances, "vector_store", MockVectorStore())

    assert document_purge.sweep_document_purges() == 0

    assert [r for r in caplog.records if r.name == document_purge.__name__] == []


def test_the_look_works_on_a_real_qdrant(env, monkeypatch):
    from adapters.qdrant_store import QdrantStore

    try:
        vs = QdrantStore(url=os.environ.get("QDRANT_URL", "http://qdrant:6333"))
        vs.create_collection("documents", 768)
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Qdrant")
    monkeypatch.setitem(config._instances, "vector_store", vs)
    alice = env.user("alice")
    left = _gone_path()
    live = env.paperless(alice, env.source(alice), 1, library=False, points=False)
    ids = {path: str(uuid.uuid4()) for path in (left, live)}
    for path, point_id in ids.items():
        payload = {"user_id": alice, "file_path": path, "scope": "personal"}
        vs.upsert("documents", point_id, [1.0] + [0.0] * 767, payload)

    try:
        document_purge.sweep_document_purges()

        kept = vs.retrieve_payloads("documents", list(ids.values()), payload_fields=["file_path"])
        assert list(kept) == [ids[live]]
    finally:
        for point_id in ids.values():
            vs.delete("documents", point_id)


# ── an entry deleted while its search point is written ───────────────────────


def _learn(name: str, owner: str) -> list[str]:
    from models.entities import ExtractedEntity

    from services import entities

    return entities.store_entities(
        [ExtractedEntity(name=name, entity_type="PERSON")],
        f"/data/{owner}.txt",
        "DOCUMENT",
        owner,
        skip_quality_gate=True,
        raise_on_error=True,
    )


@pytest.fixture
def created(monkeypatch):
    fired: list[str] = []
    monkeypatch.setattr(hooks, "fire_background", lambda event, **kw: fired.append(kw["entity_id"]))
    return fired


def _delete_entry(env, entity_id) -> None:
    env.ms.execute("DELETE FROM entity_relations WHERE source_id = %s", (entity_id,))
    env.ms.execute("DELETE FROM entities WHERE entity_id = %s", (entity_id,))


def test_an_entry_deleted_just_before_its_point_is_written_leaves_none(env, monkeypatch, created):
    alice = env.user("alice")
    upsert = env.vs.upsert

    def deleted_first(collection, id, vector, payload):  # noqa: A002
        _delete_entry(env, payload["entity_id"])
        upsert(collection, id, vector, payload)

    monkeypatch.setattr(env.vs, "upsert", deleted_first)

    assert len(_learn("Roofer", alice)) == 1

    assert _entry_points(env) == 0
    assert created == []


def test_an_entry_deleted_while_embedded_leaves_the_new_ones_point(env, monkeypatch, created):
    from services import entities

    alice = env.user("alice")
    newer = str(uuid.uuid4())

    class _Embedder(MockEmbedder):
        def embed(self, text):
            (row,) = env.ms.fetch_all("SELECT entity_id FROM entities WHERE user_id = %s", (alice,))
            _delete_entry(env, row["entity_id"])
            # A new entry of the same name writes its point first, under the same id.
            point_id, _, payload = entities.personal_entity_point(
                entity_id=newer,
                point_name="Roofer",
                name="Roofer",
                entity_type="PERSON",
                aliases=[],
                context_tags=[],
                user_id=alice,
            )
            env.vs.upsert("entities", point_id, [0.0], payload)
            return super().embed(text)

    monkeypatch.setitem(config._instances, "embedder", _Embedder())

    _learn("Roofer", alice)

    assert [p["payload"]["entity_id"] for p in env.vs._collections["entities"]] == [newer]
    assert created == []


def test_only_the_gone_entrys_points_go_not_the_point_id(env, monkeypatch, created):
    alice = env.user("alice")
    upsert = env.vs.upsert
    newer = str(uuid.uuid4())

    def replaced(collection, id, vector, payload):  # noqa: A002
        upsert(collection, id, vector, payload)
        _delete_entry(env, payload["entity_id"])
        # the new entry of the same name takes the same point id
        upsert(collection, id, vector, {**payload, "entity_id": newer})

    monkeypatch.setattr(env.vs, "upsert", replaced)

    _learn("Roofer", alice)

    assert [p["payload"]["entity_id"] for p in env.vs._collections["entities"]] == [newer]
    assert created == []


def test_a_gone_entrys_point_goes_when_the_first_try_fails(env, monkeypatch, created):
    alice = env.user("alice")
    upsert, delete_where = env.vs.upsert, env.vs.delete_where
    tries: list[str] = []

    def deleted_after(collection, id, vector, payload):  # noqa: A002
        upsert(collection, id, vector, payload)
        _delete_entry(env, payload["entity_id"])

    def first_fails(collection, filter):  # noqa: A002 - the port's name
        tries.append(collection)
        if len(tries) == 1:
            raise RuntimeError("qdrant unreachable")
        delete_where(collection, filter)

    monkeypatch.setattr(env.vs, "upsert", deleted_after)
    monkeypatch.setattr(env.vs, "delete_where", first_fails)

    _learn("Roofer", alice)

    assert _entry_points(env) == 0
    assert created == []


@pytest.mark.parametrize("answer", ["raises", "no row"])
def test_an_entry_check_without_a_clear_yes_keeps_the_point(env, monkeypatch, created, answer):
    alice = env.user("alice")
    real = env.ms.fetch_one

    def fetch_one(sql, params=None):
        if "AS gone" in sql:
            if answer == "raises":
                raise RuntimeError("database gone")
            return None
        return real(sql, params)

    monkeypatch.setattr(env.ms, "fetch_one", fetch_one)

    (entry,) = _learn("Roofer", alice)

    assert env.entry_exists(entry) and env.linked_paths(alice) == {f"/data/{alice}.txt"}
    assert _entry_points(env) == 1 and created == [entry]


def test_a_gone_entrys_point_that_cannot_be_deleted_does_not_fail_the_read(
    env, monkeypatch, created
):
    alice = env.user("alice")
    upsert = env.vs.upsert

    def deleted_and_down(collection, id, vector, payload):  # noqa: A002
        upsert(collection, id, vector, payload)
        _delete_entry(env, payload["entity_id"])
        env.vs.down = True

    monkeypatch.setattr(env.vs, "upsert", deleted_and_down)

    assert len(_learn("Roofer", alice)) == 1
    assert created == []
