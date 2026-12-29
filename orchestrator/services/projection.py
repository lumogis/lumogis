# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Projection engine for the personal/shared/system scope model.

Owns the cross-store mechanics of "publish a personal row to the
household": one ``project_<resource>(...)`` per publishable resource,
plus the inverse ``unproject_<resource>(...)`` and the merge-driven
``remap_published_from(...)`` sweep.

Six v1 publishable resources (per plan §2.4 and §6):

    * notes        (UUID PK)
    * audio_memos  (UUID PK)
    * sessions     (UUID PK)
    * file_index   (INTEGER PK — the only INTEGER case in v1)
    * entities     (UUID PK)
    * signals      (UUID PK)

Idempotency: every UUID-PK resource uses ``uuid5(NAMESPACE_URL,
f"{table}::{src_pk}::{target_scope}")`` as the projection PK so a
concurrent re-publish lands on the same row via the partial unique
index ``<table>_published_from_scope_uniq`` (plan §2.5). The
INTEGER-PK case (``file_index``) relies on the partial unique index
alone — concurrent inserts collapse via ``ON CONFLICT``.

Cross-store commit ordering (plan §7 step 4a):

    1. Mirror to Qdrant first (idempotent on deterministic uuid5 id).
    2. (Entities only) MERGE the FalkorDB shared node + sweep edges.
    3. Only after both succeed, COMMIT the Postgres projection row.

Postgres in this codebase is autocommit (``adapters/postgres_store.py``
sets ``conn.autocommit = True``), so "transaction" semantics here are
practical rather than strict: every write is itself idempotent
(``ON CONFLICT`` upserts; deterministic uuid5 ids), so retries on
partial failure converge.

