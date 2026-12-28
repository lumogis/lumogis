# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1189 against a real Postgres and Qdrant: a replaced shared file and a deleted one.

The model is faked. Skips when the real stack is unreachable.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from auth import UserContext
from tests.helpers.ingest_harness import _Scanner
from tests.integration._pgguard import require_postgres
from visibility import visible_qdrant_filter

import config
from services import document_purge
from services import inbox_look
from services import ingest
from services import projection

COLLECTION = "documents"


class _Embedder:
    vector_size = 768

    def __init__(self, size: int):
        self.vector_size = size

    def ping(self):
        return True

    def embed(self, text):
        return [1.0] + [0.0] * (self.vector_size - 1)

    def embed_batch(self, texts):
        return [self.embed(t) for t in texts]


@pytest.fixture
def env(tmp_path, monkeypatch):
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
            vs.create_collection(COLLECTION, 768)
            vs.count(COLLECTION)
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres/Qdrant")

    size = vs._client.get_collection(COLLECTION).config.params.vectors.size
    inbox = (tmp_path / "workspace" / "inbox").resolve()
    inbox.mkdir(parents=True)
    owner = f"own-{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv("WORKSPACE_PATH", str(inbox.parent))
    monkeypatch.setenv("LUMOGIS_INBOX_PATH", str(inbox))
    monkeypatch.setenv("INBOX_OWNER_USER_ID", owner)
    monkeypatch.setenv("LUMOGIS_INBOX_STABILITY_DELAY_MS", "500")
    monkeypatch.setitem(config._instances, "vector_store", vs)
    monkeypatch.setitem(config._instances, "metadata_store", ms)
    embedder = _Embedder(size)
    monkeypatch.setattr(config, "get_embedder", lambda: embedder)
    monkeypatch.setattr(config, "get_injection_scanner", lambda: _Scanner())
    monkeypatch.setattr(config, "get_graph_mode", lambda: "disabled")
    monkeypatch.setattr(
        config, "get_extractors", lambda: {".txt": lambda p: Path(p).read_text(encoding="utf-8")}
    )
    monkeypatch.setattr(ingest, "_emit_document_ingested_and_entities", lambda **k: [])
    inbox_look.reset()
    ms.execute(
        "INSERT INTO users (id, email, password_hash, role, disabled, allows_shared) "
        "VALUES (%s, %s, 'not-a-real-hash', 'user', FALSE, TRUE)",
        (owner, f"{owner}@home.lan"),
    )

    ns = type("Env", (), {})()
    ns.ms, ns.vs, ns.owner, ns.inbox, ns.size = ms, vs, owner, inbox, size
    yield ns
    inbox_look.reset()
    vs.delete_where(COLLECTION, {"must": [{"key": "user_id", "match": {"value": owner}}]})
    for table in ("file_index", "user_batch_jobs", "purged_documents"):
        ms.execute(f"DELETE FROM {table} WHERE user_id = %s", (owner,))
    ms.execute("DELETE FROM users WHERE id = %s", (owner,))


def _rows(env, scope: str) -> list[dict]:
    return env.ms.fetch_all(
        "SELECT * FROM file_index WHERE user_id = %s AND scope = %s", (env.owner, scope)
    )


def _others_find(env) -> str:
    """What another member's search returns from this owner's documents."""
    other = UserContext(user_id="someone-else", is_authenticated=True)
    hits = env.vs.search(
        COLLECTION,
        [1.0] + [0.0] * (env.size - 1),
        100,
        0.0,
        filter=visible_qdrant_filter(other, "shared"),
    )
    return " ".join(h["payload"]["text"] for h in hits if h["payload"].get("user_id") == env.owner)


def _index_and_share(env, path: Path) -> dict:
    inbox_look.look()
    (row,) = _rows(env, "personal")
    projection.project_file(
        row, target_scope="shared", actor=UserContext(user_id=env.owner, is_authenticated=True)
    )
    assert "old words" in _others_find(env)
    return row


def test_a_replaced_shared_file_is_found_with_its_new_text(env):
    path = env.inbox / "plan.txt"
    path.write_text("old words", encoding="utf-8")
    row = _index_and_share(env, path)
    assert row["source_size"] == path.stat().st_size

    path.write_text("# new words\n\n" + "a much longer second version. " * 400, encoding="utf-8")
    inbox_look.look()

    found = _others_find(env)
    assert "new words" in found and "old words" not in found
    (own,), (copy,) = _rows(env, "personal"), _rows(env, "shared")
    for column in ("file_hash", "chunk_count", "file_type", "ocr_used"):
        assert copy[column] == own[column], column
    assert own["chunk_count"] > 1 and own["source_size"] == path.stat().st_size

    # an unchanged document does not move to the top of the Library
    env.ms.execute("UPDATE file_index SET source_mtime_ns = NULL WHERE user_id = %s", (env.owner,))
    inbox_look.look()
    (again,) = _rows(env, "shared")
    assert again["updated_at"] == copy["updated_at"]


