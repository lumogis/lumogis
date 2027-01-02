# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/me/facts`` against a real Postgres (LUM-1222)."""

from __future__ import annotations

import threading
import uuid

import pytest
from auth import UserContext
from authz import require_user
from tests._chat_turn_attachments import make_turn_env
from tests._facts_db import add_members
from tests._facts_db import scratch_facts_db

from services import facts

_URL = "/api/v1/me/facts"


@pytest.fixture
def env(monkeypatch, tmp_path):
    with scratch_facts_db() as store:
        turn_env = make_turn_env(monkeypatch, tmp_path, store)
        add_members(store, alice="Alice", bob="Bob")
        yield turn_env


def _add(env, user, text, fact_id=None):
    body = {"id": fact_id or str(uuid.uuid4()), "text": text}
    return env.client.post(_URL, json=body, headers=env.headers(user))


def _list(env, user):
    r = env.client.get(_URL, headers=env.headers(user))
    assert r.status_code == 200, r.text
    return r.json()


def _offer(env, user, text="Tom likes tea.", chat=None):
    fact_id = str(uuid.uuid4())
    env.store.execute(
        "INSERT INTO facts (id, user_id, state, text, source, source_conversation_id) "
        "VALUES (%s::uuid, %s, 'offered', %s, 'noticed', %s::uuid)",
        (fact_id, user, text, chat),
    )
    return fact_id


def _state(env, fact_id):
    return env.store.fetch_one(
        "SELECT state, scope, text FROM facts WHERE id = %s::uuid", (fact_id,)
    )


def test_add_repeat_and_foreign_id(env):
    fact_id = str(uuid.uuid4())
    first = _add(env, "alice", "My shoe size is 42", fact_id)
    assert first.status_code == 201, first.text
    assert first.json()["mine"] is True and first.json()["source"]["kind"] == "typed"
    assert _add(env, "alice", "My shoe size is 42", fact_id).status_code == 200
    again = _add(env, "alice", "my shoe size is 42!")
    assert again.status_code == 200 and again.json()["id"] == fact_id
    taken = _add(env, "bob", "Something else", fact_id)
    assert taken.status_code == 409 and taken.json()["detail"] == {"error": "id_taken"}
    assert len(_list(env, "alice")["facts"]) == 1


@pytest.mark.parametrize("text", ["", "   ", "x" * 301])
def test_bad_text_is_refused(env, text):
    assert _add(env, "alice", text).status_code == 422


def test_correct_delete_and_the_marks(env):
    fact_id = _add(env, "alice", "My shoe size is 42").json()["id"]
    r = env.client.patch(
        f"{_URL}/{fact_id}", json={"text": "My shoe size is 43"}, headers=env.headers("alice")
    )
    assert r.status_code == 200 and r.json()["text"] == "My shoe size is 43"
    marks = facts.marks("alice")
    assert len(marks) == 1 and marks[0]["recall"]
    assert facts.without_forgotten("alice", "Shoe size is 42. Shoe size is 43.") == (
        "Shoe size is 43."
    )
    for _ in range(2):
        r = env.client.delete(f"{_URL}/{fact_id}", headers=env.headers("alice"))
        assert r.status_code == 204
    assert _list(env, "alice")["facts"] == []
    assert facts.without_forgotten("alice", "Shoe size is 43.") == ""


def test_another_members_rows_are_404_on_every_write(env):
    kept = _add(env, "alice", "My shoe size is 42").json()["id"]
    offered = _offer(env, "alice")
    bob = env.headers("bob")
    for fact_id in (kept, offered):
        assert (
            env.client.patch(f"{_URL}/{fact_id}", json={"text": "z"}, headers=bob).status_code
            == 404
        )
        assert env.client.delete(f"{_URL}/{fact_id}", headers=bob).status_code == 404
        assert env.client.post(f"{_URL}/{fact_id}/keep", headers=bob).status_code == 404
        assert env.client.post(f"{_URL}/{fact_id}/dismiss", headers=bob).status_code == 404
    assert _state(env, kept)["text"] == "My shoe size is 42"
    assert _state(env, offered)["state"] == "offered"


def test_offers_are_private(env):
    chat = str(uuid.uuid4())
    offered = _offer(env, "alice", chat=chat)
    assert [o["id"] for o in _list(env, "alice")["offers"]] == [offered]
    theirs = _list(env, "bob")
    assert theirs["offers"] == [] and theirs["facts"] == []
    for user, expected in (("alice", [offered]), ("bob", [])):
        r = env.client.get(f"{_URL}/offers?conversation_id={chat}", headers=env.headers(user))
        assert [o["id"] for o in r.json()["offers"]] == expected


