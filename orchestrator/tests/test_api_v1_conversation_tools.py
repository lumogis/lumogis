# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1014 — chat-tool routes: ``POST /branch``, ``POST /fork``, ``PUT pinned``, list ``pinned``.

Real routes through ``TestClient`` on the scratch Postgres (auth on, two members), so the
status codes and bodies are the ones the Web sees. What the tree does is proved in
``test_chat_tree.py``; this file proves the HTTP contract and the "saves nothing" claim of
the temporary chat.
"""

from __future__ import annotations

import uuid

import psycopg2
import pytest
from tests._chat_attachments_db import scratch_attachments_db
from tests._chat_turn_attachments import first_lumogis
from tests._chat_turn_attachments import make_turn_env
from tests._chat_turn_attachments import new_chat

from services import conversations as conv


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def env(monkeypatch, tmp_path, store):
    e = make_turn_env(monkeypatch, tmp_path, store)
    monkeypatch.setattr(conv, "_LIVE_ANSWERS", set())
    return e


def _chat_with_two_versions(env):
    chat = new_chat()
    r1 = env.turn("alice", chat=chat, text="first")
    assert r1.status_code == 200, r1.text
    rows = env.messages_rows(chat)
    q1, a1 = str(rows[0]["message_id"]), str(rows[1]["message_id"])
    r2 = env.turn("alice", chat=chat, text="first v2", after=a1, replaces=q1)
    assert r2.status_code == 200, r2.text
    return chat, q1, a1


def _h(env, uid="alice"):
    return env.headers(uid)


def _detail(r):
    return r.json()["detail"]


def _get(env, chat, uid="alice"):
    r = env.client.get(f"/api/v1/conversations/{chat}", headers=_h(env, uid))
    assert r.status_code == 200, r.text
    return r.json()


# ── branch ───────────────────────────────────────────────────────────────────


def test_branch_round_trip_returns_the_detail(env):
    chat, q1, _a1 = _chat_with_two_versions(env)
    shown = _get(env, chat)["messages"]
    assert [m["content"] for m in shown][0] == "first v2"
    assert shown[0]["siblings"][0] == q1 and shown[0]["siblings_differ"] is True
    r = env.client.post(
        f"/api/v1/conversations/{chat}/branch", headers=_h(env), json={"message_id": q1}
    )
    assert r.status_code == 200
    assert [m["content"] for m in r.json()["messages"]][0] == "first"
    assert _get(env, chat)["messages"][0]["message_id"] == q1  # the choice is remembered


def test_branch_errors(env):
    chat, q1, _a1 = _chat_with_two_versions(env)
    url = f"/api/v1/conversations/{chat}/branch"
    bad_id = env.client.post(url, headers=_h(env), json={"message_id": "nope"})
    assert bad_id.status_code == 422 and _detail(bad_id) == {"error": "invalid_message_id"}
    bad_chat = env.client.post(
        "/api/v1/conversations/not-a-uuid/branch", headers=_h(env), json={"message_id": q1}
    )
    assert bad_chat.status_code == 422 and _detail(bad_chat) == {"error": "invalid_conversation_id"}
    missing = env.client.post(url, headers=_h(env), json={"message_id": str(uuid.uuid4())})
    assert missing.status_code == 404 and _detail(missing) == {"error": "message_not_found"}
    bob = env.client.post(url, headers=_h(env, "bob"), json={"message_id": q1})
    assert bob.status_code == 404 and _detail(bob) == {"error": "conversation_not_found"}
    extra = env.client.post(url, headers=_h(env), json={"message_id": q1, "x": 1})
    assert extra.status_code == 422


def test_branch_refused_while_the_answer_is_live(env):
    chat, q1, _a1 = _chat_with_two_versions(env)
    leaf = str(env.messages_rows(chat)[-1]["message_id"])
    conv._LIVE_ANSWERS.add(leaf)
    env.store.execute(
        "UPDATE web_messages SET status = 'streaming' WHERE message_id = %s::uuid", (leaf,)
    )
    r = env.client.post(
        f"/api/v1/conversations/{chat}/branch", headers=_h(env), json={"message_id": q1}
    )
    assert r.status_code == 409 and _detail(r) == {"error": "answer_in_progress"}


# ── fork ─────────────────────────────────────────────────────────────────────


def test_fork_returns_201_and_a_readable_chat(env):
    chat, _q1, a1 = _chat_with_two_versions(env)
    r = env.client.post(
        f"/api/v1/conversations/{chat}/fork", headers=_h(env), json={"message_id": a1}
    )
    assert r.status_code == 201, r.text
    new = r.json()
    assert new["conversation_id"] != chat and new["title"].endswith("(fork)")
    got = _get(env, new["conversation_id"])
    assert [m["content"] for m in got["messages"]][0] == "first"


def test_fork_errors(env):
    chat, q1, a1 = _chat_with_two_versions(env)
    url = f"/api/v1/conversations/{chat}/fork"
    needs = env.client.post(url, headers=_h(env), json={"message_id": q1})
    assert needs.status_code == 422 and _detail(needs) == {"error": "fork_needs_answer"}
    assert env.client.post(url, headers=_h(env), json={"message_id": "x"}).status_code == 422
    missing = env.client.post(url, headers=_h(env), json={"message_id": str(uuid.uuid4())})
    assert missing.status_code == 404 and _detail(missing) == {"error": "message_not_found"}
    bob = env.client.post(url, headers=_h(env, "bob"), json={"message_id": a1})
    assert bob.status_code == 404 and _detail(bob) == {"error": "conversation_not_found"}
    other = new_chat()
    assert env.turn("alice", chat=other, text="elsewhere").status_code == 200
    foreign = str(env.messages_rows(other)[-1]["message_id"])
    cross = env.client.post(url, headers=_h(env), json={"message_id": foreign})
    assert cross.status_code == 404 and _detail(cross) == {"error": "message_not_found"}


# ── pin ──────────────────────────────────────────────────────────────────────


def _saved_chat(env, text="hello", uid="alice"):
    chat = new_chat()
    assert env.turn(uid, chat=chat, text=text).status_code == 200
    return chat


def test_pin_list_and_unpin(env):
    c1, c2 = _saved_chat(env, "one"), _saved_chat(env, "two")
    for c in (c1, c2):
        r = env.client.put(f"/api/v1/conversations/{c}", headers=_h(env), json={"pinned": True})
        assert r.status_code == 200 and r.json()["pinned"] is True
    body = env.client.get("/api/v1/conversations", headers=_h(env)).json()
    assert [p["conversation_id"] for p in body["pinned"]] == [c2, c1]
    assert not {c1, c2} & {c["conversation_id"] for c in body["conversations"]}
    assert _get(env, c1)["pinned"] is True
    r = env.client.put(f"/api/v1/conversations/{c1}", headers=_h(env), json={"pinned": False})
    assert r.status_code == 200 and r.json()["pinned"] is False


def test_pinned_rides_the_first_page_only(env):
    chats = [_saved_chat(env, f"c{i}") for i in range(3)]
    env.client.put(f"/api/v1/conversations/{chats[0]}", headers=_h(env), json={"pinned": True})
    first = env.client.get("/api/v1/conversations?limit=1", headers=_h(env)).json()
    assert len(first["pinned"]) == 1 and first["next_cursor"]
    second = env.client.get(
        "/api/v1/conversations",
        params={"limit": 1, "cursor": first["next_cursor"]},
        headers=_h(env),
    ).json()
    assert second["pinned"] == []


def test_pin_errors(env):
    fresh = str(uuid.uuid4())
    r = env.client.put(f"/api/v1/conversations/{fresh}", headers=_h(env), json={"pinned": True})
    assert r.status_code == 404 and _detail(r) == {"error": "conversation_not_found"}
    assert not env.store.fetch_one(
        "SELECT 1 AS x FROM web_conversations WHERE conversation_id = %s::uuid", (fresh,)
    )
    chat = _saved_chat(env)
    bob = env.client.put(
        f"/api/v1/conversations/{chat}", headers=_h(env, "bob"), json={"pinned": True}
    )
    assert bob.status_code == 404
    not_bool = env.client.put(
        f"/api/v1/conversations/{chat}", headers=_h(env), json={"pinned": "maybe"}
    )
    assert not_bool.status_code == 422
    unknown = env.client.put(f"/api/v1/conversations/{chat}", headers=_h(env), json={"nope": 1})
    assert unknown.status_code == 422


def test_pin_cap_is_a_409(env, monkeypatch):
    monkeypatch.setattr(conv, "PINNED_MAX", 2)
    chats = [_saved_chat(env, f"c{i}") for i in range(3)]
    for c in chats[:2]:
        assert (
            env.client.put(
                f"/api/v1/conversations/{c}", headers=_h(env), json={"pinned": True}
            ).status_code
            == 200
        )
    r = env.client.put(
        f"/api/v1/conversations/{chats[2]}", headers=_h(env), json={"title": "x", "pinned": True}
    )
    assert r.status_code == 409 and _detail(r) == {"error": "too_many_pinned"}


# ── archive ──────────────────────────────────────────────────────────────────


def _put(env, chat, body, uid="alice"):
    return env.client.put(f"/api/v1/conversations/{chat}", headers=_h(env, uid), json=body)


def _list(env, **params):
    r = env.client.get("/api/v1/conversations", params=params, headers=_h(env))
    assert r.status_code == 200, r.text
    return r.json()


def _ids(body):
    return [c["conversation_id"] for c in body["conversations"]]


def test_archive_and_bring_back(env):
    chat, other = _saved_chat(env, "one"), _saved_chat(env, "two")
    assert _list(env)["has_archived"] is False

    r = _put(env, chat, {"archived": True})
    assert r.status_code == 200 and r.json()["archived"] is True
    body = _list(env)
    assert _ids(body) == [other] and body["has_archived"] is True
    assert _get(env, chat)["archived"] is True
    archived = _list(env, archived=True)
    assert _ids(archived) == [chat] and archived["conversations"][0]["archived"] is True
    assert archived["pinned"] == [] and archived["has_archived"] is False

    r = _put(env, chat, {"archived": False})
    assert r.status_code == 200 and r.json()["archived"] is False
    assert chat in _ids(_list(env))


def test_has_archived_rides_the_first_page_of_the_own_list_only(env):
    chats = [_saved_chat(env, f"c{i}") for i in range(3)]
    _put(env, chats[0], {"archived": True})
    first = _list(env, limit=1)
    assert first["has_archived"] is True
    assert _list(env, limit=1, cursor=first["next_cursor"])["has_archived"] is False
    assert _list(env, section="household")["has_archived"] is False
    assert _list(env, section="mine")["has_archived"] is True


def test_archived_list_refuses_the_household_section_and_a_bad_cursor(env):
    r = env.client.get(
        "/api/v1/conversations",
        params={"archived": True, "section": "household"},
        headers=_h(env),
    )
    assert r.status_code == 422 and _detail(r) == {"error": "invalid_archived_filter"}
    r = env.client.get(
        "/api/v1/conversations", params={"archived": True, "cursor": "x"}, headers=_h(env)
    )
    assert r.status_code == 422 and _detail(r) == {"error": "invalid_cursor"}


def test_archive_errors(env):
    chat = _saved_chat(env)
    fresh = str(uuid.uuid4())
    for target, body, uid in (
        (chat, {"archived": True}, "bob"),
        (fresh, {"archived": True}, "alice"),
        (fresh, {"archived": True, "title": "x"}, "alice"),
    ):
        r = _put(env, target, body, uid)
        assert r.status_code == 404 and _detail(r) == {"error": "conversation_not_found"}
    assert not env.store.fetch_one(
        "SELECT 1 AS x FROM web_conversations WHERE conversation_id = %s::uuid", (fresh,)
    )
    assert _put(env, chat, {"archived": "maybe"}).status_code == 422
    assert _get(env, chat)["archived"] is False


def test_archive_and_rename_in_one_request(env):
    chat = _saved_chat(env)
    r = _put(env, chat, {"archived": True, "title": "Roof"})
    assert r.status_code == 200
    assert (r.json()["title"], r.json()["archived"]) == ("Roof", True)


def test_archive_is_a_503_when_the_database_is_down(env, monkeypatch):
    chat = _saved_chat(env)

    def down():
        raise psycopg2.OperationalError("connection refused")

    monkeypatch.setattr(env.store, "transaction", down)
    r = _put(env, chat, {"archived": True})
    assert r.status_code == 503 and _detail(r) == {"error": "conversation_store_unavailable"}


# ── the temporary chat saves nothing ─────────────────────────────────────────

_TABLES = ("web_conversations", "web_messages", "chat_attachments", "sessions", "user_batch_jobs")


def _counts(env):
    return {
        t: env.store.fetch_one(f"SELECT count(*) AS n FROM {t}")["n"]  # noqa: S608
        for t in _TABLES
    }


@pytest.mark.parametrize("stream", [True, False])
def test_turn_without_conversation_id_writes_and_queues_nothing(env, stream):
    before = _counts(env)
    r = env.client.post(
        "/api/v1/chat/completions",
        headers=_h(env),
        json={
            "model": "cloud-vision",
            "stream": stream,
            "messages": [{"role": "user", "content": "a throwaway question"}],
        },
    )
    assert r.status_code == 200, r.text
    assert _counts(env) == before
    if stream:
        # no ``lumogis.conversation`` event (and no saved ids) for an unsaved turn
        assert "conversation_id" not in first_lumogis(r)
        assert '"conversation_id"' not in r.text
