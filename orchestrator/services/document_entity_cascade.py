# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Graph-aware entity sharing: document → extracted-entity cascade (LUM-586).

When a household member shares a document, the document's **extracted
entities** (and, KG-side, the ``RELATES_TO`` edges between them) are projected
into shared scope so the household knowledge graph reflects what the shared
document is *about* — not just its raw chunks (LUM-157 already mirrors chunks).

Two directions:

* :func:`cascade_share_document_entities` — on share, project every personal
  entity extracted from the document into ``scope='shared'`` (Postgres + Qdrant
  via :mod:`services.projection`) with ``share_origin='document'`` provenance,
  then fire :attr:`events.Event.DOCUMENT_SHARED` so the KG service MERGEs the
  shared nodes and sweeps incident edges (``GRAPH_MODE=service``).
* :func:`retract_document_entities` — on unshare/purge, drop the shared entity
  projections that the document was the *last* justification for
  (refcounted; see :func:`plan_document_entity_retraction`), and downgrade
  ``share_origin='multiple'`` rows to ``'user'`` when the document was their
  last *document* justification.

Mode gating
-----------
The whole cascade is a **no-op** unless the knowledge-graph feature is enabled
(``config.get_graph_mode() != 'disabled'``). Note the gate is **graph mode**,
not ``config.get_graph_store()``: in ``GRAPH_MODE=service`` the orchestrator
process has *no* in-process FalkorDB store (``GRAPH_BACKEND`` is set only on the
``lumogis-graph`` container), so a store-presence gate would wrongly disable the
primary target. The Postgres+Qdrant shared rows are created in any non-disabled
mode so "my shared items" and unshare work regardless of graph mode; the graph
projection itself is ``service``-mode-only in v1 (in-process parity deferred).