``user_id`` on a shared/system projection row is **attribution-only**
(who published it), NOT ownership in the personal sense. Visibility
is gated on ``scope IN ('shared','system')``, not on ``user_id``
matching the requester. Analytics that ``GROUP BY user_id`` over
shared rows must read this as "publisher", not "owner".
"""

from __future__ import annotations

import logging
import uuid
from contextlib import nullcontext
from typing import Any
from typing import Optional

from auth import UserContext
from services.memory import conversation_payload

import config
from services import embed_text
from services import graph_items

_log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Deterministic projection IDs
# ---------------------------------------------------------------------------

_NS = uuid.NAMESPACE_URL


def projection_pk(table: str, src_pk: str, target_scope: str) -> str:
    """Deterministic UUID for a projection row of ``src_pk`` in ``table``.

    Concurrent re-publishes of the same source-row land on the same
    projection PK and collapse via the partial unique index on
    ``(published_from, scope)``. See plan §7 step 2.
    """
    return str(uuid.uuid5(_NS, f"{table}::{src_pk}::{target_scope}"))


def projection_point_id(collection: str, src_pk: str, target_scope: str) -> str:
    """Deterministic Qdrant point id for a projection mirror.

    Mirrors the SQL ``projection_pk`` rule so unpublish can always
    locate the projection point without a SELECT round-trip.
    """
    return str(uuid.uuid5(_NS, f"{collection}::{src_pk}::{target_scope}"))


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _validate_target_scope(target_scope: str) -> None:
    if target_scope not in ("shared", "system"):
        # v1 publish surface only ever uses 'shared'; 'system' is reserved
        # for system-owned writers (signal monitor, dedup promotion, etc.)
        raise ValueError(
            f"projection target_scope must be 'shared' or 'system'; got {target_scope!r}"
        )


def _embed_for_projection(text: str) -> Optional[list[float]]:
    """Re-embed projection text. Returns None if embedder fails.

    Projections re-embed (rather than reuse the source point's vector)
    because the ``VectorStore`` port has no ``retrieve`` method. The
    embedder is deterministic enough that repeated calls over the same
    text produce semantically identical vectors.
    """
    try:
        embedder = config.get_embedder()
        return embedder.embed(text or "")
    except Exception as exc:
        _log.warning("projection: embedder failed — %s", exc)
        return None


def _qdrant_upsert_safe(
    collection: str,
    point_id: str,
    vector: Optional[list[float]],
    payload: dict,
) -> None:
    """Upsert a Qdrant projection point; raise on hard backend failure.

    Per plan §7 step 4a, projection-backend failures must surface to
    the caller (route layer translates to HTTP 502). Returns silently
    only on transient/embedder issues that left ``vector=None``.
    """
    if vector is None:
        # No vector available — skip the Qdrant mirror; Postgres-side
        # projection is still valid, the row will just not surface in
        # semantic search until next re-embed.
        _log.warning(
            "projection: skipping Qdrant upsert collection=%s id=%s (no vector)",
            collection,
            point_id,
        )
        return
    vs = config.get_vector_store()
    vs.upsert(collection=collection, id=point_id, vector=vector, payload=payload)


def _qdrant_delete_safe(collection: str, point_id: str) -> None:
    """Best-effort delete; logs on failure (plan §7 unpublish step 6)."""
    try:
        vs = config.get_vector_store()
        vs.delete(collection=collection, id=point_id)
    except Exception as exc:
        _log.warning(
            "projection: Qdrant delete failed collection=%s id=%s — %s",
            collection,
            point_id,
            exc,
        )


class UnshareIncomplete(RuntimeError):
    """The shared text is still in the search index, so the row stays."""

    def __init__(self) -> None:
        super().__init__(
            "The shared text could not be removed from search yet, so this is still shared. "
            "Please try again."
        )


def shared_points_filter(src_pk: int | str, target_scope: str = "shared") -> dict:
    """The points of one source's copy. Two conditions, so it never matches everything.

    ``src_pk`` as the payload holds it: an int for documents, a string otherwise.
    """
    return {
        "must": [
            {"key": "published_from", "match": {"value": src_pk}},
            {"key": "scope", "match": {"value": target_scope}},
        ]
    }


def _pending_moves(collection: str) -> list[tuple]:
    """``(old, new)`` source ids of deleted members' kept items (LUM-188).

    Listed until the erasure has pointed the item's vectors at its new id.
    """
    rows = config.get_metadata_store().fetch_all(
        "SELECT kept_items FROM member_erasures WHERE kept_items <> '[]'::jsonb"
    )
    return [
        (old, new)
        for row in rows or []
        for coll, old, new in row["kept_items"]
        if coll == collection
    ]


def _pending_old_ids(collection: str, src_pk: int | str) -> list:
    """Source ids a kept item's points may still carry."""
    return [old for old, new in _pending_moves(collection) if str(new) == str(src_pk)]


def has_pending_move(collection: str, old_pk: int | str) -> bool:
    """Whether ``old_pk`` named a kept item before its member was deleted, while pending."""
    # Never a move to ``old_pk`` itself: an imported copy's id can equal the source id it kept.
    return any(
        str(old) == str(old_pk) and str(new) != str(old_pk)
        for old, new in _pending_moves(collection)
    )


def _clear_searchable_text(
    collection: str,
    src_pk: int | str,
    target_scope: str,
    *,
    point_id: str | None = None,
    owner: str | None = None,
) -> None:
    """Delete a copy's points and prove they are gone, or raise :class:`UnshareIncomplete`.

    Search and chat answer straight from these points, so the row may only go after them:
    while it exists, the item shows as shared and can be un-shared again.

    With ``owner``, only that member's points are deleted and counted. Points that
    still name a kept item's old source id go too.
    """
    flt = shared_points_filter(src_pk, target_scope)
    if owner:
        flt["must"].append({"key": "user_id", "match": {"value": owner}})
    try:
        old_ids = _pending_old_ids(collection, src_pk)
        if old_ids:
            # One filter for both ids: an erasure retry may re-point them meanwhile.
            flt["must"][0]["match"] = {"any": [src_pk, *old_ids]}
        vs = config.get_vector_store()
        if point_id is not None:
            vs.delete(collection=collection, id=point_id)
        vs.delete_where(collection, flt)
        if vs.count_where(collection, flt):
            raise UnshareIncomplete()
    except Exception as exc:
        _log.warning(
            "projection: shared text not removed collection=%s src=%s scope=%s — %s",
            collection,
            src_pk,
            target_scope,
            type(exc).__name__,
        )
        raise UnshareIncomplete() from exc


def _insert_projection_or_rollback_qdrant(
    *,
    collection: str,
    point_id: str,
    insert_sql: str,
    params: tuple,
) -> Optional[dict]:
    """Run a single-point projection's Postgres INSERT after its Qdrant upsert,
    rolling back the orphan point if the INSERT fails (LUM-581 / LUM-44).

    Every single-point ``project_*`` helper upserts the Qdrant projection point
    *before* writing the Postgres projection row. If the Postgres write then
    fails, the shared/system Qdrant point is left orphaned: it is searchable by
    the whole household, but the owner has **no** Postgres projection row, so
    ``is_shared`` reads ``false`` and they never see (or can) unshare it — a
    silent content leak that ``unproject_*`` is never asked to clean up.

    This wrapper compensates: on a Postgres failure it best-effort deletes the
    just-upserted Qdrant point and re-raises, so a failed publish leaves no
    orphaned shared vector. (The benign inverse — a Postgres row without its
    vector, e.g. an idempotent re-publish whose transient Qdrant failure was
    compensated — is visible as ``is_shared`` and self-heals on the next
    publish/unpublish, and never leaks searchable content.)
    """
    ms = config.get_metadata_store()
    try:
        return ms.fetch_one(insert_sql, params)
    except Exception:
        _qdrant_delete_safe(collection, point_id)
        _log.error(
            "projection: Postgres projection insert failed after Qdrant upsert; "
            "rolled back orphan point collection=%s id=%s",
            collection,
            point_id,
        )
        raise


# ---------------------------------------------------------------------------
# Per-resource publish helpers
# ---------------------------------------------------------------------------


def project_note(src: dict, *, target_scope: str, actor: UserContext) -> dict:
    """Project a personal `notes` row to ``target_scope``.

    ``user_id`` on the projection row is the ``actor.user_id``
    (publisher attribution). ``graph_projected_at`` is reset to NULL
    so the existing graph-projection scheduler picks up the new
    shared/system row on its next pass (plan §7 step 5).
    """
    _validate_target_scope(target_scope)
    src_pk = str(src["note_id"])
    new_pk = projection_pk("notes", src_pk, target_scope)
    point_id = projection_point_id("conversations", src_pk, target_scope)

    text = src.get("text") or ""
    payload = conversation_payload(
        item_id=new_pk,
        summary=text,
        user_id=actor.user_id,
        scope=target_scope,
        note_id=new_pk,
        source=src.get("source") or "quick_capture",
        published_from=src_pk,
    )
    vector = _embed_for_projection(text)
    _qdrant_upsert_safe("conversations", point_id, vector, payload)

    row = _insert_projection_or_rollback_qdrant(
        collection="conversations",
        point_id=point_id,
        insert_sql="""
        INSERT INTO notes (note_id, text, user_id, source, scope, published_from,
                           graph_projected_at)
        VALUES (%s, %s, %s, %s, %s, %s, NULL)
        ON CONFLICT (published_from, scope) WHERE published_from IS NOT NULL DO UPDATE SET
            text = EXCLUDED.text,
            updated_at = NOW(),
            graph_projected_at = NULL
        RETURNING *
        """,
        params=(
            new_pk,
            src.get("text") or "",
            actor.user_id,
            src.get("source") or "quick_capture",
            target_scope,
            src_pk,
        ),
    )
    _log.info(
        "projection: note src=%s new=%s scope=%s actor=%s",
        src_pk,
        new_pk,
        target_scope,
        actor.user_id,
    )
    return row or {"note_id": new_pk, "scope": target_scope, "published_from": src_pk}


def project_audio_memo(src: dict, *, target_scope: str, actor: UserContext) -> dict:
    _validate_target_scope(target_scope)
    src_pk = str(src["audio_id"])
    new_pk = projection_pk("audio_memos", src_pk, target_scope)
    point_id = projection_point_id("conversations", src_pk, target_scope)

    transcript = src.get("transcript") or ""
    payload = conversation_payload(
        item_id=new_pk,
        summary=transcript,
        user_id=actor.user_id,
        scope=target_scope,
        audio_id=new_pk,
        published_from=src_pk,
    )
    vector = _embed_for_projection(transcript)
    _qdrant_upsert_safe("conversations", point_id, vector, payload)

    row = _insert_projection_or_rollback_qdrant(
        collection="conversations",
        point_id=point_id,
        insert_sql="""
        INSERT INTO audio_memos (audio_id, file_path, transcript, duration_seconds,
                                 whisper_model, user_id, scope, published_from,
                                 transcribed_at, graph_projected_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NULL)
        ON CONFLICT (published_from, scope) WHERE published_from IS NOT NULL DO UPDATE SET
            transcript = EXCLUDED.transcript,
            duration_seconds = EXCLUDED.duration_seconds,
            whisper_model = EXCLUDED.whisper_model,
            updated_at = NOW(),
            graph_projected_at = NULL
        RETURNING *
        """,
        params=(
            new_pk,
            src.get("file_path") or "",
            src.get("transcript"),
            src.get("duration_seconds"),
            src.get("whisper_model"),
            actor.user_id,
            target_scope,
            src_pk,
            src.get("transcribed_at"),
        ),
    )
    _log.info(
        "projection: audio src=%s new=%s scope=%s actor=%s",
        src_pk,
        new_pk,
        target_scope,
        actor.user_id,
    )
    return row or {"audio_id": new_pk, "scope": target_scope, "published_from": src_pk}


def project_session(
    src: dict,
    *,
    target_scope: str,
    actor: UserContext,
    shared_summary: str | None = None,
) -> dict:
    _validate_target_scope(target_scope)
    src_pk = str(src["session_id"])
    new_pk = projection_pk("sessions", src_pk, target_scope)
    point_id = projection_point_id("conversations", src_pk, target_scope)

    # LUM-582 Rung 1 — the household-facing summary is an editable artifact on the
    # projected row, never the owner's canonical source summary. Precedence:
    #   1. an explicit ``shared_summary`` override (the sharer edited it);
    #   2. else the EXISTING projected summary (a bare re-publish must not revert
    #      a prior edit back to the raw AI summary);
    #   3. else the source AI summary (first share).
    override = (shared_summary or "").strip()
    if override:
        summary_text = override
    else:
        _existing = config.get_metadata_store().fetch_one(
            "SELECT summary FROM sessions WHERE published_from = %s AND scope = %s",
            (src_pk, target_scope),
        )
        summary_text = (_existing.get("summary") if _existing else None) or (
            src.get("summary") or ""
        )
    topics = src.get("topics") or []
    payload = conversation_payload(
        item_id=new_pk,
        summary=summary_text,
        user_id=actor.user_id,
        scope=target_scope,
        topics=topics,
        entities=src.get("entities") or [],
        published_from=src_pk,
    )
    vector = _embed_for_projection(embed_text.session(summary_text, topics))
    _qdrant_upsert_safe("conversations", point_id, vector, payload)

    row = _insert_projection_or_rollback_qdrant(
        collection="conversations",
        point_id=point_id,
        insert_sql="""
        INSERT INTO sessions (session_id, summary, topics, entities, entity_ids,
                              user_id, scope, published_from, graph_projected_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NULL)
        ON CONFLICT (published_from, scope) WHERE published_from IS NOT NULL DO UPDATE SET
            summary = EXCLUDED.summary,
            topics = EXCLUDED.topics,
            entities = EXCLUDED.entities,
            entity_ids = EXCLUDED.entity_ids,
            updated_at = NOW(),
            graph_projected_at = NULL
        RETURNING *
        """,
        params=(
            new_pk,
            summary_text,
            topics,
            src.get("entities") or [],
            src.get("entity_ids") or [],
            actor.user_id,
            target_scope,
            src_pk,
        ),
    )
    _log.info(
        "projection: session src=%s new=%s scope=%s actor=%s",
        src_pk,
        new_pk,
        target_scope,
        actor.user_id,
    )
    return row or {"session_id": new_pk, "scope": target_scope, "published_from": src_pk}


def _project_file_chunks(src: dict, *, target_scope: str) -> tuple[int, int]:
    """Mirror a personal document's Qdrant chunks into ``target_scope`` (LUM-157).

    Reuses the source chunks' stored vectors via the Qdrant adapter's
    ``scroll_collection(..., with_vectors=True)`` — the ``VectorStore`` port has
    no ``retrieve``, but the adapter exposes vectors — so **no re-embed**. Falls
    back to re-embedding a chunk's text only if its vector is unavailable.
    Idempotent: deterministic projection point ids overwrite on re-share.

    Returns ``(projected, failed)``. Resilient per-chunk: a transient upsert
    (or a chunk with no usable vector) increments ``failed`` and the loop
    continues, so the share job can report an honest ``partial`` rather than
    aborting the whole projection on the first bad chunk.
    """
    # LUM-157 finding-5: only shared documents mirror content chunks. Historically
    # project_file did nothing in Qdrant for non-'shared' scopes; the share UI only
    # ever sends 'shared', and system-scoped rows are produced by system-owned
    # writers that manage their own content. Gate defensively so a future caller
    # can't silently duplicate personal document content into 'system' scope.
    if target_scope != "shared":
        return 0, 0
    src_pk = int(src["id"])
    owner = src.get("user_id") or ""
    file_path = src.get("file_path") or ""
    if not owner or not file_path:
        return 0, 0
    vs = config.get_vector_store()
    scroll = getattr(vs, "scroll_collection", None)
    if scroll is None:  # non-Qdrant backend: chunk projection unavailable
        _log.warning(
            "projection: vector store has no scroll_collection; file chunks not mirrored src=%s",
            src_pk,
        )
        return 0, 0
    chunks = scroll("documents", user_id=owner, file_path=file_path, with_vectors=True)
    projected = 0
    failed = 0
    for pt in chunks:
        payload = pt.get("payload") or {}
        if payload.get("scope") != "personal":
            continue  # only project the personal source chunks, never a projection
        vector = pt.get("vector")
        copied = vector is not None
        if not copied:
            # LUM-972: the personal vector embeds the heading path before the text,
            # so a re-embedded shared copy must too, to match its source.
            vector = _embed_for_projection(
                embed_text.document_chunk(payload.get("heading_path"), payload.get("text") or "")
            )
        if vector is None:
            failed += 1  # no usable vector — honest partial, not a silent skip
            continue
        # LUM-157 finding-4: chunk_index must be an int. A missing/non-int value
        # would collapse multiple chunks onto the same deterministic point id
        # (f"{src_pk}:None") → silent overwrite / lost content. Skip such chunks
        # (counted as failed → honest partial) so per-chunk ids stay unique.
        chunk_ix = payload.get("chunk_index")
        if not isinstance(chunk_ix, int) or isinstance(chunk_ix, bool):
            failed += 1
            _log.warning(
                "projection: skipping chunk with non-int chunk_index src=%s value=%r",
                src_pk,
                chunk_ix,
            )
            continue
        point_id = projection_point_id("documents", f"{src_pk}:{chunk_ix}", target_scope)
        new_payload = {
            "file_path": file_path,
            "chunk_index": chunk_ix,
            "text": payload.get("text"),
            "user_id": owner,
            "scope": target_scope,
            "published_from": src_pk,
        }
        if copied:
            new_payload["embed_space"] = payload.get("embed_space", "")
        if payload.get("section_header"):
            new_payload["section_header"] = payload["section_header"]
        # LUM-972: page and heading fields survive projection (explicit allowlist).
        for _pk in ("page_start", "page_end"):
            _pv = payload.get(_pk)
            if isinstance(_pv, int) and not isinstance(_pv, bool):
                new_payload[_pk] = _pv
        _hp = payload.get("heading_path")
        if isinstance(_hp, list) and all(isinstance(h, str) for h in _hp):
            new_payload["heading_path"] = list(_hp)
        try:
            _qdrant_upsert_safe("documents", point_id, vector, new_payload)
            projected += 1
        except Exception as exc:
            failed += 1
            _log.warning(
                "projection: file chunk upsert failed src=%s chunk=%s scope=%s — %s",
                src_pk,
                chunk_ix,
                target_scope,
                exc,
            )
    _log.info(
        "projection: file chunks src=%s scope=%s projected=%s failed=%s",
        src_pk,
        target_scope,
        projected,
        failed,
    )
    return projected, failed


def _unproject_file_chunks(src_pk: int, owner: str, target_scope: str) -> None:
    """Remove the shared/system Qdrant chunk projections for a source (LUM-157).

    Scoped by ``published_from`` (+ ``user_id`` + ``scope``) — a **non-empty**
    ``must`` clause, never the empty-``must`` match-all that would wipe the
    whole ``documents`` collection.
    """
    if not owner:
        return
    vs = config.get_vector_store()
    vs.delete_where(
        "documents",
        {
            "must": [
                {"key": "published_from", "match": {"value": int(src_pk)}},
                {"key": "user_id", "match": {"value": owner}},
                {"key": "scope", "match": {"value": target_scope}},
            ]
        },
    )


def _project_file_row(
    src: dict, *, target_scope: str, actor: UserContext, folder_share: str | None = None
) -> dict:
    """Insert (or ON CONFLICT update) the ``file_index`` shared projection row.

    ``folder_share`` (LUM-891) says the family folder shares the document. An existing
    row keeps its value, so a share a person made is never taken over by the folder.
    """
    src_pk = int(src["id"])
    ms = config.get_metadata_store()
    row = ms.fetch_one(
        """
        INSERT INTO file_index (file_path, file_hash, file_type, chunk_count,
                                ocr_used, user_id, scope, published_from, folder_share)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (published_from, scope) WHERE published_from IS NOT NULL DO UPDATE SET
            file_hash = EXCLUDED.file_hash,
            chunk_count = EXCLUDED.chunk_count,
            updated_at = NOW()
        RETURNING *
        """,
        (
            src.get("file_path") or "",
            src.get("file_hash") or "",
            src.get("file_type") or "",
            int(src.get("chunk_count") or 0),
            bool(src.get("ocr_used") or False),
            actor.user_id,
            target_scope,
            src_pk,
            folder_share,
        ),
    )
    return row or {"id": None, "scope": target_scope, "published_from": src_pk}


def project_file(src: dict, *, target_scope: str, actor: UserContext) -> dict:
    """Project a personal `file_index` row + mirror its Qdrant chunks (LUM-157).

    ``file_index`` is the only INTEGER-PK resource in v1 — the
    projection PK is server-assigned by SERIAL; idempotency is
    enforced solely by the partial unique index
    ``file_index_published_from_scope_uniq``. The Postgres projection row
    (metadata) plus the reuse-vectors chunk projection (content) together make
    a shared document retrievable by other household members.
    """
    _validate_target_scope(target_scope)
    row, _projected, _failed = project_file_with_status(src, target_scope=target_scope, actor=actor)
    return row


def project_file_with_status(
    src: dict, *, target_scope: str, actor: UserContext, folder_share: str | None = None
) -> tuple[dict, int, int]:
    """Like :func:`project_file` but returns ``(row, projected, failed)``.

    Used by the ``share_document`` background job so it can report an honest
    ``partial`` share status when some content chunks could not be mirrored.
    """
    _validate_target_scope(target_scope)
    src_pk = int(src["id"])
    owner = str(src.get("user_id") or "")
    # LUM-157 finding-6: the chunk projection derives the owner from the source
    # row. That is only sound because the publish path fetches the caller's OWN
    # personal row (WHERE user_id = caller AND scope = 'personal'). Make the
    # invariant explicit so a future caller can never project another member's
    # content by passing a foreign source row.
    if owner != str(actor.user_id):
        raise ValueError(
            f"project_file: source owner does not match actor ({owner!r} != {actor.user_id!r})"
        )
    row = _project_file_row(src, target_scope=target_scope, actor=actor, folder_share=folder_share)
    # LUM-157 finding-3: unproject-then-project so the shared set EXACTLY mirrors
    # the current source chunks. Without the pre-delete, re-sharing after a
    # re-ingest with FEWER chunks would leave the removed chunk indices as
    # retrievable shared orphans (deterministic ids only overwrite matching
    # indices, never delete stale ones). Scoped delete (published_from + user_id
    # + scope) — never a match-all.
    if target_scope == "shared":
        _unproject_file_chunks(src_pk, owner, target_scope)
    # Mirror the document's content chunks to Qdrant at target_scope so other
    # household members can actually search / document-chat over it (LUM-157).
    projected, failed = _project_file_chunks(src, target_scope=target_scope)
    _log.info(
        "projection: file src=%d new=%s scope=%s actor=%s projected=%s failed=%s",
        src_pk,
        (row or {}).get("id"),
        target_scope,
        actor.user_id,
        projected,
        failed,
    )
    return row, projected, failed


def reproject_shared_on_reingest(
    user_id: str,
    file_path: str,
    *,
    removed_entity_ids: list[str] | None = None,
) -> bool:
    """Re-mirror shared chunks after a re-ingest of a currently-shared doc (LUM-157).

    A re-ingest wipes+rewrites the personal chunks (``_delete_document_vectors_for_path``
    has no scope filter, so the old shared chunks are gone too). If the source
    still has an active shared projection, re-run the projection so members see
    the **new** content, never stale/missing. Serialised against a concurrent
    share via the per-document advisory lock. Best-effort: failures are logged,
    not raised (the ingest job itself already succeeded).

    LUM-604: when ``removed_entity_ids`` is supplied (personal entities dropped
    by the latest extraction), diff-retract unjustified doc-origin shared rows
    before re-running the entity cascade for the surviving set.

    LUM-891: a library document is copied only if the family folder setting still
    allows it, checked under the gate and the document lock, so new content never
    follows an old share. Returns ``True`` when there was nothing to copy or all of it
    was copied.
    """
    if not user_id or not file_path:
        return True
    ms = config.get_metadata_store()
    # SCOPE-EXEMPT: personal source row owned by the ingest caller.
    src = ms.fetch_one(
        "SELECT * FROM file_index WHERE user_id = %s AND file_path = %s AND scope = 'personal'",
        (user_id, file_path),
    )
    if not src:
        return True
    src_pk = int(src["id"])
    if not _shared_copy(ms, src_pk, user_id):
        return True
    from services.share_lock import share_document_lock

    from services import family_folder

    try:
        decided = family_folder.load_layout() is not None
        with (
            family_folder.gate() if decided else nullcontext(),
            share_document_lock(src_pk, required=True),
        ):
            # Looked up again under the lock: the copy may just have been taken back.
            copy = _shared_copy(ms, src_pk, user_id)
            if not copy:
                return True
            allowed = family_folder.may_reshare(file_path, copy.get("folder_share"))
            from services import document_entity_cascade

            # LUM-604: retract shared rows for entities dropped by this re-ingest
            # before re-projecting chunks and (re-)cascading survivors.
            document_entity_cascade.retract_removed_entities_on_reingest(
                file_path=file_path,
                owner_user_id=user_id,
                removed_entity_ids=list(removed_entity_ids or ()),
            )
            # finding-3: clear any stale shared chunks before re-projecting so a
            # re-ingest with fewer chunks can't leave orphaned shared points.
            _unproject_file_chunks(src_pk, user_id, "shared")
            if not allowed:
                _log.info("projection: re-read document not copied to Family src=%s", src_pk)
                return False
            _projected, failed = _project_file_chunks(src, target_scope="shared")
            # LUM-586: a re-ingest can add new extracted entities; re-run the
            # entity cascade so members' shared graph reflects them. New/existing
            # entities are (re-)projected idempotently. No-op unless the graph
            # feature is enabled.
            document_entity_cascade.cascade_share_document_entities(
                src_file=src,
                actor=UserContext(user_id=user_id, is_authenticated=True),
            )
            if not failed:
                # What the Library shows of the copy follows its new text.
                values = tuple(
                    src.get(k) for k in ("file_hash", "chunk_count", "file_type", "ocr_used")
                )
                ms.execute(
                    "UPDATE file_index SET file_hash = %s, chunk_count = %s, file_type = %s, "
                    "ocr_used = %s, updated_at = NOW() "
                    # SCOPE-EXEMPT: the owner's own household copy, named by its id.
                    "WHERE id = %s AND scope = 'shared' AND "
                    "(file_hash, chunk_count, file_type, ocr_used) "
                    "IS DISTINCT FROM (%s, %s, %s, %s)",
                    (*values, int(copy["id"]), *values),
                )
        if failed:
            _log.warning(
                "projection: reingest re-projection partial src=%s failed=%s "
                "(shared content may be incomplete until next share retry)",
                src_pk,
                failed,
            )
        return not failed
    except Exception as exc:
        _log.warning("projection: reingest re-projection failed src=%s — %s", src_pk, exc)
        return False


def _shared_copy(ms, src_pk: int, user_id: str) -> dict | None:
    return ms.fetch_one(
        "SELECT id, folder_share FROM file_index WHERE published_from = %s AND scope = 'shared' "
        "AND user_id = %s LIMIT 1",
        (src_pk, user_id),
    )


def project_entity(
    src: dict,
    *,
    target_scope: str,
    actor: UserContext,
    share_origin: str = "user",
) -> dict:
    """Project a personal `entities` row.

    Entities also drive the FalkorDB shared-graph projection — the
    backward sweep over incident edges happens via
    :mod:`services.lumogis-graph.projection` (Pass 8 KG-side helper).
    The orchestrator-side keeps the Postgres + Qdrant mirror; the
    graph reconciler picks up the new shared row on its next pass.

    ``share_origin`` records why this shared projection exists (LUM-586):

    * ``"user"`` (default) — a direct LUM-581 entity share. Callers that
      publish an entity on its own (e.g. ``routes/scope.py``) omit the kwarg
      and get ``"user"`` so a later document cascade cannot silently
      reclassify a hand-shared entity as document-only.
    * ``"document"`` — a LUM-586 document cascade
      (``document_entity_cascade.cascade_share_document_entities``).

    When both paths touch the same row the ``ON CONFLICT`` rule promotes
    ``share_origin`` to ``"multiple"``; refcounted retraction reads it to
    decide whether a document unshare may drop the projection.
    """
    _validate_target_scope(target_scope)
    if share_origin not in ("document", "user"):
        raise ValueError(f"share_origin must be 'document' or 'user'; got {share_origin!r}")
    src_pk = str(src["entity_id"])
    new_pk = projection_pk("entities", src_pk, target_scope)
    point_id = projection_point_id("entities", src_pk, target_scope)

    # A projection row moved by a merge keeps its original id (``projection_pk`` of
    # the entry that was merged away), so the payload must name the row that exists,
    # not the id this source would have minted: readers resolve the point by that id
    # (``tools.py``, ``graph/query.py`` ``_fetch_entity_row_for_context``). LUM-965.
    existing = config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: projection row looked up by its (published_from, scope) key.
        "SELECT entity_id::text AS entity_id FROM entities "
        "WHERE published_from = %s AND scope = %s",
        (src_pk, target_scope),
    )
    row_id = str(existing["entity_id"]) if existing else new_pk

    payload = {
        "entity_id": row_id,
        "name": src.get("name") or "",
        "entity_type": src.get("entity_type") or "",
        "user_id": actor.user_id,
        "scope": target_scope,
        "published_from": src_pk,
    }
    vector = _embed_for_projection(
        embed_text.shared_entity(payload["name"], payload["entity_type"])
    )
    _qdrant_upsert_safe("entities", point_id, vector, payload)

    row = _insert_projection_or_rollback_qdrant(
        collection="entities",
        point_id=point_id,
        insert_sql="""
        INSERT INTO entities (entity_id, name, entity_type, aliases, context_tags,
                              mention_count, user_id, scope, published_from,
                              extraction_quality, share_origin, is_staged)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, FALSE)
        ON CONFLICT (published_from, scope) WHERE published_from IS NOT NULL DO UPDATE SET
            name = EXCLUDED.name,
            entity_type = EXCLUDED.entity_type,
            aliases = EXCLUDED.aliases,
            context_tags = EXCLUDED.context_tags,
            mention_count = EXCLUDED.mention_count,
            -- LUM-586 provenance promotion: a NULL (pre-migration) row adopts the
            -- incoming origin; identical origins are idempotent; a genuinely
            -- different origin (user vs document, or already 'multiple') promotes
            -- to 'multiple' so a doc unshare downgrades rather than deletes.
            share_origin = CASE
                WHEN entities.share_origin IS NULL THEN EXCLUDED.share_origin
                WHEN entities.share_origin = EXCLUDED.share_origin THEN entities.share_origin
                ELSE 'multiple'
              END,
            updated_at = NOW()
        RETURNING *
        """,
        params=(
            new_pk,
            src.get("name") or "",
            src.get("entity_type") or "",
            src.get("aliases") or [],
            src.get("context_tags") or [],
            int(src.get("mention_count") or 1),
            actor.user_id,
            target_scope,
            src_pk,
            src.get("extraction_quality"),
            share_origin,
        ),
    )
    _log.info(
        "projection: entity src=%s new=%s scope=%s actor=%s",
        src_pk,
        new_pk,
        target_scope,
        actor.user_id,
    )
    return row or {"entity_id": new_pk, "scope": target_scope, "published_from": src_pk}


