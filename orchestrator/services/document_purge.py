# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Multi-store purge orchestration for ingested documents (LUM-160 / LUM-500 / LUM-501)."""

from __future__ import annotations

import contextlib
import json
import logging
import time
from collections.abc import Sequence

from services.memory_purge import _SWEEPER_MIN_AGE_MINUTES
from services.memory_purge import PurgeResult
from services.memory_purge import _retry_store_arm
from services.point_ids import document_chunk_point_id

import config
from services import graph_items

_log = logging.getLogger(__name__)


class DocumentNotFoundError(Exception):
    """Raised when the caller has no matching personal document row."""


# ---------------------------------------------------------------------------
# Tombstone helpers (LUM-500 / LUM-501)
# ---------------------------------------------------------------------------


def _tombstone_insert(
    ms,
    user_id: str,
    document_id: int,
    file_path: str,
    chunk_count: int,
    orphan_entity_ids: list[str],
    shared_entity_ids: list[str],
    file_state: tuple[int | None, int | None] = (None, None),
) -> None:
    # Only for a row deleted in this transaction, so an older tombstone with the same
    # id (rows put back by a restore) is about a deletion that is over.
    ms.execute(
        "INSERT INTO purged_documents "
        "(user_id, document_id, file_path, chunk_count, orphan_entity_ids, shared_entity_ids, "
        "source_mtime_ns, source_size) "
        "VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s) "
        "ON CONFLICT (user_id, document_id) DO UPDATE SET "
        "file_path = EXCLUDED.file_path, chunk_count = EXCLUDED.chunk_count, "
        "orphan_entity_ids = EXCLUDED.orphan_entity_ids, "
        "shared_entity_ids = EXCLUDED.shared_entity_ids, "
        "source_mtime_ns = EXCLUDED.source_mtime_ns, source_size = EXCLUDED.source_size, "
        "qdrant_deleted = FALSE, graph_deleted = FALSE, qdrant_entities_deleted = FALSE, "
        "errors = '[]'::jsonb, resolved_at = NULL, purged_at = NOW(), sweep_attempts = 0",
        (
            user_id,
            document_id,
            file_path,
            chunk_count,
            json.dumps([str(i) for i in orphan_entity_ids]),
            json.dumps([str(i) for i in shared_entity_ids]),
            *file_state,
        ),
    )


def _tombstone_update(
    ms,
    user_id: str,
    document_id: int,
    result: PurgeResult,
) -> None:
    # SCOPE-EXEMPT: purged_documents tombstone updates are owner-keyed only.
    if not result.partial:
        ms.execute(
            # SCOPE-EXEMPT: purged_documents resolved tombstone update (owner-keyed).
            "UPDATE purged_documents "
            "SET qdrant_deleted = %s, graph_deleted = %s, "
            "qdrant_entities_deleted = %s, errors = %s::jsonb, "
            "resolved_at = NOW() "
            "WHERE user_id = %s AND document_id = %s",
            (
                result.qdrant_deleted,
                result.graph_deleted,
                result.qdrant_entities_deleted,
                json.dumps(result.errors),
                user_id,
                document_id,
            ),
        )
    else:
        ms.execute(
            # SCOPE-EXEMPT: purged_documents partial tombstone update (owner-keyed).
            "UPDATE purged_documents "
            "SET qdrant_deleted = %s, graph_deleted = %s, "
            "qdrant_entities_deleted = %s, errors = %s::jsonb "
            "WHERE user_id = %s AND document_id = %s",
            (
                result.qdrant_deleted,
                result.graph_deleted,
                result.qdrant_entities_deleted,
                json.dumps(result.errors),
                user_id,
                document_id,
            ),
        )


def _tombstone_fetch(ms, user_id: str, document_id: int) -> dict | None:
    # SCOPE-EXEMPT: purged_documents lookup by owner + document_id for purge retry.
    return ms.fetch_one(
        "SELECT file_path, chunk_count, qdrant_deleted, graph_deleted, "
        "qdrant_entities_deleted, orphan_entity_ids, shared_entity_ids "
        "FROM purged_documents WHERE user_id = %s AND document_id = %s",
        (user_id, document_id),
    )


# ---------------------------------------------------------------------------
# Store arms
# ---------------------------------------------------------------------------


def _path_reclaimed_by_other_document(ms, user_id: str, document_id: int, file_path: str) -> bool:
    """True when another live personal row owns this path (re-ingest after purge).

    Personal chunk point ids are keyed by ``(user_id, file_path)``; a tombstone
    retry must not run the path-wide Qdrant/graph sweep when a newer document
    has reclaimed the same path.
    """
    row = ms.fetch_one(
        # SCOPE-EXEMPT: path collision check for purge retry (owner-keyed personal row).
        "SELECT id FROM file_index WHERE user_id = %s AND file_path = %s AND scope = 'personal'",
        (user_id, file_path),
    )
    return row is not None and int(row["id"]) != int(document_id)


