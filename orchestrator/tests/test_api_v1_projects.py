# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/projects`` and the project filters of the chat routes (LUM-1040).

Real Postgres, real routes (``make_turn_env``); two members and an admin. Skips (fails under
``LUMOGIS_REQUIRE_INTEGRATION_DB=1``) without Postgres.
"""

from __future__ import annotations

import uuid

import pytest
from tests._chat_attachments_db import FakeVectorStore
from tests._chat_attachments_db import scratch_attachments_db
from tests._chat_turn_attachments import make_turn_env

import config


@pytest.fixture(scope="module")
def store():
    with scratch_attachments_db() as s:
        yield s


@pytest.fixture
def env(monkeypatch, tmp_path, store):
    e = make_turn_env(monkeypatch, tmp_path, store)
    store.execute("TRUNCATE projects, web_conversations RESTART IDENTITY CASCADE")
    store.execute("INSERT INTO users (id) VALUES ('carol')")
    e.vs = FakeVectorStore()
    monkeypatch.setitem(config._instances, "vector_store", e.vs)
    return e


def _h(env, who):
    return env.admin_headers(who) if who == "carol" else env.headers(who)


def _mk(env, who="alice", name="Bathroom", instructions="1960s house"):
    r = env.client.post(
        "/api/v1/projects", headers=_h(env, who), json={"name": name, "instructions": instructions}
    )
    assert r.status_code == 201, r.text
    return r.json()


def _doc(env, path, owner="alice", scope="personal", pf=None, text="body"):
    doc = env.store.fetch_one(
        "INSERT INTO file_index "
        "(file_path, user_id, scope, chunk_count, file_type, published_from) "
        "VALUES (%s, %s, %s, 1, '.pdf', %s) RETURNING id",
        (path, owner, scope, pf),
    )["id"]
    env.vs.put(owner, path, scope, [text])
    return doc


def test_create_get_update_share_delete_happy_path(env):
    p = _mk(env)
    assert p["is_owner"] and p["scope"] == "personal" and "user_id" not in p
    pid = p["project_id"]
    got = env.client.get(f"/api/v1/projects/{pid}", headers=_h(env, "alice"))
    assert got.status_code == 200 and got.json()["name"] == "Bathroom"
    up = env.client.put(
        f"/api/v1/projects/{pid}", headers=_h(env, "alice"), json={"name": "Kitchen"}
    )
    assert up.status_code == 200 and up.json()["name"] == "Kitchen"
    assert up.json()["instructions"] == "1960s house"
    cleared = env.client.put(
        f"/api/v1/projects/{pid}", headers=_h(env, "alice"), json={"instructions": ""}
    )
    assert cleared.json()["instructions"] == ""
    sh = env.client.post(f"/api/v1/projects/{pid}/share", headers=_h(env, "alice"))
    assert sh.status_code == 200 and sh.json()["scope"] == "shared"
    assert (
        env.client.post(f"/api/v1/projects/{pid}/share", headers=_h(env, "alice")).status_code
        == 200
    )
    un = env.client.delete(f"/api/v1/projects/{pid}/share", headers=_h(env, "alice"))
    assert un.json()["scope"] == "personal"
    assert env.client.delete(f"/api/v1/projects/{pid}", headers=_h(env, "alice")).status_code == 204
    assert env.client.get(f"/api/v1/projects/{pid}", headers=_h(env, "alice")).status_code == 404


def test_empty_put_changes_nothing_and_bad_input_is_422(env):
    pid = _mk(env)["project_id"]
    before = env.client.get(f"/api/v1/projects/{pid}", headers=_h(env, "alice")).json()
    same = env.client.put(f"/api/v1/projects/{pid}", headers=_h(env, "alice"), json={})
    assert same.status_code == 200 and same.json()["updated_at"] == before["updated_at"]
    h = _h(env, "alice")
    for body in ({"name": ""}, {"name": "   "}, {"name": "x" * 81}):
        r = env.client.post("/api/v1/projects", headers=h, json=body)
        assert (r.status_code, r.json()["detail"]) == (422, {"error": "invalid_name"})
    long = env.client.post("/api/v1/projects", headers=h, json={"name": "x" * 201})
    assert long.status_code == 422 and isinstance(long.json()["detail"], list)
    null_name = env.client.put(f"/api/v1/projects/{pid}", headers=h, json={"name": None})
    assert null_name.json()["detail"] == {"error": "invalid_name"}
    big = env.client.put(f"/api/v1/projects/{pid}", headers=h, json={"instructions": "y" * 2001})
    assert big.json()["detail"] == {"error": "invalid_instructions"}


def test_other_members_personal_project_is_404_everywhere(env):
    pid = _mk(env)["project_id"]
    doc = _doc(env, "/u/a/a.pdf")
    base = f"/api/v1/projects/{pid}"
    for who in ("bob", "carol"):
        h = _h(env, who)
        calls = [
            env.client.get(base, headers=h),
            env.client.put(base, headers=h, json={"name": "x"}),
            env.client.delete(base, headers=h),
            env.client.post(base + "/share", headers=h),
            env.client.get(base + "/files", headers=h),
            env.client.post(base + "/files", headers=h, json={"document_id": doc}),
            env.client.delete(base + f"/files/{uuid.uuid4()}", headers=h),
        ]
        assert [c.status_code for c in calls] == [404] * 7
        assert {c.json()["detail"]["error"] for c in calls} == {"project_not_found"}
        assert env.client.get("/api/v1/projects", headers=h).json() == {"projects": []}
    assert (
        env.client.get("/api/v1/projects/not-a-uuid", headers=_h(env, "alice")).status_code == 404
    )


def test_shared_project_is_readable_not_editable_by_others(env):
    pid = _mk(env)["project_id"]
    env.client.post(f"/api/v1/projects/{pid}/share", headers=_h(env, "alice"))
    h = _h(env, "bob")
    got = env.client.get(f"/api/v1/projects/{pid}", headers=h)
    assert got.status_code == 200 and got.json()["is_owner"] is False
    base = f"/api/v1/projects/{pid}"
    forbidden = [
        env.client.put(base, headers=h, json={"name": "x"}),
        env.client.delete(base, headers=h),
        env.client.post(base + "/share", headers=h),
        env.client.delete(base + "/share", headers=h),
        env.client.post(base + "/files", headers=h, json={"document_id": 1}),
        env.client.delete(base + f"/files/{uuid.uuid4()}", headers=h),
    ]
    assert [c.status_code for c in forbidden] == [403] * 6
    assert {c.json()["detail"]["error"] for c in forbidden} == {"not_project_owner"}
    env.store.execute("UPDATE users SET allows_shared = FALSE WHERE id = 'bob'")
    assert env.client.get(base, headers=h).status_code == 404


def test_file_routes_and_codes(env):
    pid = _mk(env)["project_id"]
    h = _h(env, "alice")
    doc = _doc(env, "/u/a/a.pdf")
    added = env.client.post(f"/api/v1/projects/{pid}/files", headers=h, json={"document_id": doc})
    assert added.status_code == 201 and added.json()["available"] is True
    dup = env.client.post(f"/api/v1/projects/{pid}/files", headers=h, json={"document_id": doc})
    assert (dup.status_code, dup.json()["detail"]["error"]) == (409, "already_in_project")
    foreign = _doc(env, "/u/b/b.pdf", owner="bob")
    nf = env.client.post(f"/api/v1/projects/{pid}/files", headers=h, json={"document_id": foreign})
    assert (nf.status_code, nf.json()["detail"]["error"]) == (404, "document_not_found")
    env.store.execute(
        "INSERT INTO file_index (file_path, user_id, chunk_count) VALUES ('/u/a/e.pdf', 'alice', 0)"
    )
    empty = env.store.fetch_one("SELECT id FROM file_index WHERE file_path = '/u/a/e.pdf'")["id"]
    ni = env.client.post(f"/api/v1/projects/{pid}/files", headers=h, json={"document_id": empty})
    assert (ni.status_code, ni.json()["detail"]["error"]) == (409, "document_not_indexed")
    listing = env.client.get(f"/api/v1/projects/{pid}/files", headers=h).json()["files"]
    assert len(listing) == 1
    fid = listing[0]["id"]
    assert env.client.delete(f"/api/v1/projects/{pid}/files/{fid}", headers=h).status_code == 204
    gone = env.client.delete(f"/api/v1/projects/{pid}/files/{fid}", headers=h)
    assert (gone.status_code, gone.json()["detail"]["error"]) == (404, "file_not_found")
    for i in range(20):
        r = env.client.post(
            f"/api/v1/projects/{pid}/files",
            headers=h,
            json={"document_id": _doc(env, f"/u/a/{i}.pdf")},
        )
        assert r.status_code == 201
    over = env.client.post(
        f"/api/v1/projects/{pid}/files", headers=h, json={"document_id": _doc(env, "/u/a/x.pdf")}
    )
    assert (over.status_code, over.json()["detail"]["error"]) == (409, "too_many_files")


def test_non_owner_file_view_redacts_and_leaks_no_foreign_chat_ids(env):
    pid = _mk(env)["project_id"]
    ha, hb = _h(env, "alice"), _h(env, "bob")
    secret = _doc(env, "/u/a/Divorce settlement draft.pdf")
    env.client.post(f"/api/v1/projects/{pid}/files", headers=ha, json={"document_id": secret})
    env.client.post(f"/api/v1/projects/{pid}/share", headers=ha)
    ben_chat = str(uuid.uuid4())
    env.store.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, project_id, message_count) "
        "VALUES (%s::uuid, 'bob', %s::uuid, 1)",
        (ben_chat, pid),
    )
    ben_view = env.client.get(f"/api/v1/projects/{pid}/files", headers=hb)
    assert "Divorce" not in ben_view.text
    (f,) = ben_view.json()["files"]
    assert (f["available"], f["filename"], f["document_id"], f["household_can_read"]) == (
        False,
        None,
        None,
        None,
    )
    owner_view = env.client.get(f"/api/v1/projects/{pid}/files", headers=ha).json()["files"][0]
    assert owner_view["filename"] == "Divorce settlement draft.pdf"
    assert owner_view["household_can_read"] is False
    for url in ("/api/v1/projects", f"/api/v1/projects/{pid}", f"/api/v1/projects/{pid}/files"):
        assert ben_chat not in env.client.get(url, headers=ha).text


def test_project_filters_and_move_on_conversation_routes(env):
    pid = _mk(env)["project_id"]
    other = _mk(env, "bob", "Bob's")["project_id"]
    ha, hb = _h(env, "alice"), _h(env, "bob")
    cid = str(uuid.uuid4())
    env.store.execute(
        "INSERT INTO web_conversations (conversation_id, user_id, title, message_count) "
        "VALUES (%s::uuid, 'alice', 'Roof quote', 1)",
        (cid,),
    )
    moved = env.client.put(f"/api/v1/conversations/{cid}", headers=ha, json={"project_id": pid})
    assert moved.status_code == 200 and moved.json()["project_id"] == pid
    refused = env.client.put(f"/api/v1/conversations/{cid}", headers=ha, json={"project_id": other})
    assert (refused.status_code, refused.json()["detail"]["error"]) == (404, "project_not_found")
    listed = env.client.get(f"/api/v1/conversations?project_id={pid}", headers=ha).json()
    assert [c["conversation_id"] for c in listed["conversations"]] == [cid]
    assert listed["pinned"] == []
    assert (
        env.client.get(f"/api/v1/conversations?project_id={other}", headers=ha).status_code == 404
    )
    assert env.client.get("/api/v1/conversations?project_id=zzz", headers=ha).status_code == 422
    household = env.client.get(
        f"/api/v1/conversations?project_id={pid}&section=household", headers=ha
    )
    assert (household.status_code, household.json()["detail"]["error"]) == (
        422,
        "invalid_project_filter",
    )
    keep = env.client.put(f"/api/v1/conversations/{cid}", headers=ha, json={"title": "Roof"})
    assert keep.json()["project_id"] == pid
    # Bob's view of the same chat id: not his, never reveals a project
    assert (
        env.client.get(
            f"/api/v1/conversations/search?q=roof&project_id={other}", headers=ha
        ).status_code
        == 404
    )
    hit = env.client.get(f"/api/v1/conversations/search?q=roof&project_id={pid}", headers=ha)
    assert hit.status_code == 200 and [r["conversation_id"] for r in hit.json()["results"]] == [cid]
    assert hit.json()["results"][0]["project_id"] == pid
    elsewhere = env.client.get(
        f"/api/v1/conversations/search?q=roof&project_id={other}", headers=hb
    )
    assert elsewhere.status_code == 200 and elsewhere.json()["results"] == []
    removed = env.client.put(f"/api/v1/conversations/{cid}", headers=ha, json={"project_id": None})
    assert removed.json()["project_id"] is None
    after = env.client.get(f"/api/v1/conversations/search?q=roof&project_id={pid}", headers=ha)
    assert after.json()["results"] == []


def test_store_failure_is_503(env, monkeypatch):
    from services import projects

    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(projects, "list_visible", boom)
    r = env.client.get("/api/v1/projects", headers=_h(env, "alice"))
    assert (r.status_code, r.json()["detail"]) == (503, {"error": "store_unavailable"})