def has_private_evidence_sql(entity: str) -> str:
    """True for a personal entry (table alias ``entity``) that something unshared mentions."""
    return f"""
    EXISTS (
        SELECT 1 FROM entity_relations er
        WHERE er.source_id = {entity}.entity_id AND er.user_id = {entity}.user_id
          AND NOT (
            er.evidence_type = 'DOCUMENT' AND EXISTS (
                SELECT 1 FROM file_index sf
                WHERE sf.file_path = er.evidence_id AND sf.user_id = er.user_id
                  AND sf.scope = 'shared'
            )
          )
    )
"""


# Shared by documents and also known from private sources: name and type only, once an
# admin has decided about the family folder (LUM-891).
_NAME_ONLY = f"""(p.share_origin = 'document' AND EXISTS (SELECT 1 FROM library_spaces)
               AND {has_private_evidence_sql("s")})"""

# SCOPE-EXEMPT: owner's own projection row, keyed by (published_from, scope); values
# come from the owner's live personal source row ``s`` in the same statement.
_REFRESH_ENTITY_PROJECTION_SQL = f"""
    UPDATE entities p
       SET name = s.name, entity_type = s.entity_type,
           aliases = CASE WHEN {_NAME_ONLY} THEN '{{}}' ELSE s.aliases END,
           context_tags = CASE WHEN {_NAME_ONLY} THEN '{{}}' ELSE s.context_tags END,
           mention_count = CASE WHEN {_NAME_ONLY} THEN 1 ELSE s.mention_count END,
           updated_at = NOW(), graph_projected_at = NULL
      FROM entities s
     WHERE s.entity_id = %s AND s.user_id = %s
       AND s.scope = 'personal' AND s.published_from IS NULL
       AND p.published_from = s.entity_id AND p.user_id = s.user_id AND p.scope = %s
    RETURNING p.entity_id::text AS entity_id, p.name, p.entity_type
"""