def _run_qdrant_arm(
    user_id: str,
    file_path: str,
    chunk_count: int,
    document_id: int,
    *,
    skip_path_scoped: bool = False,
) -> tuple[bool, list[str]]:
    def _arm() -> None:
        vs = config.get_vector_store()
        if not skip_path_scoped:
            # Primary: delete all chunks for this path (handles sparse indices when
            # block_ingest skips early chunks but writes later ones). Note the
            # (user_id, file_path) sweep already catches this source's shared
            # projection chunks (LUM-157 projections keep the owner's user_id +
            # file_path), so deleting a shared source does not orphan them.
            vs.delete_where(
                collection="documents",
                filter={
                    "must": [
                        {"key": "user_id", "match": {"value": user_id}},
                        {"key": "file_path", "match": {"value": file_path}},
                    ]
                },
            )
            # Legacy fallback: deterministic IDs for points ingested before file_path
            # was indexed in the payload (pre-LUM-505).
            #
            # SKIPPED for external documents, and the distinction matters (LUM-724).
            # Their chunks use `external_document_chunk_point_id` /
            # `email_attachment_chunk_point_id`, not this function, so the loop
            # would compute ids that never existed — deleting nothing while
            # reading like a safety net. The payload-filter delete above is the
            # ONLY mechanism for them, and it is correct because both external
            # paths write `file_path = <logical path>` into the payload.
            from services import external_document_index as _ext

            if not _ext.is_external_path(file_path):
                for i in range(chunk_count):
                    pid = document_chunk_point_id(user_id, file_path, i)
                    vs.delete(collection="documents", id=pid)
        # LUM-157 belt-and-suspenders: also delete the shared chunk projections
        # keyed by published_from (exact + explicit; covers any future divergence
        # between the source file_path and a projection's file_path).
        vs.delete_where(
            collection="documents",
            filter={
                "must": [
                    {"key": "published_from", "match": {"value": int(document_id)}},
                    {"key": "user_id", "match": {"value": user_id}},
                    {"key": "scope", "match": {"value": "shared"}},
                ]
            },
        )

    return _retry_store_arm("qdrant", _arm)


def _run_graph_arm(
    file_path: str, user_id: str, *, skip_path_scoped: bool = False
) -> tuple[bool, list[str]]:
    if skip_path_scoped:
        return True, []

    gs = graph_items.core_graph_store()
    if gs is None:
        # ``GRAPH_MODE=service`` (or graph off): "deleted" here means handed over to
        # the graph service; its hourly cleanup is the backstop (LUM-969).
        graph_items.fire_item_removed(
            user_id=user_id, evidence_type="DOCUMENT", evidence_ids=[file_path]
        )
        return True, []

    def _arm() -> None:
        from plugins.graph.writer import delete_document as graph_delete_document

        graph_delete_document(gs, file_path=file_path, user_id=user_id)

    return _retry_store_arm("graph", _arm)


def _run_qdrant_entity_arm(
    user_id: str, entity_ids: list[str], shared_ids: list[str] | None = None
) -> tuple[bool, list[str]]:
    """Delete the entity Qdrant points a purge left behind (LUM-501, LUM-586).

    Every filter is scoped to the owning ``user_id``. ``entity_ids`` are orphaned
    entries, whose points go two ways:

    * personal points: payload ``entity_id`` equals the orphaned id;
    * shared/system projection points: payload ``published_from`` equals the
      orphaned id (the projection's own ``entity_id`` is a distinct uuid5, see
      ``services.projection.project_entity``). Postgres cascades these rows via
      the ``published_from`` FK (``ON DELETE CASCADE``); we mirror that in Qdrant
      so a deleted personal entity cannot linger in shared-scope search.

    ``shared_ids`` are surviving entries that lost their household copy: only the
    ``scope='shared'`` points go, and not those of an entry shared again since.
    """
    if not entity_ids and not shared_ids:
        return True, []

    def _arm() -> None:
        vs = config.get_vector_store()
        if entity_ids:
            vs.delete_where(
                collection="entities",
                filter={
                    "must": [
                        {"key": "user_id", "match": {"value": user_id}},
                        {"key": "entity_id", "match": {"any": entity_ids}},
                    ]
                },
            )
            vs.delete_where(
                collection="entities",
                filter={
                    "must": [
                        {"key": "user_id", "match": {"value": user_id}},
                        {"key": "published_from", "match": {"any": entity_ids}},
                    ]
                },
            )
        if not shared_ids:
            return
        rows = config.get_metadata_store().fetch_all(
            # SCOPE-EXEMPT: the owner's own household copies, keyed by their private entry.
            "SELECT published_from::text AS id FROM entities "
            "WHERE scope = 'shared' AND published_from = ANY(%s::uuid[])",
            (list(shared_ids),),
        )
        shared_again = {r["id"] for r in rows or []}
        gone = [i for i in shared_ids if i not in shared_again]
        if gone:
            vs.delete_where(
                collection="entities",
                filter={
                    "must": [
                        {"key": "user_id", "match": {"value": user_id}},
                        {"key": "published_from", "match": {"any": gone}},
                        {"key": "scope", "match": {"value": "shared"}},
                    ]
                },
            )

    return _retry_store_arm("qdrant_entities", _arm)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def purge_document(
    *, user_id: str, document_id: int, keep_file: bool = False, stores: bool = True
) -> PurgeResult:
    """Hard-delete a personal document across Postgres, Qdrant, optional graph and disk.

    On Postgres success a tombstone row is inserted in ``purged_documents``.
    Re-calling with the same ``document_id`` after a partial failure retries
    only the failed store arms and updates the tombstone (LUM-500).

    Orphaned entities (personal, zero remaining relations) are also removed
    from Postgres and the Qdrant ``entities`` collection (LUM-501).

    Serialised against concurrent share/reproject jobs via
    ``share_document_lock`` so a purge cannot interleave with a half-finished
    chunk projection (which would otherwise resurrect ghost shared Qdrant points).

    ``keep_file=True`` leaves the uploaded original on disk; the Data check uses it,
    because an admin's removal of an index entry must not take the member's file.
    The choice is not stored in the tombstone, so a retry has to pass it again.

    ``stores=False`` runs only the database part and leaves the tombstone open
    (the result is ``partial``). It has no effect when only a tombstone is left.
    """
    from services.share_lock import share_document_lock

    ms = config.get_metadata_store()
    result = PurgeResult()

    with share_document_lock(document_id):
        # Read under the lock: a deletion that waited here must not write a second,
        # emptier tombstone over the first one.
        row = ms.fetch_one(
            "SELECT id, file_path, chunk_count, source_mtime_ns, source_size FROM file_index "
            "WHERE id = %s AND user_id = %s AND scope = 'personal'",
            (document_id, user_id),
        )
        if row:
            return _purge_document_locked(
                ms=ms,
                user_id=user_id,
                document_id=document_id,
                file_path=row["file_path"],
                chunk_count=int(row.get("chunk_count") or 0),
                file_state=(row.get("source_mtime_ns"), row.get("source_size")),
                result=result,
                keep_file=keep_file,
                stores=stores,
            )

    return _handle_missing_row(ms, user_id, document_id, result, keep_file=keep_file)


