# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A chat turn in a project: validation, system text, files, the recall boundary (LUM-1040).

Real Postgres and routes (``make_turn_env``); the provider records what it is sent.
"""

from __future__ import annotations

import uuid

import pytest
from tests._chat_attachments_db import FakeVectorStore
from tests._chat_attachments_db import scratch_attachments_db
from tests._chat_turn_attachments import make_turn_env
from tests._chat_turn_attachments import new_chat
from tests._chat_turn_attachments import system_of

import config
from services import memory as memory_mod
from services import projects


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def env(monkeypatch, tmp_path, store):
    e = make_turn_env(monkeypatch, tmp_path, store)
    store.execute("TRUNCATE projects, web_conversations RESTART IDENTITY CASCADE")
    e.vs = FakeVectorStore()
    monkeypatch.setitem(config._instances, "vector_store", e.vs)
    e.boundaries = []

    def recording_retrieve(q, limit=3, user_id="x", *, boundary=None, **kw):
        e.boundaries.append(boundary)
        return []

    monkeypatch.setattr(memory_mod, "retrieve_context", recording_retrieve)
    return e


def _project(env, who="alice", name="Bath", instructions="Budget is EUR 15,000"):
    r = env.client.post(
        "/api/v1/projects",
        headers=env.headers(who),
        json={"name": name, "instructions": instructions},
    )
    return r.json()["project_id"]


def _post(env, who, chat, **extra):
    body = {
        "model": "cloud-vision",
        "stream": True,
        "messages": [{"role": "user", "content": "How much is left?"}],
        "conversation_id": chat,
        "user_message_id": str(uuid.uuid4()),
        **extra,
    }
    return env.client.post("/api/v1/chat/completions", headers=env.headers(who), json=body)


def _chat_project(env, chat):
    row = env.store.fetch_one(
        "SELECT project_id::text AS p FROM web_conversations WHERE conversation_id = %s::uuid",
        (chat,),
    )
    return row["p"] if row else "no-row"


def test_project_id_needs_a_saved_chat_and_a_uuid(env):
    pid = _project(env)
    r = env.client.post(
        "/api/v1/chat/completions",
        headers=env.headers("alice"),
        json={
            "model": "cloud-vision",
            "messages": [{"role": "user", "content": "hi"}],
            "project_id": pid,
        },
    )
    assert (r.status_code, r.json()["detail"]) == (422, {"error": "project_needs_saved_chat"})
    bad = _post(env, "alice", new_chat(), project_id="nope")
    assert (bad.status_code, bad.json()["detail"]) == (422, {"error": "invalid_project_id"})
    assert (
        env.provider.calls == []
        and env.store.fetch_one("SELECT COUNT(*) AS n FROM web_conversations")["n"] == 0
    )


def test_another_members_personal_project_is_404_and_nothing_is_saved(env):
    pid = _project(env, "alice")
    chat = new_chat()
    r = _post(env, "bob", chat, project_id=pid)
    assert (r.status_code, r.json()["detail"]) == (404, {"error": "project_not_found"})
    assert env.provider.calls == [] and _chat_project(env, chat) == "no-row"


def test_first_turn_files_the_chat_and_a_later_body_cannot_move_it(env):
    pid, other = _project(env), _project(env, name="Other", instructions="Something else")
    chat = new_chat()
    assert _post(env, "alice", chat, project_id=pid).status_code == 200
    assert _chat_project(env, chat) == pid
    again = _post(env, "alice", chat, project_id=other)
    assert again.status_code == 200
    assert _chat_project(env, chat) == pid
    # the second turn used the stored project's instructions, not the body's
    assert "Budget is EUR 15,000" in system_of(env.last_call())


def test_instructions_are_in_the_system_text_and_recall_is_bounded(env):
    pid = _project(env, instructions="Budget is EUR 15,000")
    chat = new_chat()
    assert _post(env, "alice", chat, project_id=pid).status_code == 200
    system = system_of(env.last_call())
    assert "<project_instructions>\nBudget is EUR 15,000\n</project_instructions>" in system
    assert env.boundaries[-1].mode == "project"
    assert env.boundaries[-1].ids == (chat,) or env.boundaries[-1].ids == ()
    free = new_chat()
    assert _post(env, "alice", free).status_code == 200
    assert "<project_instructions>" not in system_of(env.last_call())
    assert env.boundaries[-1].mode == "outside" and chat in env.boundaries[-1].ids


def test_project_lookup_failure_answers_without_project_context_and_closed(env, monkeypatch):
    pid = _project(env)
    chat = new_chat()
    monkeypatch.setattr(
        projects, "project_for_turn", lambda *a, **k: projects.TurnProject("unknown")
    )
    r = _post(env, "alice", chat, project_id=pid)
    assert r.status_code == 200
    assert "<project_instructions>" not in system_of(env.last_call())
    assert env.boundaries[-1].mode == "closed"


def test_project_files_reach_every_turn_from_the_first(env):
    pid = _project(env)
    path = "/u/a/quote.pdf"
    doc = env.store.fetch_one(
        "INSERT INTO file_index (file_path, user_id, scope, chunk_count, file_type) "
        "VALUES (%s, 'alice', 'personal', 1, '.pdf') RETURNING id",
        (path,),
    )["id"]
    env.vs.put("alice", path, "personal", ["The tiler quoted EUR 4,200."])
    r = env.client.post(
        f"/api/v1/projects/{pid}/files", headers=env.headers("alice"), json={"document_id": doc}
    )
    assert r.status_code == 201
    chat = new_chat()
    assert _post(env, "alice", chat, project_id=pid).status_code == 200
    sent = str(env.last_call()["messages"])
    assert "The tiler quoted EUR 4,200." in sent
    # the next turn of the same chat reads them again, with no project_id in the body
    assert _post(env, "alice", chat).status_code == 200
    assert "The tiler quoted EUR 4,200." in str(env.last_call()["messages"])


def test_stale_pointer_answers_as_an_ordinary_chat(env):
    pid = _project(env, "alice")
    chat = new_chat()
    env.store.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, project_id) "
        "VALUES (%s::uuid, 'bob', %s::uuid)",
        (chat, pid),
    )
    assert _post(env, "bob", chat).status_code == 200  # Bob cannot see Alice's personal project
    assert "<project_instructions>" not in system_of(env.last_call())
    assert env.boundaries[-1].mode == "outside"