# SCOPE-EXEMPT: owner's own projection row, keyed by (published_from, scope).
_ENTITY_PROJECTION_PRESENT_SQL = (
    "SELECT 1 AS present FROM entities WHERE entity_id = %s AND published_from = %s AND scope = %s"
)


def _entity_projection_present(row_id: str, src_pk: str, target_scope: str) -> bool:
    """True when the projection row still exists under this source and scope.

    Errors propagate; :func:`refresh_entity_projection` handles them (fail closed).
    """
    row = config.get_metadata_store().fetch_one(
        _ENTITY_PROJECTION_PRESENT_SQL, (row_id, src_pk, target_scope)
    )
    return bool(row)


def refresh_entity_projection(src: dict, *, target_scope: str, actor: UserContext) -> bool:
    """Refresh an **existing** shared/system projection of an edited entry (LUM-1023).

    **Update-only.** Unlike :func:`project_entity` (the publish path, ``INSERT … ON
    CONFLICT``) this never creates a projection. An edit (rename, kind change, merge,
    undo, mention move) refreshes its projections after commit; an unshare landing
    between the edit and that refresh used to be undone by the re-insert, so other
    members saw the entry again. That re-inserted **Postgres row** was the leak:
    Postgres reads, the KG API and the graph reconcile treat it as household-visible.

    **Live-row copy.** The UPDATE takes its values from the owner's personal source
    row as committed when it runs (``UPDATE … FROM entities s``), not from ``src``.
    Two refreshes finishing out of order therefore cannot write an older name back
    into the household copy's **row**. Only ``src["entity_id"]`` is read from
    ``src``. The Qdrant payload is built from ``RETURNING``. ``graph_projected_at =
    NULL`` (the graph re-projection mark) is part of the same statement. Residual:
    the two refreshes' Qdrant upserts can still land out of order, leaving an older
    name in the point's payload and vector until the next edit. Readers display the
    re-confirmed row, never the payload, so only the semantic match is affected.

    **Write the point, then re-check the row.** Removers delete the row **and
    commit** first, then delete the point (:func:`_unproject_uuid_pk`); refreshers
    write the point, then re-check the row. Either the unshare's row delete commits
    before the re-check (the re-check sees no row and deletes the point), or after
    it (the unshare's own point delete runs after our upsert). The re-check keys on
    ``published_from`` as well as the row id, so a row a concurrent undo or merge
    re-points to another source between the UPDATE and the re-check also counts as
    gone (its point id belongs to the old source, which ``after_undo_commit`` /
    ``after_merge_commit`` clear). This re-check is **defence in depth**: every
    current reader of the ``entities`` collection re-confirms a hit against Postgres
    (``services/tools.py``, ``services/lumogis-graph/graph/query.py``), so an orphan
    point exposes nothing today; it would matter to a future payload-trusting reader.

    Benign inverse: unshare → re-share → this re-check's delete can leave a shared
    row without its point. Nothing leaks; the entry is missing from household
    semantic search until the next edit, publish or unpublish restores the point.

    Outcomes: ``True`` = refreshed (row updated; point written, or skipped because
    the embedder failed). ``False`` = the projection or its personal source was gone,
    a normal outcome. Raises on an abnormal outcome: the UPDATE failed; the upsert
    failed with the row still present (the re-raised error does not say whether the
    point was written — a timeout may have applied it); or the re-check failed. A
    re-check failure **fails closed**: the point is deleted (a row without a point
    is benign), then the error is raised so the caller logs it at ERROR. If the
    upsert and the re-check both fail, the re-check error is raised.

    Pattern rule for any future edit-then-refresh path (sessions, signals, the
    LUM-968 split): reuse this **pattern** — update-only from the live source row,
    write the point, re-check the row — not this entity-specific function, and
    never a ``project_*`` publish function. Notes implement it in
    :func:`refresh_note_projection` (LUM-977).
    """
    _validate_target_scope(target_scope)
    src_pk = str(src["entity_id"])
    point_id = projection_point_id("entities", src_pk, target_scope)

    updated = config.get_metadata_store().fetch_one(
        _REFRESH_ENTITY_PROJECTION_SQL, (src_pk, actor.user_id, target_scope)
    )
    if not updated:
        _log.info(
            "projection: entity refresh skipped src=%s scope=%s (projection or source gone)",
            src_pk,
            target_scope,
        )
        return False

    row_id = str(updated["entity_id"])
    name = updated["name"] or ""
    entity_type = updated["entity_type"] or ""
    vector = _embed_for_projection(embed_text.shared_entity(name, entity_type))
    if vector is None:
        _log.warning(
            "projection: entity refresh wrote no point src=%s scope=%s (embedder unavailable)",
            src_pk,
            target_scope,
        )
        return True

    payload = {
        "entity_id": row_id,
        "name": name,
        "entity_type": entity_type,
        "user_id": actor.user_id,
        "scope": target_scope,
        "published_from": src_pk,
    }
    # Re-check even if the upsert raised: a timed-out upsert may still have applied.
    upsert_error: Exception | None = None
    try:
        _qdrant_upsert_safe("entities", point_id, vector, payload)
    except Exception as exc:  # noqa: BLE001
        upsert_error = exc
    try:
        present = _entity_projection_present(row_id, src_pk, target_scope)
    except Exception:
        # Fail closed: the row's state is unknown; a row without a point is benign.
        _qdrant_delete_safe("entities", point_id)  # logs its own WARNING on failure
        _log.warning(
            "projection: entity refresh re-check failed src=%s scope=%s; "
            "point removed (fail closed)",
            src_pk,
            target_scope,
        )
        raise
    if not present:
        _qdrant_delete_safe("entities", point_id)
        _log.warning(
            "projection: entity projection removed during refresh src=%s scope=%s; removing point",
            src_pk,
            target_scope,
        )
        return False
    if upsert_error is not None:
        raise upsert_error
    return True