def _mark_external_ledger_purged(ms, *, user_id: str, file_path: str) -> None:
    """Mark an external document's verdict row purged. **Never delete it.**

    Deleting the ``email_attachment_ingest_log`` row returns the part to
    ``_CANDIDATES_SQL`` — which selects ``AND l.id IS NULL`` — and if a filing
    RULE matches its sender, the next tick re-files it. The user purges a
    document and it is back within fifteen minutes, silently. The ledger row *is*
    the "this part has been judged" record; it is what makes undo stick and a
    decline terminal.

    **Two columns, one statement, and each is read by a different consumer.**
    That is the whole design, and encoding both facts in one signal is what
    defeated three earlier attempts:

    ``reversed_at``
        Read by ``uq_email_attachment_ingest_active``, a PARTIAL index on
        ``reversed_at IS NULL AND skipped_reason IS NULL``. Setting it **frees
        the content-hash slot**, so identical bytes arriving in a later message
        can still be filed. Marking with ``purged_at`` alone leaves the row in
        that index forever and every future copy is silently recorded as a
        duplicate — with no recovery, because ``refile_row`` requires
        ``reversed_at IS NOT NULL``.

    ``purged_at``
        Read only by application code. ``refile_row`` refuses a row carrying it,
        so "File again" cannot resurrect a deliberate deletion — which is the one
        distinction ``reversed_at`` cannot make, since undo sets it too.

    ONE ``UPDATE`` per ledger, not two: as separate statements a crash between
    them leaves a row indistinguishable from an ordinary undo, and the user could
    "File again" a document whose vectors are already gone.

    ``external_documents`` gets ``purged_at`` (first time kept) — it has no content-slot
    index to free and no ``reversed_at`` column — and loses ``removed_upstream_at``, so
    the paperless deletion check never restores what was deleted here.

    Runs inside ``_postgres_arm``'s transaction, atomic with the tombstone.
    """
    from services import external_document_index as ext_index

    if not ext_index.is_external_path(file_path):
        return

    if file_path.startswith(ext_index.EMAIL_ATTACHMENT_SCHEME):
        ms.execute(
            # SCOPE-EXEMPT: the caller's own verdict row; the ledger has no
            # `scope` column (067) and this is their own purge.
            "UPDATE email_attachment_ingest_log "
            "SET reversed_at = COALESCE(reversed_at, NOW()), purged_at = NOW() "
            "WHERE user_id = %s AND logical_path = %s AND purged_at IS NULL",
            (user_id, file_path),
        )
    else:
        # Also a row already marked: the poll may have re-read a document the paperless
        # check removed, and this delete must stop that check from restoring it.
        ms.execute(
            # SCOPE-EXEMPT: the caller's own external document row (024 has no
            # `scope` column).
            "UPDATE external_documents SET purged_at = COALESCE(purged_at, NOW()), "
            "removed_upstream_at = NULL WHERE user_id = %s AND logical_path = %s",
            (user_id, file_path),
        )


def _fire_entity_unshared_for_purge(refs: list[dict]) -> None:
    """Fire ``ENTITY_UNSHARED`` per owner for the shared rows a purge removed (LUM-1083).

    Called after ``_postgres_arm`` committed. Never raises (``fire_entity_unshared``
    swallows); a lost event is covered by the graph's hourly shared-only sweep.
    """
    if not refs:
        return
    from services import document_entity_cascade

    by_owner: dict[str, list[dict]] = {}
    for ref in refs:
        by_owner.setdefault(str(ref["user_id"]), []).append(
            {
                "src_entity_id": str(ref["src_entity_id"]),
                "proj_entity_id": str(ref["proj_entity_id"]),
            }
        )
    for owner, owner_refs in by_owner.items():
        document_entity_cascade.fire_entity_unshared(
            user_id=owner, target_scope="shared", refs=owner_refs
        )


