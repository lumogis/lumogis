# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A household with real files, a real Postgres and a real Qdrant engine (LUM-891).

The Qdrant engine is qdrant-client's in-process one behind the real ``QdrantStore``, so
filters, deletes and counts behave as in production without a server. Only the embedder
and the entity model are replaced. ``Household.sees`` reads through search **and** the
document list, because the two have different sources and a leak in one is a leak.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import psycopg2
from auth import UserContext
from qdrant_client import QdrantClient

import config

DIM = 8


class ConstantEmbedder:
    """Every text gets the same vector, so a search returns all the reader may see."""

    vector_size = DIM

    def ping(self) -> bool:
        return True

    def embed(self, _text: str) -> list[float]:
        return [1.0] * DIM

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [[1.0] * DIM for _ in texts]


def make_store(dsn: str):
    from adapters.postgres_store import PostgresStore

    p = psycopg2.extensions.parse_dsn(dsn)
    return PostgresStore(
        host=p.get("host", "localhost"),
        port=int(p.get("port", 5432)),
        user=p.get("user", "lumogis"),
        password=p.get("password", ""),
        dbname=p.get("dbname", "lumogis"),
    )


def make_vector_store():
    from adapters.qdrant_store import QdrantStore

    store = QdrantStore.__new__(QdrantStore)
    store._client = QdrantClient(":memory:")
    for name in ("documents", "conversations", "entities"):
        store.create_collection(name, DIM)
    return store


class Household:
    """``anna`` runs the library, ``ben`` has Family access and ``carl`` has not.

    ``dora`` is a second admin.
    """

    def __init__(self, pg, vs, root: Path) -> None:
        self.pg, self.vs, self.root = pg, vs, root
        tag = uuid.uuid4().hex[:8]
        self.anna, self.ben, self.carl, self.dora = (
            f"{n}-{tag}" for n in ("anna", "ben", "carl", "dora")
        )
        for uid, role, allows in (
            (self.anna, "admin", True),
            (self.ben, "user", True),
            (self.carl, "user", False),
            (self.dora, "admin", True),
        ):
            pg.execute(
                "INSERT INTO users (id, email, password_hash, role, allows_shared) "
                "VALUES (%s, %s, 'x', %s, %s)",
                (uid, f"{uid}@example.com", role, allows),
            )

    # -- files -------------------------------------------------------------
    def write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    # -- acting ------------------------------------------------------------
    def save(self, who: str | None = None, mode: str = "family", **kw) -> int:
        from services import family_sync

        kw.setdefault("path", str(self.root))
        kw.setdefault("only_me", None)
        return family_sync.save(actor_user_id=who or self.anna, mode=mode, **kw)

    def sync(self, **flags) -> None:
        """One run, and every run it asked for, as the queue would do them."""
        from services import family_sync

        self.clear_jobs()
        family_sync.run(**flags)
        for _ in range(100):
            job = self.pg.fetch_one(
                "DELETE FROM user_batch_jobs WHERE id = (SELECT id FROM user_batch_jobs "
                "WHERE kind = 'family_folder_sync' AND run_after < NOW() + INTERVAL '1 minute' "
                "ORDER BY id LIMIT 1) RETURNING payload"
            )
            if job is None:
                return
            payload = job["payload"]
            family_sync.run(**(json.loads(payload) if isinstance(payload, str) else payload))
        raise AssertionError("the mirror keeps asking for more runs")

    def repeats_later(self) -> bool:
        """A run is queued for later, because something was down."""
        return bool(
            self.pg.fetch_one(
                "SELECT 1 AS x FROM user_batch_jobs WHERE kind = 'family_folder_sync' "
                "AND run_after > NOW() + INTERVAL '1 minute'"
            )
        )

    def jobs(self, kind: str = "family_folder_sync") -> list[dict]:
        return self.pg.fetch_all(
            "SELECT id, user_id, payload FROM user_batch_jobs WHERE kind = %s ORDER BY id", (kind,)
        )

    def clear_jobs(self) -> None:
        self.pg.execute(
            "DELETE FROM user_batch_jobs WHERE user_id = ANY(%s)",
            ([self.anna, self.ben, self.carl, self.dora],),
        )

    # -- looking -----------------------------------------------------------
    def listed(self, who: str) -> set[str]:
        from services.documents import list_documents

        user = UserContext(user_id=who, is_authenticated=True, role=self._role(who))
        prefix = str(self.root)
        return {
            os.path.relpath(d.file_path, prefix)
            for d in list_documents(user, limit=200)
            if d.file_path.startswith(prefix)
        }

    def found(self, who: str) -> dict[str, str]:
        """``{relative path: text}`` a search by this member returns."""
        from visibility import visible_qdrant_filter

        user = UserContext(user_id=who, is_authenticated=True, role=self._role(who))
        hits = self.vs.search(
            "documents", [1.0] * DIM, limit=500, threshold=0.0, filter=visible_qdrant_filter(user)
        )
        return {
            os.path.relpath(h["payload"]["file_path"], self.root): h["payload"]["text"]
            for h in hits
        }

    def sees(self, who: str) -> set[str]:
        listed, found = self.listed(who), set(self.found(who))
        assert listed == found, f"list {sorted(listed)} and search {sorted(found)} differ"
        return listed

    def doc_id(self, who: str, rel: str) -> int:
        row = self.pg.fetch_one(
            "SELECT id FROM file_index WHERE user_id = %s AND file_path = %s "
            "AND published_from IS NULL",
            (who, str(self.root / rel)),
        )
        assert row, f"{who} has no document {rel}"
        return int(row["id"])

    def do_job(self, who: str, kind: str, payload: dict) -> None:
        """Queue a job and run its handler, as the batch worker does."""
        from services import batch_queue

        job_id = batch_queue.enqueue(user_id=who, kind=kind, payload=payload)
        entry = batch_queue._handlers[kind]
        entry.fn(user_id=who, payload=entry.payload_model.model_validate(payload), job_id=job_id)
        self.pg.execute("DELETE FROM user_batch_jobs WHERE id = %s", (job_id,))

    def by_hand(self, who: str, rel: str) -> None:
        self.do_job(who, "share_document", {"document_id": self.doc_id(who, rel)})

    def held(self) -> int:
        from services import family_folder

        return family_folder.get_settings().held_removals

    def _role(self, who: str) -> str:
        return "admin" if who in (self.anna, self.dora) else "user"

    def close(self) -> None:
        from services import family_watch

        family_watch.stop()
        self.clear_jobs()
        users = [self.anna, self.ben, self.carl, self.dora]
        self.pg.execute("DELETE FROM library_spaces")
        self.pg.execute("DELETE FROM library_private_folders")
        for table in ("file_index", "entity_relations", "entities", "purged_documents"):
            self.pg.execute(f"DELETE FROM {table} WHERE user_id = ANY(%s)", (users,))
        self.pg.execute("DELETE FROM users WHERE id = ANY(%s)", (users,))
        self.pg.close()
        self.turn.close()