# SCOPE-EXEMPT: owner's own projection row, keyed by (published_from, scope); values
# come from the owner's live personal source row ``s`` in the same statement.
_REFRESH_NOTE_PROJECTION_SQL = """
    UPDATE notes p
       SET text = s.text, updated_at = NOW(), graph_projected_at = NULL
      FROM notes s
     WHERE s.note_id = %s::uuid AND s.user_id = %s
       AND s.scope = 'personal' AND s.published_from IS NULL
       AND p.published_from = s.note_id AND p.user_id = s.user_id AND p.scope = %s
    RETURNING p.note_id::text AS note_id, p.text, p.source
"""

# SCOPE-EXEMPT: owner's own projection row, keyed by (published_from, scope).
_NOTE_PROJECTION_PRESENT_SQL = (
    "SELECT 1 AS present FROM notes "
    "WHERE note_id = %s::uuid AND published_from = %s::uuid AND scope = %s"
)


def _note_projection_present(row_id: str, src_pk: str, target_scope: str) -> bool:
    """True when the note's projection row still exists. Errors propagate."""
    row = config.get_metadata_store().fetch_one(
        _NOTE_PROJECTION_PRESENT_SQL, (row_id, src_pk, target_scope)
    )
    return bool(row)


class NoteProjectionStale(RuntimeError):
    """A note's household copy has the new text but no point (embedder down)."""


