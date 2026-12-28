# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1030 — a Library document attached to a chat by id (``source = 'library'``).

Real Postgres (the scratch database of ``_chat_attachments_db``; skips, or fails under
``LUMOGIS_REQUIRE_INTEGRATION_DB=1``, without one). The vector store is a fake whose
``scroll_collection`` answers like the adapter: by owner, path and chunk window, and with
``honour_scope=False`` the way an adapter that ignored ``scope`` would.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path

import psycopg2.errors
import pytest
from auth import UserContext
from tests._chat_attachments_db import FakeVectorStore
from tests._chat_attachments_db import prepare_env
from tests._chat_attachments_db import scratch_attachments_db

import config
from services import chat_attachments as svc

ALICE = UserContext(user_id="alice")
BOB = UserContext(user_id="bob")
BIG = 1_000_000


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def env(monkeypatch, tmp_path, store):
    prepare_env(monkeypatch, tmp_path, store, inline=True)
    store.execute("TRUNCATE file_index, users, user_batch_jobs RESTART IDENTITY CASCADE")
    store.execute("INSERT INTO users (id) VALUES ('alice'), ('bob')")
    vs = FakeVectorStore()
    monkeypatch.setitem(config._instances, "vector_store", vs)
    return vs


def _doc(
    store,
    path,
    *,
    owner="alice",
    scope="personal",
    chunks=3,
    display_name=None,
    file_type=".pdf",
    published_from=None,
) -> int:
    return store.fetch_one(
        "INSERT INTO file_index (file_path, user_id, scope, chunk_count, display_name, "
        "file_type, published_from) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (path, owner, scope, chunks, display_name, file_type, published_from),
    )["id"]


def _chat(store, user="alice") -> tuple[str, str]:
    chat, msg = str(uuid.uuid4()), str(uuid.uuid4())
    store.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, title) VALUES (%s, %s, 't')",
        (chat, user),
    )
    store.execute(
        "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) "
        "VALUES (%s, %s, %s, 'user', 'q')",
        (msg, chat, user),
    )
    return chat, msg


def _message(store, chat, user="alice") -> str:
    msg = str(uuid.uuid4())
    store.execute(
        "INSERT INTO web_messages (message_id, conversation_id, user_id, role, content) "
        "VALUES (%s, %s, %s, 'user', 'q2')",
        (msg, chat, user),
    )
    return msg


def _row(store, att_id):
    return store.fetch_one("SELECT * FROM chat_attachments WHERE id = %s::uuid", (att_id,))


def _bind(store, ids, chat, msg, user="alice"):
    svc.bind_for_turn(ms=store, user_id=user, ids=ids, conversation_id=chat, user_message_id=msg)


def _current(user, ids, chat):
    return svc.load_for_turn(user_id=user, ids=ids, conversation_id=chat)


def _context(user_ctx, current, chat, path=(), max_chars=BIG):
    return svc.context_attachments(
        user_id=user_ctx.user_id,
        conversation_id=chat,
        current=current,
        path_message_ids=list(path),
        max_chars=max_chars,
        reader=user_ctx,
    )


# ── create ──────────────────────────────────────────────────────────────────────


def test_L1_create_from_library_personal_document(env, store):
    doc = _doc(store, "/u/alice/aaaa_lease.pdf")
    row = svc.create_from_library(user=ALICE, document_id=doc)
    raw = _row(store, row.id)
    assert (raw["source"], raw["document_id"], raw["status"]) == ("library", doc, "ready")
    assert raw["stored_path"] is None and raw["text"] is None and raw["filed_at"] is None
    assert raw["size_bytes"] == 0
    assert (raw["original_filename"], raw["kind"], raw["stored_suffix"]) == (
        "aaaa_lease.pdf",
        "document",
        ".pdf",
    )
    assert raw["mime_type"] == "application/pdf"


