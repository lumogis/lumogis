# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Renewing the search index against a real Postgres and Qdrant: in place, nothing comes back.

Skips when the real stack is unreachable.
"""

from __future__ import annotations

import os
import uuid

import pytest
from auth import UserContext
from tests._search_refresh_fakes import Embedder
from tests._search_refresh_fakes import vector
from tests.integration._pgguard import require_postgres

import config
from services import app_update
from services import ollama_model_install
from services import projection
from services import search_refresh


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
        size = vs.vector_size("documents") or 768
        for name in search_refresh.COLLECTIONS:
            vs.create_collection(name, size)
    except Exception as exc:  # pragma: no cover - env-dependent
        require_postgres(exc, what="Postgres/Qdrant")

    embedder = Embedder()
    embedder.size = size
    for key, value in (("vector_store", vs), ("metadata_store", ms), ("embedder", embedder)):
        monkeypatch.setitem(config._instances, key, value)
    monkeypatch.setattr(search_refresh, "MAX_PAUSE_S", 0)
    monkeypatch.setattr(app_update, "update_unfinished", lambda: False)
    monkeypatch.setattr(ollama_model_install, "in_progress", lambda: False)
    spaces = ms.fetch_one(
        "SELECT value FROM app_settings WHERE key = %s", (search_refresh.SETTING,)
    )
    search_refresh.reset_for_tests()
    ns = type("Env", (), {})()
    ns.ms, ns.vs, ns.embedder, ns.size = ms, vs, embedder, size
    ns.owner = f"own-{uuid.uuid4().hex[:8]}"
    yield ns
    search_refresh.reset_for_tests()
    for name in search_refresh.COLLECTIONS:
        vs.delete_where(name, {"must": [{"key": "user_id", "match": {"value": ns.owner}}]})
    for table in ("file_index", "memories", "signals"):
        ms.execute(f"DELETE FROM {table} WHERE user_id = %s", (ns.owner,))  # noqa: S608
    ms.execute("DELETE FROM app_settings WHERE key = %s", (search_refresh.SETTING,))
    if spaces:
        ms.execute(
            "INSERT INTO app_settings (key, value) VALUES (%s, %s)",
            (search_refresh.SETTING, spaces["value"]),
        )
    ms.close()


def _count(env, collection) -> int:
    return env.vs.count_where(
        collection, {"must": [{"key": "user_id", "match": {"value": env.owner}}]}
    )


def _legacy(env, collection, payload, text) -> str:
    """A point as it was written before this version: no mark."""
    point_id = str(uuid.uuid4())
    payload = {"user_id": env.owner, "scope": "personal", **payload}
    env.vs.upsert(collection, point_id, vector(text, "old", env.size), payload)
    env.vs._client.delete_payload(collection, keys=["embed_space"], points=[point_id], wait=True)
    return point_id


def _find(env, collection, text, user) -> list[str]:
    from visibility import visible_qdrant_filter

    other = UserContext(user_id=user, is_authenticated=True)
    hits = env.vs.search(
        collection,
        vector(text, "new", env.size),
        10,
        0.9,
        filter=visible_qdrant_filter(other),
    )
    return [h["id"] for h in hits]


def test_legacy_points_are_renewed_and_nothing_comes_back(env):
    ms, vs = env.ms, env.vs
    path = f"/docs/{env.owner}.md"
    doc_id = ms.fetch_one(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, scope) "
        "VALUES (%s, 'h', '.md', 2, %s, 'personal') RETURNING id",
        (path, env.owner),
    )["id"]
    chunks = {}
    for i, text in enumerate(("Der Zaun ist blau", "Die Garage ist leer")):
        chunks[text] = _legacy(
            env, "documents", {"file_path": path, "chunk_index": i, "text": text}, text
        )
    src = ms.fetch_one("SELECT * FROM file_index WHERE id = %s", (doc_id,))
    projection.project_file(
        src, target_scope="shared", actor=UserContext(user_id=env.owner, is_authenticated=True)
    )
    memory_ids = {}
    for text in ("Oma mag Kirschen", "Der Ersatzschlüssel"):
        memory_id = uuid.uuid4().hex
        ms.execute(
            "INSERT INTO memories (id, user_id, content) VALUES (%s, %s, %s)",
            (memory_id, env.owner, text),
        )
        memory_ids[text] = _legacy(env, "memories", {"memory_id": memory_id}, text)
    signal_id = str(uuid.uuid4())
    ms.execute(
        "INSERT INTO signals (signal_id, user_id, source_id, title, content_summary) "
        "VALUES (%s, %s, 'src', 'Müll', 'Am Dienstag')",
        (signal_id, env.owner),
    )
    signal = _legacy(env, "signals", {"signal_id": signal_id}, "Am Dienstag")
    entry = _legacy(env, "entities", {"name": "Ada", "entity_type": "PERSON"}, "Ada (PERSON)")
    chat = _legacy(env, "conversations", {"summary": "Heizung warten"}, "Heizung warten")

    before_counts = {c: _count(env, c) for c in search_refresh.COLLECTIONS}
    before = {
        c: {p["id"]: p["payload"] for p in vs.scroll_collection(c, user_id=env.owner)}
        for c in search_refresh.COLLECTIONS
    }

    def meanwhile(texts):
        if "Der Ersatzschlüssel" in texts:
            vs.delete("memories", memory_ids["Der Ersatzschlüssel"])
        if "Der Zaun ist blau" in texts:
            projection.unproject_file(doc_id)
            vs.delete("documents", chunks["Die Garage ist leer"])

    env.embedder.version = "new"
    env.embedder.on_batch = meanwhile
    search_refresh.run_pass()

    assert search_refresh.status().state == "idle"
    space = vs.embedding_space()
    after = {
        c: {p["id"]: p for p in vs.scroll_collection(c, user_id=env.owner, with_vectors=True)}
        for c in search_refresh.COLLECTIONS
    }
    for collection, points in after.items():
        assert len(points) <= before_counts[collection]
        for point_id, point in points.items():
            payload = dict(point["payload"])
            assert payload.pop("embed_space") == space
            was = dict(before[collection][point_id])
            was.pop("embed_space", None)
            assert payload == was
    assert set(after["documents"]) == {chunks["Der Zaun ist blau"]}
    assert set(after["memories"]) == {memory_ids["Oma mag Kirschen"]}
    assert "bm25" in after["documents"][chunks["Der Zaun ist blau"]]["vector"]

    assert _find(env, "documents", "Der Zaun ist blau", "someone-else") == []
    assert _find(env, "documents", "Die Garage ist leer", env.owner) == []
    assert _find(env, "memories", "Der Ersatzschlüssel", env.owner) == []
    for collection, text, point_id in (
        ("documents", "Der Zaun ist blau", chunks["Der Zaun ist blau"]),
        ("memories", "Oma mag Kirschen", memory_ids["Oma mag Kirschen"]),
        ("signals", "Am Dienstag", signal),
        ("entities", "Ada (PERSON)", entry),
        ("conversations", "Heizung warten", chat),
    ):
        assert _find(env, collection, text, env.owner) == [point_id]


def test_bad_points_do_not_stop_the_renewal(env):
    """What the real drivers refuse: a ``urn:uuid:`` signal id, a NUL; and a number as id."""
    signal = _legacy(env, "signals", {"signal_id": f"urn:uuid:{uuid.uuid4()}"}, "a")
    memory = _legacy(env, "memories", {"memory_id": "a\x00b"}, "b")
    number = uuid.uuid4().int % 2**62
    payload = {"user_id": env.owner, "scope": "personal", "summary": "Fuenf"}
    env.vs.upsert("conversations", number, vector("c", "old", env.size), {**payload})
    env.vs._client.delete_payload("conversations", keys=["embed_space"], points=[number], wait=True)
    good = _legacy(env, "conversations", {"summary": "Heizung"}, "Heizung")

    env.embedder.version = "new"
    search_refresh.run_pass()

    space = env.vs.embedding_space()
    marks = {
        p["id"]: p["payload"].get("embed_space")
        for c in ("signals", "memories", "conversations")
        for p in env.vs.scroll_collection(c, user_id=env.owner)
    }
    assert marks[good] == marks[str(number)] == space
    assert marks[signal] is None and marks[memory] is None
    assert _find(env, "conversations", "Fuenf", env.owner) == [str(number)]
    assert search_refresh.status().failed >= 2