def refresh_note_projection(src: dict, *, target_scope: str, actor: UserContext) -> bool:
    """Refresh an **existing** shared/system copy of an edited note (LUM-977).

    Same contract as :func:`refresh_entity_projection`: update-only from the live
    personal row (only ``src["note_id"]`` is read from ``src``), write the point,
    re-check the row. It never creates a copy, so it cannot re-share a note.

    Unlike entries, recall shows a note hit's text straight from the point, with
    no Postgres re-confirmation. So a point that cannot be rewritten is
    **deleted** rather than left holding the old text:

    * the UPDATE raises → point deleted, then re-raised;
    * embedder unavailable → point deleted, raises :class:`NoteProjectionStale`;
    * the note has no words → point deleted, returns ``True`` (nothing to embed);
    * upsert raises → point deleted, then re-raised after the re-check.

    A row without a point is the benign state: the note is missing from household
    recall until the caller retries, or a republish. The delete
    itself is best-effort (it logs a WARNING if Qdrant is unreachable).

    The only caller today runs this inside a transaction, where the UPDATE's row
    lock already makes an unshare wait until commit; the re-check guards a caller
    that autocommits.

    The caller serialises refreshes with edits of the source note
    (``services.capture_recall``), so upserts cannot land out of order.

    Returns ``False`` when the projection or its personal source was gone.
    """
    _validate_target_scope(target_scope)
    src_pk = str(src["note_id"])
    point_id = projection_point_id("conversations", src_pk, target_scope)

    try:
        updated = config.get_metadata_store().fetch_one(
            _REFRESH_NOTE_PROJECTION_SQL, (src_pk, actor.user_id, target_scope)
        )
    except Exception:
        # The copy could not be rewritten, so its point must not keep the old text.
        _qdrant_delete_safe("conversations", point_id)
        raise
    if not updated:
        _log.info(
            "projection: note refresh skipped src=%s scope=%s (projection or source gone)",
            src_pk,
            target_scope,
        )
        return False

    row_id = str(updated["note_id"])
    text = updated["text"] or ""
    if not text.strip():
        _qdrant_delete_safe("conversations", point_id)
        return True
    vector = _embed_for_projection(text)
    if vector is None:
        # Skipping the upsert would leave the OLD text in the point's summary.
        _qdrant_delete_safe("conversations", point_id)
        _log.warning(
            "projection: note refresh removed point src=%s scope=%s (embedder unavailable)",
            src_pk,
            target_scope,
        )
        raise NoteProjectionStale(f"embedder unavailable src={src_pk} scope={target_scope}")

    payload = conversation_payload(
        item_id=row_id,
        summary=text,
        user_id=actor.user_id,
        scope=target_scope,
        note_id=row_id,
        source=updated.get("source") or "quick_capture",
        published_from=src_pk,
    )
    upsert_error: Exception | None = None
    try:
        _qdrant_upsert_safe("conversations", point_id, vector, payload)
    except Exception as exc:  # noqa: BLE001
        upsert_error = exc
        _qdrant_delete_safe("conversations", point_id)
    try:
        present = _note_projection_present(row_id, src_pk, target_scope)
    except Exception:
        # Fail closed: the row's state is unknown; a row without a point is benign.
        _qdrant_delete_safe("conversations", point_id)
        _log.warning(
            "projection: note refresh re-check failed src=%s scope=%s; point removed (fail closed)",
            src_pk,
            target_scope,
        )
        raise
    if not present:
        _qdrant_delete_safe("conversations", point_id)
        _log.warning(
            "projection: note projection removed during refresh src=%s scope=%s; removing point",
            src_pk,
            target_scope,
        )
        return False
    if upsert_error is not None:
        raise upsert_error
    return True


# SCOPE-EXEMPT: owner's own projection row, keyed by (published_from, scope); values
# come from the owner's live personal source row ``s`` in the same statement.
_REFRESH_SIGNAL_PROJECTION_SQL = """
    UPDATE signals p
       SET title = s.title, published_at = s.published_at,
           content_summary = s.content_summary, entities = s.entities, topics = s.topics,
           importance_score = s.importance_score, relevance_score = s.relevance_score
      FROM signals s
     WHERE s.signal_id = %s::uuid AND s.user_id = %s
       AND s.scope = 'personal' AND s.published_from IS NULL
       AND p.published_from = s.signal_id AND p.user_id = s.user_id AND p.scope = %s
    RETURNING p.signal_id::text AS signal_id, p.title, p.content_summary, p.url
"""

# SCOPE-EXEMPT: owner's own projection row, keyed by (published_from, scope).
_SIGNAL_PROJECTION_PRESENT_SQL = (
    "SELECT 1 AS present FROM signals "
    "WHERE signal_id = %s::uuid AND published_from = %s::uuid AND scope = %s"
)


def refresh_signal_projection_row(
    src: dict, *, target_scope: str, actor: UserContext
) -> dict | None:
    """Refresh the row of an **existing** shared copy of a signal that changed (a moved event),
    in the caller's transaction with the personal row.

    Follows the pattern rule in :func:`refresh_entity_projection`: update-only from the
    live personal row (only ``src["signal_id"]`` is read from ``src``). ``None`` when there
    is no copy, else what :func:`refresh_signal_projection_point` takes, which then writes
    the point and re-checks the row. Nothing shows a signal from its point, so a point that
    could not be written only affects matching.
    """
    _validate_target_scope(target_scope)
    return config.get_metadata_store().fetch_one(
        _REFRESH_SIGNAL_PROJECTION_SQL, (str(src["signal_id"]), actor.user_id, target_scope)
    )


def refresh_signal_projection_point(
    updated: dict, src: dict, *, target_scope: str, actor: UserContext
) -> bool:
    """Write the point for the row :func:`refresh_signal_projection_row` wrote.
    ``False`` when the copy went away meanwhile."""
    src_pk = str(src["signal_id"])
    ms = config.get_metadata_store()
    title, summary = updated["title"] or "", updated["content_summary"] or ""
    vector = _embed_for_projection(embed_text.shared_signal(title, summary))
    if vector is None:
        return True
    point_id = projection_point_id("signals", src_pk, target_scope)
    payload = {
        "signal_id": updated["signal_id"],
        "title": title,
        "url": updated["url"] or "",
        "user_id": actor.user_id,
        "scope": target_scope,
        "published_from": src_pk,
    }
    present = False
    try:
        _qdrant_upsert_safe("signals", point_id, vector, payload)
    finally:
        # Also after a failed upsert: one that timed out may still have been applied.
        try:
            present = bool(
                ms.fetch_one(
                    _SIGNAL_PROJECTION_PRESENT_SQL, (updated["signal_id"], src_pk, target_scope)
                )
            )
        finally:
            if not present:
                _qdrant_delete_safe("signals", point_id)
    return present


