# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Un-sharing against a real Postgres and Qdrant: no path leaves findable text behind.

Skips when the real stack is unreachable.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid

import pytest
from auth import UserContext
from fastapi import FastAPI
from fastapi.testclient import TestClient
from services.batch_handlers.share_document import ShareDocumentPayload
from services.batch_handlers.share_document import handle_share
from services.batch_handlers.share_document import handle_unshare
from services.integrity import actions
from services.integrity import checks
from services.share_lock import share_document_lock
from tests.integration._pgguard import require_postgres
from visibility import visible_qdrant_filter

import config
from services import admin_unshare
from services import document_purge
from services import documents as doc_svc
from services import projection

COLLECTION = "documents"


def _dim() -> int:
    try:
        return int(config.get_embedder().vector_size)
    except Exception:
        return 768


@pytest.fixture
def env(monkeypatch):
    try:
        from adapters.postgres_store import PostgresStore
        from adapters.qdrant_store import QdrantStore

        vs = QdrantStore(url=os.environ.get("QDRANT_URL", "http://qdrant:6333"))
        ms = PostgresStore(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            user=os.environ.get("POSTGRES_USER", "lumogis"),
            password=os.environ.get("POSTGRES_PASSWORD", "lumogis-dev"),
            dbname=os.environ.get("POSTGRES_DB", "lumogis"),
        )
        if not ms.ping():
            raise RuntimeError("postgres ping failed")
        try:
            vs.count(COLLECTION)
        except Exception:
            vs.create_collection(COLLECTION, _dim())
            vs.count(COLLECTION)
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres/Qdrant")

    monkeypatch.setitem(config._instances, "vector_store", vs)
    monkeypatch.setitem(config._instances, "metadata_store", ms)
    ns = type("Env", (), {})()
    ns.ms, ns.vs = ms, vs
    ns.owner = f"own-{uuid.uuid4().hex[:8]}"
    ns.path = f"/docs/{ns.owner}.md"
    # nothing listens here: every call raises, as with a stopped container
    ns.dead = QdrantStore(url="http://127.0.0.1:1")
    row = ms.fetch_one(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, scope) "
        "VALUES (%s, 'h', '.md', 2, %s, 'personal') RETURNING id",
        (ns.path, ns.owner),
    )
    ns.doc_id = int(row["id"])
    for i in range(2):
        vs.upsert(
            COLLECTION,
            str(uuid.uuid4()),
            _vector(),
            {
                "user_id": ns.owner,
                "file_path": ns.path,
                "chunk_index": i,
                "text": f"chunk {i}",
                "scope": "personal",
            },
        )
    yield ns
    vs.delete_where(COLLECTION, {"must": [{"key": "user_id", "match": {"value": ns.owner}}]})
    ms.execute("DELETE FROM file_index WHERE user_id = %s", (ns.owner,))
    ms.execute("DELETE FROM user_batch_jobs WHERE user_id = %s", (ns.owner,))
    ms.execute("DELETE FROM purged_documents WHERE user_id = %s", (ns.owner,))
    ms.close()  # ten connections per test; the CI run shares one Postgres


def _vector() -> list[float]:
    v = [0.0] * _dim()
    v[0] = 1.0
    return v


def _payload(env):
    return ShareDocumentPayload(document_id=env.doc_id)


def _share_now(env):
    src = env.ms.fetch_one("SELECT * FROM file_index WHERE id = %s", (env.doc_id,))
    projection.project_file(
        src, target_scope="shared", actor=UserContext(user_id=env.owner, is_authenticated=True)
    )


def _is_shared(env) -> bool:
    return bool(
        env.ms.fetch_one(
            "SELECT 1 AS x FROM file_index WHERE published_from = %s AND scope = 'shared'",
            (env.doc_id,),
        )
    )


def _shared_count(env) -> int:
    return env.vs.count_where(
        COLLECTION,
        {
            "must": [
                {"key": "published_from", "match": {"value": env.doc_id}},
                {"key": "scope", "match": {"value": "shared"}},
            ]
        },
    )


def _others_find(env) -> list[str]:
    """What another member's search returns from this document."""
    other = UserContext(user_id="someone-else", is_authenticated=True)
    hits = env.vs.search(
        COLLECTION, _vector(), 50, 0.0, filter=visible_qdrant_filter(other, "shared")
    )
    return [h["payload"]["text"] for h in hits if h["payload"].get("published_from") == env.doc_id]


def _client(env) -> TestClient:
    from authz import require_user
    from routes.scope import router

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_user] = lambda: UserContext(
        user_id=env.owner, is_authenticated=True
    )
    return TestClient(app)