def _purge_document_locked(
    *,
    ms,
    user_id: str,
    document_id: int,
    file_path: str,
    chunk_count: int,
    result: PurgeResult,
    keep_file: bool,
    stores: bool = True,
    file_state: tuple[int | None, int | None] = (None, None),
) -> PurgeResult:
    """Body of :func:`purge_document` while the per-document advisory lock is held."""
    # --- Postgres arm ---
    orphan_entity_ids: list[str] = []
    # LUM-586: shared entity projections this document was the last justification
    # for — deleted in-transaction (survivors) or cascaded (orphans); their
    # shared Qdrant points are cleaned post-commit. The shared FalkorDB nodes go
    # through ENTITY_UNSHARED, fired after the commit (LUM-1083), with the KG orphan
    # sweeps as backstop.
    shared_retract_ids: list[str] = []
    # LUM-1083: (proj, src, owner) of every shared row this purge removes, read inside
    # the transaction before the cascade takes the orphans' rows away.
    shared_retract_refs: list[dict] = []

    def _postgres_arm() -> None:
        nonlocal orphan_entity_ids, shared_retract_ids, shared_retract_refs
        with ms.transaction():
            ms.execute(
                "DELETE FROM file_index WHERE published_from = %s",
                (document_id,),
            )
            # LUM-586: plan shared-entity retraction BEFORE the entity_relations
            # delete below removes the provenance rows the planner enumerates
            # over. Runs inside the txn so it reads the just-deleted shared
            # file_index row as gone (and other shared docs as still present).
            from services import document_entity_cascade

            shared_retract_ids, _shared_downgrade_ids = (
                document_entity_cascade.plan_document_entity_retraction(ms, file_path, user_id)
            )
            # Detect orphans while their entity_relations rows still exist.
            from services import entities as entity_service

            orphan_entity_ids = entity_service.orphan_entry_ids(
                ms, user_id=user_id, evidence_type="DOCUMENT", evidence_id=file_path
            )
            # LUM-1083: read the shared rows that are about to go, for ENTITY_UNSHARED.
            # Orphans are included because the orphan delete below cascades EVERY
            # shared row of an orphan, not only the planner's retract set: an orphan
            # whose shared row has ``share_origin IS NULL`` is "keep" for the planner
            # and not excluded by ``orphan_entry_ids``, so its shared row would go by
            # ON DELETE CASCADE with no other record. ``scope = 'shared'`` because
            # ``system`` is reserved and unused in v1 (``projection.py``); widen to
            # ``IN ('shared','system')`` when ``system`` rows ship.
            ref_ids = sorted(set(shared_retract_ids) | {str(i) for i in orphan_entity_ids})
            if ref_ids:
                shared_retract_refs = ms.fetch_all(
                    "SELECT entity_id::text AS proj_entity_id, "
                    "published_from::text AS src_entity_id, user_id "
                    "FROM entities WHERE scope = 'shared' "
                    "AND published_from = ANY(%s::uuid[])",
                    (ref_ids,),
                )
            # NOTE (LUM-977): this delete arm predates ``entity_deletions``: it leaves
            # ``entity_edges`` and ``sessions.entity_ids`` rows behind. A note delete
            # uses ``entity_deletions.delete_entries_in_transaction`` instead.
            ms.execute(
                "DELETE FROM entity_relations "
                "WHERE evidence_id = %s AND evidence_type = 'DOCUMENT' AND user_id = %s",
                (file_path, user_id),
            )
            if orphan_entity_ids:
                ms.execute(
                    "DELETE FROM entities "
                    "WHERE entity_id = ANY(%s::uuid[]) AND user_id = %s AND scope = 'personal'",
                    (orphan_entity_ids, user_id),
                )
            # LUM-586: drop the shared projections of SURVIVING entities this
            # document was the last shared-doc justification for. Orphaned
            # entities' shared rows already cascaded via the personal delete
            # above (published_from FK ON DELETE CASCADE); this DELETE is a
            # harmless no-op for those and removes the rest. Downgrade
            # 'multiple' rows (a direct share still holds) rather than delete.
            if shared_retract_ids:
                ms.execute(
                    "DELETE FROM entities "
                    "WHERE scope = 'shared' AND published_from = ANY(%s::uuid[])",
                    (shared_retract_ids,),
                )
            if _shared_downgrade_ids:
                ms.execute(
                    "UPDATE entities SET share_origin = 'user', updated_at = NOW() "
                    "WHERE scope = 'shared' AND published_from = ANY(%s::uuid[])",
                    (_shared_downgrade_ids,),
                )
            ms.execute(
                "DELETE FROM file_index WHERE id = %s AND user_id = %s AND scope = 'personal'",
                (document_id, user_id),
            )
            # LUM-1017: a chat attachment filed in Library reads "Removed from Library".
            # Not in a savepoint on purpose: if this fails the delete rolls back, because a
            # skipped update would keep the deleted document's text in later chat turns.
            from services import chat_attachments

            chat_attachments.on_document_purged(ms, user_id=user_id, file_path=file_path)
            _mark_external_ledger_purged(ms, user_id=user_id, file_path=file_path)
            # Or a deleted file without text would come back as "not read". It must raise:
            # a swallowed error would let the commit roll back without a word.
            ms.execute(
                # SCOPE-EXEMPT: unread_files has no scope column; keyed to the owner.
                "DELETE FROM unread_files WHERE user_id = %s AND file_path = %s",
                (user_id, file_path),
            )
            # Insert the tombstone inside the same transaction as the deletes so
            # the recovery record is atomic with them: a crash can never leave
            # rows deleted without a retryable tombstone (LUM-500 / LUM-501).
            _tombstone_insert(
                ms,
                user_id,
                document_id,
                file_path,
                chunk_count,
                orphan_entity_ids,
                shared_retract_ids,
                file_state,
            )

    try:
        _postgres_arm()
        result.postgres_deleted = True
        result.orphan_entity_ids = orphan_entity_ids
    except Exception as exc:
        result.errors.append(f"postgres: {exc}")
        _log.warning("purge_document: Postgres arm failed document_id=%s", document_id)
        return result

    _fire_entity_unshared_for_purge(shared_retract_refs)

    if orphan_entity_ids:
        _log.info(
            "document_entity_gc",
            extra={
                "event": "document_entity_gc",
                "document_id": document_id,
                "file_path": file_path,
                "orphan_count": len(orphan_entity_ids),
                "user_id": user_id,
            },
        )

    if not stores:
        return result

    return _run_store_arms(
        ms,
        user_id,
        document_id,
        file_path,
        chunk_count,
        result,
        keep_file=keep_file,
        shared_entity_ids=[str(i) for i in shared_retract_ids],
    )


