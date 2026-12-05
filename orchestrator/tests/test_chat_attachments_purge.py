# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017 — what happens to attachments when a Library document or a chat is deleted.

Real Postgres (skips, or fails under ``LUMOGIS_REQUIRE_INTEGRATION_DB=1``, without one).
The chat delete is driven through ``purge_session_memory``; the Library delete hook is
called the way ``document_purge`` calls it, inside a transaction.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from datetime import timezone
from pathlib import Path

import pytest
from services.memory_purge import purge_session_memory
from tests._chat_attachments_db import prepare_env
from tests._chat_attachments_db import scratch_attachments_db

from services import chat_attachments as svc


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def env(monkeypatch, tmp_path, store):
    prepare_env(monkeypatch, tmp_path, store, inline=True)
    store.execute("TRUNCATE purged_conversations, sessions")
    return tmp_path


def _file(tmp_path: Path, user: str, name: str) -> Path:
    folder = tmp_path / "uploads" / user
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("content")
    return path


def _chat(store, user="alice", messages=1) -> tuple[str, str]:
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


def _attach(store, path: Path | None, *, user="alice", chat=None, msg=None, filed=False) -> str:
    aid = str(uuid.uuid4())
    store.execute(
        "INSERT INTO chat_attachments (id, user_id, stored_path, original_filename, stored_suffix, "
        "mime_type, kind, size_bytes, status, text, conversation_id, message_id, filed_at) "
        "VALUES (%s::uuid, %s, %s, 'f.txt', '.txt', 'text/plain', 'document', 7, 'ready', "
        "'some text', %s::uuid, %s::uuid, %s)",
        (
            aid,
            user,
            str(path) if path else None,
            chat,
            msg,
            datetime.now(timezone.utc) if filed else None,
        ),
    )
    return aid


def _exists(store, aid: str) -> bool:
    return (
        store.fetch_one("SELECT 1 AS x FROM chat_attachments WHERE id = %s::uuid", (aid,))
        is not None
    )


# ── Library delete ──────────────────────────────────────────────────────────────


def test_on_document_purged_when_filed_attachment_then_marked_removed_and_text_dropped(env, store):
    chat, msg = _chat(store)
    path = _file(env, "alice", "f1_letter.txt")
    mine = _attach(store, path, chat=chat, msg=msg, filed=True)
    with store.transaction():
        svc.on_document_purged(store, user_id="alice", file_path=str(path))
    row = store.fetch_one("SELECT * FROM chat_attachments WHERE id = %s::uuid", (mine,))
    assert (row["stored_path"], row["text"], row["removed_from_library"]) == (None, None, True)
    assert row["conversation_id"] is not None and row["message_id"] is not None  # keeps its place


def test_on_document_purged_when_same_path_belongs_to_another_member_then_untouched(env, store):
    chat, msg = _chat(store, "bob")
    path = _file(env, "bob", "f1_letter.txt")
    bobs = _attach(store, path, user="bob", chat=chat, msg=msg, filed=True)
    with store.transaction():
        svc.on_document_purged(store, user_id="alice", file_path=str(path))
    row = store.fetch_one(
        "SELECT stored_path, removed_from_library FROM chat_attachments WHERE id = %s::uuid",
        (bobs,),
    )
    assert row["stored_path"] == str(path) and row["removed_from_library"] is False


# ── chat delete ─────────────────────────────────────────────────────────────────


def test_chat_delete_when_attachments_then_rows_cascade_and_only_unfiled_files_are_unlinked(
    env, store
):
    chat, msg = _chat(store)
    unfiled_file = _file(env, "alice", "f1_unfiled.jpg")
    filed_file = _file(env, "alice", "f2_filed.txt")
    unfiled = _attach(store, unfiled_file, chat=chat, msg=msg)
    filed = _attach(store, filed_file, chat=chat, msg=msg, filed=True)
    result = purge_session_memory(user_id="alice", session_id=chat)
    assert result.postgres_deleted is True and not result.errors
    assert not _exists(store, unfiled) and not _exists(store, filed)  # cascade
    assert not unfiled_file.exists()  # never reached Library: nothing else points at it
    assert filed_file.exists()  # Library's file


def test_chat_delete_when_stored_path_is_outside_the_member_folder_then_file_stays(env, store):
    chat, msg = _chat(store)
    outside = env / "precious.txt"
    outside.write_text("do not delete")
    other = _file(env, "bob", "f1_bobs.txt")
    _attach(store, outside, chat=chat, msg=msg)
    _attach(store, other, chat=chat, msg=msg)
    purge_session_memory(user_id="alice", session_id=chat)
    assert outside.exists() and other.exists()


def test_chat_delete_when_the_purge_rolls_back_then_no_file_is_unlinked(env, store, monkeypatch):
    chat, msg = _chat(store)
    path = _file(env, "alice", "f1_unfiled.jpg")
    aid = _attach(store, path, chat=chat, msg=msg)
    real_execute = store.execute

    def failing(query, params=None):
        if "DELETE FROM web_conversations" in query:
            raise RuntimeError("database went away")
        return real_execute(query, params)

    monkeypatch.setattr(store, "execute", failing)
    result = purge_session_memory(user_id="alice", session_id=chat)
    monkeypatch.setattr(store, "execute", real_execute)
    assert result.postgres_deleted is False and result.errors
    assert path.exists()  # the unlink waits for the commit
    assert _exists(store, aid)


def test_chat_delete_when_another_chat_has_attachments_then_they_are_untouched(env, store):
    chat, msg = _chat(store)
    other_chat, other_msg = _chat(store)
    mine = _file(env, "alice", "f1_a.jpg")
    theirs = _file(env, "alice", "f2_b.jpg")
    _attach(store, mine, chat=chat, msg=msg)
    keep = _attach(store, theirs, chat=other_chat, msg=other_msg)
    purge_session_memory(user_id="alice", session_id=chat)
    assert not mine.exists() and theirs.exists() and _exists(store, keep)


def test_unlink_member_files_when_mixed_paths_then_only_the_members_own_are_removed(env):
    own = _file(env, "alice", "f1_a.txt")
    bobs = _file(env, "bob", "f2_b.txt")
    outside = env / "x.txt"
    outside.write_text("x")
    assert (
        svc.unlink_member_files("alice", [str(own), str(bobs), str(outside), "", "/etc/hostname"])
        == 1
    )
    assert not own.exists() and bobs.exists() and outside.exists()