def test_L1b_create_from_library_uses_the_display_name_and_file_type(env, store):
    doc = _doc(
        store,
        "paperless://s/documents/42",
        display_name="Gas bill March",
        file_type=".pdf",
    )
    raw = _row(store, svc.create_from_library(user=ALICE, document_id=doc).id)
    assert raw["original_filename"] == "Gas bill March"
    assert raw["stored_suffix"] == ".pdf"


def test_L2_another_members_personal_document_is_not_found(env, store):
    doc = _doc(store, "/u/bob/b.pdf", owner="bob")
    with pytest.raises(svc.DocumentNotFound):
        svc.create_from_library(user=ALICE, document_id=doc)
    with pytest.raises(svc.DocumentNotFound):
        svc.create_from_library(user=ALICE, document_id=0)
    with pytest.raises(svc.DocumentNotFound):
        svc.create_from_library(user=ALICE, document_id=99_999)
    assert store.fetch_one("SELECT count(*) AS n FROM chat_attachments")["n"] == 0


def test_L2b_a_member_without_shared_access_cannot_attach_a_shared_document(env, store):
    source = _doc(store, "/u/bob/b.pdf", owner="bob")
    shared = _doc(store, "/u/bob/b.pdf", owner="bob", scope="shared", published_from=source)
    store.execute("UPDATE users SET allows_shared = FALSE WHERE id = 'alice'")
    with pytest.raises(svc.DocumentNotFound):
        svc.create_from_library(user=ALICE, document_id=shared)
    store.execute("UPDATE users SET allows_shared = TRUE WHERE id = 'alice'")
    assert svc.create_from_library(user=ALICE, document_id=shared).document_id == shared


def test_L3_a_document_without_chunks_is_not_indexed(env, store):
    doc = _doc(store, "/u/alice/a.pdf", chunks=0)
    with pytest.raises(svc.DocumentNotIndexed):
        svc.create_from_library(user=ALICE, document_id=doc)
    assert store.fetch_one("SELECT count(*) AS n FROM chat_attachments")["n"] == 0


def test_L4_library_rows_count_towards_pending_rows_not_bytes(env, store):
    doc = _doc(store, "/u/alice/a.pdf")
    for _ in range(19):
        svc.create_from_library(user=ALICE, document_id=doc)
    assert svc._pending(store, "alice") == (19, 0)
    svc.create_from_library(user=ALICE, document_id=doc)
    with pytest.raises(svc.TooManyPending):
        svc.create_from_library(user=ALICE, document_id=doc)


@pytest.mark.parametrize(
    "cols",
    [
        dict(source="library", document_id=7, size_bytes=0, stored_path="/u/a/x.txt"),
        dict(source="library", document_id=7, size_bytes=0, text="t"),
        dict(source="library", document_id=None, size_bytes=0),
        dict(source="upload", document_id=7, size_bytes=10),
        dict(source="upload", document_id=None, size_bytes=0),
        dict(source="x", document_id=None, size_bytes=10),
    ],
)
def test_L5_the_shape_check_refuses_bad_rows(env, store, cols):
    names = ", ".join(cols)
    marks = ", ".join(["%s"] * len(cols))
    with pytest.raises(psycopg2.errors.CheckViolation):
        store.execute(
            f"INSERT INTO chat_attachments (id, user_id, original_filename, stored_suffix, "
            f"mime_type, kind, status, {names}) VALUES (%s::uuid, 'alice', 'a', '.txt', "
            f"'text/plain', 'document', 'ready', {marks})",
            (str(uuid.uuid4()), *cols.values()),
        )


# ── binding, copies and the file hooks ──────────────────────────────────────────


def test_L6_binding_a_library_row_files_nothing(env, store, monkeypatch):
    from services import batch_queue

    enqueued: list = []
    monkeypatch.setattr(batch_queue, "enqueue", lambda **kw: enqueued.append(kw) or 1)
    doc = _doc(store, "/u/alice/a.pdf")
    att = svc.create_from_library(user=ALICE, document_id=doc)
    chat, msg = _chat(store)
    _bind(store, [att.id], chat, msg)
    raw = _row(store, att.id)
    assert str(raw["conversation_id"]) == chat and str(raw["message_id"]) == msg
    assert raw["filed_at"] is None and raw["ingest_job_id"] is None
    assert enqueued == []


