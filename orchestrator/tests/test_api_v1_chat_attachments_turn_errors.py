# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017 — a chat turn that names attachments it may not use: refusals, validation, rollback.

Every refusal happens before the model runs and before anything is saved. Real Postgres and
the real routes (see ``_chat_turn_attachments``).
"""

from __future__ import annotations

import uuid

import pytest
from tests._chat_attachments_db import scratch_attachments_db
from tests._chat_turn_attachments import make_turn_env
from tests._chat_turn_attachments import new_chat

from services import batch_queue
from services import chat_attachments as svc


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def env(monkeypatch, tmp_path, store):
    return make_turn_env(monkeypatch, tmp_path, store)


def _detail(r) -> dict:
    return r.json()["detail"]


def _nothing_saved(env, chat: str) -> None:
    assert env.messages_rows(chat) == []
    assert not env.provider.calls
    assert env.jobs() == []


# ── refusals before any save ────────────────────────────────────────────────────


def test_turn_when_attachment_still_reading_then_409_not_ready_and_nothing_saved(env):
    att = env.upload("alice", "a.txt", b"hello")
    env.store.execute("UPDATE chat_attachments SET status = 'reading' WHERE id = %s::uuid", (att,))
    chat = new_chat()
    r = env.turn("alice", chat=chat, attachment_ids=[att])
    assert r.status_code == 409
    assert _detail(r) == {"error": "attachment_not_ready", "attachment_ids": [att]}
    _nothing_saved(env, chat)


def test_turn_when_attachment_failed_then_409_failed(env):
    att = env.upload("alice", "a.txt", b"hello")
    env.store.execute(
        "UPDATE chat_attachments SET status = 'failed', error = 'extract_failed' "
        "WHERE id = %s::uuid",
        (att,),
    )
    chat = new_chat()
    r = env.turn("alice", chat=chat, attachment_ids=[att])
    assert r.status_code == 409
    assert _detail(r) == {"error": "attachment_failed", "attachment_ids": [att]}
    _nothing_saved(env, chat)


def test_turn_when_another_members_attachment_then_404_and_nothing_saved(env):
    mine = env.upload("alice", "a.txt", b"alice private text")
    chat = new_chat()
    r = env.turn("bob", chat=chat, attachment_ids=[mine])
    assert r.status_code == 404 and _detail(r) == {"error": "attachment_not_found"}
    _nothing_saved(env, chat)
    row = env.attachment_row(mine)
    assert row["message_id"] is None and row["conversation_id"] is None  # untouched


def test_turn_when_unknown_id_then_404(env):
    r = env.turn("alice", chat=new_chat(), attachment_ids=[str(uuid.uuid4())])
    assert r.status_code == 404 and _detail(r) == {"error": "attachment_not_found"}


def test_turn_when_attachment_is_bound_to_another_chat_then_409_in_other_chat(env):
    att = env.upload("alice", "a.txt", b"hello there")
    chat_x = new_chat()
    assert (
        env.turn("alice", chat=chat_x, attachment_ids=[att], model="cloud-blind").status_code == 200
    )
    chat_y = new_chat()
    r = env.turn("alice", chat=chat_y, attachment_ids=[att])
    assert r.status_code == 409
    assert _detail(r) == {"error": "attachment_in_other_chat", "attachment_ids": [att]}
    assert env.messages_rows(chat_y) == []


def test_turn_when_attachment_is_on_a_kept_message_then_409_already_sent_and_it_stays(env):
    att = env.upload("alice", "a.txt", b"hello there")
    chat = new_chat()
    assert (
        env.turn("alice", chat=chat, attachment_ids=[att], model="cloud-blind").status_code == 200
    )
    rows = env.messages_rows(chat)
    first_user = next(m for m in rows if m["role"] == "user")
    last = str(rows[-1]["message_id"])
    r = env.turn("alice", chat=chat, attachment_ids=[att], after=last, text="again")
    assert r.status_code == 409
    assert _detail(r) == {"error": "attachment_already_sent", "attachment_ids": [att]}
    assert str(env.attachment_row(att)["message_id"]) == str(first_user["message_id"])
    assert len(env.messages_rows(chat)) == len(rows)  # the second question was rolled back


# ── request validation ──────────────────────────────────────────────────────────


def test_request_when_ids_without_conversation_then_422_needs_conversation(env):
    att = env.upload("alice", "a.txt", b"hello")
    r = env.client.post(
        "/api/v1/chat/completions",
        headers=env.headers("alice"),
        json={
            "model": "cloud-vision",
            "messages": [{"role": "user", "content": "hi"}],
            "attachment_ids": [att],
        },
    )
    assert r.status_code == 422 and _detail(r) == {"error": "attachments_need_conversation"}


@pytest.mark.parametrize(
    "ids,status,error",
    [
        (["not-a-uuid"], 422, "invalid_attachment_id"),
        ([str(uuid.UUID(int=1))] * 2, 422, "duplicate_attachment_id"),
    ],
)
def test_request_when_ids_malformed_then_422(env, ids, status, error):
    r = env.turn("alice", chat=new_chat(), attachment_ids=ids)
    assert r.status_code == status and _detail(r) == {"error": error}


def test_request_when_eleven_ids_then_422(env):
    r = env.turn("alice", chat=new_chat(), attachment_ids=[str(uuid.uuid4()) for _ in range(11)])
    assert r.status_code == 422


# ── rollback ────────────────────────────────────────────────────────────────────


def test_turn_when_row_deleted_between_check_and_lock_then_404_and_no_question(env, monkeypatch):
    att = env.upload("alice", "a.txt", b"hello there")
    real = svc.load_for_turn

    def check_then_delete(**kw):
        found = real(**kw)
        env.store.execute("DELETE FROM chat_attachments WHERE id = %s::uuid", (att,))
        return found

    monkeypatch.setattr("routes.api_v1.chat.attachments_svc.load_for_turn", check_then_delete)
    chat = new_chat()
    r = env.turn("alice", chat=chat, attachment_ids=[att])
    assert r.status_code == 404 and _detail(r) == {"error": "attachment_not_found"}
    assert env.messages_rows(chat) == []
    assert not env.provider.calls


def test_turn_when_enqueue_raises_then_503_and_neither_question_nor_binding_saved(env, monkeypatch):
    att = env.upload("alice", "a.txt", b"hello there")

    def boom(**kw):
        raise RuntimeError("queue is down")

    monkeypatch.setattr(batch_queue, "enqueue", boom)
    chat = new_chat()
    r = env.turn("alice", chat=chat, attachment_ids=[att])
    assert r.status_code == 503 and _detail(r) == {"error": "conversation_store_unavailable"}
    assert env.messages_rows(chat) == []
    row = env.attachment_row(att)
    assert row["message_id"] is None and row["conversation_id"] is None and row["filed_at"] is None
    assert not env.provider.calls


# ── owner scoping below the route ───────────────────────────────────────────────


def test_bind_when_the_pre_check_is_bypassed_then_a_foreign_id_still_404s_and_saves_nothing(
    env, monkeypatch
):
    """The lock-time check in ``begin_turn`` owns ownership too; it never trusts the pre-check."""
    mine = env.upload("alice", "a.txt", b"alice private text")
    monkeypatch.setattr(svc, "load_for_turn", lambda **kw: [])
    chat = new_chat()
    r = env.turn("bob", chat=chat, attachment_ids=[mine])
    assert r.status_code == 404 and _detail(r) == {"error": "attachment_not_found"}
    assert env.messages_rows(chat) == []
    assert env.attachment_row(mine)["message_id"] is None


def test_context_attachments_when_asked_for_another_members_chat_then_nothing(env):
    mine = env.upload("alice", "a.txt", b"alice private text")
    chat = new_chat()
    assert (
        env.turn("alice", chat=chat, attachment_ids=[mine], model="cloud-blind").status_code == 200
    )
    ids = [str(m["message_id"]) for m in env.messages_rows(chat)]
    got = svc.context_attachments(
        user_id="bob", conversation_id=chat, current=[], path_message_ids=ids, max_chars=10_000
    )
    assert got == []
    assert [
        a.id
        for a in svc.context_attachments(
            user_id="alice",
            conversation_id=chat,
            current=[],
            path_message_ids=ids,
            max_chars=10_000,
        )
    ] == [mine]


def test_message_attachments_when_another_member_asks_then_nothing(env):
    from auth import UserContext

    mine = env.upload("alice", "a.txt", b"alice private text")
    chat = new_chat()
    assert (
        env.turn("alice", chat=chat, attachment_ids=[mine], model="cloud-blind").status_code == 200
    )
    msg = str(next(m for m in env.messages_rows(chat) if m["role"] == "user")["message_id"])
    assert svc.message_attachments(UserContext(user_id="bob"), chat, [msg]) == {}
    assert list(svc.message_attachments(UserContext(user_id="alice"), chat, [msg])) == [msg]


def test_turn_when_foreign_attachment_is_still_reading_then_404_not_a_revealing_409(env):
    """A foreign id never reads as "not ready" / "failed" / "in another chat": one 404."""
    mine = env.upload("alice", "a.txt", b"alice private text")
    env.store.execute("UPDATE chat_attachments SET status = 'reading' WHERE id = %s::uuid", (mine,))
    r = env.turn("bob", chat=new_chat(), attachment_ids=[mine])
    assert r.status_code == 404 and _detail(r) == {"error": "attachment_not_found"}
