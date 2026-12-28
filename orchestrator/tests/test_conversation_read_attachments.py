# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017 — ``GET /api/v1/conversations/{id}``: a message's attachments and their Library state.

Real Postgres and routes. ``library`` is decided in a fixed order (removed, never filed, a
visible Library document, a dead job, a running job, otherwise not filed); ``document_id`` is
resolved per reader at read time and a stored id is never a grant.
"""

from __future__ import annotations

import uuid

import pytest
from tests._chat_attachments_db import scratch_attachments_db
from tests._chat_turn_attachments import make_turn_env
from tests._chat_turn_attachments import new_chat

from services import chat_attachments as svc


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def env(monkeypatch, tmp_path, store):
    return make_turn_env(monkeypatch, tmp_path, store)


def _sent(env, name="letter.txt", data=b"The warranty ends 2028.") -> tuple[str, str, str]:
    """A chat with one attached file sent; returns (chat, attachment id, user message id)."""
    chat, att = new_chat(), env.upload("alice", name, data)
    assert (
        env.turn("alice", chat=chat, attachment_ids=[att], model="cloud-blind").status_code == 200
    )
    return (
        chat,
        att,
        str(next(m for m in env.messages_rows(chat) if m["role"] == "user")["message_id"]),
    )


def _read(env, user, chat):
    return env.client.get(f"/api/v1/conversations/{chat}", headers=env.headers(user))


def _chip(env, user, chat, message_id) -> dict | None:
    r = _read(env, user, chat)
    assert r.status_code == 200, r.text
    msg = next(m for m in r.json()["messages"] if m["message_id"] == message_id)
    atts = msg.get("attachments")
    return atts[0] if atts else None


def _file(env, att, *, user="alice") -> int:
    path = env.attachment_row(att)["stored_path"]
    return env.store.fetch_one(
        "INSERT INTO file_index (file_path, user_id, chunk_count) VALUES (%s, %s, 3) RETURNING id",
        (path, user),
    )["id"]


def test_read_when_owner_and_job_pending_then_chip_says_filing(env):
    chat, att, msg = _sent(env)
    assert _chip(env, "alice", chat, msg) == {
        "attachment_id": att,
        "filename": "letter.txt",
        "kind": "document",
        "document_id": None,
        "library": "filing",
        "source": "upload",
    }


def test_read_when_library_row_exists_then_kept_with_document_id(env):
    chat, att, msg = _sent(env)
    doc_id = _file(env, att)
    chip = _chip(env, "alice", chat, msg)
    assert chip["library"] == "kept" and chip["document_id"] == doc_id


def test_read_when_job_is_dead_then_failed(env):
    chat, att, msg = _sent(env)
    env.store.execute("UPDATE user_batch_jobs SET status = 'dead'")
    assert _chip(env, "alice", chat, msg)["library"] == "failed"


def test_read_when_job_done_without_a_library_row_then_not_filed(env):
    chat, att, msg = _sent(env)
    env.store.execute("UPDATE user_batch_jobs SET status = 'done'")
    chip = _chip(env, "alice", chat, msg)
    assert chip["library"] == "not_filed" and chip["document_id"] is None


def test_read_when_job_row_was_pruned_then_not_filed(env):
    chat, att, msg = _sent(env)
    env.store.execute("DELETE FROM user_batch_jobs")
    assert _chip(env, "alice", chat, msg)["library"] == "not_filed"


def test_read_when_never_filed_then_not_filed(env):
    chat, att, msg = _sent(env)
    env.store.execute("UPDATE chat_attachments SET filed_at = NULL WHERE id = %s::uuid", (att,))
    assert _chip(env, "alice", chat, msg)["library"] == "not_filed"


def test_read_when_removed_from_library_then_removed_without_a_link_and_text_leaves_context(env):
    chat, att, msg = _sent(env)
    _file(env, att)
    with env.store.transaction():
        svc.on_document_purged(
            env.store, user_id="alice", file_path=env.attachment_row(att)["stored_path"]
        )
    env.store.execute("DELETE FROM file_index")
    chip = _chip(env, "alice", chat, msg)
    assert chip["library"] == "removed" and chip["document_id"] is None
    last = str(env.messages_rows(chat)[-1]["message_id"])
    assert (
        env.turn("alice", chat=chat, after=last, text="and?", model="cloud-blind").status_code
        == 200
    )
    assert "warranty ends 2028" not in str(env.last_call()["messages"])


def test_read_when_stored_document_is_no_longer_visible_then_no_link(env):
    chat, att, msg = _sent(env)
    env.store.execute("UPDATE user_batch_jobs SET status = 'done'")
    _file(env, att, user="bob")  # a row for the same path, but not the owner's
    chip = _chip(env, "alice", chat, msg)
    assert chip["document_id"] is None and chip["library"] == "not_filed"


def test_read_when_another_member_opens_the_chat_then_404(env):
    chat, att, msg = _sent(env)
    assert _read(env, "bob", chat).status_code == 404


def test_read_when_member_opens_a_shared_projection_then_no_attachments(env):
    chat, att, msg = _sent(env)
    projection = str(uuid.uuid4())
    env.store.execute(
        "INSERT INTO sessions (session_id, user_id, scope, published_from, summary) "
        "VALUES (%s::uuid, 'alice', 'shared', %s::uuid, 'Shared summary')",
        (projection, chat),
    )
    r = _read(env, "bob", projection)
    assert r.status_code == 200, r.text
    assert all(not m.get("attachments") for m in r.json()["messages"])
    assert "letter.txt" not in r.text


def test_read_when_message_has_none_then_attachments_is_null(env):
    chat, att, msg = _sent(env)
    r = _read(env, "alice", chat)
    other = [m for m in r.json()["messages"] if m["message_id"] != msg]
    assert other and all(m.get("attachments") is None for m in other)