def test_L7_copy_bound_rows_copies_the_library_columns(env, store):
    doc = _doc(store, "/u/alice/a.pdf")
    att = svc.create_from_library(user=ALICE, document_id=doc)
    chat, msg = _chat(store)
    _bind(store, [att.id], chat, msg)
    new_msg = _message(store, chat)
    copied = svc.copy_bound_rows(
        store, user_id="alice", conversation_id=chat, message_map={msg: new_msg}
    )
    copy = _row(store, copied[att.id])
    assert (copy["source"], copy["document_id"], copy["status"]) == ("library", doc, "ready")
    assert str(copy["message_id"]) == new_msg and copy["stored_path"] is None


def test_L8_the_file_hooks_never_touch_a_library_row_or_its_file(env, store, monkeypatch, tmp_path):
    folder = tmp_path / "uploads" / "alice"
    folder.mkdir(parents=True)
    library_file = folder / "aaaa_lease.pdf"
    library_file.write_text("the Library's file")
    doc = _doc(store, str(library_file))

    unlinked: list = []
    monkeypatch.setattr(Path, "unlink", lambda self, *a, **k: unlinked.append(str(self)))
    monkeypatch.setattr(
        svc,
        "_unlink_member_file",
        # ``_unlink_member_file(user, None)`` is the no-op the hooks call for a row with no path.
        lambda user, path: bool(path) and unlinked.append((user, path)) or False,
    )

    # delete_unsent: an unsent Library row goes, nothing is unlinked.
    unsent = svc.create_from_library(user=ALICE, document_id=doc)
    svc.delete_unsent("alice", unsent.id)
    assert _row(store, unsent.id) is None

    # unfiled_paths_for_conversation: a bound Library row is not deleted and names no file.
    chat, msg = _chat(store)
    bound = svc.create_from_library(user=ALICE, document_id=doc)
    _bind(store, [bound.id], chat, msg)
    with store.transaction():
        paths = svc.unfiled_paths_for_conversation(store, user_id="alice", conversation_id=chat)
    assert paths == [] and _row(store, bound.id) is not None

    # on_document_purged: the row is untouched (it reads "removed" through visibility).
    with store.transaction():
        svc.on_document_purged(store, user_id="alice", file_path=str(library_file))
    after = _row(store, bound.id)
    assert after["removed_from_library"] is False and after["document_id"] == doc

    # The sweep deletes stale unsent and unbound Library rows, and unlinks nothing.
    stale = svc.create_from_library(user=ALICE, document_id=doc)
    svc.sweep_chat_attachments(now=datetime.now(timezone.utc) + timedelta(hours=25))
    assert _row(store, stale.id) is None
    assert unlinked == []
    assert library_file.read_text() == "the Library's file"


# ── the read model ──────────────────────────────────────────────────────────────


def _sent(store, doc, *, user="alice") -> tuple[str, str, str]:
    att = svc.create_from_library(user=UserContext(user_id=user), document_id=doc)
    chat, msg = _chat(store, user)
    _bind(store, [att.id], chat, msg, user=user)
    return chat, msg, att.id


def test_L9_the_read_model_says_kept_then_removed(env, store, monkeypatch):
    doc = _doc(store, "/u/alice/a.pdf")
    chat, msg, att = _sent(store, doc)
    dto = svc.message_attachments(ALICE, chat, [msg])[msg][0]
    # Never ``not_filed``, though a Library row has no ``filed_at``.
    assert (dto.source, dto.library, dto.document_id) == ("library", "kept", doc)

    # A failing lookup reads "removed" and the read itself does not fail.
    with monkeypatch.context() as patched:
        patched.setattr(svc, "visible_documents", lambda *a, **k: 1 / 0)
        broken = svc.message_attachments(ALICE, chat, [msg])[msg][0]
    assert (broken.library, broken.document_id) == ("removed", None)

    store.execute("DELETE FROM file_index WHERE id = %s", (doc,))
    gone = svc.message_attachments(ALICE, chat, [msg])[msg][0]
    assert (gone.library, gone.document_id) == ("removed", None)