def test_keep_and_dismiss(env):
    alice = env.headers("alice")
    offered = _offer(env, "alice")
    r = env.client.post(f"{_URL}/{offered}/keep", json={"text": "I like green tea"}, headers=alice)
    assert r.status_code == 200 and r.json()["text"] == "I like green tea"
    assert r.json()["source"]["kind"] == "noticed"
    assert env.client.post(f"{_URL}/{offered}/keep", headers=alice).status_code == 200
    # a kept fact is not an offer
    assert env.client.post(f"{_URL}/{offered}/dismiss", headers=alice).status_code == 404
    other = _offer(env, "alice", "Tom likes olives.")
    assert env.client.post(f"{_URL}/{other}/dismiss", headers=alice).status_code == 204
    assert env.client.post(f"{_URL}/{other}/dismiss", headers=alice).status_code == 204
    assert env.client.post(f"{_URL}/{other}/keep", headers=alice).status_code == 404
    marks = facts.marks("alice")
    assert len(marks) == 1 and not marks[0]["recall"]


def test_share_and_unshare(env):
    fact_id = _add(env, "alice", "The bins go out on Tuesday").json()["id"]
    assert _list(env, "bob")["facts"] == []
    r = env.client.patch(f"{_URL}/{fact_id}", json={"shared": True}, headers=env.headers("alice"))
    assert r.json()["shared"] is True
    [seen] = _list(env, "bob")["facts"]
    assert seen["mine"] is False and seen["shared_by"] == "Alice"
    assert seen["source"]["conversation_id"] is None
    env.store.execute("UPDATE users SET allows_shared = FALSE WHERE id = 'bob'")
    assert _list(env, "bob")["facts"] == []
    env.store.execute("UPDATE users SET allows_shared = TRUE WHERE id = 'bob'")
    env.client.patch(f"{_URL}/{fact_id}", json={"shared": False}, headers=env.headers("alice"))
    assert _list(env, "bob")["facts"] == []


def test_own_shared_fact_stays_visible_without_shared_access(env):
    env.store.execute("UPDATE users SET allows_shared = FALSE WHERE id = 'alice'")
    fact_id = _add(env, "alice", "The bins go out on Tuesday").json()["id"]
    env.client.patch(f"{_URL}/{fact_id}", json={"shared": True}, headers=env.headers("alice"))
    assert [f["id"] for f in _list(env, "alice")["facts"]] == [fact_id]


def test_limit(env):
    env.store.execute(
        "INSERT INTO facts (id, user_id, state, text, source, kept_at) "
        "SELECT gen_random_uuid(), 'alice', 'kept', 'fact number ' || n, 'typed', NOW() "
        "FROM generate_series(1, 300) n"
    )
    r = _add(env, "alice", "One more thing entirely")
    assert r.status_code == 409 and r.json()["detail"] == {"error": "too_many_facts"}
    offered = _offer(env, "alice")
    r = env.client.post(f"{_URL}/{offered}/keep", headers=env.headers("alice"))
    assert r.status_code == 409


def test_two_saves_at_once_make_one_fact(env):
    results = []

    def save():
        saved = facts.add("alice", fact_id=str(uuid.uuid4()), text="I like tea", source="typed")
        results.append(saved.created)

    threads = [threading.Thread(target=save) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [False, False, False, True]


def test_signed_out_is_401(env):
    assert env.client.get(_URL).status_code == 401


def test_a_foreign_origin_cannot_write(env):
    """Bearer requests skip the origin check, so the router is mounted with the member put
    in directly."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routes.api_v1.facts import router

    fact_id = _add(env, "alice", "I like tea").json()["id"]
    mini = FastAPI()
    mini.include_router(router)
    mini.dependency_overrides[require_user] = lambda: UserContext(
        user_id="alice", is_authenticated=True
    )
    client = TestClient(mini)
    evil = {"Origin": "https://evil.example"}
    body = {"id": str(uuid.uuid4()), "text": "x y"}
    calls = [
        client.post(_URL, json=body, headers=evil),
        client.patch(f"{_URL}/{fact_id}", json={"text": "z"}, headers=evil),
        client.delete(f"{_URL}/{fact_id}", headers=evil),
        client.post(f"{_URL}/{fact_id}/keep", headers=evil),
        client.post(f"{_URL}/{fact_id}/dismiss", headers=evil),
    ]
    assert [r.status_code for r in calls] == [403] * 5
    assert _state(env, fact_id)["text"] == "I like tea"
