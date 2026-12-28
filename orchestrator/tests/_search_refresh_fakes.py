# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""An embedder, a metadata store and an in-memory Qdrant for the search index renewal."""

from __future__ import annotations

import random
from contextlib import nullcontext

import httpx
from adapters.qdrant_store import QdrantStore
from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import UnexpectedResponse
from qdrant_client.models import UpdateVectorsOperation

DIM = 16


def vector(text: str, version: str = "old", size: int = DIM) -> list[float]:
    rnd = random.Random(f"{version}|{text}")
    return [rnd.gauss(0, 1) for _ in range(size)]


class Embedder:
    """Vectors depend on the text and on ``version``, as with two Ollama versions.

    It fails the way ``OllamaEmbedder`` does: ``httpx`` errors, and ``[]`` for no text.
    """

    def __init__(self) -> None:
        self.version, self.size, self.noise = "old", DIM, 0.0
        self.texts: list[str] = []
        self.poison: set[str] = set()
        self.down = False
        self.on_batch = None

    @property
    def vector_size(self) -> int:
        return self.size

    def ping(self) -> bool:
        return not self.down

    def embed(self, text: str) -> list[float]:
        if self.down:
            raise httpx.ConnectError("refused")
        if text in self.poison:
            request = httpx.Request("POST", "http://ollama/api/embed")
            raise httpx.HTTPStatusError("400", request=request, response=httpx.Response(400))
        if not text:
            return []
        self.texts.append(text)
        rnd = random.Random(f"noise|{text}|{len(self.texts)}")
        return [x + rnd.gauss(0, self.noise) for x in vector(text, self.version, self.size)]

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        vectors = [self.embed(t) for t in texts]
        if self.on_batch:
            self.on_batch(texts)
        return vectors


class Metadata:
    """``app_settings``, the two tables the renewal reads, and one row for the writers."""

    def __init__(self) -> None:
        self.settings: dict[str, str] = {}
        self.memories: dict[str, str] = {}
        self.signals: dict[str, dict] = {}
        self.row: dict = {}
        #: ids of the notes, memos, chats and pages that exist.
        self.sources: set[str] = set()

    def ping(self) -> bool:
        return True

    def execute(self, query: str, params: tuple | None = None) -> None:
        if "app_settings" in query:
            self.settings[params[0]] = params[1]

    def fetch_one(self, query: str, params: tuple | None = None) -> dict | None:
        if "app_settings" in query:
            value = self.settings.get(params[0])
            return None if value is None else {"value": value}
        return dict(self.row) or None

    def fetch_all(self, query: str, params: tuple | None = None) -> list[dict]:
        if params and isinstance(params[0], list):
            # As psycopg2 and Postgres refuse them.
            if any("\x00" in i for i in params[0]):
                raise ValueError("A string literal cannot contain NUL (0x00) characters.")
            if "::uuid[]" in query and any(i.startswith("urn:") for i in params[0]):
                raise ValueError("invalid input syntax for type uuid")
            if " AS id FROM " in query:
                return [{"id": i} for i in params[0] if i in self.sources]
        if "FROM memories WHERE id = ANY" in query:
            return [{"id": i, "content": self.memories[i]} for i in params[0] if i in self.memories]
        if "FROM signals WHERE signal_id = ANY" in query:
            return [{"signal_id": i, **self.signals[i]} for i in params[0] if i in self.signals]
        return []

    def transaction(self):
        return nullcontext()


def _not_found() -> UnexpectedResponse:
    return UnexpectedResponse(404, "Not Found", b"No point with id found", httpx.Headers())


class ServerLikeClient(QdrantClient):
    """Qdrant in memory, answering a missing point as the server does: 404, after it
    may have written the ones before it (the local mode raises ``KeyError``)."""

    def _present(self, collection: str, ids: list) -> list:
        found = {str(p.id) for p in self.retrieve(collection, ids)}
        missing = next((n for n, i in enumerate(ids) if str(i) not in found), len(ids))
        return ids[:missing]

    def batch_update_points(self, collection_name, update_operations, **kw):
        for op in update_operations:  # in order; the first 404 ends the request
            if isinstance(op, UpdateVectorsOperation):
                self.update_vectors(collection_name, op.update_vectors.points)
            else:
                self.set_payload(collection_name, op.set_payload.payload, op.set_payload.points)

    def update_vectors(self, collection_name, points, **kw):
        present = self._present(collection_name, [p.id for p in points])
        if present:
            super().update_vectors(collection_name, points[: len(present)], **kw)
        if len(present) < len(points):
            raise _not_found()

    def set_payload(self, collection_name, payload, points, **kw):
        if not isinstance(points, list):
            return super().set_payload(collection_name, payload, points, **kw)
        present = self._present(collection_name, points)
        if present:
            super().set_payload(collection_name, payload, present, **kw)
        if len(present) < len(points):
            raise _not_found()


def memory_store(collections, size: int = DIM) -> QdrantStore:
    store = QdrantStore(url="http://127.0.0.1:1")
    store._client = ServerLikeClient(":memory:")
    for name in collections:
        store.create_collection(name, size)
    return store