def _handle_missing_row(
    ms, user_id: str, document_id: int, result: PurgeResult, *, keep_file: bool
) -> PurgeResult:
    """Called when no file_index row exists; checks for a partial tombstone."""
    tombstone = _tombstone_fetch(ms, user_id, document_id)
    if tombstone is None:
        raise DocumentNotFoundError(document_id)

    if (
        tombstone["qdrant_deleted"]
        and tombstone["graph_deleted"]
        and tombstone["qdrant_entities_deleted"]
    ):
        # Already fully resolved — idempotent success.
        result.postgres_deleted = True
        result.qdrant_deleted = True
        result.graph_deleted = True
        result.qdrant_entities_deleted = True
        return result

    # Partial tombstone — retry only the failed store arms.
    file_path = tombstone["file_path"]
    chunk_count = int(tombstone.get("chunk_count") or 0)
    result.postgres_deleted = True
    result.qdrant_deleted = bool(tombstone["qdrant_deleted"])
    result.graph_deleted = bool(tombstone["graph_deleted"])
    result.qdrant_entities_deleted = bool(tombstone["qdrant_entities_deleted"])

    def _ids(column: str) -> list[str]:
        raw = tombstone.get(column) or []
        return json.loads(raw) if isinstance(raw, str) else list(raw)

    result.orphan_entity_ids = _ids("orphan_entity_ids")
    from services.share_lock import share_document_lock

    with share_document_lock(document_id):
        return _run_store_arms(
            ms,
            user_id,
            document_id,
            file_path,
            chunk_count,
            result,
            keep_file=keep_file,
            shared_entity_ids=_ids("shared_entity_ids"),
        )


def _run_store_arms(
    ms,
    user_id: str,
    document_id: int,
    file_path: str,
    chunk_count: int,
    result: PurgeResult,
    *,
    keep_file: bool,
    shared_entity_ids: list[str],
) -> PurgeResult:
    """Execute whichever store arms have not yet succeeded, then update the tombstone."""
    skip_path_scoped = _path_reclaimed_by_other_document(ms, user_id, document_id, file_path)
    if skip_path_scoped:
        _log.info(
            "purge_document: path %r reclaimed by another live document — "
            "skipping path-scoped Qdrant/graph delete for document_id=%s",
            file_path,
            document_id,
        )

    if not result.qdrant_deleted:
        ok, errs = _run_qdrant_arm(
            user_id,
            file_path,
            chunk_count,
            document_id,
            skip_path_scoped=skip_path_scoped,
        )
        result.qdrant_deleted = ok
        result.errors.extend(errs)

    if not result.graph_deleted:
        ok, errs = _run_graph_arm(file_path, user_id, skip_path_scoped=skip_path_scoped)
        result.graph_deleted = ok
        result.errors.extend(errs)

    if not result.qdrant_entities_deleted:
        ok, errs = _run_qdrant_entity_arm(user_id, result.orphan_entity_ids, shared_entity_ids)
        result.qdrant_entities_deleted = ok
        result.errors.extend(errs)

    if not skip_path_scoped and not keep_file:
        # The original too (LUM-188), but only inside the member's own uploads folder: a
        # file from the watched folder, a mailbox or Paperless is not ours to delete.
        from services import chat_attachments

        chat_attachments.unlink_member_files(user_id, [file_path])

    _tombstone_update(ms, user_id, document_id, result)

    if result.partial:
        _log.warning(
            "document_purge_partial",
            extra={
                "event": "document_purge_partial",
                "document_id": document_id,
                "file_path": file_path,
                "qdrant_deleted": result.qdrant_deleted,
                "graph_deleted": result.graph_deleted,
                "qdrant_entities_deleted": result.qdrant_entities_deleted,
                "errors": result.errors,
                "user_id": user_id,
            },
        )

    return result


# ---------------------------------------------------------------------------
# A document deleted while it is read
# ---------------------------------------------------------------------------

#: True when a document of this member lives at this path: a Library row, or a Paperless
#: or mail record. A kind of document without a Library row has to be added here, or the
#: sweep removes its names once its path has a deletion record.
#: NOTE: a file deleted, dropped in again and then partly blocked (``block_ingest``) has
#: text and no Library row, so it loses its names; so does a restored Paperless document
#: that is partly blocked.
_PATH_LIVES_SQL = (
    "(EXISTS (SELECT 1 FROM file_index f "
    "  WHERE f.user_id = {user} AND f.file_path = {item} AND f.scope = 'personal') "
    "OR EXISTS (SELECT 1 FROM external_documents x "
    "  WHERE x.user_id = {user} AND x.logical_path = {item} "
    "    AND x.purged_at IS NULL AND x.removed_upstream_at IS NULL) "
    "OR EXISTS (SELECT 1 FROM email_attachment_ingest_log l "
    "  WHERE l.user_id = {user} AND l.logical_path = {item} "
    "    AND l.skipped_reason IS NULL AND l.reversed_at IS NULL AND l.purged_at IS NULL))"
)


def _remove_leftover_links(user_id: str, path: str) -> bool:
    """:func:`entity_deletions.forget_item` for a path no document lives at."""
    from services import entity_deletions

    return entity_deletions.forget_item(
        user_id=user_id, evidence_type="DOCUMENT", evidence_id=path, lives_sql=_PATH_LIVES_SQL
    )