def test_unshare_with_search_down_stays_shared_then_finishes(env, monkeypatch):
    _share_now(env)
    assert len(_others_find(env)) == 2
    job_id = doc_svc.unshare_document(env.owner, env.doc_id).job_id
    with monkeypatch.context() as m:
        m.setitem(config._instances, "vector_store", env.dead)
        with pytest.raises(RuntimeError):
            handle_unshare(user_id=env.owner, payload=_payload(env), job_id=job_id)
        assert _client(env).delete(f"/api/v1/files/{env.doc_id}/publish").status_code == 502
    assert _is_shared(env)
    assert len(_others_find(env)) == 2

    handle_unshare(user_id=env.owner, payload=_payload(env), job_id=job_id)
    assert not _is_shared(env)
    assert _others_find(env) == []
    assert _shared_count(env) == 0


def test_unshare_waits_for_a_running_share_and_leaves_nothing(env):
    _share_now(env)
    holding, late_done = threading.Event(), threading.Event()

    def running_share():
        with share_document_lock(env.doc_id, required=True):
            holding.set()
            time.sleep(1.0)
            env.vs.upsert(
                COLLECTION,
                str(uuid.uuid4()),
                _vector(),
                {
                    "user_id": env.owner,
                    "published_from": env.doc_id,
                    "scope": "shared",
                    "text": "written late",
                },
            )
            late_done.set()

    t = threading.Thread(target=running_share)
    t.start()
    assert holding.wait(10)
    resp = _client(env).delete(f"/api/v1/files/{env.doc_id}/publish")
    t.join()
    assert late_done.is_set()
    assert resp.status_code == 204, resp.text
    assert _shared_count(env) == 0
    assert not _is_shared(env)


def test_unshare_leaves_another_members_chunks_with_the_same_source_id(env):
    # An import gives documents new ids but keeps published_from.
    _share_now(env)
    other = f"oth-{uuid.uuid4().hex[:8]}"
    theirs = {"user_id": other, "published_from": env.doc_id, "scope": "shared", "text": "theirs"}
    env.vs.upsert(COLLECTION, str(uuid.uuid4()), _vector(), theirs)
    try:
        assert _client(env).delete(f"/api/v1/files/{env.doc_id}/publish").status_code == 204
        assert not _is_shared(env)
        assert _others_find(env) == ["theirs"]
    finally:
        env.vs.delete_where(COLLECTION, {"must": [{"key": "user_id", "match": {"value": other}}]})


def test_a_second_try_after_a_failed_unshare_is_accepted_and_finishes(env, monkeypatch):
    _share_now(env)
    first = doc_svc.unshare_document(env.owner, env.doc_id).job_id
    with monkeypatch.context() as m:
        m.setitem(config._instances, "vector_store", env.dead)
        with pytest.raises(RuntimeError):
            handle_unshare(user_id=env.owner, payload=_payload(env), job_id=first)
    env.ms.execute("UPDATE user_batch_jobs SET status = 'dead' WHERE id = %s", (first,))
    assert _is_shared(env)

    second = doc_svc.unshare_document(env.owner, env.doc_id).job_id
    assert second != first
    _run(env, second, "unshare")
    assert not _is_shared(env)
    assert _shared_count(env) == 0
    assert _others_find(env) == []


def _finish(env, job_id):
    env.ms.execute("UPDATE user_batch_jobs SET status = 'done' WHERE id = %s", (job_id,))


def _run(env, job_id, kind):
    handler = handle_share if kind == "share" else handle_unshare
    handler(user_id=env.owner, payload=_payload(env), job_id=job_id)
    _finish(env, job_id)


@pytest.mark.parametrize("first", ["share", "unshare"])
def test_share_then_unshare_ends_private_in_either_order(env, first):
    share = doc_svc.share_document(env.owner, env.doc_id).job_id
    unshare = doc_svc.unshare_document(env.owner, env.doc_id).job_id
    jobs = [(share, "share"), (unshare, "unshare")]
    if first == "unshare":
        jobs.reverse()
    for job_id, kind in jobs:
        _run(env, job_id, kind)
    assert not _is_shared(env)
    assert _shared_count(env) == 0


def test_a_new_share_after_both_finished_shares(env):
    _run(env, doc_svc.share_document(env.owner, env.doc_id).job_id, "share")
    _run(env, doc_svc.unshare_document(env.owner, env.doc_id).job_id, "unshare")
    _run(env, doc_svc.share_document(env.owner, env.doc_id).job_id, "share")
    assert _is_shared(env)
    assert _shared_count(env) == 2


def test_a_reused_waiting_share_job_ends_private(env):
    waiting = doc_svc.share_document(env.owner, env.doc_id).job_id
    _run(env, doc_svc.unshare_document(env.owner, env.doc_id).job_id, "unshare")
    assert doc_svc.share_document(env.owner, env.doc_id).job_id == waiting
    _run(env, waiting, "share")
    assert not _is_shared(env)


