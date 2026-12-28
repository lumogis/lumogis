# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Port: vector store protocol.

Implemented by adapters/qdrant_store.py (default).
Swap the backend by writing one new adapter and changing VECTOR_STORE_BACKEND in .env.

Collections used by core
-------------------------
  documents    — chunked document text embeddings (768-dim, Nomic Embed)
  conversations — session summary embeddings for memory retrieval
  entities     — entity name + context_tag embeddings for resolution
  signals      — signal content_summary embeddings for semantic deduplication

All collections use the same vector size (config.get_embedder().vector_size).

Search return format
--------------------
search() returns a list of dicts, each with at minimum:
  {"id": str, "score": float, "payload": dict}
where payload contains the metadata stored at upsert time.

Implementing a new backend
--------------------------
See docs/extending/code-extensions.md (storage backends). The sparse_query parameter
must be accepted even if the backend does not support sparse/hybrid retrieval —
implement it as a no-op. The filter parameter uses the payload filter structure
defined by the adapter (e.g. Qdrant filter dicts).
"""

from typing import Protocol


class VectorStore(Protocol):
    def ping(self) -> bool:
        """Return True if the vector store is reachable. Does not raise."""
        ...

    def create_collection(self, name: str, vector_size: int) -> None:
        """Create a collection if it does not already exist.

        Idempotent — calling on an existing collection must not raise.
        """
        ...

    def ensure_payload_index(self, collection: str, field: str) -> None:
        """Create a keyword payload index on `field` if it does not exist.

        Required for the household-visibility filter (see
        ``visibility.visible_qdrant_filter``): without payload indexes on
        ``user_id`` and ``scope``, every Qdrant search degrades to a full
        payload scan once the household corpus grows past a few thousand
        points. The ``documents`` collection is additionally indexed on
        ``file_path`` for document-scoped chat (LUM-175 Bridge A / LUM-505),
        which AND-filters retrieval to a single document's path. Idempotent —
        calling on an already-indexed field must not raise. Backends that do
        not support payload indexing must implement this as a no-op.
        """
        ...

    def ensure_tenant_payload_index(self, collection: str, field: str) -> None:
        """Create a keyword payload index with ``is_tenant=true`` when supported.

        Used for Qdrant multitenancy on the ``bank`` field (LUM-293). Backends
        without tenant indexing implement this as a no-op.
        """
        ...

    def upsert(
        self,
        collection: str,
        id: str,
        vector: list[float],
        payload: dict,
    ) -> None:
        """Insert or update a vector with its metadata payload.

        id: stable string identifier (UUID recommended). Upserting with the
            same id overwrites the existing entry.
        payload: arbitrary metadata stored alongside the vector and returned
            in search results.
        """
        ...

    def search(
        self,
        collection: str,
        vector: list[float],
        limit: int,
        threshold: float,
        filter: dict | None = None,
        sparse_query: str | None = None,
    ) -> list[dict]:
        """Return nearest neighbours above the score threshold.

        threshold: minimum similarity score (0.0–1.0); results below are excluded.
        filter: optional backend-specific payload filter (e.g. {"user_id": "default"}).
        sparse_query: optional raw text for hybrid dense+sparse retrieval (BM25).
            Backends that do not support sparse search must accept and ignore this.

        Returns list of {"id": str, "score": float, "payload": dict}, highest score first.
        """
        ...

    def delete(self, collection: str, id: str) -> None:
        """Delete a single vector by ID. No-op if the ID does not exist,
        or if the collection does not exist (yet): collections are created when
        the embedder first answers, and a missing collection holds no point.
        An unreachable or failing store still raises.
        """
        ...

    def delete_where(self, collection: str, filter: dict) -> None:
        """Delete all points matching a payload filter dict.

        filter format: {"must": [{"key": "field", "match": {"value": "x"}}]}
        An optional top-level ``"must_not"`` list of field clauses (same shapes)
        excludes points (LUM-972: "everything of this path except what was just
        written"). ``must_not`` requires a non-empty ``must`` — an adapter refuses
        a ``must_not``-only filter with ``ValueError`` rather than match everything.
        No-op if no points match, or if the collection does not exist (yet):
        collections are created when the embedder first answers, and a missing
        collection holds no point. An unreachable or failing store still raises.
        """
        ...

    def set_payload(self, collection: str, payload: dict, filter: dict) -> None:
        """Merge *payload* into every point matching *filter*; other fields stay.

        A no-op when nothing matches or the collection does not exist.
        """
        ...

    def count(self, collection: str) -> int:
        """Return the number of vectors in the collection."""
        ...

    def count_where(self, collection: str, filter: dict) -> int:
        """Return the number of points matching a payload filter dict.

        filter format: {"must": [{"key": "field", "match": {"value": "x"}}]}
        (same shape as :meth:`delete_where`). Returns 0 if no points match, or if the
        collection does not exist. An unreachable or failing store still raises.

        Used by the admin unshare path (LUM-584) to verify a share's Qdrant
        mirror is actually gone after teardown — the shared delete primitive
        swallows backend failures, so a post-teardown count is the honest
        check for a privacy-critical retraction. Backends without a
        server-side count must scroll-and-count.
        """
        ...