def finish_if_deleted(*, user_id: str, document_id: int, logical_path: str) -> bool:
    """Delete what a read wrote when its document was deleted meanwhile. Never raises.

    A deletion removes the row and then what the stores hold; a read writes and then
    looks for the row. Whichever comes second sees the other. Call it after storing
    names or text for a document that has a row. True when the document was deleted.
    """
    try:
        ms = config.get_metadata_store()
        row = ms.fetch_one(
            # SCOPE-EXEMPT: existence checks by id and by the owner's own path.
            "SELECT EXISTS (SELECT 1 FROM users WHERE id = %s) AS member, "
            "EXISTS (SELECT 1 FROM file_index WHERE id = %s) AS own, "
            "EXISTS (SELECT 1 FROM file_index WHERE user_id = %s AND file_path = %s "
            "  AND scope = 'personal' AND published_from IS NULL) AS other",
            (user_id, document_id, user_id, logical_path),
        )
        # The answer leads to a deletion, so anything unclear changes nothing. A member
        # who is gone: the household's kept copies carry the same member id and path.
        if row is None or row.get("member") is not True or row.get("own") is not False:
            return False
        if row.get("other") is not False:
            return row.get("other") is True  # the path belongs to a newer document
    except Exception:  # noqa: BLE001 - the sweep finds the links
        _log.warning("finish_if_deleted: check failed document_id=%s", document_id, exc_info=True)
        return False

    try:
        from services.share_lock import share_document_lock

        # A deletion still running holds this lock until it has written its "done"
        # flags; reopening the record before that would be written over.
        with share_document_lock(document_id):
            qdrant_ok, _ = _run_qdrant_arm(user_id, logical_path, 0, document_id)
            graph_ok, _ = _run_graph_arm(logical_path, user_id)
            if not (qdrant_ok and graph_ok):
                ms.execute(
                    # SCOPE-EXEMPT: the owner's own deletion record, reopened for the sweep.
                    "UPDATE purged_documents SET qdrant_deleted = qdrant_deleted AND %s, "
                    "graph_deleted = graph_deleted AND %s, resolved_at = NULL "
                    "WHERE user_id = %s AND document_id = %s",
                    (qdrant_ok, graph_ok, user_id, document_id),
                )
    except Exception:  # noqa: BLE001
        _log.warning("finish_if_deleted: stores failed document_id=%s", document_id, exc_info=True)
    try:
        _remove_leftover_links(user_id, logical_path)
    except Exception as exc:  # noqa: BLE001 - the sweep finds them
        _log.warning(
            "finish_if_deleted: links left document_id=%s: %s", document_id, type(exc).__name__
        )
    return True


def forget_names(user_id: str, path: str) -> bool:
    """Remove what Lumogis learned from a file that never became a document.

    A file that was held back has names, but no Library row and so no deletion record.
    False when the graph could not be cleaned; calling it again is safe.
    """
    _remove_leftover_links(user_id, path)
    ok, _ = _run_graph_arm(path, user_id)
    return ok


# ---------------------------------------------------------------------------
# Documents of a source that is removed
# ---------------------------------------------------------------------------

#: How long a source removal waits on the search and graph stores before the
#: remaining documents get their database part only.
_SOURCE_STORES_BUDGET_S = 20.0
#: ``file_hash`` of a Library row made only to delete a document. No other row has it:
#: real rows carry a digest, or '' when their entries could not be read.
_PLACEHOLDER_HASH = "removing"
#: A removed source can leave points that no record names (a read that stopped halfway,
#: a deletion that failed). True when the next sweep has to look at the search index:
#: after a start (Core runs one worker) and after a removal, so nothing is stored.
_look_at_points = True


@contextlib.contextmanager
def look_at_points_afterwards():
    """Ask for that look, also when the removal or import failed."""
    global _look_at_points
    try:
        yield
    finally:
        _look_at_points = True


def _purge_external(
    user_id: str, file_path: str, document_id: int | None = None, *, stores: bool = True
) -> PurgeResult:
    """:func:`purge_document` for a Paperless or mail document, listed in Library or not.

    A document without a Library row gets one first; it is taken out again when the
    database part fails, so no nameless entry stays in the Library.
    """
    from services import external_document_index as ext_index

    made_row = False
    if document_id is None:
        row = config.get_metadata_store().fetch_one(
            "SELECT id FROM file_index "
            # SCOPE-EXEMPT: the owner's own private row (user_id and scope are both named).
            "WHERE user_id = %s AND file_path = %s AND scope = 'personal'",
            (user_id, file_path),
        )
        if row is not None:
            document_id = int(row["id"])
        else:
            document_id = ext_index.record(
                user_id=user_id,
                logical_path=file_path,
                file_hash=_PLACEHOLDER_HASH,
                file_type="",
                chunk_count=0,
                display_name="",
                strict=True,
            )
            made_row = True
    done = False
    try:
        result = purge_document(user_id=user_id, document_id=document_id, stores=stores)
        done = result.postgres_deleted
    finally:
        if made_row and not done:
            ext_index.remove(user_id=user_id, logical_path=file_path)
    return result