def build(monkeypatch, tmp_path: Path, dsn: str) -> Household:
    from services import family_sync
    from services import family_watch

    pg, vs = make_store(dsn), make_vector_store()
    # The setting is one row per database, so parallel test workers take turns.
    turn = pg.new_lock_connection()
    with turn.cursor() as cur:
        cur.execute("SELECT pg_advisory_lock(8421891, 99)")
    pg.execute("DELETE FROM library_spaces")
    pg.execute("DELETE FROM library_private_folders")
    root = (tmp_path / "library").resolve()
    root.mkdir()
    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir()
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "family-folder-tests-secret-0123456789abcdef")
    monkeypatch.setenv("FILESYSTEM_ROOT", str(root))
    monkeypatch.setenv("INGEST_PATHS_ALLOWED_PREFIX", str(tmp_path))
    monkeypatch.setenv("WORKSPACE_PATH", str(workspace))
    monkeypatch.setenv("LUMOGIS_INBOX_STABILITY_DELAY_MS", "300")
    for name in (
        "INGEST_PATHS",
        "INGEST_PATHS_OWNER_USER_ID",
        "INBOX_OWNER_USER_ID",
        "LUMOGIS_INBOX_OWNER_USER_ID",
        "INGEST_PATHS_WATCH_MODE",
        "LUMOGIS_INBOX_PATH",
        "LUMOGIS_UPLOADS_PATH",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setitem(config._instances, "metadata_store", pg)
    monkeypatch.setitem(config._instances, "vector_store", vs)
    monkeypatch.setitem(config._instances, "embedder", ConstantEmbedder())
    # No model here. "Nothing found" is an ordinary answer of the real function.
    monkeypatch.setattr("services.entities.extract_entities", lambda *a, **k: [])
    monkeypatch.setattr("services.ingest._PerformanceGuard.wait_if_needed", lambda self: None)
    # The watcher has its own tests; a save must not start threads in the others.
    monkeypatch.setattr(family_watch, "start", lambda: False)
    family_sync._given_up.clear()
    family_sync._failed_reads.clear()
    home = Household(pg, vs, root)
    home.turn = turn
    return home
