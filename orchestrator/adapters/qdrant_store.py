# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""VectorStore adapter for Qdrant.

Hybrid search: the ``documents`` collection stores both a dense vector (cosine
similarity) and a BM25 sparse vector.  When ``sparse_query`` is supplied to
``search()``, both are queried in parallel and fused with Reciprocal Rank
Fusion (RRF).  All other collections fall back to dense-only search.

Community adapters (Chroma, Milvus, …) must add the ``sparse_query``
parameter to their ``search()`` signature to satisfy the VectorStore Protocol,
but may ignore it if the backend does not support sparse vectors.
"""

import hashlib
import logging
import re

from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import UnexpectedResponse
from qdrant_client.models import Distance
from qdrant_client.models import FieldCondition
from qdrant_client.models import Filter
from qdrant_client.models import Fusion
from qdrant_client.models import FusionQuery
from qdrant_client.models import KeywordIndexParams
from qdrant_client.models import KeywordIndexType
from qdrant_client.models import MatchAny
from qdrant_client.models import MatchValue
from qdrant_client.models import Modifier
from qdrant_client.models import PayloadSchemaType
from qdrant_client.models import PointStruct
from qdrant_client.models import Prefetch
from qdrant_client.models import SparseIndexParams
from qdrant_client.models import SparseVector
from qdrant_client.models import SparseVectorParams
from qdrant_client.models import VectorParams

_log = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"\b\w+\b")

# The documents collection uses BM25 sparse vectors for hybrid search.
_SPARSE_COLLECTION = "documents"
_SPARSE_VECTOR_NAME = "bm25"


def _tok_hash(token: str) -> int:
    """Stable 20-bit hash for a lowercase token (hashlib, not Python hash()).

    ``usedforsecurity=False`` is load-bearing, not decoration: this is a BM25
    bucket index, and on a FIPS-mode host an unflagged ``hashlib.md5()`` raises
    ValueError rather than hashing. Lumogis is installed on other people's
    machines, some of which are hardened.
    """
    return int.from_bytes(
        hashlib.md5(token.encode(), usedforsecurity=False).digest()[:4], "big"
    ) % (2**20)


def _tokenize_bm25(text: str) -> tuple[list[int], list[float]]:
    """Sparse BM25 representation: (indices, raw_term_counts).

    Qdrant's ``Modifier.IDF`` applies corpus-level IDF weighting at query time,
    so we only need to supply raw term frequencies here.
    """
    tokens = _TOKEN_RE.findall(text.lower())
    if not tokens:
        return [], []
    counts: dict[int, float] = {}
    for tok in tokens:
        h = _tok_hash(tok)
        counts[h] = counts.get(h, 0) + 1.0
    return list(counts.keys()), list(counts.values())


class QdrantStore:
    def __init__(self, url: str) -> None:
        self._client = QdrantClient(url=url)

    def ping(self) -> bool:
        try:
            self._client.get_collections()
            return True
        except Exception:
            return False

    def create_collection(self, name: str, vector_size: int) -> None:
        existing = {c.name for c in self._client.get_collections().collections}
        if name in existing:
            _log.info("Collection '%s' already exists, skipping creation", name)
            if name == _SPARSE_COLLECTION:
                self._ensure_sparse_config(name)
            return

        sparse_cfg = (
            {
                _SPARSE_VECTOR_NAME: SparseVectorParams(
                    index=SparseIndexParams(on_disk=False),
                    modifier=Modifier.IDF,
                )
            }
            if name == _SPARSE_COLLECTION
            else None
        )
        self._client.create_collection(
            collection_name=name,
            vectors_config=VectorParams(size=vector_size, distance=Distance.COSINE),
            sparse_vectors_config=sparse_cfg,
        )
        _log.info(
            "Created Qdrant collection '%s' (dim=%d, sparse=%s)",
            name,
            vector_size,
            sparse_cfg is not None,
        )

    def ensure_payload_index(self, collection: str, field: str) -> None:
        """Create a keyword payload index on `field` if it does not exist.

        Idempotent: Qdrant raises a recognisable ``"already exists"`` /
        ``"already indexed"`` error when the index is present, which we
        swallow. Any other failure is logged at WARNING and re-raised by
        the underlying client only when we genuinely cannot tell.

        Required for the household-visibility filter to be selective at
        scale — without indexes on ``user_id`` and ``scope`` every search
        scans the full collection payload (see plan §4 / Qdrant pass).
        """
        try:
            self._client.create_payload_index(
                collection_name=collection,
                field_name=field,
                field_schema=PayloadSchemaType.KEYWORD,
            )
            _log.info("Created Qdrant keyword payload index '%s.%s'", collection, field)
        except Exception as exc:
            msg = str(exc).lower()
            if "already" in msg or "exist" in msg:
                _log.debug(
                    "Qdrant payload index '%s.%s' already exists — skipping",
                    collection,
                    field,
                )
                return
            _log.warning(
                "Qdrant payload index create failed for '%s.%s': %s — visible filter "
                "will still work but searches may scan full payload.",
                collection,
                field,
                exc,
            )

    def ensure_tenant_payload_index(self, collection: str, field: str) -> None:
        """Create a tenant keyword payload index on ``field`` (LUM-293 ``bank`` isolation)."""
        try:
            self._client.create_payload_index(
                collection_name=collection,
                field_name=field,
                field_schema=KeywordIndexParams(
                    type=KeywordIndexType.KEYWORD,
                    is_tenant=True,
                ),
            )
            _log.info("Created Qdrant tenant payload index '%s.%s'", collection, field)
        except Exception as exc:
            msg = str(exc).lower()
            if "already" in msg or "exist" in msg:
                _log.debug(
                    "Qdrant tenant payload index '%s.%s' already exists — skipping",
                    collection,
                    field,
                )
                return
            _log.warning(
                "Qdrant tenant payload index create failed for '%s.%s': %s — "
                "bank filter will still work but searches may scan full payload.",
                collection,
                field,
                exc,
            )

    def _ensure_sparse_config(self, collection_name: str) -> None:
        """Add BM25 sparse vector config to an existing collection if absent.

        Called when ``documents`` collection already exists (e.g. upgrade from a
        version before hybrid search).  Safe to call repeatedly.
        """
        try:
            info = self._client.get_collection(collection_name)
            sparse = info.config.params.sparse_vectors or {}
            if _SPARSE_VECTOR_NAME not in sparse:
                self._client.update_collection(
                    collection_name=collection_name,
                    sparse_vectors_config={
                        _SPARSE_VECTOR_NAME: SparseVectorParams(
                            index=SparseIndexParams(on_disk=False),
                            modifier=Modifier.IDF,
                        )
                    },
                )
                _log.info(
                    "Upgraded '%s' collection with BM25 sparse vector config", collection_name
                )
        except Exception:
            _log.exception(
                "Failed to ensure sparse config for '%s' — hybrid search will be unavailable",
                collection_name,
            )

    def upsert(self, collection: str, id: str, vector: list[float], payload: dict) -> None:
        if collection == _SPARSE_COLLECTION:
            text = payload.get("text", "")
            indices, values = _tokenize_bm25(text) if text else ([], [])
            if indices:
                try:
                    # Named-vector dict: "" = default unnamed dense, "bm25" = sparse.
                    self._client.upsert(
                        collection_name=collection,
                        points=[
                            PointStruct(
                                id=id,
                                vector={
                                    "": vector,
                                    _SPARSE_VECTOR_NAME: SparseVector(
                                        indices=indices, values=values
                                    ),
                                },
                                payload=payload,
                            )
                        ],
                    )
                    return
                except Exception:
                    _log.debug(
                        "Hybrid upsert rejected by Qdrant for '%s' (sparse config missing?); "
                        "falling back to dense-only. Re-create the collection to enable BM25.",
                        collection,
                    )

        self._client.upsert(
            collection_name=collection,
            points=[PointStruct(id=id, vector=vector, payload=payload)],
        )

    def search(
        self,
        collection: str,
        vector: list[float],
        limit: int,
        threshold: float,
        filter: dict | None = None,
        sparse_query: str | None = None,
    ) -> list[dict]:
        query_filter = self._build_filter(filter) if filter else None

        if sparse_query and collection == _SPARSE_COLLECTION:
            sparse_idx, sparse_vals = _tokenize_bm25(sparse_query)
            if sparse_idx:
                try:
                    results = self._client.query_points(
                        collection_name=collection,
                        prefetch=[
                            Prefetch(
                                query=vector,
                                limit=limit * 4,
                                score_threshold=threshold,
                                filter=query_filter,
                            ),
                            Prefetch(
                                query=SparseVector(indices=sparse_idx, values=sparse_vals),
                                using=_SPARSE_VECTOR_NAME,
                                limit=limit * 4,
                                filter=query_filter,
                            ),
                        ],
                        query=FusionQuery(fusion=Fusion.RRF),
                        limit=limit,
                        with_payload=True,
                    )
                    return [
                        {
                            "id": str(r.id),
                            "score": r.score,
                            "payload": r.payload,
                            "score_space": "rrf",
                        }
                        for r in results.points
                    ]
                except Exception:
                    _log.debug(
                        "Hybrid search rejected by Qdrant for '%s' (sparse config missing?); "
                        "falling back to dense-only.",
                        collection,
                    )

        results = self._client.query_points(
            collection_name=collection,
            query=vector,
            limit=limit,
            score_threshold=threshold,
            query_filter=query_filter,
        )
        return [
            {"id": str(r.id), "score": r.score, "payload": r.payload, "score_space": "cosine"}
            for r in results.points
        ]

    def _collection_is_missing(self, collection: str, exc: UnexpectedResponse) -> bool:
        """True only when ``exc`` is a 404 and Qdrant confirms ``collection`` does not exist.

        Collections are created when the embedder first answers, so on a stack
        where none has run there is no ``conversations`` collection, and a missing
        collection holds no point: a delete there has nothing to delete (ADR 325
        decision 9 still refuses a delete only when a point cannot be deleted).
        Any other 404 (a misrouted proxy, a wrong path) or a failing existence
        check returns False, and the caller re-raises the original error.

        REST only: with ``prefer_grpc`` the error is a gRPC ``NOT_FOUND`` and this
        check must be extended.
        """
        if exc.status_code != 404:
            return False
        try:
            return not self._client.collection_exists(collection_name=collection)
        except Exception:  # noqa: BLE001 - the original 404 is what the caller raises
            return False

    def delete(self, collection: str, id: str) -> None:
        try:
            self._client.delete(
                collection_name=collection,
                points_selector=[id],
            )
        except UnexpectedResponse as exc:
            if not self._collection_is_missing(collection, exc):
                raise
            _log.debug("Qdrant collection '%s' does not exist; nothing to delete", collection)

    def delete_where(self, collection: str, filter: dict) -> None:
        q_filter = self._build_filter(filter)
        try:
            self._client.delete(collection_name=collection, points_selector=q_filter)
        except UnexpectedResponse as exc:
            if not self._collection_is_missing(collection, exc):
                raise
            _log.debug("Qdrant collection '%s' does not exist; nothing to delete", collection)

    def count(self, collection: str) -> int:
        info = self._client.get_collection(collection_name=collection)
        return info.points_count or 0

    def count_where(self, collection: str, filter: dict) -> int:
        """Exact server-side count of points matching a payload filter (LUM-584)."""
        q_filter = self._build_filter(filter)
        result = self._client.count(
            collection_name=collection,
            count_filter=q_filter,
            exact=True,
        )
        return result.count or 0

    def scroll_collection(
        self,
        name: str,
        user_id: str | None = None,
        with_vectors: bool = False,
        batch_size: int = 100,
        file_path: str | None = None,
    ) -> list[dict]:
        """Return all points in *name* as plain dicts.

        Used by backup/export and by the LUM-157 shared-document projection —
        not part of the VectorStore Protocol. ``file_path`` narrows the scroll
        to one document's chunks (selectivity for the projection path); combine
        with ``user_id`` to scope to a single owner's copy of that document.
        """
        conds = []
        if user_id is not None:
            conds.append(FieldCondition(key="user_id", match=MatchValue(value=user_id)))
        if file_path is not None:
            conds.append(FieldCondition(key="file_path", match=MatchValue(value=file_path)))
        query_filter = Filter(must=conds) if conds else None

        points: list[dict] = []
        offset = None
        while True:
            batch, offset = self._client.scroll(
                collection_name=name,
                scroll_filter=query_filter,
                offset=offset,
                limit=batch_size,
                with_payload=True,
                with_vectors=with_vectors,
            )
            for pt in batch:
                vec = pt.vector if with_vectors else None
                points.append({"id": str(pt.id), "payload": pt.payload, "vector": vec})
            if offset is None:
                break
        return points

    def iter_points(
        self,
        name: str,
        *,
        payload_fields: list[str],
        batch_size: int = 256,
    ):
        """Yield ``{"id", "payload"}`` for every point in *name*, payload fields only.

        A generator, so a 100 000-point collection is never materialised, and with
        no vectors and only the named payload fields (no chunk text), unlike
        :meth:`scroll_collection`. Used by the data check (LUM-970); not part of
        the VectorStore Protocol, so callers probe it with ``getattr``.
        """
        offset = None
        while True:
            batch, offset = self._client.scroll(
                collection_name=name,
                offset=offset,
                limit=batch_size,
                with_payload=payload_fields,
                with_vectors=False,
            )
            for pt in batch:
                yield {"id": str(pt.id), "payload": dict(pt.payload or {})}
            if offset is None:
                break

    def retrieve_payloads(
        self, name: str, ids: list[str], *, payload_fields: list[str]
    ) -> dict[str, dict]:
        """``{id: payload}`` for the given point ids that still exist (one request).

        Not part of the VectorStore Protocol (LUM-970 re-check of orphaned vectors).
        """
        if not ids:
            return {}
        found = self._client.retrieve(
            collection_name=name,
            ids=list(ids),
            with_payload=payload_fields,
            with_vectors=False,
        )
        return {str(pt.id): dict(pt.payload or {}) for pt in found}

    @staticmethod
    def _field_condition_from_clause(clause: dict) -> FieldCondition:
        """Map one portable ``{"key": ..., "match": ...}`` clause to Qdrant."""
        key = clause["key"]
        match = clause["match"]
        if "value" in match:
            return FieldCondition(key=key, match=MatchValue(value=match["value"]))
        if "any" in match:
            return FieldCondition(key=key, match=MatchAny(any=list(match["any"])))
        raise ValueError(f"Unsupported Qdrant match dict keys: {set(match)!r}")

    @staticmethod
    def _should_branch_to_filter(branch: dict) -> Filter:
        """One arm of a top-level ``should`` list (nested ``must`` or flat clause)."""
        if "must" in branch:
            inner = [QdrantStore._field_condition_from_clause(c) for c in branch["must"]]
            return Filter(must=inner)
        return Filter(must=[QdrantStore._field_condition_from_clause(branch)])

    @staticmethod
    def _must_entry_to_filter(entry: dict) -> FieldCondition | Filter:
        """One element of a top-level ``must`` list — field clause or nested filter."""
        if "key" in entry:
            return QdrantStore._field_condition_from_clause(entry)
        return QdrantStore._build_filter(entry)

    @staticmethod
    def _build_filter(filter_dict: dict) -> Filter:
        """Translate portable filter dict to Qdrant :class:`Filter`.

        Supports the shapes emitted by :func:`visibility.visible_qdrant_filter`:

        * Top-level ``should`` — OR of branches; each branch is either a nested
          ``{"must": [ ...clauses ]}`` or a single field clause dict.
        * Top-level ``must`` — AND of field clauses and/or nested filter dicts
          (e.g. visibility ``should`` union AND ``file_path`` from auto-RAG).

        The default household-union visibility filter uses only ``should``; the
        previous implementation ignored that key and built ``Filter(must=[])``,
        which applied **no** payload restriction in Qdrant (critical isolation bug).
        * Top-level ``must_not`` (LUM-972) — a list of field clauses (same ``value`` /
          ``any`` shapes) that must NOT match, combined with ``must``. A filter with
          ``must_not`` and no ``must`` is refused (``ValueError``): it would match
          everything else, and a delete built from it would be a match-all delete.
        """
        must_not = [
            QdrantStore._field_condition_from_clause(c) for c in filter_dict.get("must_not", [])
        ]
        if must_not and "should" in filter_dict:
            raise ValueError("must_not cannot be combined with should")
        if must_not and not filter_dict.get("must"):
            raise ValueError("a must_not filter needs a non-empty must (refusing a match-all)")
        if "should" in filter_dict:
            branches = filter_dict["should"]
            should_filters = [QdrantStore._should_branch_to_filter(b) for b in branches]
            return Filter(should=should_filters)
        conditions = [QdrantStore._must_entry_to_filter(c) for c in filter_dict.get("must", [])]
        if must_not:
            return Filter(must=conditions, must_not=must_not)
        return Filter(must=conditions)