@look_at_points_afterwards()
def purge_source_documents(
    *, user_id: str, source_id: str, also: Sequence[str] = ()
) -> tuple[int, list[str]]:
    """Delete every document that came from ``source_id``, as the Library deletes one.

    Returns how many documents had their database part deleted, and the paths of those
    that failed. One failure is logged and the next goes on; only a failure to list the
    documents is raised. The ledgers cascade with the source row, so call this before
    deleting it, and pass the failed paths as ``also`` to the call after it.
    """
    from services import external_document_index as ext_index

    ms = config.get_metadata_store()
    prefixes = [f"{scheme}{source_id}/" for scheme in ext_index._EXTERNAL_SCHEMES]
    rows = ms.fetch_all(
        # SCOPE-EXEMPT: the caller's own source; the two ledgers have no scope column.
        "SELECT p.path, f.id FROM ("
        "  SELECT logical_path AS path FROM external_documents "
        "  WHERE user_id = %s AND source_id = %s::uuid AND purged_at IS NULL "
        "  UNION "
        "  SELECT logical_path FROM email_attachment_ingest_log "
        "  WHERE user_id = %s AND source_id = %s::uuid AND purged_at IS NULL "
        "    AND skipped_reason IS NULL "
        "  UNION "
        "  SELECT file_path FROM file_index "
        # SCOPE-EXEMPT: the owner's own private rows.
        "  WHERE user_id = %s AND scope = 'personal' "
        "    AND EXISTS (SELECT 1 FROM unnest(%s::text[]) x WHERE starts_with(file_path, x)) "
        "  UNION "
        "  SELECT evidence_id FROM entity_relations "
        # SCOPE-EXEMPT: entity_relations has no scope column; owner-keyed.
        "  WHERE user_id = %s AND evidence_type = 'DOCUMENT' "
        "    AND EXISTS (SELECT 1 FROM unnest(%s::text[]) x WHERE starts_with(evidence_id, x))"
        "  UNION SELECT unnest(%s::text[])"
        ") p LEFT JOIN file_index f "
        "  ON f.user_id = %s AND f.file_path = p.path AND f.scope = 'personal' "
        "ORDER BY p.path",
        (
            user_id,
            source_id,
            user_id,
            source_id,
            user_id,
            prefixes,
            user_id,
            prefixes,
            list(also),
            user_id,
        ),
    )

    deleted = 0
    failed: list[str] = []
    stores = True
    started = time.monotonic()
    for row in rows or []:
        path = str(row["path"])
        if time.monotonic() - started >= _SOURCE_STORES_BUDGET_S:
            stores = False
        try:
            document_id = None if row["id"] is None else int(row["id"])
            result = _purge_external(user_id, path, document_id, stores=stores)
        except Exception:  # noqa: BLE001 - one document must not stop the others
            _log.warning("purge_source_documents: delete failed path=%s", path, exc_info=True)
            failed.append(path)
            continue
        if not result.postgres_deleted:
            _log.warning("purge_source_documents: delete failed path=%s", path)
            failed.append(path)
            continue
        deleted += 1
        if result.partial:
            stores = False

    if rows:
        _log.info(
            "purge_source_documents: source=%s documents=%d deleted=%d",
            source_id,
            len(rows),
            deleted,
        )
    return deleted, failed


def source_removed(user_id: str, source_id: str) -> bool:
    """True only when the database says the member exists and the source does not.

    The answer leads to a deletion, so no row and an error both mean False.
    """
    global _look_at_points
    try:
        row = config.get_metadata_store().fetch_one(
            # SCOPE-EXEMPT: existence check by id; reads nothing of the source.
            "SELECT EXISTS (SELECT 1 FROM users WHERE id = %s) "
            "AND NOT EXISTS (SELECT 1 FROM sources WHERE id::text = %s) AS removed",
            (user_id, str(source_id)),
        )
        return row is not None and row.get("removed") is True
    except Exception:  # noqa: BLE001
        _log.warning("source_removed: check failed source_id=%s", source_id, exc_info=True)
        _look_at_points = True  # what was written may belong to a removed source
        return False


def forget_if_source_removed(*, user_id: str, source_id: str, logical_path: str) -> None:
    """Delete a document just read in when its source went meanwhile. Never raises."""
    global _look_at_points
    if not source_removed(user_id, source_id):
        return
    try:
        if not _purge_external(user_id, logical_path).postgres_deleted:
            raise RuntimeError("database part failed")
        _log.info("Source removed while a document was read; deleted it source=%s", source_id)
    except Exception:  # noqa: BLE001 - the caller's own result or error stands
        _look_at_points = True
        _log.warning("forget_if_source_removed: failed path=%s", logical_path, exc_info=True)


# ---------------------------------------------------------------------------
# The sweep
# ---------------------------------------------------------------------------

_SWEEP_TOMBSTONES = 1000
_SWEEP_LEFTOVERS = 500
_SWEEP_STOP_AFTER = 3
_UUID_SHAPE = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"


def sweep_document_purges() -> int:
    """Finish open document tombstones, then delete leftovers.

    Of removed sources: links to entries and, when asked for, points in the search
    index. Of deleted documents: links to entries.

    Called by the scheduler. It never gives up on a tombstone and never deletes a
    file. Three partial results or errors in a row end the pass: a store is down.
    Returns how many documents were fully deleted.

    Accepted window: a watched file read again at the same path while its old
    tombstone is retried can lose its new points between their write and its
    Library row; a rescan with force repairs it.
    """
    ms = config.get_metadata_store()
    rows = ms.fetch_all(
        # SCOPE-EXEMPT: the sweep finishes every member's own tombstones.
        "SELECT p.user_id, p.document_id FROM purged_documents p "
        "WHERE p.resolved_at IS NULL AND p.purged_at < NOW() - make_interval(mins => %s) "
        "AND NOT EXISTS (SELECT 1 FROM file_index f WHERE f.id = p.document_id) "
        "ORDER BY p.sweep_attempts, p.purged_at LIMIT %s",
        (_SWEEPER_MIN_AGE_MINUTES, _SWEEP_TOMBSTONES),
    )
    done = open_ = failures = 0
    for row in rows or []:
        user_id, document_id = str(row["user_id"]), int(row["document_id"])
        try:
            ms.execute(
                # SCOPE-EXEMPT: purged_documents tombstone updates are owner-keyed.
                "UPDATE purged_documents SET sweep_attempts = sweep_attempts + 1 "
                "WHERE user_id = %s AND document_id = %s",
                (user_id, document_id),
            )
            finished = not purge_document(
                user_id=user_id, document_id=document_id, keep_file=True
            ).partial
        except Exception:  # noqa: BLE001 - tried again next pass
            _log.warning(
                "sweep_document_purges: retry failed document_id=%s", document_id, exc_info=True
            )
            finished = False
        if finished:
            done += 1
            failures = 0
            continue
        open_ += 1
        failures += 1
        if failures >= _SWEEP_STOP_AFTER:
            break

    if failures < _SWEEP_STOP_AFTER:
        leftover_done, leftover_open = _purge_removed_source_leftovers()
        done += leftover_done
        open_ += leftover_open

    links = _sweep_leftover_links()  # Postgres only, so also when a store is down

    if open_:
        _log.warning(
            "sweep_document_purges: finished=%d still_open=%d leftover_links=%d",
            done,
            open_,
            links,
        )
    elif done or links:
        _log.info("sweep_document_purges: finished=%d leftover_links=%d", done, links)
    return done


