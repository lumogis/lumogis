# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017 — regenerate and edit (``replaces_message_id``) with attachments.

A replace keeps the target as an earlier version (LUM-1014): the attachments on it stay
with it, and the ones the resend names are **copied** onto the new question. Real Postgres.
"""

from __future__ import annotations

import pytest
from tests._chat_attachments_db import scratch_attachments_db
from tests._chat_turn_attachments import make_turn_env
from tests._chat_turn_attachments import new_chat


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def env(monkeypatch, tmp_path, store):
    return make_turn_env(monkeypatch, tmp_path, store)


def _detail(r):
    return r.json()["detail"]


def _send(
    env, chat, ids, *, text="q", replaces=None, after=None, model="cloud-blind", history=None
):
    return env.turn(
        "alice",
        chat=chat,
        attachment_ids=ids,
        text=text,
        replaces=replaces,
        after=after,
        model=model,
        history=history,
    )


def _user_row(env, chat, nth=0) -> dict:
    return [m for m in env.messages_rows(chat) if m["role"] == "user"][nth]


def _rows_for(env, att_id):
    """Every attachment row sharing the original's stored file."""
    path = env.attachment_row(att_id)["stored_path"]
    return env.store.fetch_all(
        "SELECT id, message_id, filed_at, ingest_job_id FROM chat_attachments "
        "WHERE stored_path = %s ORDER BY created_at, id",
        (path,),
    )


def test_regenerate_when_same_ids_resent_then_copied_to_the_new_question_and_old_keeps_its_chip(
    env,
):
    chat = new_chat()
    att = env.upload("alice", "a.txt", b"The tank holds 200 litres.")
    assert _send(env, chat, [att]).status_code == 200
    target = _user_row(env, chat)
    jobs_before = env.jobs()
    assert len(jobs_before) == 1
    last = str(env.messages_rows(chat)[-1]["message_id"])
    r = _send(env, chat, [att], replaces=str(target["message_id"]), after=last)
    assert r.status_code == 200
    # The old question keeps the original row; the new one has its own copy.
    assert str(env.attachment_row(att)["message_id"]) == str(target["message_id"])
    rows = _rows_for(env, att)
    assert len(rows) == 2
    new_user = [m for m in env.messages_rows(chat) if m["role"] == "user"][-1]
    assert str(new_user["message_id"]) != str(target["message_id"])
    assert {str(x["message_id"]) for x in rows} == {
        str(target["message_id"]),
        str(new_user["message_id"]),
    }
    assert all(x["filed_at"] is not None for x in rows)  # filed_at is copied
    assert env.jobs() == jobs_before  # so nothing is filed twice


def test_regenerate_when_ids_not_resent_then_old_version_keeps_it_and_new_path_context_excludes_it(
    env,
):
    chat = new_chat()
    att = env.upload("alice", "a.txt", b"The tank holds 200 litres.")
    assert _send(env, chat, [att]).status_code == 200
    target = _user_row(env, chat)
    last = str(env.messages_rows(chat)[-1]["message_id"])
    r = _send(env, chat, [], replaces=str(target["message_id"]), after=last)
    assert r.status_code == 200
    row = env.attachment_row(att)
    assert str(row["message_id"]) == str(target["message_id"])  # the old version keeps it
    assert len(_rows_for(env, att)) == 1  # nothing was copied
    assert "200 litres" not in str(env.last_call()["messages"])  # not in this turn's context


def test_replace_copies_only_the_resent_attachments(env):
    chat = new_chat()
    p = env.upload("alice", "p.txt", b"PEACH file text.")
    q = env.upload("alice", "q.txt", b"QUINCE file text.")
    assert _send(env, chat, [p, q]).status_code == 200
    target = _user_row(env, chat)
    last = str(env.messages_rows(chat)[-1]["message_id"])
    r = _send(env, chat, [p], replaces=str(target["message_id"]), after=last)
    assert r.status_code == 200
    assert len(_rows_for(env, p)) == 2
    assert len(_rows_for(env, q)) == 1  # not re-sent: stays on the old question only


def test_replace_resending_an_attachment_of_another_message_is_refused(env):
    chat = new_chat()
    a1 = env.upload("alice", "one.txt", b"ONE")
    assert _send(env, chat, [a1], text="m1").status_code == 200
    last = str(env.messages_rows(chat)[-1]["message_id"])
    assert _send(env, chat, [], text="m2", after=last).status_code == 200
    second = _user_row(env, chat, 1)
    last = str(env.messages_rows(chat)[-1]["message_id"])
    r = _send(env, chat, [a1], text="m2b", replaces=str(second["message_id"]), after=last)
    assert r.status_code == 409 and _detail(r)["error"] == "attachment_already_sent"


def test_edit_earlier_message_then_context_has_its_attachment_once_and_not_a_later_one(env):
    chat = new_chat()
    a1 = env.upload("alice", "first.txt", b"FIRST-FILE-TEXT about herons.")
    assert _send(env, chat, [a1], text="m1").status_code == 200
    last = str(env.messages_rows(chat)[-1]["message_id"])
    a3 = env.upload("alice", "third.txt", b"THIRD-FILE-TEXT about boilers.")
    assert _send(env, chat, [a3], text="m3", after=last).status_code == 200
    first_user = _user_row(env, chat, 0)
    last = str(env.messages_rows(chat)[-1]["message_id"])
    r = _send(env, chat, [a1], text="m1 edited", replaces=str(first_user["message_id"]), after=last)
    assert r.status_code == 200
    sent = str(env.last_call()["messages"])
    assert sent.count("FIRST-FILE-TEXT") == 1
    assert "THIRD-FILE-TEXT" not in sent  # the target's ancestors only: none here
    assert env.attachment_row(a3)["message_id"] is not None  # kept on its own version
