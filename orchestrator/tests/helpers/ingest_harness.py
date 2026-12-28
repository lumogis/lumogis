# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Shared wiring for ingest write-path tests (LUM-972).

An in-memory vector store (``tests._fakes.MockVectorStore``) wrapped to record every
call in order, a recording embedder, a ``MagicMock`` metadata store and a scanner that
flags nothing. ``wire()`` points ``services.ingest.config`` at them.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from tests._fakes import MockVectorStore


class _Scanner:
    def scan(self, text):
        return {"adjusted_text": text, "flagged": False, "patterns": []}


class RecordingStore(MockVectorStore):
    def __init__(self, events: list):
        super().__init__()
        self.events = events
        self.fail_upsert_on: int | None = None
        self.upserts = 0

    def upsert(self, collection, id, vector, payload):
        self.upserts += 1
        if self.fail_upsert_on is not None and self.upserts == self.fail_upsert_on:
            raise RuntimeError("qdrant went away")
        self.events.append(("upsert", payload.get("chunk_index")))
        super().upsert(collection, id, vector, payload)

    def delete_where(self, collection, filter):
        self.events.append(("delete_where", filter))
        super().delete_where(collection, filter)

    def delete(self, collection, id):
        self.events.append(("delete", id))
        super().delete(collection, id)

    def points(self, collection="documents"):
        return list(self._collections.get(collection, []))


class RecordingEmbedder:
    def __init__(self, events: list):
        self.events = events
        self.batches: list[list[str]] = []
        self.fail = None  # callable(texts) -> exception | None

    def ping(self):
        return True

    def embed(self, text):
        return [0.0, 1.0]

    def embed_batch(self, texts):
        self.batches.append(list(texts))
        self.events.append(("embed", len(texts)))
        if self.fail is not None:
            exc = self.fail(texts)
            if exc is not None:
                raise exc
        return [[0.0, 1.0] for _ in texts]


class Harness:
    def __init__(
        self, monkeypatch, *, existing: dict | None = None, extractors: dict | None = None
    ):
        self.events: list = []
        self.vs = RecordingStore(self.events)
        self.emb = RecordingEmbedder(self.events)
        self.ms = MagicMock()
        self.ms.fetch_one.return_value = existing
        self.ms.execute.return_value = None
        self.hooks: list = []
        mp = monkeypatch
        mp.setattr("services.ingest.config.get_metadata_store", lambda: self.ms)
        mp.setattr("services.ingest.config.get_vector_store", lambda: self.vs)
        mp.setattr("services.ingest.config.get_embedder", lambda: self.emb)
        mp.setattr("services.ingest.config.get_injection_scanner", lambda: _Scanner())
        mp.setattr("services.ingest.config.get_graph_mode", lambda: "disabled")
        mp.setattr("services.ingest.config.get_extractors", lambda: dict(extractors or {}))
        mp.setattr("services.ingest.hooks.fire", lambda *a, **k: None)
        mp.setattr(
            "services.ingest.hooks.fire_background", lambda *a, **k: self.hooks.append((a, k))
        )
        mp.setattr("services.ingest._emit_document_ingested_and_entities", lambda **k: [])

    def file_index_writes(self):
        """(sql, params) of every INSERT/UPDATE on file_index, also those that return the id."""
        out = []
        for call in self.ms.execute.call_args_list + self.ms.fetch_one.call_args_list:
            sql = " ".join(str(call.args[0]).split()).lower()
            if "file_index" in sql and sql.startswith(("insert", "update")):
                out.append((sql, call.args[1] if len(call.args) > 1 else ()))
        return out