def project_signal(src: dict, *, target_scope: str, actor: UserContext) -> dict:
    _validate_target_scope(target_scope)
    src_pk = str(src["signal_id"])
    new_pk = projection_pk("signals", src_pk, target_scope)
    point_id = projection_point_id("signals", src_pk, target_scope)

    title = src.get("title") or ""
    summary = src.get("content_summary") or ""
    payload = {
        "signal_id": new_pk,
        "title": title,
        "url": src.get("url") or "",
        "user_id": actor.user_id,
        "scope": target_scope,
        "published_from": src_pk,
    }
    vector = _embed_for_projection(embed_text.shared_signal(title, summary))
    _qdrant_upsert_safe("signals", point_id, vector, payload)

    row = _insert_projection_or_rollback_qdrant(
        collection="signals",
        point_id=point_id,
        insert_sql="""
        INSERT INTO signals (signal_id, user_id, source_id, title, url, published_at,
                             content_summary, entities, topics, importance_score,
                             relevance_score, notified, scope, published_from,
                             source_url, source_label, category, extra_labels, from_addr,
                             from_display, reply_to)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (published_from, scope) WHERE published_from IS NOT NULL DO UPDATE SET
            title = EXCLUDED.title,
            url = EXCLUDED.url,
            content_summary = EXCLUDED.content_summary,
            entities = EXCLUDED.entities,
            topics = EXCLUDED.topics,
            importance_score = EXCLUDED.importance_score,
            relevance_score = EXCLUDED.relevance_score,
            source_url = EXCLUDED.source_url,
            source_label = EXCLUDED.source_label,
            category = EXCLUDED.category,
            extra_labels = EXCLUDED.extra_labels,
            from_addr = EXCLUDED.from_addr,
            from_display = EXCLUDED.from_display,
            reply_to = EXCLUDED.reply_to
        RETURNING *
        """,
        params=(
            new_pk,
            actor.user_id,
            src.get("source_id") or "",
            title,
            src.get("url") or "",
            src.get("published_at"),
            summary,
            _json_or_default(src.get("entities"), "[]"),
            _json_or_default(src.get("topics"), "[]"),
            float(src.get("importance_score") or 0.0),
            float(src.get("relevance_score") or 0.0),
            bool(src.get("notified") or False),
            target_scope,
            src_pk,
            src.get("source_url"),
            src.get("source_label"),
            src.get("category") or "",
            list(src.get("extra_labels") or []),
            src.get("from_addr") or "",  # LUM-642: carry sender onto shared rows
            src.get("from_display") or "",
            list(src.get("reply_to") or []),
        ),
    )
    _log.info(
        "projection: signal src=%s new=%s scope=%s actor=%s",
        src_pk,
        new_pk,
        target_scope,
        actor.user_id,
    )
    return row or {"signal_id": new_pk, "scope": target_scope, "published_from": src_pk}


# ---------------------------------------------------------------------------
# Per-resource unpublish helpers
# ---------------------------------------------------------------------------


def _usual_uuid_form(src_pk: str) -> str:
    """``src_pk`` as a hyphenated lower-case UUID; anything else unchanged.

    Point ids, payloads and graph nodes hold this form, while Postgres takes any spelling.
    """
    try:
        return str(uuid.UUID(str(src_pk)))
    except ValueError:
        return src_pk


def _unproject_uuid_pk_row(
    *,
    table: str,
    pk_col: str,
    src_pk: str,
    target_scope: str,
    qdrant_collection: Optional[str],
) -> Optional[dict]:
    """Delete a UUID-PK projection row + its Qdrant mirror; return the deleted row.

    Returns ``{pk_col, user_id}`` of the deleted Postgres row, or ``None`` when no
    row matched (LUM-1083: the caller needs the row's id and owner to fire
    ``ENTITY_UNSHARED``).

    For ``conversations`` (notes, chats, memos) the text goes first, checked, because
    search answers from the points; a failure raises :class:`UnshareIncomplete` and
    keeps the row. ``entities`` and ``signals`` do not: their readers look at the row
    before they answer, so the row is what shows them and must go even when search is down.

    Then row first, point second, for every collection. ``refresh_entity_projection``
    relies on it (LUM-1023), and it catches a point written since the check. Nothing
    between the ``DELETE … RETURNING`` and the ``return`` may raise
    (``projection_point_id`` is a pure ``uuid5``; ``_qdrant_delete_safe`` swallows), so a
    committed delete always yields its row.
    """
    src_pk = _usual_uuid_form(src_pk)
    if qdrant_collection == "conversations":
        _clear_searchable_text(
            qdrant_collection,
            str(src_pk),
            target_scope,
            point_id=projection_point_id(qdrant_collection, src_pk, target_scope),
        )
    ms = config.get_metadata_store()
    deleted = ms.fetch_one(
        f"DELETE FROM {table} WHERE published_from = %s AND scope = %s RETURNING {pk_col}, user_id",
        (src_pk, target_scope),
    )
    if qdrant_collection is not None:
        _qdrant_delete_safe(
            qdrant_collection,
            projection_point_id(qdrant_collection, src_pk, target_scope),
        )
        if deleted and str(deleted.get(pk_col)) == str(src_pk):
            _delete_kept_item_points(qdrant_collection, src_pk, target_scope)
    return deleted or None


def _delete_kept_item_points(collection: str, src_pk: str, target_scope: str) -> None:
    """Delete the points of a shared item whose member was deleted (LUM-188). Never raises.

    Such an item is its own source, while its point id was made from the source it had
    before, so it is found by payload.
    """
    try:
        config.get_vector_store().delete_where(
            collection, shared_points_filter(str(src_pk), target_scope)
        )
    except Exception as exc:  # noqa: BLE001 - as _qdrant_delete_safe
        _log.warning("projection: point delete failed collection=%s — %s", collection, exc)


# Items with a node of their own in the graph.
_ITEM_EVIDENCE_TYPE = {"notes": "NOTE", "audio_memos": "AUDIO", "sessions": "SESSION"}


def _unproject_uuid_pk(
    *,
    table: str,
    pk_col: str,
    src_pk: str,
    target_scope: str,
    qdrant_collection: Optional[str],
) -> int:
    """Delete a UUID-PK projection row + its Qdrant mirror.

    Returns the number of Postgres rows deleted (0 or 1). A deleted note, audio memo
    or chat copy also fires ``EVIDENCE_REMOVED`` (LUM-969), unless a transaction is
    open: the event has to follow the commit, so that caller fires it itself.
    """
    src_pk = _usual_uuid_form(src_pk)
    row = _unproject_uuid_pk_row(
        table=table,
        pk_col=pk_col,
        src_pk=src_pk,
        target_scope=target_scope,
        qdrant_collection=qdrant_collection,
    )
    # ``.get``: nothing after a committed delete may raise (see ``_unproject_uuid_pk_row``).
    if row and row.get("user_id") and table in _ITEM_EVIDENCE_TYPE:
        in_txn = getattr(config.get_metadata_store(), "in_transaction", None)
        if not (callable(in_txn) and in_txn()):
            graph_items.fire_item_removed(
                user_id=row["user_id"],
                evidence_type=_ITEM_EVIDENCE_TYPE[table],
                evidence_ids=[src_pk],
            )
    return 1 if row else 0


def unproject_note(src_pk: str, target_scope: str = "shared") -> int:
    return _unproject_uuid_pk(
        table="notes",
        pk_col="note_id",
        src_pk=src_pk,
        target_scope=target_scope,
        qdrant_collection="conversations",
    )


def unproject_audio_memo(src_pk: str, target_scope: str = "shared") -> int:
    return _unproject_uuid_pk(
        table="audio_memos",
        pk_col="audio_id",
        src_pk=src_pk,
        target_scope=target_scope,
        qdrant_collection="conversations",
    )


def unproject_session(src_pk: str, target_scope: str = "shared") -> int:
    return _unproject_uuid_pk(
        table="sessions",
        pk_col="session_id",
        src_pk=src_pk,
        target_scope=target_scope,
        qdrant_collection="conversations",
    )