def test_L9b_unsharing_makes_the_chip_read_removed(env, store):
    source = _doc(store, "/u/bob/b.pdf", owner="bob")
    shared = _doc(store, "/u/bob/b.pdf", owner="bob", scope="shared", published_from=source)
    chat, msg, _ = _sent(store, shared)
    assert svc.message_attachments(ALICE, chat, [msg])[msg][0].library == "kept"
    store.execute("DELETE FROM file_index WHERE id = %s", (shared,))
    assert svc.message_attachments(ALICE, chat, [msg])[msg][0].library == "removed"


# ── the turn context ────────────────────────────────────────────────────────────


def test_L10_context_reads_the_documents_text_in_order(env, store):
    env.reverse = True  # the adapter may return a window in any order
    env.put("alice", "/u/alice/a.pdf", "personal", ["c0", "c1", "c2"])
    doc = _doc(store, "/u/alice/a.pdf", chunks=3)
    att = svc.create_from_library(user=ALICE, document_id=doc)
    chat = str(uuid.uuid4())

    (got,) = _context(ALICE, _current("alice", [att.id], chat), chat)
    assert got.text == "c0\n\nc1\n\nc2" and got.text_truncated is False
    assert (got.doc_file_path, got.doc_scope, got.doc_owner, got.doc_chunk_count) == (
        "/u/alice/a.pdf",
        "personal",
        "alice",
        3,
    )
    assert got.index_path == "/u/alice/a.pdf" and got.stored_path is None

    (short,) = _context(ALICE, _current("alice", [att.id], chat), chat, max_chars=5)
    assert len(short.text) == 5 and short.text_truncated is True


def test_L10b_a_reader_of_a_shared_document_reads_the_projection(env, store):
    env.honour_scope = False  # an adapter that ignores ``scope`` still must not leak
    env.put("bob", "/u/bob/b.pdf", "personal", ["PERSONAL-ONLY"])
    env.put("bob", "/u/bob/b.pdf", "shared", ["shared text"])
    source = _doc(store, "/u/bob/b.pdf", owner="bob", chunks=1)
    shared = _doc(
        store, "/u/bob/b.pdf", owner="bob", scope="shared", chunks=1, published_from=source
    )
    att = svc.create_from_library(user=ALICE, document_id=shared)
    chat = str(uuid.uuid4())
    (got,) = _context(ALICE, _current("alice", [att.id], chat), chat)
    assert got.text == "shared text"
    assert "PERSONAL-ONLY" not in got.text
    assert env.calls[-1] == {"user_id": "bob", "path": "/u/bob/b.pdf", "scope": "shared"}


def test_L11_an_earlier_library_row_on_the_path_is_offered(env, store):
    env.put("alice", "/u/alice/a.pdf", "personal", ["c0"])
    doc = _doc(store, "/u/alice/a.pdf", chunks=1)
    chat, msg_on_path = _chat(store)
    kept = svc.create_from_library(user=ALICE, document_id=doc)
    _bind(store, [kept.id], chat, msg_on_path)
    abandoned_msg = _message(store, chat)
    other = svc.create_from_library(user=ALICE, document_id=doc)
    _bind(store, [other.id], chat, abandoned_msg)

    got = _context(ALICE, [], chat, path=[msg_on_path])
    assert [a.id for a in got] == [kept.id] and got[0].text == "c0" and got[0].current is False


