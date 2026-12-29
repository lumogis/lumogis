# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A document deleted while it is read leaves nothing (LUM-969).

Real Postgres; the in-memory vector store of the source-removal suite, which fails the way
Qdrant does (by raising). The model is faked.
"""

# ruff: noqa: F811  (fixtures imported from other suites are used as test parameters)

from __future__ import annotations

import os
import threading
import uuid
from pathlib import Path

import pytest
from models.entities import ExtractedEntity
from psycopg2.errors import ForeignKeyViolation
from tests.conftest import MockEmbedder
from tests.helpers.ingest_harness import _Scanner
from tests.integration._kg_live import _chat
from tests.integration._kg_live import _doc
from tests.integration._kg_live import _rel
from tests.integration._kg_live import live_pg  # noqa: F401 - fixture
from tests.integration.test_source_removal_live import env  # noqa: F401 - fixture

import config
from services import document_purge
from services import entities as entity_service
from services import entity_deletions
from services import inbox_look
from services import ingest

WATERMARK = "2026-01-01T00:00:00Z"
LATER = "2026-02-01T00:00:00Z"
NAMES = ("Ada Lovelace", "Grace Hopper")


class Reads:
    """The model and the stores, as a read sees them."""

    def __init__(self, env, folder: Path):
        self.env, self.folder = env, folder
        self.on_extract = lambda: None  # while the model reads names
        self.on_entry = lambda: None  # while an entry is stored
        self.on_embed = lambda: None  # while the text is embedded

    def extract(self, text, **_):
        self.on_extract()
        return [ExtractedEntity(name=n, entity_type="PERSON") for n in NAMES]

    def file(self, text="Ada Lovelace wrote to Grace Hopper.") -> str:
        path = self.folder / f"{uuid.uuid4().hex}.txt"
        path.write_text(text, encoding="utf-8")
        return str(path)


@pytest.fixture
def reads(env, tmp_path, monkeypatch):
    r = Reads(env, tmp_path.resolve())

    class _Embedder(MockEmbedder):
        def embed(self, text):
            r.on_entry()
            return super().embed(text)

        def embed_batch(self, texts):
            r.on_embed()
            return super().embed_batch(texts)

    monkeypatch.setitem(config._instances, "embedder", _Embedder())
    monkeypatch.setattr(config, "get_injection_scanner", lambda: _Scanner())
    monkeypatch.setattr(config, "get_graph_mode", lambda: "disabled")
    monkeypatch.setattr(
        config, "get_extractors", lambda: {".txt": lambda p: Path(p).read_text(encoding="utf-8")}
    )
    monkeypatch.setattr("services.entities.extract_entities", r.extract)
    return r


# ── what is left ─────────────────────────────────────────────────────────────


def _record(env, owner: str, path: str) -> None:
    """The deletion record of a finished deletion."""
    env.ms.execute(
        "INSERT INTO purged_documents (user_id, document_id, file_path, chunk_count, "
        "qdrant_deleted, graph_deleted, qdrant_entities_deleted, resolved_at) "
        "VALUES (%s, %s, %s, 1, TRUE, TRUE, TRUE, NOW())",
        (owner, uuid.uuid4().int % 10**8, path),
    )


def _gone(env, owner: str) -> str:
    path = f"/lib/{uuid.uuid4().hex}.md"
    _record(env, owner, path)
    return path


def _entry_points_of(env, entry: str) -> int:
    return env.vs.count_where(
        "entities", {"must": [{"key": "entity_id", "match": {"value": entry}}]}
    )


def _entries(env, owner: str) -> list:
    return env.ms.fetch_all(
        "SELECT name FROM entities WHERE user_id = %s AND scope = 'personal'", (owner,)
    )


def _points(env, owner: str, collection="documents") -> list:
    return [
        p for p in env.vs._collections.get(collection, []) if p["payload"].get("user_id") == owner
    ]


def _nothing_left(env, owner: str) -> None:
    assert env.linked_paths(owner) == set()
    assert _entries(env, owner) == []
    assert _points(env, owner) == [] and _points(env, owner, "entities") == []
    assert env.ms.fetch_all("SELECT 1 AS x FROM file_index WHERE user_id = %s", (owner,)) == []


def _delete(env, owner: str, path: str):
    """As the member does, once, while something else is running."""
    done: list[bool] = []

    def now():
        if not done:
            done.append(True)
            doc = env.file_id(owner, path)
            assert not document_purge.purge_document(user_id=owner, document_id=doc).partial

    now.done = done
    return now


# ── the sweep ────────────────────────────────────────────────────────────────


def test_the_sweep_removes_a_link_to_a_deleted_document_and_its_entry(env):
    alice = env.user("alice")
    path = _gone(env, alice)
    entry = env.entry(alice, path)

    document_purge.sweep_document_purges()

    assert path not in env.linked_paths(alice)
    assert not env.entry_exists(entry)
    assert _entry_points_of(env, entry) == 0


@pytest.mark.parametrize(
    "why", ["document", "note", "chat", "memory", "typed link", "edited", "household copy"]
)
def test_an_entry_something_else_holds_stays_without_the_link(env, why):
    alice = env.user("alice")
    path = _gone(env, alice)
    entry = env.entry(alice, path)
    other = None
    if why == "document":
        other = f"/lib/{uuid.uuid4().hex}.md"
        _doc(env.ms, alice, other)
        _rel(env.ms, alice, entry, other)
    elif why in ("note", "memory"):
        other = str(uuid.uuid4())
        _rel(env.ms, alice, entry, other, etype=why.upper())
    elif why == "chat":
        other = _chat(env.ms, alice, "s")
        _rel(env.ms, alice, entry, other, etype="SESSION")
    elif why == "typed link":
        friend = env.entry(alice)
        env.ms.execute(
            "INSERT INTO entity_edges (id, user_id, src_entity_id, dst_entity_id, relation_type) "
            "VALUES (%s, %s, %s, %s, 'KNOWS')",
            (str(uuid.uuid4()), alice, friend, entry),
        )
    elif why == "edited":
        env.ms.execute("UPDATE entities SET version = 2 WHERE entity_id = %s", (entry,))
    else:
        copy = env.household_copy(alice, entry, "user")

    document_purge.sweep_document_purges()

    assert env.entry_exists(entry)
    assert env.linked_paths(alice) == ({other} if other else set())
    assert _entry_points_of(env, entry) == 1
    if why == "household copy":
        assert env.entry_exists(copy)


def test_an_entry_only_two_deleted_documents_named_goes(env):
    alice = env.user("alice")
    first, second = _gone(env, alice), _gone(env, alice)
    entry = env.entry(alice, first, second)

    document_purge.sweep_document_purges()

    assert env.linked_paths(alice) == set()
    assert not env.entry_exists(entry)


def test_the_sweep_leaves_everything_that_still_has_a_document(env):
    alice, gone_member = env.user("alice"), env.user("gone")
    src = env.source(alice)
    living = f"/lib/{uuid.uuid4().hex}.md"
    _doc(env.ms, alice, living)
    paperless = env.paperless(alice, src, 1, library=False)
    mail = env.attachment(alice, src, 0, library=False)
    for path in (living, paperless, mail):
        _record(env, alice, path)
    never_deleted = f"/lib/{uuid.uuid4().hex}.md"  # as a partly blocked file
    kept = f"/lib/{uuid.uuid4().hex}.md"
    _record(env, gone_member, kept)
    entries = [env.entry(alice, p) for p in (living, paperless, mail, never_deleted)]
    theirs = env.entry(gone_member, kept)
    env.ms.execute("DELETE FROM users WHERE id = %s", (gone_member,))

    document_purge.sweep_document_purges()

    assert env.linked_paths(alice) == {living, paperless, mail, never_deleted}
    assert env.linked_paths(gone_member) == {kept}
    assert all(env.entry_exists(e) for e in [*entries, theirs])


def test_the_same_path_of_another_member_stays(env):
    alice, bob = env.user("alice"), env.user("bob")
    path = _gone(env, alice)
    mine = env.entry(alice, path)
    theirs = env.entry(bob, path)

    document_purge.sweep_document_purges()

    assert not env.entry_exists(mine)
    assert env.entry_exists(theirs) and env.linked_paths(bob) == {path}


def test_a_path_uploaded_again_is_left_alone(env):
    alice = env.user("alice")
    path = _gone(env, alice)
    _doc(env.ms, alice, path)
    entry = env.entry(alice, path)

    document_purge.sweep_document_purges()

    assert env.entry_exists(entry) and env.linked_paths(alice) == {path}


def test_one_path_that_fails_does_not_stop_the_others(env, monkeypatch, caplog):
    alice = env.user("alice")
    bad, good = sorted([_gone(env, alice), _gone(env, alice)])
    entries = {p: env.entry(alice, p) for p in (bad, good)}
    real = entity_service.orphan_entry_ids

    def fails_on_bad(ms, **kwargs):
        if kwargs["evidence_id"] == bad:
            raise RuntimeError(f"boom {bad}")
        return real(ms, **kwargs)

    monkeypatch.setattr(entity_service, "orphan_entry_ids", fails_on_bad)
    document_purge.sweep_document_purges()

    assert env.linked_paths(alice) == {bad} and not env.entry_exists(entries[good])
    assert bad not in caplog.text

    monkeypatch.setattr(entity_service, "orphan_entry_ids", real)
    document_purge.sweep_document_purges()
    assert env.linked_paths(alice) == set() and not env.entry_exists(entries[bad])


def test_with_qdrant_down_the_links_go_and_the_points_later(env):
    alice = env.user("alice")
    path = _gone(env, alice)
    entry = env.entry(alice, path)
    env.vs.down = True

    document_purge.sweep_document_purges()

    assert env.linked_paths(alice) == set() and not env.entry_exists(entry)
    assert _entry_points_of(env, entry) == 1

    env.vs.down = False
    env.ms.execute(
        "UPDATE entity_deletions SET deleted_at = NOW() - INTERVAL '1 hour' WHERE user_id = %s",
        (alice,),
    )
    entity_deletions.sweep_entity_deletions()
    assert _entry_points_of(env, entry) == 0


def test_a_second_sweep_finds_nothing(env):
    alice = env.user("alice")
    env.entry(alice, _gone(env, alice))

    assert document_purge._sweep_leftover_links() >= 1
    assert document_purge._sweep_leftover_links() == 0


# ── the check after a read ───────────────────────────────────────────────────


def test_the_check_leaves_a_living_document_and_clears_a_missing_one(env):
    alice = env.user("alice")
    path = f"/lib/{uuid.uuid4().hex}.md"
    doc = _doc(env.ms, alice, path)
    env.point(alice, path)
    entry = env.entry(alice, path)

    assert not document_purge.finish_if_deleted(user_id=alice, document_id=doc, logical_path=path)
    assert env.linked_paths(alice) == {path} and env.vs.paths() == {path}

    env.ms.execute("DELETE FROM file_index WHERE id = %s", (doc,))  # no deletion record
    assert document_purge.finish_if_deleted(user_id=alice, document_id=doc, logical_path=path)
    assert env.linked_paths(alice) == set() and env.vs.paths() == set()
    assert not env.entry_exists(entry)


def test_an_upload_deleted_while_the_model_reads_names_leaves_nothing(env, reads):
    alice = env.user("alice")
    path = reads.file()
    reads.on_extract = delete = _delete(env, alice, path)

    ingest.ingest_file(path, user_id=alice)

    assert delete.done
    _nothing_left(env, alice)
    (record,) = env.tombstones(alice)
    assert record["resolved_at"] is not None


def test_a_paperless_document_deleted_while_the_model_reads_names_leaves_nothing(env, reads):
    alice = env.user("alice")
    src = env.source(alice)
    path = f"paperless://{src}/documents/1"
    reads.on_extract = delete = _delete(env, alice, path)

    _paperless(alice, src, "Ada Lovelace wrote.")

    assert delete.done
    _nothing_left(env, alice)
    (record,) = env.tombstones(alice)
    assert record["resolved_at"] is not None


def _paperless(owner: str, source: str, content: str, watermark: str = WATERMARK):
    return ingest.ingest_external_document(
        user_id=owner,
        source_id=source,
        external_kind="paperless",
        external_document_id="1",
        content=content,
        poll_watermark=watermark,
        stored_source_poll_cursor=None,
    )


@pytest.mark.parametrize("kind", ["paperless", "attachment"])
def test_an_emptied_document_of_a_source_keeps_no_links(env, reads, kind):
    alice = env.user("alice")
    src = env.source(alice, "paperless" if kind == "paperless" else "imap")

    def read(content: str, watermark: str) -> None:
        if kind == "paperless":
            _paperless(alice, src, content, watermark)
            return
        ingest.ingest_email_attachment(
            user_id=alice,
            source_id=src,
            signal_id="11111111-2222-3333-4444-555555555555",
            part_index=1,
            filename="ada.txt",
            content=content,
            prior_chunk_count=1,
        )

    read("Ada Lovelace wrote.", WATERMARK)
    assert len(env.linked_paths(alice)) == 1
    read("", LATER)
    assert env.linked_paths(alice) == set() and _points(env, alice) == []


def test_a_delete_between_two_entries_leaves_nothing(env, reads):
    alice = env.user("alice")
    path = reads.file()
    reads.on_entry = delete = _delete(env, alice, path)

    ingest.ingest_file(path, user_id=alice)

    assert delete.done
    _nothing_left(env, alice)


def test_a_reread_deleted_while_embedding_stays_deleted(env, reads):
    alice = env.user("alice")
    path = reads.file()
    ingest.ingest_file(path, user_id=alice)
    env.ms.execute(
        "UPDATE file_index SET source_mtime_ns = 11, source_size = 22 WHERE user_id = %s",
        (alice,),
    )
    reads.on_embed = delete = _delete(env, alice, path)

    result = ingest.ingest_file(path, user_id=alice, force=True)

    assert delete.done and result.skipped
    _nothing_left(env, alice)
    (record,) = env.tombstones(alice)
    assert (record["source_mtime_ns"], record["source_size"]) == (11, 22)


def test_a_paperless_reread_deleted_while_embedding_stays_deleted(env, reads):
    alice = env.user("alice")
    src = env.source(alice)
    path = f"paperless://{src}/documents/1"
    _paperless(alice, src, "first words")
    reads.on_embed = delete = _delete(env, alice, path)

    result = _paperless(alice, src, "second words", LATER)

    assert delete.done and result.skipped and result.advance_external_poll_cursor
    _nothing_left(env, alice)
    cursor = env.ms.fetch_one("SELECT poll_cursor FROM sources WHERE id::text = %s", (src,))
    assert cursor["poll_cursor"] == LATER


@pytest.mark.parametrize("fails", ["embedder", "store after a write"])
def test_a_deleted_reread_that_then_fails_leaves_no_text(env, reads, monkeypatch, fails):
    alice = env.user("alice")
    path = reads.file()
    ingest.ingest_file(path, user_id=alice)
    delete = _delete(env, alice, path)

    def delete_then_fail():
        delete()
        raise RuntimeError("went away")

    if fails == "embedder":
        reads.on_embed = delete_then_fail
    else:
        upsert = env.vs.upsert

        def upsert_then_fail(collection, *args, **kwargs):
            upsert(collection, *args, **kwargs)
            if collection == "documents":
                delete_then_fail()

        monkeypatch.setattr(env.vs, "upsert", upsert_then_fail)

    with pytest.raises(RuntimeError):
        ingest.ingest_file(path, user_id=alice, force=True)

    _nothing_left(env, alice)


def test_qdrant_down_during_the_clean_up_is_finished_by_the_sweep(env, reads):
    alice = env.user("alice")
    path = reads.file()
    ingest.ingest_file(path, user_id=alice)
    delete = _delete(env, alice, path)

    def delete_then_lose_qdrant():
        delete()
        env.vs.down = True  # the re-read can still write; nothing can be deleted

    reads.on_embed = delete_then_lose_qdrant
    assert ingest.ingest_file(path, user_id=alice, force=True).skipped

    (record,) = env.tombstones(alice, open_only=True)
    assert not record["qdrant_deleted"] and _points(env, alice) != []

    env.vs.down = False
    env.age_tombstones(alice)
    document_purge.sweep_document_purges()
    assert _points(env, alice) == []
    assert env.tombstones(alice, open_only=True) == []


def test_a_partly_blocked_reread_deleted_meanwhile_leaves_nothing(env, reads, monkeypatch):
    alice = env.user("alice")
    path = reads.file()
    ingest.ingest_file(path, user_id=alice)
    real = ingest._ingest_chunked_text
    monkeypatch.setattr(ingest, "_ingest_chunked_text", lambda **k: (real(**k)[0], 1))
    reads.on_extract = delete = _delete(env, alice, path)

    ingest.ingest_file(path, user_id=alice, force=True)

    assert delete.done
    _nothing_left(env, alice)


def test_an_ordinary_read_and_reread_keep_id_names_and_shared_copy(env, reads):
    alice = env.user("alice")
    path = reads.file()
    ingest.ingest_file(path, user_id=alice)
    doc = env.file_id(alice, path)
    _doc(env.ms, alice, path, scope="shared", published_from=doc)
    names = sorted(r["name"] for r in _entries(env, alice))

    result = ingest.ingest_file(path, user_id=alice, force=True)

    assert not result.skipped and env.file_id(alice, path) == doc
    assert names == sorted(NAMES) == sorted(r["name"] for r in _entries(env, alice))
    assert env.linked_paths(alice) == {path} and _points(env, alice) != []
    assert env.ms.fetch_one("SELECT 1 AS x FROM file_index WHERE published_from = %s", (doc,))
    assert env.tombstones(alice) == []


def test_an_inbox_file_deleted_while_its_read_waits_stays_deleted(env, reads, monkeypatch):
    alice = env.user("alice")
    inbox = reads.folder / "workspace" / "inbox"
    inbox.mkdir(parents=True)
    monkeypatch.setenv("WORKSPACE_PATH", str(inbox.parent))
    monkeypatch.setenv("LUMOGIS_INBOX_PATH", str(inbox))
    monkeypatch.setenv("INBOX_OWNER_USER_ID", alice)
    monkeypatch.setenv("LUMOGIS_INBOX_STABILITY_DELAY_MS", "500")
    path = inbox / "plan.txt"
    path.write_text("old words", encoding="utf-8")
    inbox_look.reset()
    inbox_look.look()
    delete = _delete(env, alice, str(path))

    def delete_while_waiting(p, **_):
        delete()
        return True

    monkeypatch.setattr(ingest, "wait_for_stable_file", delete_while_waiting)
    embedded: list[bool] = []
    reads.on_embed = lambda: embedded.append(True)
    path.write_text("new words, a second version", encoding="utf-8")
    inbox_look.look()

    assert delete.done and os.path.exists(path)
    _nothing_left(env, alice)
    # Nothing was read: not a new document that then had to be deleted again.
    assert embedded == [] and len(env.tombstones(alice)) == 1
    inbox_look.reset()


@pytest.mark.parametrize("when", ["on_embed", "on_extract"])
def test_a_member_erased_during_a_reread_keeps_what_the_household_has(env, reads, when):
    alice = env.user("alice")
    path = reads.file()
    ingest.ingest_file(path, user_id=alice)
    doc = env.file_id(alice, path)
    shared = _doc(env.ms, alice, path, scope="shared", published_from=doc)

    erased: list[bool] = []

    def erase():
        # As an erasure does it: the kept copy becomes its own source.
        env.point(alice, path, scope="shared", published_from=shared)
        env.ms.execute("UPDATE file_index SET published_from = id WHERE id = %s", (shared,))
        env.ms.execute("DELETE FROM file_index WHERE id = %s", (doc,))
        env.ms.execute("DELETE FROM users WHERE id = %s", (alice,))
        erased.append(True)

    setattr(reads, when, erase)

    ingest.ingest_file(path, user_id=alice, force=True)

    assert erased and env.file_id(alice, path) is None
    assert env.ms.fetch_one("SELECT 1 AS x FROM file_index WHERE id = %s", (shared,))
    assert any(p["payload"]["scope"] == "shared" for p in _points(env, alice))
    assert env.linked_paths(alice) == {path}


@pytest.mark.parametrize("words", ["second words", ""])
def test_a_member_erased_during_a_paperless_reread_keeps_the_shared_text(
    env, reads, monkeypatch, words
):
    alice = env.user("alice")
    src = env.source(alice)
    path = f"paperless://{src}/documents/1"
    _paperless(alice, src, "first words")
    doc = env.file_id(alice, path)

    def erase(*_a):
        env.point(alice, path, scope="shared", published_from=doc)
        env.ms.execute("DELETE FROM file_index WHERE id = %s", (doc,))
        env.ms.execute("DELETE FROM users WHERE id = %s", (alice,))

    if words:
        reads.on_embed = erase
    else:  # the new version has no text: the other place that clears the path
        monkeypatch.setattr(ingest, "chunk_elements", lambda *a: erase() or [])
    # The source went with the member; that clean-up is the erasure's own.
    monkeypatch.setattr(document_purge, "forget_if_source_removed", lambda **_: None)

    _paperless(alice, src, words, LATER)

    assert any(p["payload"]["scope"] == "shared" for p in _points(env, alice))


# ── "Read again" of a document that is deleted ───────────────────────────────


def _read_again(env, owner: str, path: str, monkeypatch, *, uploaded: bool):
    """Queue "Read again" and return a function that runs the job as the worker does."""
    import services.batch_handlers  # noqa: F401 - registers the two kinds

    from services import batch_queue
    from services import documents

    # Always set: the default, /workspace/uploads, can't be created by an ordinary user.
    uploads = Path(path).parent.parent if uploaded else Path(path).parent / "uploads"
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(uploads))
    doc = env.file_id(owner, path)
    job_id = documents.reingest_document(owner, doc, force=True).job_id
    job = env.ms.fetch_one("SELECT kind, payload FROM user_batch_jobs WHERE id = %s", (job_id,))
    env.ms.execute("UPDATE user_batch_jobs SET status = 'done' WHERE id = %s", (job_id,))
    assert job["kind"] == ("ingest_upload" if uploaded else "ingest_watch_file")
    entry = batch_queue._handlers[job["kind"]]

    def run(payload=job["payload"]):
        entry.fn(user_id=owner, payload=entry.payload_model.model_validate(payload), job_id=job_id)

    run.payload = job["payload"]
    return run


def _uploaded_or_watched(env, reads, owner: str, uploaded: bool) -> str:
    if uploaded:
        reads.folder = reads.folder / owner
        reads.folder.mkdir()
    path = reads.file()
    ingest.ingest_file(path, user_id=owner)
    return path


@pytest.mark.parametrize("uploaded", [False, True])
def test_read_again_of_a_document_deleted_while_it_waits(env, reads, monkeypatch, uploaded):
    alice = env.user("alice")
    path = _uploaded_or_watched(env, reads, alice, uploaded)
    run = _read_again(env, alice, path, monkeypatch, uploaded=uploaded)
    _delete(env, alice, path)()

    run()

    _nothing_left(env, alice)


@pytest.mark.parametrize("uploaded", [False, True])
def test_read_again_retried_after_a_deletion_and_a_failure(env, reads, monkeypatch, uploaded):
    alice = env.user("alice")
    path = _uploaded_or_watched(env, reads, alice, uploaded)
    run = _read_again(env, alice, path, monkeypatch, uploaded=uploaded)
    delete = _delete(env, alice, path)

    def delete_then_fail():
        reads.on_embed = lambda: None
        delete()
        raise RuntimeError("went away")

    reads.on_embed = delete_then_fail
    with pytest.raises(RuntimeError):
        run()

    run()  # the queue's second try

    _nothing_left(env, alice)


def test_a_read_again_job_queued_before_the_update_still_runs(env, reads, monkeypatch):
    alice = env.user("alice")
    path = _uploaded_or_watched(env, reads, alice, False)
    run = _read_again(env, alice, path, monkeypatch, uploaded=False)
    doc = env.file_id(alice, path)

    run({"path": path, "force": True})

    assert env.file_id(alice, path) == doc and env.linked_paths(alice) == {path}


# ── while a deletion is still running, and while another document is read ────


def test_a_deletion_still_running_does_not_close_what_the_check_reopened(env, monkeypatch):
    alice = env.user("alice")
    path = f"/lib/{uuid.uuid4().hex}.md"
    doc = _doc(env.ms, alice, path)
    real = document_purge._tombstone_update
    check = threading.Thread(
        target=document_purge.finish_if_deleted,
        kwargs={"user_id": alice, "document_id": doc, "logical_path": path},
    )

    def check_before_the_flags_are_written(*args):
        env.vs.down = True  # the deletion's own store work is done
        check.start()
        check.join(3)
        real(*args)

    monkeypatch.setattr(document_purge, "_tombstone_update", check_before_the_flags_are_written)

    document_purge.purge_document(user_id=alice, document_id=doc)
    check.join(30)

    (record,) = env.tombstones(alice)
    assert record["resolved_at"] is None and not record["qdrant_deleted"]


def test_a_link_to_a_living_document_made_during_the_clean_up_is_not_lost(env, monkeypatch):
    alice = env.user("alice")
    gone, living = _gone(env, alice), f"/lib/{uuid.uuid4().hex}.md"
    _doc(env.ms, alice, living)
    entry = env.entry(alice, gone)
    real = entity_service.orphan_entry_ids
    errors: list[Exception] = []

    def link():
        try:
            _rel(env.ms, alice, entry, living)
        except Exception as exc:  # noqa: BLE001 - asserted below
            errors.append(exc)

    other = threading.Thread(target=link)

    def another_read_links_it(ms, **kwargs):
        orphans = real(ms, **kwargs)
        other.start()
        other.join(2)
        return orphans

    monkeypatch.setattr(entity_service, "orphan_entry_ids", another_read_links_it)

    assert document_purge._remove_leftover_links(alice, gone)
    other.join(30)

    # It waited and was told that the entry is gone, or its link is there.
    assert living in env.linked_paths(alice) or isinstance(errors[0], ForeignKeyViolation)


# ── the two findings about the index ─────────────────────────────────────────


def test_after_an_import_the_sweep_looks_at_the_index(env, tmp_path, monkeypatch):
    from services import user_export

    alice = env.user("alice")
    monkeypatch.setattr(user_export, "_USER_EXPORT_DIR", tmp_path / "exports")
    _data, filename = user_export.export_user(alice)
    monkeypatch.setattr(document_purge, "_look_at_points", False)

    receipt = user_export.import_user(
        user_export._USER_EXPORT_DIR / alice / filename,
        f"lum969-{env.sfx}@home.lan",
        "correct-horse-battery-1",
    )
    env.users.append(receipt.new_user_id)
    scans = env.vs.scans
    document_purge.sweep_document_purges()

    assert env.vs.scans == scans + 1


def test_a_search_store_that_cannot_open_does_not_stop_the_links(env, monkeypatch):
    alice = env.user("alice")
    path = f"paperless://{uuid.uuid4()}/documents/1"  # its source is gone
    env.entry(alice, path)

    def cannot_open():
        raise RuntimeError("qdrant unreachable")

    monkeypatch.setattr(config, "get_vector_store", cannot_open)

    document_purge.sweep_document_purges()

    assert env.linked_paths(alice) == set()


def test_a_damaged_point_does_not_stop_the_look_at_the_index(env):
    alice = env.user("alice")
    good = f"paperless://{uuid.uuid4()}/documents/1"  # its source is gone
    env.point(alice, good)
    env.point(alice, f"paperless://{uuid.uuid4()}/documents/\x00")
    env.point(f"{alice}\x00", f"paperless://{uuid.uuid4()}/documents/2")

    document_purge.sweep_document_purges()

    assert good not in env.vs.paths()