def test_only_a_newer_live_unshare_of_this_document_counts(env):
    from services.batch_handlers.share_document import _unshared_since

    def job(kind, document_id, status="pending"):
        row = env.ms.fetch_one(
            "INSERT INTO user_batch_jobs (user_id, kind, payload, status) "
            "VALUES (%s, %s, jsonb_build_object('document_id', %s::int), %s) RETURNING id",
            (env.owner, kind, document_id, status),
        )
        return int(row["id"])

    older = job("unshare_document", env.doc_id)
    mine = job("share_document", env.doc_id)
    assert older < mine
    job("unshare_document", env.doc_id, "dead")
    job("unshare_document", env.doc_id + 100000)
    job("share_document", env.doc_id)
    assert _unshared_since(env.owner, env.doc_id, mine) is False
    newer = job("unshare_document", env.doc_id)
    for status in ("pending", "running", "done"):
        env.ms.execute("UPDATE user_batch_jobs SET status = %s WHERE id = %s", (status, newer))
        assert _unshared_since(env.owner, env.doc_id, mine) is True


def _delete_while_search_is_down(env, monkeypatch):
    with monkeypatch.context() as m:
        m.setitem(config._instances, "vector_store", env.dead)
        assert document_purge.purge_document(user_id=env.owner, document_id=env.doc_id).partial
    env.ms.execute(
        "UPDATE purged_documents SET purged_at = NOW() - INTERVAL '1 hour' WHERE user_id = %s",
        (env.owner,),
    )


def _deletion_finished(env) -> bool:
    row = env.ms.fetch_one(
        "SELECT resolved_at FROM purged_documents WHERE user_id = %s AND document_id = %s",
        (env.owner, env.doc_id),
    )
    return row["resolved_at"] is not None


def _leftover(env) -> dict:
    """The Data check's finding for this document's shared text, as it is stored."""
    drafts = [
        d
        for d in checks._document_findings(env.vs.iter_points)
        if d.user_id == env.owner and d.detail.get("shared_copy")
    ]
    assert len(drafts) == 1
    return {"id": 1, "resolved_at": None, **vars(drafts[0])}


@pytest.mark.parametrize("first", ["sweep", "unshare"])
def test_the_deletion_sweep_and_an_unshare_wait_for_each_other(env, monkeypatch, first):
    _share_now(env)
    unshare = doc_svc.unshare_document(env.owner, env.doc_id).job_id
    _delete_while_search_is_down(env, monkeypatch)
    assert _shared_count(env) == 2

    steps = {
        "sweep": document_purge.sweep_document_purges,
        "unshare": lambda: _run(env, unshare, "unshare"),
    }
    order = [first, *(k for k in steps if k != first)]
    threads = [threading.Thread(target=steps[k], daemon=True) for k in order]
    with share_document_lock(env.doc_id, required=True):
        threads[0].start()
        time.sleep(0.3)
        threads[1].start()
        time.sleep(0.3)
        assert _shared_count(env) == 2  # the sweep waits for the lock
    for t in threads:
        t.join(30)
        assert not t.is_alive()
    assert _shared_count(env) == 0
    assert _others_find(env) == []
    assert _deletion_finished(env)


def test_the_sweep_leaves_a_document_that_is_only_unshared(env):
    _share_now(env)
    assert _client(env).delete(f"/api/v1/files/{env.doc_id}/publish").status_code == 204
    document_purge.sweep_document_purges()
    own = {"must": [{"key": "user_id", "match": {"value": env.owner}}]}
    assert env.vs.count_where(COLLECTION, own) == 2


def test_data_check_drops_shared_text_the_sweep_has_deleted(env, monkeypatch):
    _share_now(env)
    _delete_while_search_is_down(env, monkeypatch)
    finding = _leftover(env)
    assert checks.recheck_many([finding]) == {1: True}
    document_purge.sweep_document_purges()
    assert checks.recheck_many([finding]) == {1: False}


def test_removing_shared_text_before_the_sweep_does_not_stop_it(env, monkeypatch):
    _share_now(env)
    _delete_while_search_is_down(env, monkeypatch)
    actions._remove_orphan(_leftover(env))
    assert _shared_count(env) == 0
    document_purge.sweep_document_purges()
    assert _deletion_finished(env)
    own = {"must": [{"key": "user_id", "match": {"value": env.owner}}]}
    assert env.vs.count_where(COLLECTION, own) == 0


def _kept_with_pending_vectors(env, collection, table, pk, old_id, new_id) -> None:
    """As after deleting the member while search was down: the row names itself, points not."""
    env.ms.execute(f"UPDATE {table} SET published_from = {pk} WHERE {pk} = %s", (new_id,))
    env.ms.execute(
        "INSERT INTO member_erasures (erased_user_id, self_requested, kept_items) "
        "VALUES (%s, FALSE, %s::jsonb)",
        (env.owner, json.dumps([[collection, old_id, new_id]])),
    )