def test_L12_a_library_row_the_reader_cannot_see_is_dropped(env, store):
    from models.api_v1 import ChatAttachmentTurnInfo  # noqa: F401
    from routes.api_v1.chat import _attachment_turn_info

    env.put("alice", "/u/alice/a.pdf", "personal", ["c0"])
    doc = _doc(store, "/u/alice/a.pdf", chunks=1)
    chat, msg, _earlier = _sent(store, doc)
    current_row = svc.create_from_library(user=ALICE, document_id=doc)
    current = _current("alice", [current_row.id], chat)

    assert [a.id for a in _context(ALICE, current, chat, path=[msg])] == [current_row.id]
    store.execute("DELETE FROM file_index WHERE id = %s", (doc,))
    assert _context(ALICE, current, chat, path=[msg]) == []
    info = _attachment_turn_info(current, svc.ImageSelection([], 0, []), {})
    assert [i.text for i in info] == ["none"]


def test_L13_one_document_twice_in_one_message_is_refused(env, store):
    doc = _doc(store, "/u/alice/a.pdf")
    first = svc.create_from_library(user=ALICE, document_id=doc)
    second = svc.create_from_library(user=ALICE, document_id=doc)
    chat = str(uuid.uuid4())
    with pytest.raises(svc.DuplicateDocument) as ei:
        _current("alice", [first.id, second.id], chat)
    assert ei.value.ids == [second.id]

    # The same document in two separate messages binds fine.
    chat2, msg1 = _chat(store)
    msg2 = _message(store, chat2)
    _bind(store, [first.id], chat2, msg1)
    _bind(store, [second.id], chat2, msg2)


def test_L14_the_same_document_is_read_once_per_turn(env, store):
    env.put("alice", "/u/alice/a.pdf", "personal", ["c0"])
    doc = _doc(store, "/u/alice/a.pdf", chunks=1)
    chat, msg, _earlier = _sent(store, doc)
    current_row = svc.create_from_library(user=ALICE, document_id=doc)
    current = _current("alice", [current_row.id], chat)
    env.calls.clear()
    got = _context(ALICE, current, chat, path=[msg])
    assert [a.id for a in got] == [current_row.id]  # the newest (the current row) wins
    assert len(env.calls) == 1

    # Bob attaches his personal id in one message and the projection id in a later one.
    env.put("bob", "/u/bob/b.pdf", "personal", ["bob text"])
    env.put("bob", "/u/bob/b.pdf", "shared", ["bob text"])
    source = _doc(store, "/u/bob/b.pdf", owner="bob", chunks=1)
    shared = _doc(
        store, "/u/bob/b.pdf", owner="bob", scope="shared", chunks=1, published_from=source
    )
    chat_b, msg_b = _chat(store, "bob")
    first = svc.create_from_library(user=BOB, document_id=source)
    _bind(store, [first.id], chat_b, msg_b, user="bob")
    second = svc.create_from_library(user=BOB, document_id=shared)
    got_b = _context(BOB, _current("bob", [second.id], chat_b), chat_b, path=[msg_b])
    # Different copies (personal vs shared) of one path: the owner's key is (owner, path).
    assert len(got_b) == 1 and got_b[0].id == second.id


def test_L15_library_reads_stop_at_the_turn_budget(env, store):
    paths = [f"/u/alice/doc{i}.txt" for i in range(3)]
    chat = str(uuid.uuid4())
    ids = []
    for path in paths:
        env.put("alice", path, "personal", ["x" * 3000])
        ids.append(svc.create_from_library(user=ALICE, document_id=_doc(store, path, chunks=1)).id)
    env.calls.clear()
    got = _context(ALICE, _current("alice", ids, chat), chat, max_chars=4_000)
    assert [a.id for a in got] == ids
    assert [bool(a.text) for a in got] == [True, True, False]
    assert got[2].doc_file_path == paths[2] and got[2].doc_scope == "personal"
    assert [c["path"] for c in env.calls] == paths[:2]  # no scroll for the third