def _sweep_leftover_links() -> int:
    """Delete the names of deleted documents that older reads left. Returns paths cleaned.

    Only for a path with a deletion record: a partly blocked file has text and names on
    purpose without a Library row, and nothing else tells the two apart.
    """
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: reads across members; each path is cleaned under its own user_id.
        "SELECT DISTINCT er.user_id, er.evidence_id FROM entity_relations er "  # noqa: S608
        "JOIN purged_documents p ON p.user_id = er.user_id AND p.file_path = er.evidence_id "
        "WHERE er.evidence_type = 'DOCUMENT' AND NOT "
        + _PATH_LIVES_SQL.format(user="er.user_id", item="er.evidence_id")
        + " AND EXISTS (SELECT 1 FROM users u WHERE u.id = er.user_id) "
        "ORDER BY er.evidence_id, er.user_id LIMIT %s",
        (_SWEEP_LEFTOVERS,),
    )
    done = 0
    for row in rows or []:
        user_id, path = str(row["user_id"]), str(row["evidence_id"])
        try:
            if _remove_leftover_links(user_id, path):
                done += 1
                _run_graph_arm(path, user_id)
        except Exception as exc:  # noqa: BLE001 - found again next pass
            _log.warning("sweep_document_purges: leftover links left: %s", type(exc).__name__)
    return done


def _of_removed_sources(candidates: str, params: tuple) -> list[dict]:
    """The ``(user_id, path)`` rows of ``candidates`` left over from a removed source.

    The source is gone, the member still exists, no Library row names the path and no
    tombstone still has its search points to delete. A deleted member's kept entry has
    links and points like this, and purging them would take it from the household.
    """
    return config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: reads across members; each row is deleted under its own user_id.
        f"SELECT DISTINCT c.user_id, c.path FROM ({candidates}) AS c(user_id, path) "  # noqa: S608
        # A path without a source id cannot name a removed source.
        "WHERE split_part(c.path, '/', 3) ~ %s "
        "AND NOT EXISTS (SELECT 1 FROM sources s "
        "  WHERE s.id::text = split_part(c.path, '/', 3)) "
        "AND EXISTS (SELECT 1 FROM users u WHERE u.id = c.user_id) "
        "AND NOT EXISTS (SELECT 1 FROM file_index f "
        # A row _purge_external made for a deletion that then stopped does not count.
        "  WHERE f.user_id = c.user_id AND f.file_path = c.path "
        "    AND f.file_hash IS DISTINCT FROM %s) "
        # The tombstone part of the sweep deletes these; a second one would pile up.
        "AND NOT EXISTS (SELECT 1 FROM purged_documents p "
        "  WHERE p.user_id = c.user_id AND p.file_path = c.path "
        "    AND NOT p.qdrant_deleted) "
        "ORDER BY c.path, c.user_id LIMIT %s",
        (*params, _UUID_SHAPE, _PLACEHOLDER_HASH, _SWEEP_LEFTOVERS),
    )


def _removed_source_points() -> list[dict]:
    """Leftovers the search index itself shows. Never raises.

    Looked for only when asked, and asked again until a look finds nothing.
    """
    global _look_at_points
    from services import external_document_index as ext_index

    if not _look_at_points:
        return []
    _look_at_points = False  # first, so that a removal during the look asks again
    try:
        iter_points = getattr(config.get_vector_store(), "iter_points", None)
        if iter_points is None:
            return []
        pairs = set()
        for point in iter_points("documents", payload_fields=["user_id", "file_path"]):
            payload = point.get("payload") or {}
            user_id, path = payload.get("user_id"), payload.get("file_path")
            if not (isinstance(user_id, str) and ext_index.is_external_path(path)):
                continue
            # Postgres refuses the whole list for one NUL, from a damaged imported point.
            if "\x00" not in user_id and "\x00" not in path:
                pairs.add((user_id, path))
        # Postgres is read after the index, so a document written meanwhile has its row.
        found = _of_removed_sources(
            "SELECT * FROM unnest(%s::text[], %s::text[])",
            ([u for u, _ in pairs], [p for _, p in pairs]),
        )
    except Exception as exc:  # noqa: BLE001 - looked for again next pass
        _look_at_points = True
        # One line: without an embedding model the collection does not exist yet.
        _log.warning("sweep_document_purges: looking at the index failed: %s", type(exc).__name__)
        return []
    if found:
        _look_at_points = True
    return found


def _purge_removed_source_leftovers() -> tuple[int, int]:
    """Delete documents of a removed source that only links or search points name.

    A removal by an older version left such links, and a read or a removal that failed
    partway can leave such points. Returns ``(finished, still open)``.
    """
    from services import external_document_index as ext_index

    linked = _of_removed_sources(
        "SELECT er.user_id, er.evidence_id FROM entity_relations er "
        "WHERE er.evidence_type = 'DOCUMENT' "
        "AND EXISTS (SELECT 1 FROM unnest(%s::text[]) x WHERE starts_with(er.evidence_id, x))",
        (list(ext_index._EXTERNAL_SCHEMES),),
    )
    documents = dict.fromkeys(
        (str(r["user_id"]), str(r["path"])) for r in [*linked, *_removed_source_points()]
    )
    done = open_ = 0
    for user_id, path in list(documents)[:_SWEEP_LEFTOVERS]:
        try:
            result = _purge_external(user_id, path)
        except Exception:  # noqa: BLE001 - found again next pass
            _log.warning("sweep_document_purges: leftover delete failed", exc_info=True)
            open_ += 1
            continue
        if not result.postgres_deleted:
            open_ += 1
        elif result.partial:
            open_ += 1
            break  # a store does not answer
        else:
            done += 1
    return done, open_
