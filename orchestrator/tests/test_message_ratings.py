# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1047 — per-member answer ratings: routes, isolation, admin counts, export/import.

Real routes through ``TestClient`` on the scratch Postgres (auth on; ``alice`` and ``bob``), so
the status codes, the FK cascade and the upsert are the real ones.
"""

from __future__ import annotations

import json
import uuid
import zipfile

import pytest
from tests._chat_attachments_db import scratch_attachments_db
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


def _h(env, uid="alice"):
    return env.headers(uid)


def _chat(env, uid="alice", text="hello", model="cloud-vision"):
    chat = new_chat()
    r = env.turn(uid, chat=chat, text=text, model=model)
    assert r.status_code == 200, r.text
    rows = env.messages_rows(chat)
    return chat, str(rows[0]["message_id"]), str(rows[1]["message_id"])


def _url(chat, mid):
    return f"/api/v1/conversations/{chat}/messages/{mid}/rating"


def _put(env, chat, mid, rating="up", uid="alice"):
    return env.client.put(_url(chat, mid), headers=_h(env, uid), json={"rating": rating})


def _delete(env, chat, mid, uid="alice"):
    return env.client.delete(_url(chat, mid), headers=_h(env, uid))


def _detail_ratings(env, chat, uid="alice"):
    r = env.client.get(f"/api/v1/conversations/{chat}", headers=_h(env, uid))
    assert r.status_code == 200, r.text
    return {m["message_id"]: m["rating"] for m in r.json()["messages"]}


def _rows(env, mid):
    return env.store.fetch_all(
        "SELECT user_id, rating, created_at, updated_at FROM web_message_ratings "
        "WHERE message_id = %s::uuid",
        (mid,),
    )


def _two_versions(env):
    chat = new_chat()
    assert env.turn("alice", chat=chat, text="first").status_code == 200
    rows = env.messages_rows(chat)
    q1, a1 = str(rows[0]["message_id"]), str(rows[1]["message_id"])
    r2 = env.turn("alice", chat=chat, text="first v2", after=a1, replaces=q1)
    assert r2.status_code == 200, r2.text
    a2 = str(env.messages_rows(chat)[-1]["message_id"])
    return chat, q1, a1, a2


# ── the rating itself ───────────────────────────────────────────────────────


def test_rate_up_then_change_to_down_then_remove(env):
    chat, _q, a = _chat(env)
    r = _put(env, chat, a, "up")
    assert r.status_code == 200 and r.json() == {"message_id": a, "rating": "up"}
    assert _detail_ratings(env, chat)[a] == "up"
    assert _put(env, chat, a, "down").json()["rating"] == "down"
    rows = _rows(env, a)
    assert len(rows) == 1 and rows[0]["rating"] == -1
    assert rows[0]["updated_at"] >= rows[0]["created_at"]
    assert _delete(env, chat, a).status_code == 204
    assert _detail_ratings(env, chat)[a] is None
    assert _rows(env, a) == []


def test_delete_unrated_is_204(env):
    chat, _q, a = _chat(env)
    assert _delete(env, chat, a).status_code == 204


def test_other_member_cannot_rate_or_remove(env):
    chat, _q, a = _chat(env)
    assert _put(env, chat, a, "up").status_code == 200
    for r in (_put(env, chat, a, "down", "bob"), _delete(env, chat, a, "bob")):
        assert r.status_code == 404 and r.json()["detail"] == {"error": "conversation_not_found"}
    rows = _rows(env, a)
    assert [(x["user_id"], x["rating"]) for x in rows] == [("alice", 1)]


def test_other_member_sees_no_rating(env):
    chat, _q, a = _chat(env)
    assert _put(env, chat, a, "up").status_code == 200
    assert (
        env.client.get(f"/api/v1/conversations/{chat}", headers=_h(env, "bob")).status_code == 404
    )
    bob_chat, _bq, ba = _chat(env, "bob")
    assert _detail_ratings(env, bob_chat, "bob")[ba] is None


def test_detail_shows_only_the_callers_rating_of_a_message(env):
    """The read filters by member even though only owners can rate today (LUM-594 later)."""
    chat, _q, a = _chat(env)
    env.store.execute(
        "INSERT INTO web_message_ratings (message_id, user_id, rating) "
        "VALUES (%s::uuid, 'bob', -1)",
        (a,),
    )
    assert _detail_ratings(env, chat)[a] is None
    assert _put(env, chat, a, "up").status_code == 200
    assert _detail_ratings(env, chat)[a] == "up"


def test_rating_a_question_is_422_not_an_answer(env):
    chat, q, _a = _chat(env)
    for r in (_put(env, chat, q, "up"), _delete(env, chat, q)):
        assert r.status_code == 422 and r.json()["detail"] == {"error": "not_an_answer"}


def test_detail_with_ratings_table_error_keeps_messages(env, monkeypatch):
    from psycopg2 import errors as pg_errors

    chat, _q, a = _chat(env)
    assert _put(env, chat, a, "up").status_code == 200

    def boom(*_a, **_k):
        raise pg_errors.UndefinedTable("no ratings table")

    monkeypatch.setattr(conv, "_ratings_for", boom)
    got = _detail_ratings(env, chat)
    assert len(got) == 2 and all(v is None for v in got.values())


def test_message_from_another_chat_is_404_message_not_found(env):
    chat_a, _q, _a = _chat(env)
    _chat_b, _qb, ab = _chat(env)
    r = _put(env, chat_a, ab, "up")
    assert r.status_code == 404 and r.json()["detail"] == {"error": "message_not_found"}


def test_streaming_answer_is_409(env):
    chat, _q, a = _chat(env)
    conv._LIVE_ANSWERS.add(a)
    env.store.execute(
        "UPDATE web_messages SET status = 'streaming' WHERE message_id = %s::uuid", (a,)
    )
    for r in (_put(env, chat, a, "up"), _delete(env, chat, a)):
        assert r.status_code == 409 and r.json()["detail"] == {"error": "answer_in_progress"}


def test_bad_ids_and_body_are_422(env):
    chat, _q, a = _chat(env)
    bad_chat = env.client.put(_url("nope", a), headers=_h(env), json={"rating": "up"})
    assert bad_chat.status_code == 422 and bad_chat.json()["detail"] == {
        "error": "invalid_conversation_id"
    }
    bad_msg = env.client.put(_url(chat, "nope"), headers=_h(env), json={"rating": "up"})
    assert bad_msg.status_code == 422 and bad_msg.json()["detail"] == {
        "error": "invalid_message_id"
    }
    assert _put(env, chat, a, "meh").status_code == 422
    extra = env.client.put(_url(chat, a), headers=_h(env), json={"rating": "up", "who": "me"})
    assert extra.status_code == 422


def test_purged_chat_is_404_and_ratings_cascade(env):
    chat, _q, a = _chat(env)
    assert _put(env, chat, a, "up").status_code == 200
    assert env.client.delete(f"/api/v1/conversations/{chat}", headers=_h(env)).status_code == 200
    assert _rows(env, a) == []
    assert _put(env, chat, a, "up").status_code == 404


def test_switch_branch_returns_the_callers_ratings(env):
    chat, q1, a1, a2 = _two_versions(env)
    assert _put(env, chat, a1, "up").status_code == 200
    assert _put(env, chat, a2, "down").status_code == 200
    for target, expect in ((a1, "up"), (a2, "down")):
        r = env.client.post(
            f"/api/v1/conversations/{chat}/branch", headers=_h(env), json={"message_id": target}
        )
        assert r.status_code == 200, r.text
        got = {m["message_id"]: m["rating"] for m in r.json()["messages"]}
        assert got[target] == expect


def test_rating_an_older_version_is_allowed(env):
    chat, _q1, a1, _a2 = _two_versions(env)
    assert _put(env, chat, a1, "down").status_code == 200
    env.client.post(
        f"/api/v1/conversations/{chat}/branch", headers=_h(env), json={"message_id": a1}
    )
    assert _detail_ratings(env, chat)[a1] == "down"


def test_ratings_fire_no_hooks(env, monkeypatch):
    import hooks

    fired: list = []
    monkeypatch.setattr(hooks, "fire", lambda *a, **k: fired.append(a))
    monkeypatch.setattr(hooks, "fire_background", lambda *a, **k: fired.append(a))
    chat, _q, a = _chat(env)
    fired.clear()
    assert _put(env, chat, a, "up").status_code == 200
    assert _delete(env, chat, a).status_code == 204
    assert fired == []


def test_fork_starts_unrated(env):
    chat, _q, a = _chat(env)
    assert _put(env, chat, a, "up").status_code == 200
    before = conv.answer_rating_counts()
    fork = env.client.post(
        f"/api/v1/conversations/{chat}/fork", headers=_h(env), json={"message_id": a}
    )
    assert fork.status_code == 201, fork.text
    assert all(v is None for v in _detail_ratings(env, fork.json()["conversation_id"]).values())
    assert conv.answer_rating_counts() == before


# ── admin counts ────────────────────────────────────────────────────────────


def _clear_ratings(env):
    env.store.execute("DELETE FROM web_message_ratings")


def test_admin_counts_by_model(env):
    _clear_ratings(env)
    env.store.execute("INSERT INTO users (id) VALUES ('carol') ON CONFLICT DO NOTHING")
    ca, _q, a1 = _chat(env)
    cb, _q2, a2 = _chat(env)
    cc, _q3, a3 = _chat(env, "carol")
    cd, _q4, a4 = _chat(env)
    env.store.execute(
        "UPDATE web_messages SET model = 'm1' WHERE message_id = ANY(%s::uuid[])", ([a1, a2, a3],)
    )
    env.store.execute("UPDATE web_messages SET model = 'm2' WHERE message_id = %s::uuid", (a4,))
    assert _put(env, ca, a1, "up").status_code == 200
    assert _put(env, cb, a2, "down").status_code == 200
    assert _put(env, cc, a3, "up", "carol").status_code == 200
    assert _put(env, cd, a4, "up").status_code == 200
    r = env.client.get("/api/v1/admin/answer-ratings", headers=env.admin_headers("carol"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"models"}
    assert body["models"] == [
        {"model": "m1", "up": 2, "down": 1},
        {"model": "m2", "up": 1, "down": 0},
    ]
    assert all(set(m) == {"model", "up", "down"} for m in body["models"])


def test_admin_counts_refused_for_members(env):
    assert env.client.get("/api/v1/admin/answer-ratings", headers=_h(env)).status_code == 403
    assert env.client.get("/api/v1/admin/answer-ratings").status_code in (401, 403)


def test_admin_counts_db_error_is_503(env, monkeypatch):
    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(conv, "answer_rating_counts", boom)
    r = env.client.get("/api/v1/admin/answer-ratings", headers=env.admin_headers("alice"))
    assert r.status_code == 503 and r.json()["detail"] == {"error": "ratings_unavailable"}


# ── migration ───────────────────────────────────────────────────────────────


def test_migration_095_is_idempotent(env):
    from tests._chat_attachments_db import _MIGRATIONS

    sql = (_MIGRATIONS / "095-web-message-ratings.sql").read_text()
    env.store.execute(sql)
    env.store.execute(sql)
    pk = env.store.fetch_all(
        "SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid "
        "AND a.attnum = ANY(i.indkey) WHERE i.indrelid = 'web_message_ratings'::regclass "
        "AND i.indisprimary ORDER BY a.attname"
    )
    assert [r["attname"] for r in pk] == ["message_id", "user_id"]


# ── export / import ─────────────────────────────────────────────────────────


def test_filter_ratings_for_import(env):
    from services.user_export import _filter_ratings_for_import

    _chat_a, _q, mine = _chat(env)
    _chat_b, _q2, other = _chat(env, "bob")
    env.store.execute(
        "UPDATE web_messages SET user_id = 'alice' WHERE message_id = %s::uuid", (mine,)
    )
    rows = [
        {"message_id": mine, "user_id": "x", "rating": 1},
        {"message_id": other, "user_id": "x", "rating": 1},
        {"message_id": str(uuid.uuid4()), "user_id": "x", "rating": -1},
        {"message_id": "not-a-uuid", "user_id": "x", "rating": 1},
    ]
    kept, dropped = _filter_ratings_for_import(env.store, "alice", rows)
    assert [r["message_id"] for r in kept] == [mine] and dropped == 3


def test_filter_ratings_for_import_sets_the_new_member(env):
    """VERIFY-PLAN: a kept row without user_id must not insert as 'default' (owner invariant)."""
    from services.user_export import _filter_ratings_for_import

    _chat_a, _q, mine = _chat(env)
    env.store.execute(
        "UPDATE web_messages SET user_id = 'alice' WHERE message_id = %s::uuid", (mine,)
    )
    kept, dropped = _filter_ratings_for_import(
        env.store, "alice", [{"message_id": mine, "rating": 1}]
    )
    assert dropped == 0 and kept == [{"message_id": mine, "rating": 1, "user_id": "alice"}]


def test_import_counts_are_added():
    """The ratings filter's drops and the insert's skips are summed, not overwritten."""
    from services import user_export

    class Meta:
        def fetch_all(self, *_a, **_k):
            return []

        def execute(self, *_a, **_k):
            raise RuntimeError("conflict")

    rows = [{"message_id": str(uuid.uuid4()), "user_id": "n", "rating": 1}]
    kept, dropped = user_export._filter_ratings_for_import(Meta(), "n", rows + rows)
    assert kept == [] and dropped == 2
    ok = {"message_id": str(uuid.uuid4()), "user_id": "n", "rating": 1}
    _ins, skipped = user_export._insert_rows_for_table(Meta(), "web_message_ratings", [ok])
    assert dropped + skipped == 3


def _export_and_import(env, tmp_path, monkeypatch, *, delete_source_chat: str | None):
    """Export alice with the real function, optionally free her message ids, import a new member."""
    from services import user_export

    monkeypatch.setattr(user_export, "_USER_EXPORT_DIR", tmp_path / "exports")
    # The scratch ``users`` stub carries only what chat tests need; the import creates a login.
    env.store.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS email TEXT, "
        "ADD COLUMN IF NOT EXISTS password_hash TEXT, "
        "ADD COLUMN IF NOT EXISTS role TEXT, "
        "ADD COLUMN IF NOT EXISTS disabled BOOLEAN NOT NULL DEFAULT FALSE, "
        "ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
        "ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMPTZ, "
        "ADD COLUMN IF NOT EXISTS display_name TEXT, "
        "ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 0"
    )
    env.store.execute("DELETE FROM users WHERE email = 'newmember@example.com'")
    data, filename = user_export.export_user("alice")
    path = tmp_path / "exports" / filename
    path.write_bytes(data)
    if delete_source_chat is not None:
        r = env.client.delete(f"/api/v1/conversations/{delete_source_chat}", headers=_h(env))
        assert r.status_code == 200, r.text
    else:
        # A chat still here refuses the import, so the archive's chat takes a new id: the
        # message ids stay the living member's.
        _rekey_chats(path)
    return user_export.import_user(path, "newmember@example.com", "correct-horse-battery-1")


def _rekey_chats(path) -> None:
    with zipfile.ZipFile(path) as src:
        entries = {name: src.read(name) for name in src.namelist()}
    new_ids: dict[str, str] = {}
    for name in ("postgres/web_conversations.json", "postgres/web_messages.json"):
        rows = json.loads(entries[name])
        for row in rows:
            old = row["conversation_id"]
            row["conversation_id"] = new_ids.setdefault(old, str(uuid.uuid4()))
        entries[name] = json.dumps(rows)
    with zipfile.ZipFile(path, "w") as dst:
        for name, data in entries.items():
            dst.writestr(name, data)


def test_export_import_round_trip_keeps_ratings(env, tmp_path, monkeypatch):
    chat, _q, a = _chat(env)
    assert _put(env, chat, a, "up").status_code == 200
    receipt = _export_and_import(env, tmp_path, monkeypatch, delete_source_chat=chat)
    new_id = str(receipt.new_user_id)
    rows = env.store.fetch_all(
        "SELECT message_id, rating FROM web_message_ratings WHERE user_id = %s", (new_id,)
    )
    assert [(str(r["message_id"]), r["rating"]) for r in rows] == [(a, 1)]


def test_same_instance_import_drops_ratings_and_counts_them(env, tmp_path, monkeypatch):
    chat, _q, a = _chat(env)
    assert _put(env, chat, a, "up").status_code == 200
    receipt = _export_and_import(env, tmp_path, monkeypatch, delete_source_chat=None)
    new_id = str(receipt.new_user_id)
    rows = env.store.fetch_all("SELECT 1 FROM web_message_ratings WHERE user_id = %s", (new_id,))
    assert rows == []
    assert receipt.leaf_pk_collisions_per_table.get("web_message_ratings") == 1