@pytest.fixture
def erased(env):
    if not env.vs._client.collection_exists("conversations"):
        env.vs.create_collection("conversations", _dim())
    yield
    mine = {"must": [{"key": "user_id", "match": {"value": env.owner}}]}
    env.vs.delete_where("conversations", mine)
    env.ms.execute("DELETE FROM notes WHERE user_id = %s", (env.owner,))
    env.ms.execute("DELETE FROM member_erasures WHERE erased_user_id = %s", (env.owner,))


def _admin_unshare(resource, pk):
    admin = UserContext(user_id="an-admin", role="admin", is_authenticated=True)
    return admin_unshare.admin_unshare(actor=admin, resource=resource, pk=str(pk))


def _assert_old_id_deletes_nothing(env, resource, old):
    audited = "SELECT count(*) AS n FROM audit_log WHERE input_summary = %s"
    summary = (f"admin_unshare {resource}/{old}",)
    before = env.ms.fetch_one(audited, summary)["n"]
    with pytest.raises(admin_unshare.SharedItemMoved):
        _admin_unshare(resource, old)
    assert env.ms.fetch_one(audited, summary)["n"] == before


@pytest.mark.parametrize("asked", ["new", "old"])  # "old": a list loaded before the deletion
def test_unsharing_a_kept_document_takes_the_points_with_the_old_id(env, erased, asked):
    _share_now(env)
    row = env.ms.fetch_one(
        "SELECT id FROM file_index WHERE published_from = %s AND scope = 'shared'", (env.doc_id,)
    )
    new_id = int(row["id"])
    _kept_with_pending_vectors(env, COLLECTION, "file_index", "id", env.doc_id, new_id)
    other = f"oth-{uuid.uuid4().hex[:8]}"
    theirs = {"user_id": other, "published_from": env.doc_id, "scope": "shared", "text": "theirs"}
    env.vs.upsert(COLLECTION, str(uuid.uuid4()), _vector(), theirs)
    try:
        assert len(_others_find(env)) == 3

        pk = new_id
        if asked == "old":
            _assert_old_id_deletes_nothing(env, "files", env.doc_id)
            assert len(_others_find(env)) == 3
            assert env.ms.fetch_one("SELECT 1 AS x FROM file_index WHERE id = %s", (new_id,))
        assert _admin_unshare("files", pk)["unshared"] is True

        assert _others_find(env) == ["theirs"]
        assert env.ms.fetch_one("SELECT 1 AS x FROM file_index WHERE id = %s", (new_id,)) is None
        with pytest.raises(admin_unshare.SharedItemNotFound):
            _admin_unshare("files", pk)
        assert _others_find(env) == ["theirs"]
    finally:
        env.vs.delete_where(COLLECTION, {"must": [{"key": "user_id", "match": {"value": other}}]})


@pytest.mark.parametrize("asked", ["new", "old"])
def test_unsharing_a_kept_note_takes_the_point_with_the_old_id(env, erased, asked):
    insert = (
        "INSERT INTO notes (text, user_id, scope, published_from) "
        "VALUES ('t', %s, %s, %s) RETURNING note_id::text AS id"
    )
    old = env.ms.fetch_one(insert, (env.owner, "personal", None))["id"]
    new = env.ms.fetch_one(insert, (env.owner, "shared", old))["id"]
    info = env.vs._client.get_collection("conversations")
    vector = [1.0] + [0.0] * (info.config.params.vectors.size - 1)
    payload = {"user_id": env.owner, "published_from": old, "scope": "shared", "note_id": old}
    env.vs.upsert("conversations", str(uuid.uuid4()), vector, payload)
    _kept_with_pending_vectors(env, "conversations", "notes", "note_id", old, new)
    mine = {"must": [{"key": "user_id", "match": {"value": env.owner}}]}
    assert env.vs.count_where("conversations", mine) == 1

    pk = new
    if asked == "old":
        _assert_old_id_deletes_nothing(env, "notes", old)
        assert env.vs.count_where("conversations", mine) == 1
        assert env.ms.fetch_one("SELECT 1 AS x FROM notes WHERE note_id = %s", (new,))
    assert _admin_unshare("notes", pk)["unshared"] is True

    assert env.vs.count_where("conversations", mine) == 0
    assert env.ms.fetch_one("SELECT 1 AS x FROM notes WHERE note_id = %s", (new,)) is None
    with pytest.raises(admin_unshare.SharedItemNotFound):
        _admin_unshare("notes", pk)


def test_a_count_in_a_collection_that_does_not_exist_is_zero(env):
    absent = f"absent-{uuid.uuid4().hex}"
    assert env.vs.count_where(absent, {"must": [{"key": "user_id", "match": {"value": "x"}}]}) == 0