def unproject_entity_ref(src_pk: str, target_scope: str = "shared") -> Optional[dict]:
    """Delete an entry's shared/system row (+ Qdrant point) and return what was deleted.

    Returns ``{"src_entity_id", "proj_entity_id", "user_id"}`` or ``None`` when no
    row was deleted. **Fires nothing**: batching callers (the document retraction
    loop) collect the refs and fire ``ENTITY_UNSHARED`` once per owner through
    ``document_entity_cascade.fire_entity_unshared`` (LUM-1083).

    Must run outside an open transaction, because the event has to follow the
    commit. Enforced, not only documented: inside one it raises ``RuntimeError``
    **before** the DELETE (nothing changes). A refused unshare fails on a route (and is
    logged by the retraction loop) and the entry stays visibly shared; a fail-open
    delete with an early fire would leave the name in other members' answers with no
    signal.
    """
    ms = config.get_metadata_store()
    in_txn = getattr(ms, "in_transaction", None)
    if callable(in_txn) and in_txn():
        raise RuntimeError(
            "unproject_entity_ref must run outside an open transaction: "
            "ENTITY_UNSHARED has to follow the commit"
        )
    row = _unproject_uuid_pk_row(
        table="entities",
        pk_col="entity_id",
        src_pk=src_pk,
        target_scope=target_scope,
        qdrant_collection="entities",
    )
    if not row:
        return None
    return {
        "src_entity_id": src_pk,
        "proj_entity_id": str(row["entity_id"]),
        "user_id": str(row["user_id"]),
    }


def unproject_entity(src_pk: str, target_scope: str = "shared") -> int:
    """Unshare one entry: delete its shared row, then fire ``ENTITY_UNSHARED`` (LUM-1083).

    The event follows the delete (which autocommits), so the graph removes the shared
    node at once. Must not be called inside an open transaction (see
    :func:`unproject_entity_ref`; no current caller does).
    """
    ref = unproject_entity_ref(src_pk, target_scope)
    if ref:
        from services import document_entity_cascade

        document_entity_cascade.fire_entity_unshared(
            user_id=ref["user_id"], target_scope=target_scope, refs=[ref]
        )
    return 1 if ref else 0


def unproject_signal(src_pk: str, target_scope: str = "shared") -> int:
    return _unproject_uuid_pk(
        table="signals",
        pk_col="signal_id",
        src_pk=src_pk,
        target_scope=target_scope,
        qdrant_collection="signals",
    )


def unproject_file(src_pk: int, target_scope: str = "shared") -> int:
    """INTEGER-PK unpublish for ``file_index`` (LUM-157).

    The shared chunks go first, checked (:class:`UnshareIncomplete`), then the row. The
    chunks are picked by source id and owner: an import gives documents new ids but keeps
    ``published_from``, so the id alone can name another member's text. The owner is the
    shared row's, else the source row's, so un-sharing again also clears what an earlier
    version left behind. With neither row there is no owner to filter by.

    LUM-586: after the chunk teardown, retract the document's cascaded shared
    **entity** projections (refcounted — only those this document was the last
    justification for). ``file_path`` is resolved from the deleted shared row so
    the retraction planner can enumerate the document's extracted entities. This
    single choke point covers both owner unshare (route + share_document job)
    and admin unshare (``admin_unshare`` routes ``files`` through here).
    """
    ms = config.get_metadata_store()
    found = ms.fetch_one(
        # SCOPE-EXEMPT: the owner of the copy being taken back, so only their points go.
        "SELECT user_id FROM file_index WHERE (published_from = %s AND scope = %s) OR id = %s "
        "ORDER BY COALESCE(published_from = %s AND scope = %s, FALSE) DESC LIMIT 1",
        (int(src_pk), target_scope, int(src_pk), int(src_pk), target_scope),
    )
    owner = (found or {}).get("user_id")
    _clear_searchable_text("documents", int(src_pk), target_scope, owner=owner)
    deleted = ms.fetch_one(
        "DELETE FROM file_index WHERE published_from = %s AND scope = %s "
        "RETURNING id, user_id, file_path",
        (int(src_pk), target_scope),
    )
    if not deleted:
        return 0
    owner = deleted.get("user_id") or ""
    file_path = deleted.get("file_path") or ""
    if target_scope == "shared" and file_path and owner:
        from services import document_entity_cascade

        document_entity_cascade.retract_document_entities(file_path=file_path, owner_user_id=owner)
    return 1


# ---------------------------------------------------------------------------
# Merge-driven remap (called from entity_merge.merge_entities)
# ---------------------------------------------------------------------------


_PROJECTION_TABLES: tuple[tuple[str, str], ...] = (
    ("notes", "note_id"),
    ("audio_memos", "audio_id"),
    ("sessions", "session_id"),
    ("file_index", "id"),
    ("entities", "entity_id"),
    ("signals", "signal_id"),
)


def remap_published_from(
    loser_id: Any, winner_id: Any, *, tables: tuple[str, ...] | None = None
) -> None:
    """Repoint every projection row from ``loser_id`` to ``winner_id``.

    The entity merge (``services/entity_merge``) used to call this and now runs
    the same two statements inline (LUM-965), because it must capture the rows it
    drops and moves into the undo record. Kept for its documented contract.
    Originally called after the primary merge so dedup-driven merges keep household
    projections wired to the surviving canonical row (plan §2.11
    rule 31). Sweeps every projection-capable table because a single
    merge can touch any of them indirectly via attached projections.

    Two-step per table:

      1. ``DELETE`` colliding projections — rows whose ``(winner_id,
         scope)`` already has a projection (the partial unique index
         would otherwise reject the UPDATE).
      2. ``UPDATE`` survivors to point at ``winner_id``.

    ``tables`` restricts the sweep to the named projection tables (default: all).
    Each table's ``published_from`` references that table's OWN primary key, so a
    caller remapping an entity id must pass ``("entities",)``: sweeping
    ``file_index`` (``published_from INTEGER``) with a UUID raises
    ``invalid input syntax for type integer`` and aborts the transaction.

    Postcondition: ``SELECT 1 FROM <each table> WHERE published_from
    = $loser_id LIMIT 1`` returns nothing on every table.

    It deletes colliding shared ``entities`` rows without firing anything: a caller
    that passes ``entities`` must fire ``ENTITY_UNSHARED`` for them after its commit
    (LUM-1083). No production caller does today; the merge inlines the statements.

    Failure mode: this function **does not** swallow exceptions. The
    primary caller (``entity_merge._run_phase_a``) wraps the merge in
    a single Postgres transaction; if a sweep statement aborts, the
    caller's ``conn.rollback()`` must restore the loser entity rather
    than leave the household graph half-remapped.
    """
    ms = config.get_metadata_store()
    swept = [t for t, _pk in _PROJECTION_TABLES if tables is None or t in tables]
    for table in swept:
        ms.execute(
            f"DELETE FROM {table} t "
            f"WHERE t.published_from = %s "
            f"  AND EXISTS ("
            f"    SELECT 1 FROM {table} sib "
            f"    WHERE sib.published_from = %s AND sib.scope = t.scope"
            f"  )",
            (loser_id, winner_id),
        )
        ms.execute(
            f"UPDATE {table} SET published_from = %s WHERE published_from = %s",
            (winner_id, loser_id),
        )

    _log.info(
        "remap_published_from: swept %d tables loser=%s winner=%s",
        len(swept),
        loser_id,
        winner_id,
    )


# ---------------------------------------------------------------------------
# Local helpers
# ---------------------------------------------------------------------------


def _json_or_default(value: Any, default: str) -> str:
    """Serialise ``value`` to JSON text for a JSONB column, else default.

    Mirrors the loose JSON handling in ``signal_processor._persist`` —
    accepts already-serialised text or list/dict and produces text
    suitable for the ``%s::jsonb`` cast.
    """
    if value is None:
        return default
    if isinstance(value, str):
        return value
    try:
        import json as _json

        return _json.dumps(value)
    except Exception:
        return default


__all__ = [
    "projection_pk",
    "projection_point_id",
    "project_note",
    "project_audio_memo",
    "project_session",
    "project_file",
    "project_entity",
    "refresh_entity_projection",
    "refresh_note_projection",
    "refresh_signal_projection_point",
    "refresh_signal_projection_row",
    "project_signal",
    "unproject_note",
    "unproject_audio_memo",
    "unproject_session",
    "unproject_file",
    "unproject_entity",
    "unproject_entity_ref",
    "unproject_signal",
    "remap_published_from",
]
