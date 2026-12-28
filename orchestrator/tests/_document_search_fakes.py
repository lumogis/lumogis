# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Fakes for the one-search tests (LUM-173): the ``file_index`` and project reads, and Qdrant.

The store answers each statement the search makes and fails on any other, and counts them.
It filters by owner and scope itself; that the SQL does so is proved on a real Postgres in
``tests/integration/test_document_search_live.py``.
"""

from __future__ import annotations

from datetime import datetime
from datetime import timezone

from services.document_names import name_spans

import config

ME = "anna"
PROJECT = "11111111-1111-4111-9111-111111111111"


class Store:
    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.project_files: list[int] = []
        self.chat_rows: list[dict] = []
        self.labels: list[dict] = []
        self.mail_paths: set[str] = set()  # ``paperless://`` paths that are mailbox bodies
        self.queries: list[str] = []
        self.down = False
        self.labels_down = False
        self.me = ME

    def add(self, name, *, owner=ME, scope="personal", published_from=None, chunks=1, path=None):
        row = {
            "id": len(self.rows) + 1,
            "file_path": path or f"/lib/{owner}/{name}",
            "user_id": owner,
            "scope": scope,
            "published_from": published_from,
            "chunk_count": chunks,
            "display_name": name,
            "file_type": "pdf",
            "updated_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        }
        self.rows.append(row)
        return row

    def _visible(self, row):
        return row["scope"] != "personal" or row["user_id"] == self.me

    def ping(self):
        return True

    def execute(self, query, params=None):
        pass

    def fetch_one(self, query, params=None):
        q = " ".join(query.split())
        if "FROM users" in q:
            return {"allows_shared": True}
        self._count(q)
        if "FROM projects p WHERE p.project_id" in q:
            if params[0] != PROJECT:
                return None
            now = datetime(2026, 1, 1, tzinfo=timezone.utc)
            return {
                "project_id": PROJECT,
                "user_id": ME,
                "name": "Job hunt",
                "instructions": "",
                "scope": "personal",
                "created_at": now,
                "updated_at": now,
            }
        return None

    def _count(self, q):
        self.queries.append(q)
        if self.down:
            raise ConnectionError("postgres is down")

    def fetch_all(self, query, params=None):
        q = " ".join(query.split())
        self._count(q)
        seen = [r for r in self.rows if self._visible(r)]
        if "AS all_words" in q:
            return self._by_name(q, params, seen)
        if "FROM external_documents WHERE" in q:
            return [
                {"logical_path": p, "external_kind": "email"}
                for p in params[1]
                if p in self.mail_paths
            ]
        if q.startswith("SELECT stored_path FROM chat_attachments"):
            return []
        if q.startswith("SELECT id, file_path, scope, user_id FROM file_index WHERE file_path"):
            return [r for r in seen if r["file_path"] in params[0]]
        if "published_from, updated_at FROM file_index" in q:
            own = {r["published_from"] for r in self.rows if r["id"] in params[0]}
            return [r for r in seen if r["id"] in params[0] or r["id"] in own]
        if "(published_from = ANY(%s) AND scope = 'shared')" in q:
            return [r for r in seen if r["id"] in params[0] or r["published_from"] in params[0]]
        if "FROM file_index WHERE file_path = ANY" in q:
            return [r for r in seen if r["file_path"] in params[0]]
        if "FROM file_index WHERE id = ANY" in q:
            return [r for r in seen if r["id"] in params[0]]
        if "FROM chat_attachments a JOIN projects p" in q or "JOIN projects p ON" in q:
            if self.labels_down:
                raise ConnectionError("lost")
            return self.labels if "a.source" not in q else []
        if "JOIN web_conversations c" in q:
            return self.chat_rows
        if "FROM chat_attachments a WHERE a.project_id" in q:
            return [{"id": str(i), "document_id": i} for i in self.project_files]
        raise AssertionError(f"unexpected statement: {q}")

    def _by_name(self, q, params, seen):
        words = [p[2:-2] for p in params if str(p).startswith("% ") and str(p).endswith(" %")]
        ids = next((p for p in params if isinstance(p, list)), None)
        found = []
        for r in seen:
            if r["published_from"] is not None and r["user_id"] == self.me:
                continue
            if (ids is not None and r["id"] not in ids) or (
                "chunk_count > 0" in q and not r["chunk_count"]
            ):
                continue
            name = r["display_name"]
            every = all(name_spans(name, [w]) for w in words)
            stem = " " + name.lower().replace(".", " ").replace("_", " ") + " "
            whole = sum(f" {w} " in stem for w in words)
            if every or whole:
                found.append({**r, "all_words": every, "whole_words": whole})
        found.sort(key=lambda r: (r["all_words"], r["whole_words"], r["id"]), reverse=True)
        return found[: params[-1]]


class Embedder:
    def embed(self, text):
        return [1.0]


class VectorStore:
    """Returns the seeded chunks whatever the query; ``down`` raises as the adapter does."""

    def __init__(self) -> None:
        self.chunks: list[dict] = []
        self.searches: list[dict] = []
        self.down = False

    def add(self, row, text):
        payload = {
            "file_path": row["file_path"],
            "scope": row["scope"],
            "user_id": row["user_id"],
            "text": text,
            "chunk_index": len(self.chunks),
        }
        self.chunks.append(payload)

    def ping(self):
        return True

    def search(self, **kw):
        self.searches.append(kw)
        if self.down:
            raise ConnectionError("qdrant is down")
        hits = [{"id": str(i), "score": 0.9, "payload": c} for i, c in enumerate(self.chunks)]
        return hits[: kw["limit"]]

    def scroll_collection(self, collection, *, user_id, file_path, scope, chunk_index_range, **_):
        lo, hi = chunk_index_range
        return [
            {"payload": c}
            for c in self.chunks
            if (c["user_id"], c["file_path"], c["scope"]) == (user_id, file_path, scope)
            and lo <= c["chunk_index"] < hi
        ]


def install(monkeypatch) -> tuple[Store, VectorStore]:
    store, vectors = Store(), VectorStore()
    monkeypatch.setitem(config._instances, "metadata_store", store)
    monkeypatch.setitem(config._instances, "vector_store", vectors)
    monkeypatch.setitem(config._instances, "embedder", Embedder())
    monkeypatch.setitem(config._instances, "reranker", None)
    return store, vectors