Graph teardown
--------------
Retraction deletes the **authoritative** Postgres shared row + Qdrant point, then
fires :attr:`events.Event.ENTITY_UNSHARED` (:func:`fire_entity_unshared`, LUM-1083)
after the delete has committed. The graph handler is remove-only: it re-reads the
shared row under the per-entity lock and deletes the node only when the row is gone.
Backstops: the graph service's hourly shared-only orphan sweep (a lost event) and
the daily orphan GC.
"""

from __future__ import annotations

import logging

import hooks
from auth import UserContext
from events import Event
from models.webhook import DocumentSharedPayload
from models.webhook import SharedEntityRef

import config
from services import entities as entity_service

_log = logging.getLogger(__name__)

# Cap the DOCUMENT_SHARED payload size so a large document (hundreds of
# extracted entities) is dispatched in bounded batches rather than one giant
# webhook body. The KG side processes each batch independently and idempotently.
_SHARE_BATCH = 200


def _graph_feature_enabled() -> bool:
    """True when the KG feature is on (either graph mode; see module docstring)."""
    try:
        return config.get_graph_mode() != "disabled"
    except Exception:  # pragma: no cover — defensive: unknown/unwired mode
        return False


def fire_entity_unshared(*, user_id: str, target_scope: str, refs: list[dict]) -> None:
    """Fire ``ENTITY_UNSHARED`` for shared rows already deleted and committed (LUM-1083).

    No-op when ``refs`` is empty or the graph feature is off. Fires in batches of
    ``_SHARE_BATCH``. Never raises: a failed fire must not fail an unshare whose
    Postgres work has committed (the hourly sweep removes the node).

    Input refs may carry extra keys (``unproject_entity_ref`` adds ``user_id``); each
    **fired** ref has exactly ``src_entity_id`` and ``proj_entity_id``, ids only.
    """
    if not refs or not _graph_feature_enabled():
        return
    try:
        for start in range(0, len(refs), _SHARE_BATCH):
            batch = refs[start : start + _SHARE_BATCH]
            hooks.fire_background(
                Event.ENTITY_UNSHARED,
                user_id=user_id,
                target_scope=target_scope,
                refs=[
                    {
                        "src_entity_id": r["src_entity_id"],
                        "proj_entity_id": r["proj_entity_id"],
                    }
                    for r in batch
                ],
            )
    except Exception:
        _log.warning(
            "entity_unshared fire failed user=%s refs=%d", user_id, len(refs), exc_info=True
        )


def _extracted_personal_entities(ms, file_path: str, owner_user_id: str) -> list[dict]:
    """Return the owner's personal entities extracted from ``file_path``.

    Mirrors ``services.documents`` provenance: ``entity_relations`` rows with
    ``evidence_type='DOCUMENT'`` and ``evidence_id=<file_path>`` joined to the
    personal ``entities`` row. Full rows are returned so
    :func:`services.projection.project_entity` can mirror name/aliases/tags.
    """
    return ms.fetch_all(
        """
        SELECT DISTINCT e.*
        FROM entity_relations er
        JOIN entities e
          ON e.entity_id = er.source_id AND e.user_id = er.user_id
        WHERE er.evidence_type = 'DOCUMENT'
          AND er.evidence_id = %s
          AND er.user_id = %s
          AND e.scope = 'personal'
          AND (e.is_staged IS NOT TRUE)
        """,
        (file_path, owner_user_id),
    )


def _dispatch_document_shared(
    *, file_path: str, user_id: str, target_scope: str, refs: list[SharedEntityRef]
) -> None:
    """Fire ``DOCUMENT_SHARED`` in bounded batches (fire-and-forget).

    Consumed only when ``GRAPH_MODE=service`` (the outbound webhook callback is
    wired by :mod:`services.graph_webhook_dispatcher`); with no registered
    listener the fire is a harmless no-op.
    """
    for start in range(0, len(refs), _SHARE_BATCH):
        batch = refs[start : start + _SHARE_BATCH]
        payload = DocumentSharedPayload(
            file_path=file_path,
            user_id=user_id,
            target_scope=target_scope,  # type: ignore[arg-type]
            entities=batch,
        )
        # Fire the raw kwargs (not the model): graph_webhook_dispatcher's
        # kwargs-only callback rebuilds the payload and posts the envelope.
        hooks.fire_background(
            Event.DOCUMENT_SHARED,
            file_path=payload.file_path,
            user_id=payload.user_id,
            target_scope=payload.target_scope,
            entities=[r.model_dump() for r in batch],
        )


# LUM-891: an entry gathers other names and tags from everything its owner has. Once a
# family folder shares documents by itself, only what shared documents say may go along.
_BARE_ENTRY = {"aliases": [], "context_tags": [], "mention_count": 1}


def _entries_with_private_evidence(ms, entity_ids: list[str]) -> set[str]:
    """Entries to share by name and type only, once an admin has decided (LUM-891).

    An entry the owner shared by hand stays as they shared it.
    """
    from services import family_folder
    from services import projection

    if family_folder.get_settings() is None:
        return set()
    rows = ms.fetch_all(
        "SELECT pe.entity_id::text AS entity_id FROM entities pe "
        # SCOPE-EXEMPT: the owner's own entries.
        "WHERE pe.entity_id = ANY(%s::uuid[]) AND pe.scope = 'personal' AND NOT EXISTS ("
        "  SELECT 1 FROM entities sh WHERE sh.published_from = pe.entity_id "
        "  AND sh.scope = 'shared' AND sh.share_origin IN ('user', 'multiple')) "
        f"AND {projection.has_private_evidence_sql('pe')}",
        (entity_ids,),
    )
    return {str(r["entity_id"]) for r in rows or []}


def _bare_mixed_entries(ms, owner_user_id: str) -> None:
    """The same rule for entries shared earlier: a mark or an edit may have changed it."""
    from services import projection

    ms.execute(
        "UPDATE entities sh SET aliases = '{}', context_tags = '{}', mention_count = 1, "
        "updated_at = NOW(), graph_projected_at = NULL FROM entities pe "
        # SCOPE-EXEMPT: the owner's own household entries.
        "WHERE sh.published_from = pe.entity_id AND sh.scope = 'shared' "
        "AND sh.share_origin = 'document' AND pe.user_id = %s "
        "AND (sh.aliases <> '{}' OR sh.context_tags <> '{}' OR sh.mention_count <> 1) "
        f"AND {projection.has_private_evidence_sql('pe')}",
        (owner_user_id,),
    )


def cascade_share_document_entities(
    *, src_file: dict, actor: UserContext, target_scope: str = "shared"
) -> tuple[int, int]:
    """Project a shared document's extracted entities into ``target_scope``.

    Returns ``(projected, failed)`` so the share_document handler can fold the
    entity cascade into its honest ``partial`` status. A no-op ``(0, 0)`` when
    the graph feature is disabled or the document has no extracted entities.

    Owner invariant: ``src_file`` is the caller's OWN personal ``file_index``
    row (the publish path fetches ``WHERE user_id=caller AND scope='personal'``),
    so ``actor.user_id`` is the entity owner.
    """
    from services import projection

    if not _graph_feature_enabled():
        return 0, 0
    file_path = str(src_file.get("file_path") or "")
    if not file_path:
        return 0, 0
    owner = str(src_file.get("user_id") or actor.user_id)
    if owner != str(actor.user_id):
        raise ValueError(
            "cascade_share_document_entities: source owner does not match actor "
            f"({owner!r} != {actor.user_id!r})"
        )

    ms = config.get_metadata_store()
    rows = _extracted_personal_entities(ms, file_path, owner)
    if not rows:
        return 0, 0

    projected = 0
    failed = 0
    refs: list[SharedEntityRef] = []
    mixed = _entries_with_private_evidence(ms, [str(e["entity_id"]) for e in rows])
    for e in rows:
        if str(e["entity_id"]) in mixed:
            e = {**e, **_BARE_ENTRY}
        try:
            proj = projection.project_entity(
                e, target_scope=target_scope, actor=actor, share_origin="document"
            )
            refs.append(
                SharedEntityRef(
                    src_entity_id=str(e["entity_id"]),
                    proj_entity_id=str(proj.get("entity_id")),
                    name=str(e.get("name") or ""),
                    entity_type=str(e.get("entity_type") or ""),
                )
            )
            projected += 1
        except Exception:
            failed += 1
            _log.warning(
                "cascade_share: entity projection failed file=%s entity=%s",
                file_path[:80],
                e.get("entity_id"),
                exc_info=True,
            )

    if refs:
        _dispatch_document_shared(
            file_path=file_path,
            user_id=owner,
            target_scope=target_scope,
            refs=refs,
        )
    _log.info(
        "cascade_share: file=%s owner=%s projected=%d failed=%d",
        file_path[:80],
        owner,
        projected,
        failed,
    )
    return projected, failed


def _split_retract_and_downgrade(rows: list[dict]) -> tuple[list[str], list[str]]:
    """Classify planner rows into delete vs ``multiple`` → ``user`` downgrades."""
    retract: list[str] = []
    downgrade: list[str] = []
    for r in rows:
        if bool(r.get("other_justification")):
            continue
        origin = r.get("share_origin")
        if origin == "document":
            retract.append(str(r["src_entity_id"]))
        elif origin == "multiple":
            downgrade.append(str(r["src_entity_id"]))
        # 'user' / NULL → keep
    return retract, downgrade


def prune_stale_document_entity_relations(
    ms, file_path: str, owner_user_id: str, keep_entity_ids: list[str]
) -> list[str]:
    """Drop DOCUMENT relations for ``file_path`` not in the current extraction set.

    Without this prune, ``_extracted_personal_entities`` would keep returning
    entities dropped by the latest extraction. Returns the personal ``entity_id``
    values whose relations were removed (the prior-minus-new diff).
    """
    return entity_service.prune_stale_entity_relations(
        ms,
        evidence_type="DOCUMENT",
        evidence_id=file_path,
        user_id=owner_user_id,
        keep_entity_ids=keep_entity_ids,
    )


def plan_document_entity_retraction(
    ms, file_path: str, owner_user_id: str
) -> tuple[list[str], list[str]]:
    """Refcounted retraction plan for a document unshare/purge.

    Returns ``(retract_ids, downgrade_ids)`` — personal ``entity_id`` values
    whose shared projection should be **deleted** (``retract_ids``) or
    **downgraded** ``multiple`` → ``user`` (``downgrade_ids``).

    Decision per extracted entity with a live shared projection, given the
    projection's ``share_origin`` and whether the owner still has **another**
    currently-shared document that mentions it (``other_justification``):

    * ``'user'`` or ``NULL`` (pre-migration) → keep (never doc-retracted).
    * ``'document'`` → retract iff no other shared doc justifies it.
    * ``'multiple'`` → downgrade to ``'user'`` iff no other shared doc justifies
      it (the direct share still holds); otherwise keep as ``'multiple'``.
    """
    rows = ms.fetch_all(
        """
        SELECT DISTINCT pe.entity_id AS src_entity_id,
               sh.share_origin AS share_origin,
               EXISTS (
                 SELECT 1
                 FROM file_index sf
                 JOIN entity_relations er2
                   ON er2.evidence_id = sf.file_path AND er2.user_id = sf.user_id
                 WHERE sf.scope = 'shared'
                   AND sf.user_id = %s
                   AND sf.file_path <> %s
                   AND er2.evidence_type = 'DOCUMENT'
                   AND er2.source_id = pe.entity_id
               ) AS other_justification
        FROM entity_relations er
        JOIN entities pe
          ON pe.entity_id = er.source_id AND pe.user_id = er.user_id
         -- a kept entry of a deleted member is its own source (LUM-188)
         AND (pe.scope = 'personal' OR pe.published_from = pe.entity_id)
        JOIN entities sh
          ON sh.published_from = pe.entity_id AND sh.scope = 'shared'
        WHERE er.evidence_type = 'DOCUMENT'
          AND er.evidence_id = %s
          AND er.user_id = %s
        """,
        (owner_user_id, file_path, file_path, owner_user_id),
    )
    return _split_retract_and_downgrade(rows)


def plan_reingest_removed_entity_retraction(
    ms, file_path: str, owner_user_id: str, removed_entity_ids: list[str]
) -> tuple[list[str], list[str]]:
    """Refcounted retraction plan for entities dropped on a shared-doc re-ingest.

    Same ``share_origin`` / ``other_justification`` rules as
    :func:`plan_document_entity_retraction`, but scoped to an explicit removed-id
    list (relations already pruned — the unshare planner's join would miss them).
    """
    if not removed_entity_ids:
        return [], []
    rows = ms.fetch_all(
        """
        SELECT DISTINCT pe.entity_id AS src_entity_id,
               sh.share_origin AS share_origin,
               EXISTS (
                 SELECT 1
                 FROM file_index sf
                 JOIN entity_relations er2
                   ON er2.evidence_id = sf.file_path AND er2.user_id = sf.user_id
                 WHERE sf.scope = 'shared'
                   AND sf.user_id = %s
                   AND sf.file_path <> %s
                   AND er2.evidence_type = 'DOCUMENT'
                   AND er2.source_id = pe.entity_id
               ) AS other_justification
        FROM entities pe
        JOIN entities sh
          ON sh.published_from = pe.entity_id AND sh.scope = 'shared'
        WHERE pe.scope = 'personal'
          AND pe.user_id = %s
          AND pe.entity_id = ANY(%s::uuid[])
        """,
        (owner_user_id, file_path, owner_user_id, removed_entity_ids),
    )
    return _split_retract_and_downgrade(rows)


def _apply_entity_retraction_plan(
    *,
    file_path: str,
    owner_user_id: str,
    retract_ids: list[str],
    downgrade_ids: list[str],
    log_prefix: str,
) -> int:
    from services import projection

    ms = config.get_metadata_store()
    retracted = 0
    pending: dict[str, list[dict]] = {}

    def _flush(owner: str) -> None:
        refs = pending.pop(owner, [])
        fire_entity_unshared(user_id=owner, target_scope="shared", refs=refs)

    try:
        for src_entity_id in retract_ids:
            try:
                ref = projection.unproject_entity_ref(src_entity_id, "shared")
            except Exception:
                _log.warning(
                    "%s: unproject failed file=%s entity=%s",
                    log_prefix,
                    file_path[:80],
                    src_entity_id,
                    exc_info=True,
                )
                continue
            if not ref:
                continue
            retracted += 1
            owner = ref["user_id"]
            pending.setdefault(owner, []).append(ref)
            # Each delete autocommitted, so a mid-loop fire still follows its commit.
            if len(pending[owner]) >= _SHARE_BATCH:
                _flush(owner)
        if downgrade_ids:
            try:
                ms.execute(
                    "UPDATE entities SET share_origin = 'user', updated_at = NOW() "
                    "WHERE scope = 'shared' AND published_from = ANY(%s::uuid[])",
                    (downgrade_ids,),
                )
            except Exception:
                _log.warning(
                    "%s: downgrade failed file=%s count=%d",
                    log_prefix,
                    file_path[:80],
                    len(downgrade_ids),
                    exc_info=True,
                )
        _log.info(
            "%s: file=%s owner=%s retracted=%d downgraded=%d",
            log_prefix,
            file_path[:80],
            owner_user_id,
            retracted,
            len(downgrade_ids),
        )
    finally:
        # An abnormal exit still fires the refs whose rows are already gone.
        for owner in list(pending):
            _flush(owner)
    return retracted


def retract_document_entities(*, file_path: str, owner_user_id: str) -> int:
    """Retract/downgrade shared entity projections after a document unshare.

    Standalone path used by the owner unshare (``projection.unproject_file``)
    and admin unshare (``admin_unshare``) — NOT the purge path, which folds the
    Postgres deletes into its own transaction (see
    ``document_purge._postgres_arm``).

    Deletes each ``retract`` projection via ``projection.unproject_entity_ref``
    (Postgres shared row + Qdrant point), then fires ``ENTITY_UNSHARED`` once per
    owner and batch so the graph removes the shared nodes at once (LUM-1083).
    Downgrades ``multiple`` → ``user`` in place. Returns the number of shared
    projections retracted (deleted).
    """
    if not _graph_feature_enabled() or not file_path or not owner_user_id:
        return 0

    ms = config.get_metadata_store()
    retract_ids, downgrade_ids = plan_document_entity_retraction(ms, file_path, owner_user_id)
    return _apply_entity_retraction_plan(
        file_path=file_path,
        owner_user_id=owner_user_id,
        retract_ids=retract_ids,
        downgrade_ids=downgrade_ids,
        log_prefix="retract_document_entities",
    )


def retract_removed_entities_on_reingest(
    *, file_path: str, owner_user_id: str, removed_entity_ids: list[str]
) -> int:
    """Diff-retract shared projections after a shared-doc re-ingest (LUM-604).

    Called from :func:`services.projection.reproject_shared_on_reingest` with
    the personal entity ids pruned from ``entity_relations`` during ingest.
    """
    if not _graph_feature_enabled() or not file_path or not owner_user_id or not removed_entity_ids:
        return 0

    ms = config.get_metadata_store()
    retract_ids, downgrade_ids = plan_reingest_removed_entity_retraction(
        ms, file_path, owner_user_id, removed_entity_ids
    )
    return _apply_entity_retraction_plan(
        file_path=file_path,
        owner_user_id=owner_user_id,
        retract_ids=retract_ids,
        downgrade_ids=downgrade_ids,
        log_prefix="retract_removed_entities_on_reingest",
    )


def plan_unjustified_entities(
    ms, owner_user_id: str, entity_ids: list[str] | None = None
) -> tuple[list[str], list[str]]:
    """``(retract_ids, downgrade_ids)`` for copies that no shared document justifies.

    ``entity_ids`` narrows the look to those private entries.
    """
    rows = ms.fetch_all(
        """
        SELECT pe.entity_id AS src_entity_id, sh.share_origin AS share_origin,
               FALSE AS other_justification
        FROM entities sh
        JOIN entities pe ON pe.entity_id = sh.published_from AND pe.scope = 'personal'
        WHERE sh.scope = 'shared' AND pe.user_id = %s
          AND (%s::uuid[] IS NULL OR pe.entity_id = ANY(%s::uuid[]))
          AND sh.share_origin IN ('document', 'multiple')
          AND NOT EXISTS (
            SELECT 1 FROM file_index sf
            JOIN entity_relations er
              ON er.evidence_id = sf.file_path AND er.user_id = sf.user_id
            WHERE sf.scope = 'shared' AND sf.user_id = pe.user_id
              AND er.evidence_type = 'DOCUMENT' AND er.source_id = pe.entity_id
          )
        """,
        (owner_user_id, entity_ids, entity_ids),
    )
    return _split_retract_and_downgrade(rows)


def retract_unjustified_entities(owner_user_id: str) -> int:
    """Retract the owner's document-shared entries that no shared document mentions (LUM-891).

    Works from stored state, not from a list a run remembered, so it also repairs an
    unshare or a re-read that stopped halfway. Same rules as the planners above: only
    ``share_origin`` ``document`` (retracted) and ``multiple`` (back to ``user``).
    """
    if not _graph_feature_enabled() or not owner_user_id:
        return 0
    ms = config.get_metadata_store()
    _bare_mixed_entries(ms, owner_user_id)
    retract_ids, downgrade_ids = plan_unjustified_entities(ms, owner_user_id)
    if not retract_ids and not downgrade_ids:
        return 0
    return _apply_entity_retraction_plan(
        file_path="(all)",
        owner_user_id=owner_user_id,
        retract_ids=retract_ids,
        downgrade_ids=downgrade_ids,
        log_prefix="retract_unjustified_entities",
    )


# ── split an entry (LUM-968) ─────────────────────────────────────────────────


def share_entry_via_documents(
    row: dict, *, actor: UserContext, file_paths: list[str]
) -> tuple[bool, list[str]]:
    """Give a split-off entry its household copy through the shared documents it took.

    Returns ``(shared_copy, shared_paths)``: ``shared_paths`` are those of
    ``file_paths`` (the owner's moved documents) that are shared now. ``(False,
    [])`` when the graph feature is off, ``file_paths`` is empty or none is shared;
    ``(False, shared_paths)`` when the projection fails. Otherwise the entry is
    projected with ``share_origin='document'`` and one ``DOCUMENT_SHARED`` batch is
    fired for the first shared path. Never raises (logs WARNING).
    """
    from services import projection

    if not file_paths or not _graph_feature_enabled():
        return False, []
    try:
        shared = config.get_metadata_store().fetch_all(
            "SELECT file_path FROM file_index "
            # SCOPE-EXEMPT: the owner's own shared rows (user_id and scope are both named).
            "WHERE user_id = %s AND scope = 'shared' AND file_path = ANY(%s)",
            (actor.user_id, list(file_paths)),
        )
        shared_paths = sorted({str(r["file_path"]) for r in shared})
        if not shared_paths:
            return False, []
        entity_id = str(row["entity_id"])
        if entity_id in _entries_with_private_evidence(config.get_metadata_store(), [entity_id]):
            row = {**row, **_BARE_ENTRY}
        try:
            proj = projection.project_entity(
                row, target_scope="shared", actor=actor, share_origin="document"
            )
            _dispatch_document_shared(
                file_path=shared_paths[0],
                user_id=str(actor.user_id),
                target_scope="shared",
                refs=[
                    SharedEntityRef(
                        src_entity_id=str(row["entity_id"]),
                        proj_entity_id=str(proj.get("entity_id")),
                        name=str(row.get("name") or ""),
                        entity_type=str(row.get("entity_type") or ""),
                    )
                ],
            )
        except Exception:
            _log.warning(
                "split: household copy failed entity=%s", row.get("entity_id"), exc_info=True
            )
            return False, shared_paths
        return True, shared_paths
    except Exception:
        _log.warning(
            "split: shared document lookup failed entity=%s", row.get("entity_id"), exc_info=True
        )
        return False, []


def retract_split_original(*, original_id: str, owner_user_id: str, shared_paths: list[str]) -> int:
    """Retract the split original's doc-origin household copy when no shared document justifies it.

    No-op (0) when ``shared_paths`` is empty or the graph feature is off. Also
    skips when the original still has a ``DOCUMENT`` relation on any of
    ``shared_paths``: a re-read committing between the split and this post-commit
    step can put a link from a moved shared document back on the original, and the
    re-ingest planner excludes exactly its ``file_path`` from ``other_justification``,
    so it would otherwise retract a copy that is still justified. Otherwise runs the
    re-ingest retraction for the original (its relations already moved, so
    ``other_justification`` is "another shared document still mentions it").
    Never raises.

    Residual: if Core stops after the split commits and before this runs, the
    original keeps its household copy and nothing repairs it automatically (a later
    re-read of that document retracts only entries whose links it pruned itself, and
    the original's link already moved). The member can unshare the original.
    Direction: the household keeps seeing an entry it already saw. Considered, not filed.
    """
    if not shared_paths or not _graph_feature_enabled():
        return 0
    try:
        ms = config.get_metadata_store()
        still = ms.fetch_one(
            "SELECT 1 AS present FROM entity_relations "
            "WHERE source_id = %s AND user_id = %s AND evidence_type = 'DOCUMENT' "
            "  AND evidence_id = ANY(%s) LIMIT 1",
            (original_id, owner_user_id, list(shared_paths)),
        )
        if still:
            return 0
        return retract_removed_entities_on_reingest(
            file_path=shared_paths[0],
            owner_user_id=owner_user_id,
            removed_entity_ids=[original_id],
        )
    except Exception:
        _log.warning("split: retraction failed entity=%s", original_id, exc_info=True)
        return 0