def test_a_shared_file_that_lost_its_text_is_repaired_by_the_first_look(env):
    path = env.inbox / "plan.txt"
    path.write_text("old words", encoding="utf-8")
    row = _index_and_share(env, path)
    env.vs.delete_where(
        COLLECTION,
        {
            "must": [
                {"key": "user_id", "match": {"value": env.owner}},
                {"key": "scope", "match": {"value": "shared"}},
            ]
        },
    )
    env.ms.execute("UPDATE file_index SET source_mtime_ns = NULL WHERE id = %s", (row["id"],))
    assert _others_find(env) == ""

    inbox_look.look()

    assert "old words" in _others_find(env)


def test_a_deleted_document_does_not_come_back(env):
    path = env.inbox / "plan.txt"
    path.write_text("old words", encoding="utf-8")
    row = _index_and_share(env, path)
    st = path.stat()

    assert not document_purge.purge_document(user_id=env.owner, document_id=row["id"]).partial
    inbox_look.look()

    assert _rows(env, "personal") == [] and _rows(env, "shared") == []
    assert _others_find(env) == ""
    gone = env.ms.fetch_one(
        "SELECT source_mtime_ns, source_size FROM purged_documents WHERE user_id = %s",
        (env.owner,),
    )
    assert (gone["source_mtime_ns"], gone["source_size"]) == (st.st_mtime_ns, st.st_size)

    os.utime(path, (1_000_000, 1_000_000))  # another file, with an older time
    inbox_look.look()
    assert len(_rows(env, "personal")) == 1


@pytest.mark.parametrize("why", ["household copy failed", "partly blocked"])
def test_a_replacement_read_in_part_and_then_deleted_stays_deleted(env, monkeypatch, why):
    path = env.inbox / "plan.txt"
    path.write_text("old words", encoding="utf-8")
    row = _index_and_share(env, path)
    with monkeypatch.context() as broken:
        if why == "partly blocked":
            real = ingest._ingest_chunked_text
            broken.setattr(ingest, "_ingest_chunked_text", lambda **k: (real(**k)[0], 1))
        else:
            broken.setattr(projection, "reproject_shared_on_reingest", lambda *a, **k: False)
        path.write_text("new words, a second version", encoding="utf-8")
        inbox_look.look()
    (read,) = _rows(env, "personal")
    assert read["source_mtime_ns"] is None

    assert not document_purge.purge_document(user_id=env.owner, document_id=row["id"]).partial
    inbox_look.reset()  # a restart
    inbox_look.look()

    assert _rows(env, "personal") == [] and _rows(env, "shared") == []
    assert (
        env.vs._client.count(
            COLLECTION,
            count_filter={"must": [{"key": "user_id", "match": {"value": env.owner}}]},
        ).count
        == 0
    )


def test_a_document_deleted_while_its_file_is_read_stays_deleted(env, monkeypatch):
    path = env.inbox / "plan.txt"
    path.write_text("old words", encoding="utf-8")
    row = _index_and_share(env, path)

    def delete_then_extract(p):
        assert not document_purge.purge_document(user_id=env.owner, document_id=row["id"]).partial
        return Path(p).read_text(encoding="utf-8")

    monkeypatch.setattr(config, "get_extractors", lambda: {".txt": delete_then_extract})
    path.write_text("new words, a second version", encoding="utf-8")
    inbox_look.look()
    inbox_look.reset()  # a restart
    inbox_look.look()

    assert path.exists()
    assert _rows(env, "personal") == [] and _rows(env, "shared") == []
    assert (
        env.vs._client.count(
            COLLECTION,
            count_filter={"must": [{"key": "user_id", "match": {"value": env.owner}}]},
        ).count
        == 0
    )


def test_a_waiting_continuation_does_not_swallow_a_plain_scan(env):
    insert = (
        "INSERT INTO user_batch_jobs (user_id, kind, payload, status, run_after) "
        "VALUES (%s, 'ingest_folder', %s::jsonb, 'pending', NOW() + INTERVAL '1 day')"
    )
    env.ms.execute(
        insert, (env.owner, '{"path": "/lib", "reread_older": false, "resume_after": "a.txt"}')
    )
    assert ingest._inflight_ingest_folder_paths(env.owner) == set()
    env.ms.execute(
        insert, (env.owner, '{"path": "/other", "reread_older": false, "resume_after": null}')
    )
    assert ingest._inflight_ingest_folder_paths(env.owner) == {"/other"}


def test_a_copy_finished_during_the_wait_of_a_deleted_document_stays_deleted(env, monkeypatch):
    path = env.inbox / "plan.txt"
    path.write_text("old words", encoding="utf-8")
    row = _index_and_share(env, path)
    path.write_text("new words, half", encoding="utf-8")
    real = ingest.wait_for_stable_file

    def finish_the_copy_then_delete(p, **kwargs):
        path.write_text("new words, a second version, whole", encoding="utf-8")
        assert not document_purge.purge_document(user_id=env.owner, document_id=row["id"]).partial
        return real(p, **kwargs)

    monkeypatch.setattr(ingest, "wait_for_stable_file", finish_the_copy_then_delete)
    inbox_look.look()
    monkeypatch.setattr(ingest, "wait_for_stable_file", real)
    inbox_look.reset()  # a restart
    inbox_look.look()

    assert _rows(env, "personal") == [] and _rows(env, "shared") == []
    assert _others_find(env) == ""
