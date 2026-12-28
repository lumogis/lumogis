# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Graph writer: hook callbacks that project Lumogis events into FalkorDB.

Each public on_* function is registered as a hook handler in plugins/graph/__init__.py.
All functions are designed to be called from hooks.fire_background() — they
run in the hooks ThreadPoolExecutor and must be thread-safe.

Projection helpers
------------------
Each projection unit is exposed as a public _project_* function that accepts
explicit arguments drawn from Postgres rows.  The hook handlers are thin
wrappers that parse hook payloads and delegate to these helpers.

The reconciliation module (reconcile.py) imports and calls the same helpers
directly, ensuring that scheduled reconciliation and live hook handling use
identical graph-write logic with no drift.

Log policy
----------
NEVER log raw user text (note content, session summaries, transcript text).
Log only IDs, types, counts, and truncated previews (max 80 chars).
This prevents sensitive user data from appearing in application logs.

Projection units
----------------
On success: write to FalkorDB, then stamp graph_projected_at in Postgres.
On any failure: log the error and return. Do NOT stamp graph_projected_at.
The reconciliation job will retry the next cycle.

Idempotency
-----------
All graph writes use MERGE with deterministic match keys. Re-processing
the same event is always safe — no duplicates can result.
"""

import logging
import os
import re
import threading
import uuid
from datetime import datetime
from datetime import timezone
from typing import Literal

import config
from graph import evidence_cleanup
from graph.schema import EVIDENCE_TYPE_LABEL_MAP
from graph.schema import MAX_TEXT_LENGTH
from graph.schema import PERSONAL_SCOPE
from graph.schema import EdgeType
from graph.schema import NodeLabel
from graph.schema import node_scope
from graph.temporal import min_rule_set
from graph.temporal import now_utc
from graph.temporal import parse_graph_ts
from graph.temporal import stamp_once_set
from graph.temporal import temporal_feature_enabled
from graph.temporal import to_graph_ts

_log = logging.getLogger(__name__)

_PREVIEW_LEN = 80

_SHARED_ENTITY_LABEL = NodeLabel.SHARED_ENTITY

# Transfer-Cypher interpolation guards (entity-merge edge transfer): rel_type
# comes back from `type(r)` and property keys from `properties(r)` — both are
# graph-sourced, but guard anyway (same posture as the code-structure
# frozenset allowlist).
_SAFE_REL_TYPE = re.compile(r"^[A-Z_]+$")
_SAFE_PROP_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _truncate(text: str | None, max_len: int = MAX_TEXT_LENGTH) -> str:
    if not text:
        return ""
    return text[:max_len]


def _preview(text: str | None) -> str:
    if not text:
        return ""
    s = text[:_PREVIEW_LEN]
    return s + "…" if len(text) > _PREVIEW_LEN else s


def _entity_row_for_projection(store, entity_id: str, user_id: str) -> dict | None:
    """The ``entities`` row the projection labels, names and stamps from.

    The stored row is the **label and name authority** (LUM-967, LUM-1022): an
    ``ENTITY_CREATED`` event that left extraction before a kind change, rename
    or merge committed carries the old kind or name, and must not write it back.
    Returns ``None`` only when there is no row. **Raises** on a read failure — the
    authority fails closed, so ``project_entity`` stops before any graph write, the
    row stays stale and reconcile retries.
    """
    row = store.fetch_one(
        "SELECT name, memory_type, last_verified_at, entity_type, graph_projected_at, version "
        "FROM entities WHERE entity_id = %s AND user_id = %s",
        (entity_id, user_id),
    )
    return row or None


# Per-entity projection lock (LUM-967). FalkorDB serialises single queries, not
# the read-label → converge → MERGE *sequence*: two projectors of one entry (the
# graph service's webhook worker threads and the reconcile scheduler; in
# ``inprocess`` the hooks executor and the reconcile thread) could otherwise
# interleave as "A reads PERSON → B reads ORG, converges, MERGEs :Organisation →
# A MERGEs :Person", leaving two nodes — and the converge only moves labels, it
# cannot merge two nodes afterwards. Striped (bounded memory, no dict growth).
#
# Scope: ONE process. Core refuses ``WEB_CONCURRENCY > 1`` and the graph service
# runs a single uvicorn process; ``GRAPH_MODE`` selects exactly one of them as
# the writer. If the graph service ever runs several workers, this lock is not
# enough and needs a cross-process guard.
_ENTITY_PROJECTION_LOCKS: tuple[threading.Lock, ...] = tuple(threading.Lock() for _ in range(64))


def _entity_projection_lock(user_id: str, entity_id: str) -> threading.Lock:
    return _ENTITY_PROJECTION_LOCKS[hash((user_id, entity_id)) % len(_ENTITY_PROJECTION_LOCKS)]


def _entity_deleted(store, entity_id: str, user_id: str) -> bool:
    """Did a member delete this entry (LUM-966)? Reads the ``entity_deletions`` tombstone.

    Failure semantics: ``UndefinedTable`` (migration 084 not applied, so no delete
    can exist) → ``False``. Any other error → ``True`` with a WARNING: fail closed,
    skip the write — the entity row is already missing, so nothing is lost, while a
    wrongly *written* node for a deleted entry would be a privacy leak.
    """
    try:
        row = store.fetch_one(
            # SCOPE-EXEMPT: entity_deletions is an ids-only per-member tombstone table.
            "SELECT 1 AS x FROM entity_deletions WHERE entity_id = %s AND user_id = %s",
            (entity_id, user_id),
        )
    except Exception as exc:  # noqa: BLE001
        if getattr(exc, "pgcode", None) == "42P01" or type(exc).__name__ == "UndefinedTable":
            return False
        _log.warning(
            "Graph writer: tombstone lookup failed entity_id=%s (%s); skipping the write",
            entity_id,
            type(exc).__name__,
        )
        return True
    return row is not None


def _converge_entity_label(gs, *, entity_id: str, user_id: str, label: str) -> None:
    """Move an existing entity node onto ``label`` in place (LUM-967).

    ``create_node`` MERGEs on label + ``lumogis_id`` + ``user_id``, so projecting
    a kind-corrected entry under its new label would create a **second** node the
    orphan GC cannot see. This runs first and relabels the existing node
    (``REMOVE n:Old SET n:New``), which keeps ``id(n)`` and every edge (spiked on
    FalkorDB v4.18.1); the MERGE that follows then reuses it. Idempotent, and a
    no-op on a node already under ``label``.

    One label-scoped statement per *other* entity label (≤ 3 today), never one
    unlabelled ``MATCH (n)``: FalkorDB has no indexes here, so an unlabelled match
    scans every node (documents, sessions, notes). Labels come only from
    :attr:`NodeLabel.ENTITY_LABELS`; ids travel only as parameters. If projection
    time regresses, collapse these into one statement behind a cheap existence
    check. If LUM-533 adds labels the statement count grows with them.
    """
    if label not in NodeLabel.ENTITY_LABELS:
        raise ValueError(f"not an entity label: {label!r}")
    params = {"lid": entity_id, "uid": user_id}
    for other in NodeLabel.ENTITY_LABELS:
        if other == label:
            continue
        gs.query(
            f"MATCH (n:{other}) WHERE n.lumogis_id = $lid AND n.user_id = $uid "
            f"REMOVE n:{other} SET n:{label}",
            params,
        )


def _last_verified_at_graph_string(val: object) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        ts = val if val.tzinfo else val.replace(tzinfo=timezone.utc)
        return ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    s = str(val).strip()
    return s if s else None


# ---------------------------------------------------------------------------
# Shared projection helpers (called by hook handlers AND reconciliation)
# ---------------------------------------------------------------------------


def project_document(
    gs,
    *,
    file_path: str,
    file_type: str,
    user_id: str,
    ms=None,
) -> None:
    """Project a document row into FalkorDB and stamp graph_projected_at.

    Creates or merges the Document node.  Stamps file_index.graph_projected_at
    only after a successful write.  Raises on failure (caller decides to stamp
    or not).

    The node is always ``scope='personal'`` (LUM-961) and this function has no
    ``scope`` parameter on purpose: the Document node is keyed
    ``(file_path, user_id)``, which the shared ``file_index`` projection row also
    has, so a shared row must never be able to flip the personal node to
    ``shared``.  The reconcile arm only ever passes personal rows.
    """
    ext = file_type or os.path.splitext(file_path)[1].lstrip(".").lower() or "unknown"
    node_id = gs.create_node(
        labels=[NodeLabel.DOCUMENT],
        properties={
            "lumogis_id": file_path,
            "file_path": file_path,
            "file_type": ext,
            "user_id": user_id,
            "scope": PERSONAL_SCOPE,
            "ingested_at": _now_iso(),
        },
    )
    _log.debug(
        "Graph: Document node merged file_path=%r node_id=%s",
        _preview(file_path),
        node_id,
    )
    _stamp_graph_projected_at("file_index", "file_path", file_path, user_id, ms=ms)


def project_entity(
    gs,
    *,
    entity_id: str,
    entity_type: str,
    name: str,
    evidence_id: str,
    evidence_type: str,
    user_id: str,
    ms=None,
    is_staged: bool = False,
    update_cooccurrence: bool = True,
    converge_label: bool = True,
) -> None:
    """Project an entity row into FalkorDB and stamp graph_projected_at.

    Merges entity node, creates MENTIONS edge from evidence object, updates
    RELATES_TO co-occurrence edges.  Stamps entities.graph_projected_at only
    after all steps succeed.  Raises on failure.

    LUM-967: the stored row's ``entity_type`` (not the event's) labels the node,
    so a stale ``ENTITY_CREATED`` cannot undo a kind correction; the event kind
    is only the fallback when there is no row.  When ``converge_label`` is true
    and the row is stale (``graph_projected_at IS NULL``: new entries and
    kind-corrected ones) an existing node under another entity label is
    relabelled in place before the node is merged (:func:`_converge_entity_label`); a
    projected, unchanged entry pays nothing extra.  The row read, converge and
    merge run under a per-entity lock (:func:`_entity_projection_lock`).  The
    stamp only lands if the stored kind is still the one projected, so a kind
    change that commits mid-projection leaves the row stale for reconcile.
    A row-read failure raises before any graph write.

    LUM-1022: the stored row's ``name`` is written the same way, so a late
    ``ENTITY_CREATED`` carrying a pre-rename or pre-merge name cannot put it back
    on the node; the event name is only the fallback when there is no row or its
    name is empty.  This relies on every personal name writer bumping ``version``
    (and clearing ``graph_projected_at``): the version-guarded stamp then keeps
    the row stale when a rename commits mid-projection, and reconcile writes the
    new name.

    Staged entities (is_staged=True) are skipped entirely — no node, no edges,
    no graph_projected_at stamp.  The reconciliation cycle will project them
    once they are promoted to is_staged=FALSE.
    """
    if is_staged:
        _log.debug("Graph writer: skipping staged entity entity_id=%s (is_staged=True)", entity_id)
        return

    store = ms or config.get_metadata_store()
    with _entity_projection_lock(user_id, entity_id):
        row = _entity_row_for_projection(store, entity_id, user_id)
        if row is None and _entity_deleted(store, entity_id, user_id):
            # LUM-966: a late ENTITY_CREATED for an entry the member deleted. With
            # no row the fallback below would write the node the delete just
            # removed, so write nothing — no node, no edges, no stamp.
            _log.debug("Graph writer: skipping tombstoned entity entity_id=%s", entity_id)
            return
        mem = row or {}
        effective_type = mem.get("entity_type") or entity_type
        effective_name = mem.get("name") or name
        expect_version = mem.get("version")
        label = NodeLabel.for_entity_type(effective_type)
        if converge_label and row is not None and row.get("graph_projected_at") is None:
            _converge_entity_label(gs, entity_id=entity_id, user_id=user_id, label=label)
        props: dict[str, object] = {
            "lumogis_id": entity_id,
            "name": effective_name,
            "entity_type": effective_type,
            "user_id": user_id,
            # LUM-961: shared/system entity nodes are written only by
            # projection.project_entity_into_graph.
            "scope": PERSONAL_SCOPE,
        }
        mt = mem.get("memory_type")
        if isinstance(mt, str) and mt.strip():
            props["memory_type"] = mt.strip()
        lva_iso = _last_verified_at_graph_string(mem.get("last_verified_at"))
        if lva_iso:
            props["last_verified_at"] = lva_iso

        entity_node_id = gs.create_node(
            labels=[label],
            properties=props,
        )

    source_node_id = _ensure_source_node(gs, evidence_id, evidence_type, user_id)
    if source_node_id is not None:
        gs.create_edge(
            from_id=source_node_id,
            to_id=entity_node_id,
            rel_type=EdgeType.MENTIONS,
            properties={
                "evidence_id": evidence_id,
                "evidence_type": evidence_type,
                "timestamp": _now_iso(),
                "user_id": user_id,
            },
        )
        if temporal_feature_enabled():
            # LUM-104: guarded follow-up stamp — create_edge SETs every
            # property unconditionally on re-projection, so the once-only
            # temporal properties (min-rule valid_at, created_at, edge_uid)
            # must be applied in a separate coalesce-guarded MATCH.
            _stamp_temporal_on_merged_edge(
                gs,
                from_node_id=source_node_id,
                to_node_id=entity_node_id,
                evidence_id=evidence_id,
            )

    if update_cooccurrence:
        _update_cooccurrence_edges(gs, entity_id, user_id, evidence_id)

    _log.debug(
        "Graph: entity node merged entity_id=%s type=%s evidence_id=%r",
        entity_id,
        effective_type,
        _preview(evidence_id),
    )
    _stamp_graph_projected_at(
        "entities",
        "entity_id",
        entity_id,
        user_id,
        ms=ms,
        expect_entity_type=effective_type,
        expect_version=expect_version,
    )


def project_session(
    gs,
    *,
    session_id: str,
    summary: str,
    topics: list,
    entities: list,
    entity_ids: list | None = None,
    user_id: str,
    scope: str = PERSONAL_SCOPE,
    published_from: str | None = None,
    ms=None,
) -> None:
    """Project a session row into FalkorDB and stamp graph_projected_at.

    Merges Session node and creates DISCUSSED_IN edges to resolved entity
    nodes.  Stamps sessions.graph_projected_at only after success.  Raises
    on failure.  ``published_from`` is set on projection (shared/system)
    session nodes so purge can find them by source ID without a Postgres
    round-trip.

    ``scope`` is the row's scope (LUM-961): ``personal`` for the owner's own
    session, ``shared`` / ``system`` for a projection.  It is validated against
    ``published_from`` by :func:`graph.schema.node_scope` *before* any graph
    write, so an invalid combination raises ``ValueError`` and nothing is
    written.  The scope-less default is the live hook path (always personal).
    """
    node_scope(scope, published_from)
    props: dict = {
        "lumogis_id": session_id,
        "user_id": user_id,
        "scope": scope,
        "summary": _truncate(summary),
        "topics": topics,
        "created_at": _now_iso(),
    }
    if published_from is not None:
        props["published_from"] = published_from
    gs.create_node(
        labels=[NodeLabel.SESSION],
        properties=props,
    )

    resolved_ids: list[str] = entity_ids or []
    if not resolved_ids and entities:
        resolved_ids = _resolve_entity_names(entities, user_id)

    now = _now_iso()
    temporal_on = temporal_feature_enabled()
    for eid in resolved_ids:
        try:
            cypher = (
                "MATCH (e) WHERE e.lumogis_id = $eid AND e.user_id = $uid "
                f"MATCH (s:{NodeLabel.SESSION}) WHERE s.lumogis_id = $sid AND s.user_id = $uid "
                f"MERGE (e)-[r:{EdgeType.DISCUSSED_IN}]->(s) "
                "SET r.timestamp = $now, r.user_id = $uid"
            )
            params: dict = {"eid": eid, "sid": session_id, "uid": user_id, "now": now}
            if temporal_on:
                # LUM-104: additive temporal stamps (min-rule; fixed-format
                # to_graph_ts, never _now_iso()). Flag off → byte-identical.
                cypher += _TEMPORAL_MIN_RULE_SUFFIX
                params["ts"] = to_graph_ts(now_utc())
                params["edge_uid"] = uuid.uuid4().hex
            gs.query(cypher, params)
        except Exception:
            _log.exception(
                "Graph writer: DISCUSSED_IN edge failed entity_id=%s session_id=%s",
                eid,
                session_id,
            )

    _log.debug(
        "Graph: Session node merged session_id=%s discussed_in_count=%d",
        session_id,
        len(resolved_ids),
    )
    _stamp_graph_projected_at("sessions", "session_id", session_id, user_id, ms=ms)


def delete_session(
    gs,
    *,
    session_id: str,
    user_id: str,
) -> None:
    """Remove the personal Session node and incident edges; never delete Entity nodes.

    Edges are ``(Entity)-[:DISCUSSED_IN]->(Session)`` per ``project_session``;
    ``DETACH DELETE`` removes incident edges only.
    """
    if gs is None:
        return
    cypher = (
        f"MATCH (s:{NodeLabel.SESSION}) "
        "WHERE s.lumogis_id = $sid AND s.user_id = $uid "
        "DETACH DELETE s"
    )
    gs.query(cypher, {"sid": session_id, "uid": user_id})
    _log.debug("Graph: Session node deleted session_id=%s", session_id)


def delete_session_projections(
    gs,
    *,
    source_session_id: str,
) -> None:
    """Remove all published Session projection nodes for a personal session.

    Matches by ``published_from`` (stamped by :func:`project_session` for
    projection rows) so callers need no Postgres lookup of projection PKs.
    Never deletes Entity nodes — DETACH DELETE removes only Session nodes
    and their incident DISCUSSED_IN edges.
    """
    if gs is None:
        return
    cypher = f"MATCH (s:{NodeLabel.SESSION}) WHERE s.published_from = $src_id DETACH DELETE s"
    gs.query(cypher, {"src_id": source_session_id})
    _log.debug("Graph: Session projection nodes deleted src=%s", source_session_id)


def delete_document(
    gs,
    *,
    file_path: str,
    user_id: str,
) -> None:
    """Remove the personal Document node and incident MENTIONS edges; never delete Entity nodes."""
    if gs is None:
        return
    cypher = (
        f"MATCH (d:{NodeLabel.DOCUMENT}) "
        "WHERE d.lumogis_id = $fp AND d.user_id = $uid "
        "DETACH DELETE d"
    )
    gs.query(cypher, {"fp": file_path, "uid": user_id})
    _log.debug("Graph: Document node deleted file_path=%r", _preview(file_path))


def project_note(
    gs,
    *,
    note_id: str,
    user_id: str,
    scope: str = PERSONAL_SCOPE,
    published_from: str | None = None,
    ms=None,
) -> None:
    """Project a note row into FalkorDB and stamp graph_projected_at.

    Creates or merges the Note node only.  Entity extraction fires separate
    ENTITY_CREATED events; this helper does not re-run extraction.

    ``scope`` / ``published_from`` follow :func:`project_session` (LUM-961):
    validated first, ``published_from`` stored only on a projection node.
    """
    node_scope(scope, published_from)
    props: dict = {
        "lumogis_id": note_id,
        "user_id": user_id,
        "scope": scope,
        "source": "quick_capture",
        "created_at": _now_iso(),
    }
    if published_from is not None:
        # Unpublish removes this node through ``on_evidence_removed``, which finds it
        # by published_from (LUM-969). While it is published the owner sees the item
        # twice in a count of their nodes (personal node + projection node).
        props["published_from"] = published_from
    gs.create_node(labels=[NodeLabel.NOTE], properties=props)
    _log.debug("Graph: Note node merged note_id=%s", note_id)
    _stamp_graph_projected_at("notes", "note_id", note_id, user_id, ms=ms)


def project_audio(
    gs,
    *,
    audio_id: str,
    file_path: str,
    duration_seconds: float = 0.0,
    user_id: str,
    scope: str = PERSONAL_SCOPE,
    published_from: str | None = None,
    ms=None,
) -> None:
    """Project an audio memo row into FalkorDB and stamp graph_projected_at.

    Creates or merges the AudioMemo node only.  Entity extraction fires
    separate ENTITY_CREATED events; this helper does not re-run extraction.

    ``scope`` / ``published_from`` follow :func:`project_session` (LUM-961).
    The unpublish comment at :func:`project_note` applies here too.
    """
    node_scope(scope, published_from)
    props: dict = {
        "lumogis_id": audio_id,
        "file_path": file_path,
        "user_id": user_id,
        "scope": scope,
        "duration_seconds": duration_seconds,
        "created_at": _now_iso(),
    }
    if published_from is not None:
        props["published_from"] = published_from
    gs.create_node(labels=[NodeLabel.AUDIO_MEMO], properties=props)
    _log.debug(
        "Graph: AudioMemo node merged audio_id=%s file_path=%r",
        audio_id,
        _preview(file_path),
    )
    _stamp_graph_projected_at("audio_memos", "audio_id", audio_id, user_id, ms=ms)


def mark_entity_correction_on_graph(gs, *, entity_id: str, user_id: str) -> None:
    """Set FalkorDB entity node ``memory_type`` to ``correction`` when the node exists.

    Postgres remains authoritative for durable ``memory_type``; this is a projection
    seam for the LUM-114 placeholder path (feature-flagged). Idempotent SET.
    """
    cypher = (
        "MATCH (n {lumogis_id: $eid, user_id: $uid}) SET n.memory_type = $mt RETURN id(n) AS nid"
    )
    try:
        rows = gs.query(
            cypher,
            {"eid": str(entity_id), "uid": user_id, "mt": "correction"},
        )
    except Exception:
        _log.warning(
            "mark_entity_correction_on_graph: query failed entity_id=%s user_id=%s",
            entity_id,
            user_id,
            exc_info=True,
        )
        return
    if not rows:
        _log.warning(
            "mark_entity_correction_on_graph: no graph node matched entity_id=%s user_id=%s",
            entity_id,
            user_id,
        )


# ---------------------------------------------------------------------------
# Hook handlers (thin wrappers around projection helpers)
# ---------------------------------------------------------------------------


def on_document_ingested(*, file_path: str, chunk_count: int, user_id: str, **_kw) -> None:
    """Create/merge a Document node for the ingested file."""
    gs = config.get_graph_store()
    if gs is None:
        return
    try:
        project_document(gs, file_path=file_path, file_type="", user_id=user_id)
    except Exception:
        _log.exception(
            "Graph writer: DOCUMENT_INGESTED failed for file_path=%r",
            _preview(file_path),
        )


def on_entity_created(
    *,
    entity_id: str,
    name: str,
    entity_type: str,
    evidence_id: str,
    evidence_type: str,
    user_id: str,
    is_staged: bool = False,
    **_kw,
) -> None:
    """Upsert entity node, create MENTIONS edge from evidence object, update RELATES_TO.

    Staged entities (is_staged=True) are skipped entirely — project_entity returns
    immediately without writing to FalkorDB.
    """
    gs = config.get_graph_store()
    if gs is None:
        return
    try:
        project_entity(
            gs,
            entity_id=entity_id,
            entity_type=entity_type,
            name=name,
            evidence_id=evidence_id,
            evidence_type=evidence_type,
            user_id=user_id,
            is_staged=is_staged,
        )
    except Exception:
        _log.exception(
            "Graph writer: ENTITY_CREATED failed entity_id=%s type=%s",
            entity_id,
            entity_type,
        )


# --------------------------------------------------------------------------- #
# Shared entity node: one converge step (LUM-1083)
# --------------------------------------------------------------------------- #
# Postgres is the authority for "is this entry shared"; the shared ``:Entity`` node
# is a derived copy. Every writer of that node (the share event, the unshare event,
# the daily reconcile, the orphan sweep) goes through ``_converge_shared_entity_node``
# so a late event of either kind ends in the state the shared row dictates.

ConvergeOutcome = Literal["written", "kept", "removed", "absent", "failed"]


def _shared_entity_row(store, proj_entity_id: str, user_id: str, target_scope: str) -> dict | None:
    """The shared/system ``entities`` row a shared node mirrors (LUM-1083).

    ``None`` means "no **projectable** shared row": a shared row without
    ``published_from`` counts as absent, so its node (if any) is removed;
    ``reconcile_shared_entities`` never projects such a row, and nothing writes one
    today (``published_from`` is set by every projection and the FK cascades).
    **Raises** on a read failure, like :func:`_entity_row_for_projection`: the
    authority fails closed.
    """
    row = store.fetch_one(
        "SELECT name, entity_type, published_from::text AS published_from "
        "FROM entities WHERE entity_id = %s AND user_id = %s AND scope = %s "
        "AND published_from IS NOT NULL",
        (proj_entity_id, user_id, target_scope),
    )
    return row or None


def converge_shared_entity_node(
    *,
    user_id: str,
    proj_entity_id: str,
    target_scope: str = "shared",
    ms=None,
) -> ConvergeOutcome:
    """Make the shared node match its shared row, writing it when the row exists.

    The writer: used by the share event and the daily reconcile. Returns
    ``"written"``, ``"removed"``, ``"absent"`` or ``"failed"`` and never
    ``"kept"``. See :func:`_converge_shared_entity_node`.
    """
    return _converge_shared_entity_node(
        user_id=user_id,
        proj_entity_id=proj_entity_id,
        target_scope=target_scope,
        ms=ms,
        write=True,
    )


def teardown_shared_entity_node(
    *,
    user_id: str,
    proj_entity_id: str,
    target_scope: str = "shared",
    ms=None,
) -> ConvergeOutcome:
    """Remove the shared node when its row is gone; never write one.

    The remove-only form: used by the unshare event and the orphan cleanup, so
    ``GRAPH_MODE=inprocess`` gains no shared-node writer (ADR 158, LUM-603). Returns
    ``"kept"`` (row present, nothing done), ``"removed"``, ``"absent"`` or
    ``"failed"`` and never ``"written"``.
    """
    return _converge_shared_entity_node(
        user_id=user_id,
        proj_entity_id=proj_entity_id,
        target_scope=target_scope,
        ms=ms,
        write=False,
    )


def _converge_shared_entity_node(
    *,
    user_id: str,
    proj_entity_id: str,
    target_scope: str = "shared",
    ms=None,
    write: bool,
) -> ConvergeOutcome:
    """The one converge step, under the per-entity projection lock.

    Nothing inside the lock calls a function that takes it again (it is a
    non-reentrant ``threading.Lock``).

    1. Read the shared row; a read failure writes and deletes nothing.
    2. No row: delete the node (``"removed"`` / ``"absent"``).
       Row present and ``not write``: ``"kept"``.
    3. Row present: MERGE the node with the **row's** name, kind and
       ``published_from``. Even when that reports failure the node MERGE may have
       succeeded (the edge sweep can fail after it), so go on to the re-check.
    4. Re-check the row. Gone: delete what was written. A re-check that cannot
       read deletes the node too (fail closed: never leave a written node
       unverified) and clears ``graph_projected_at`` so reconcile re-projects a row
       that does exist. Residual, accepted: if that clear also fails, a
       still-shared entry's node stays absent until its row next changes.
    5. Stamp ``graph_projected_at`` guarded on the written name, kind and
       ``published_from`` (and only when the re-check still shows the same
       ``published_from``), so a rename or a merge that committed meanwhile, before
       or after the re-check, leaves the row stale for reconcile.
       ``"written"`` means the node was written and the stamp **attempted**.
    """
    import projection as shared_projection

    store = ms if ms is not None else config.get_metadata_store()
    with _entity_projection_lock(user_id, proj_entity_id):
        try:
            row = _shared_entity_row(store, proj_entity_id, user_id, target_scope)
        except Exception as exc:
            _log.warning(
                "Graph writer: shared row read failed proj=%s — %s",
                proj_entity_id,
                type(exc).__name__,
            )
            return "failed"

        if row is None:
            n = shared_projection.delete_shared_entity_node(
                proj_entity_id=proj_entity_id, user_id=user_id, target_scope=target_scope
            )
            if n is None:
                return "failed"
            return "removed" if n > 0 else "absent"
        if not write:
            return "kept"

        ok = shared_projection.project_entity_into_graph(
            src_entity_id=row["published_from"],
            proj_entity_id=proj_entity_id,
            target_scope=target_scope,
            actor_user_id=user_id,
            name=row["name"] or "",
            entity_type=row["entity_type"] or "",
        )

        try:
            again = _shared_entity_row(store, proj_entity_id, user_id, target_scope)
        except Exception as exc:
            _log.warning(
                "Graph writer: shared row re-check failed proj=%s — %s",
                proj_entity_id,
                type(exc).__name__,
            )
            shared_projection.delete_shared_entity_node(
                proj_entity_id=proj_entity_id, user_id=user_id, target_scope=target_scope
            )
            try:
                store.execute(
                    "UPDATE entities SET graph_projected_at = NULL "
                    "WHERE entity_id = %s AND user_id = %s",
                    (proj_entity_id, user_id),
                )
            except Exception:
                _log.warning(
                    "Graph writer: could not clear graph_projected_at proj=%s", proj_entity_id
                )
            return "failed"
        if again is None:
            n = shared_projection.delete_shared_entity_node(
                proj_entity_id=proj_entity_id, user_id=user_id, target_scope=target_scope
            )
            return "failed" if n is None else "removed"
        if not ok:
            return "failed"
        if again["published_from"] != row["published_from"]:
            # A merge re-pointed the row (and cleared its stamp) while the node was being
            # written: leave it stale so reconcile writes the new source.
            return "failed"

        _stamp_graph_projected_at(
            "entities",
            "entity_id",
            proj_entity_id,
            user_id,
            ms=store,
            expect_entity_type=row["entity_type"],
            expect_name=row["name"],
            expect_published_from=row["published_from"],
        )
        return "written"


def _ref_field(ref, key: str):
    """One field of a shared-entity ref, as a dict or an object.

    Refs arrive as plain dicts (webhook ``payload.model_dump()``); tolerate both
    mapping and attribute access defensively.
    """
    return ref.get(key) if isinstance(ref, dict) else getattr(ref, key, None)


def on_document_shared(
    *,
    file_path: str,
    user_id: str,
    entities: list,
    target_scope: str = "shared",
    **_kw,
) -> None:
    """Project a shared document's extracted entities into the shared graph (LUM-586).

    Consumes :attr:`models.webhook.WebhookEvent.DOCUMENT_SHARED`. For each ref the
    orchestrator already committed to Postgres+Qdrant, the node is made to match the
    **shared row** through :func:`converge_shared_entity_node`: the row's own name,
    kind and ``published_from`` are written, never the payload's (LUM-1083, which
    also closes the shared arm LUM-1022 left open). A row gone since the share was
    queued (an unshare, a purge) means the node is deleted and nothing is written, so
    a late event cannot bring an unshared name back. A per-ref failure is left
    unstamped and retried by ``reconcile_shared_entities``.
    """
    gs = config.get_graph_store()
    if gs is None:
        return

    ms = config.get_metadata_store()

    for ent in entities or []:
        src_id = _ref_field(ent, "src_entity_id")
        proj_id = _ref_field(ent, "proj_entity_id")
        if not src_id or not proj_id:
            continue
        # LUM-966: a source the member deleted since the share was queued. NOTE:
        # DOCUMENT_SHARED has no in-process handler, so this guard runs in
        # GRAPH_MODE=service only.
        if _entity_deleted(ms, str(src_id), user_id):
            continue
        try:
            converge_shared_entity_node(
                user_id=user_id,
                proj_entity_id=str(proj_id),
                target_scope=target_scope,
                ms=ms,
            )
        except Exception:
            _log.exception("Graph writer: DOCUMENT_SHARED projection failed proj=%s", proj_id)


def on_entity_unshared(
    *,
    user_id: str,
    refs: list,
    target_scope: str = "shared",
    **_kw,
) -> None:
    """Take unshared entries' shared nodes out of the graph (LUM-1083).

    Consumes :attr:`models.webhook.WebhookEvent.ENTITY_UNSHARED`, fired after the
    shared Postgres row was deleted and committed. Per ref it calls
    :func:`teardown_shared_entity_node`: the shared row is re-read under the
    per-entity lock and the node is deleted only when no row exists.

    Remove-only, not a plain delete: a re-share between the unshare and this event
    must keep its node (the row is re-read). Remove-only, not a write: shared-node
    writes stay with the share event and the reconcile (ADR 158, LUM-603), which is
    also why this handler may be registered in ``GRAPH_MODE=inprocess``. A forged or
    replayed event can therefore only remove a node whose row is gone.

    No in-handler retry on a failed row read: a sleep would hold one of the webhook
    worker threads; the hourly shared-only orphan sweep is the retry. Never raises.
    """
    gs = config.get_graph_store()
    if gs is None:
        return
    ms = config.get_metadata_store()

    for ref in refs or []:
        proj_id = _ref_field(ref, "proj_entity_id")
        if not proj_id:
            continue
        try:
            teardown_shared_entity_node(
                user_id=user_id,
                proj_entity_id=str(proj_id),
                target_scope=target_scope,
                ms=ms,
            )
        except Exception:
            _log.exception("Graph writer: ENTITY_UNSHARED teardown failed proj=%s", proj_id)


def on_evidence_removed(*, user_id: str, refs: list, **_kw) -> None:
    """Take deleted or unshared items' nodes out of the graph (LUM-969, ADR 412).

    Consumes :attr:`models.webhook.WebhookEvent.EVIDENCE_REMOVED`, fired after the
    delete or unshare committed. Remove-only: the rows are read again and a node
    with a row is kept, so a late, repeated or forged event cannot remove a live
    item (and it may be registered in ``GRAPH_MODE=inprocess``, ADR 158). The
    hourly pass is the retry. Never raises.
    """
    try:
        gs = config.get_graph_store()
        if gs is None:
            return
        ms = config.get_metadata_store()
    except Exception as exc:
        _log.warning("Graph writer: EVIDENCE_REMOVED failed error=%s", type(exc).__name__)
        return
    for ref in refs or []:
        kind, item_id = _ref_field(ref, "evidence_type"), _ref_field(ref, "evidence_id")
        if not kind or not item_id:
            continue
        try:
            evidence_cleanup.remove_if_gone(
                gs, ms, evidence_type=str(kind), evidence_id=str(item_id), user_id=user_id
            )
        except Exception as exc:
            # Type only: the message can carry a file path.
            _log.warning(
                "Graph writer: EVIDENCE_REMOVED failed kind=%s error=%s", kind, type(exc).__name__
            )


def on_session_ended(
    *,
    session_id: str,
    summary: str,
    topics: list,
    entities: list,
    entity_ids: list | None = None,
    user_id: str = "default",
    **_kw,
) -> None:
    """Create Session node and DISCUSSED_IN edges to resolved entity nodes."""
    gs = config.get_graph_store()
    if gs is None:
        return
    try:
        project_session(
            gs,
            session_id=session_id,
            summary=summary,
            topics=topics,
            entities=entities,
            entity_ids=entity_ids,
            user_id=user_id,
        )
        # A chat deleted meanwhile leaves no summary, whichever event came first.
        evidence_cleanup.remove_if_gone(
            gs,
            config.get_metadata_store(),
            evidence_type="SESSION",
            evidence_id=session_id,
            user_id=user_id,
        )
    except Exception:
        _log.exception("Graph writer: SESSION_ENDED failed session_id=%s", session_id)


def on_note_captured(*, note_id: str, user_id: str, **_kw) -> None:
    """Create a Note node. Entity extraction fires separate ENTITY_CREATED events."""
    gs = config.get_graph_store()
    if gs is None:
        return
    try:
        project_note(gs, note_id=note_id, user_id=user_id)
    except Exception:
        _log.exception("Graph writer: NOTE_CAPTURED failed note_id=%s", note_id)


def on_audio_transcribed(
    *, audio_id: str, file_path: str, duration_seconds: float = 0.0, user_id: str, **_kw
) -> None:
    """Create an AudioMemo node. Entity extraction fires separate ENTITY_CREATED events."""
    gs = config.get_graph_store()
    if gs is None:
        return
    try:
        project_audio(
            gs,
            audio_id=audio_id,
            file_path=file_path,
            duration_seconds=duration_seconds,
            user_id=user_id,
        )
    except Exception:
        _log.exception("Graph writer: AUDIO_TRANSCRIBED failed audio_id=%s", audio_id)


def on_feedback_received(
    *,
    item_type: str,
    item_id: str,
    positive: bool | None = None,
    user_id: str = "default",
    **_kw: object,
) -> None:
    """LUM-124 placeholder: negative explicit feedback on an entity → graph ``correction`` flag."""
    del _kw
    if not config.get_memory_correction_placeholder_enabled():
        return
    if item_type != "entity" or not item_id:
        return
    if positive is not False:
        return
    gs = config.get_graph_store()
    if gs is None:
        return
    try:
        mark_entity_correction_on_graph(gs, entity_id=item_id, user_id=user_id)
    except Exception:
        _log.warning(
            "on_feedback_received: mark_entity_correction_on_graph failed entity_id=%s",
            item_id,
            exc_info=True,
        )


# ---------------------------------------------------------------------------
# ENTITY_MERGED
# ---------------------------------------------------------------------------


def on_entity_merged(*, winner_id: str, loser_id: str, user_id: str, **_kw) -> None:
    """Transfer edges from loser node to winner node (deduplicating), then delete loser.

    The transfer keeps the larger of two co-occurrence counts; the recount after it
    raises them to the shared evidence Postgres now has for the winner (LUM-569).

    The loser node is deleted only once every edge has moved. Otherwise it stays, and
    the daily orphan GC finishes the merge from its ``entity_merges`` record.
    """
    gs = config.get_graph_store()
    if gs is None:
        return

    try:
        if not _transfer_all_edges(gs, winner_id, loser_id, user_id):
            return

        cypher = (
            "MATCH (loser) WHERE loser.lumogis_id = $loser_id AND loser.user_id = $uid "
            "DETACH DELETE loser"
        )
        gs.query(cypher, {"loser_id": loser_id, "uid": user_id})
        _update_cooccurrence_edges(gs, winner_id, user_id, None)
        _log.info(
            "Graph: entity merge complete winner=%s loser=%s (deleted)",
            winner_id,
            loser_id,
        )
    except Exception:
        _log.exception(
            "Graph writer: ENTITY_MERGED failed winner=%s loser=%s",
            winner_id,
            loser_id,
        )


def on_entity_deleted(*, entity_id: str, user_id: str, projection_ids=(), **_kw) -> None:
    """Remove a deleted entry's node and its household copy's node (LUM-966).

    Consumes :attr:`models.webhook.WebhookEvent.ENTITY_DELETED`. The Postgres rows
    are already gone and ``entity_deletions`` holds the tombstone. For each label
    in :attr:`NodeLabel.ENTITY_LABELS` it deletes the personal node by
    ``lumogis_id`` + ``user_id`` (never one unlabelled ``MATCH (n)``: FalkorDB has
    no indexes here, so that would scan every node), then the shared ``:Entity``
    nodes (``lumogis_id`` in the projection ids, or ``published_from`` the source),
    then stamps ``graph_cleared_at``. Any failure is logged and leaves the stamp
    unset, so the sweep re-fires. Idempotent: DETACH DELETE on a missing node is a
    no-op. Labels come only from constants; ids travel only as parameters. One
    label-scoped scan per label per delete is fine at household scale.

    This runs under the per-entity projection lock, so it cannot interleave with
    the node read/converge/create part of a concurrent :func:`project_entity` of
    the same entry. The lock does **not** cover ``project_entity``'s MENTIONS /
    co-occurrence edge writes, which run after it is released and address nodes by
    internal id; an edge write racing this delete can fail or, in the worst case,
    touch a reused id. Not closed here: the window is one projection's edge loop,
    and the orphan GC (``reconcile.garbage_collect_orphan_nodes``) re-checks user,
    id and label.
    """
    gs = config.get_graph_store()
    if gs is None:
        return
    try:
        with _entity_projection_lock(user_id, entity_id):
            params = {"lid": entity_id, "uid": user_id}
            for label in NodeLabel.ENTITY_LABELS:
                gs.query(
                    f"MATCH (n:{label}) WHERE n.lumogis_id = $lid AND n.user_id = $uid "
                    "DETACH DELETE n",
                    params,
                )
            gs.query(
                f"MATCH (n:{_SHARED_ENTITY_LABEL}) WHERE n.user_id = $uid "
                "AND (n.lumogis_id IN $pids OR n.published_from = $lid) DETACH DELETE n",
                {**params, "pids": [str(p) for p in (projection_ids or ())]},
            )
        config.get_metadata_store().execute(
            "UPDATE entity_deletions SET graph_cleared_at = NOW() "
            # SCOPE-EXEMPT: entity_deletions is an ids-only per-member tombstone table.
            "WHERE entity_id = %s AND user_id = %s",
            (entity_id, user_id),
        )
        _log.info("Graph: entity delete complete entity_id=%s", entity_id)
    except Exception:
        _log.exception("Graph writer: ENTITY_DELETED failed entity_id=%s", entity_id)


def on_entity_merged_unknown_loser(
    *,
    winner_id: str,
    loser_lumogis_id: str,
    user_id: str,
) -> bool:
    """Reconciliation-only variant of `on_entity_merged` for orphan FalkorDB nodes.

    Used by `reconcile.garbage_collect_orphan_nodes()` when an `ENTITY_MERGED`
    webhook was lost: Core's `services/entity_merge.py:apply_merge` has
    already DELETEd the loser row from Postgres (so we cannot recover the
    loser PG id), but a FalkorDB node with `lumogis_id=loser_lumogis_id`
    still exists because the projection step never ran.

    Behavior:
        - Same edge-transfer Cypher as `on_entity_merged`: any edges still
          pointing at the orphan are re-pointed at the winner before the
          orphan is deleted, so we do not lose evidence the live handler
          would have preserved.
        - Skips the loser-row Postgres DELETE step (the row is already gone).
        - Idempotent: re-running on a graph with no matching loser node is a
          no-op because `_transfer_*_edges` and the DETACH DELETE all run
          via `MATCH ... WHERE` clauses that simply find no rows.
        - Returns True once the loser is gone; False when an edge could not be
          moved, in which case the loser node is kept for the next pass.

    See the lumogis-graph extraction plan §"Webhook-loss recovery: per-event
    reconciliation mapping" for why this exists.
    """
    gs = config.get_graph_store()
    if gs is None:
        return False

    try:
        if not _transfer_all_edges(gs, winner_id, loser_lumogis_id, user_id):
            return False

        cypher = (
            "MATCH (loser) WHERE loser.lumogis_id = $loser_id AND loser.user_id = $uid "
            "DETACH DELETE loser"
        )
        gs.query(cypher, {"loser_id": loser_lumogis_id, "uid": user_id})
        _update_cooccurrence_edges(gs, winner_id, user_id, None)
        _log.info(
            "Graph: orphan-node GC complete winner=%s loser_lumogis_id=%s (deleted)",
            winner_id,
            loser_lumogis_id,
        )
        return True
    except Exception:
        _log.exception(
            "Graph writer: orphan-node GC failed winner=%s loser_lumogis_id=%s",
            winner_id,
            loser_lumogis_id,
        )
        return False


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

# LUM-104 temporal SET suffixes — appended to write Cypher ONLY when
# LUMOGIS_FF_TEMPORAL_KG is on (flag off ⇒ byte-identical strings, pinned by
# test). Timestamps bind $ts via graph.temporal.to_graph_ts (fixed-format
# UTC); $edge_uid is an app-side uuid4 per edge write, coalesce-guarded so an
# existing uid is never overwritten.

# Min-rule (MENTIONS / DISCUSSED_IN): the fragments come from graph.temporal, the
# one source of them (LUM-569).
_TEMPORAL_MIN_RULE_SUFFIX = ", " + min_rule_set("$ts", "$edge_uid")

# RELATES_TO recurrence rule R1: an invalidated pair that GENUINELY co-occurs
# again is a NEW validity interval — valid_at rewrites FORWARD to the episode
# time and invalid_at is removed (SET ... = NULL drops the property; the prior
# interval's history lives in SUPERSEDES). Replay guard (verify-plan fix): the
# projection layer is deliberately replayable (webhook redelivery, the daily
# reconcile re-projecting stale entities), and a replay of an episode OLDER
# than the invalidation must NOT count as recurrence — otherwise every
# reconcile pass would resurrect superseded facts. $ev_ts is the episode's
# original recording time (entity_relations.created_at, app-side normalised);
# R1 fires only when the invalidation predates it (r.invalid_at < $ev_ts).
# The CASEs read r.invalid_at before the reset (SET items apply left-to-right).
# contradiction_count is strictly increment-only: R1 does NOT reset it
# (LUM-369's stability signal).
_TEMPORAL_RELATES_TO_SUFFIX = (
    ", "
    "    r.valid_at = CASE "
    "WHEN r.invalid_at IS NOT NULL AND r.invalid_at < $ev_ts THEN $ev_ts "
    "WHEN r.invalid_at IS NOT NULL THEN r.valid_at "
    "WHEN r.valid_at IS NULL THEN $ts ELSE r.valid_at END, "
    + stamp_once_set("$ts", "$edge_uid")
    + ", "
    "    r.invalid_at = CASE "
    "WHEN r.invalid_at IS NOT NULL AND r.invalid_at < $ev_ts THEN NULL "
    "ELSE r.invalid_at END"
)


def _evidence_recorded_ts(ms, evidence_id: str, user_id: str) -> str:
    """Fixed-format timestamp of when this episode was first recorded.

    Reads the earliest entity_relations.created_at for the evidence — stable
    across replays (webhook redelivery, reconcile re-projection), which is
    what makes the R1 replay guard sound. Falls back to now (treat as new)
    when the row is missing or unparseable.
    """
    try:
        row = ms.fetch_one(
            "SELECT min(created_at) AS created_at FROM entity_relations "
            "WHERE evidence_id = %s AND user_id = %s",
            (evidence_id, user_id),
        )
        val = (row or {}).get("created_at")
        if val is not None:
            return to_graph_ts(parse_graph_ts(str(val)))
    except Exception:
        _log.warning("Graph writer: evidence timestamp lookup failed", exc_info=True)
    return to_graph_ts(now_utc())


def _stamp_temporal_on_merged_edge(
    gs, *, from_node_id: str, to_node_id: str, evidence_id: str
) -> None:
    """Apply the temporal min-rule to a just-MERGE'd MENTIONS edge.

    MATCH-only (never MERGE): targets the single edge by endpoint internal
    ids + evidence_id, so re-projections cannot advance valid_at or rotate
    edge_uid. Never raises — a stamp failure degrades to the pre-temporal
    edge shape and the reconcile/backfill pass repairs it.
    """
    try:
        gs.query(
            f"MATCH (a)-[r:{EdgeType.MENTIONS} {{evidence_id: $eid}}]->(b) "
            "WHERE id(a) = $aid AND id(b) = $bid "
            "SET " + min_rule_set("$ts", "$edge_uid"),
            {
                "eid": evidence_id,
                "aid": int(from_node_id),
                "bid": int(to_node_id),
                "ts": to_graph_ts(now_utc()),
                "edge_uid": uuid.uuid4().hex,
            },
        )
    except Exception:
        _log.exception(
            "Graph writer: temporal stamp failed evidence_id=%r",
            _preview(evidence_id),
        )


def _ensure_source_node(gs, evidence_id: str, evidence_type: str, user_id: str) -> str | None:
    """Return the internal node ID of the source information-object node.

    Creates a stub node if the source does not yet exist in the graph.
    Returns None if the evidence_type is unknown.

    The stub is ``scope='personal'`` (LUM-961).  ``create_node`` SETs ``scope``
    on an existing node with the same ``(lumogis_id, user_id)``, so
    ``evidence_id`` must be a personal row id, never a shared/system projection
    id.  True today: entity extraction fires only from personal capture,
    ingest and session paths, and publish (``orchestrator/services/projection.py``)
    fires no extraction hook.
    """
    label = EVIDENCE_TYPE_LABEL_MAP.get(evidence_type.upper())
    if label is None:
        _log.warning(
            "Graph writer: unknown evidence_type=%r for evidence_id=%r — no source node created",
            evidence_type,
            _preview(evidence_id),
        )
        return None

    props: dict = {
        "lumogis_id": evidence_id,
        "user_id": user_id,
        "scope": PERSONAL_SCOPE,
    }
    if label == NodeLabel.DOCUMENT:
        props["file_path"] = evidence_id

    return gs.create_node(labels=[label], properties=props)


def _cooccurrence_siblings(
    ms, entity_id: str, user_id: str, evidence_id: str | None = None
) -> tuple[list[dict], bool]:
    """The entities that share evidence with ``entity_id``, with their shared counts.

    Returns ``(rows, capped)``: ``rows`` are ``{sibling_id, shared, last_shared_at}``
    (strongest pairs first, ties by id, at most MAX_COOCCURRENCE_PAIRS) and
    ``capped`` is true when the cap was hit, so the list may be incomplete.
    Raises whatever the store raises. Shared by :func:`_update_cooccurrence_edges`
    and the reconcile prune (LUM-965), which must agree on what "co-occurs" means.
    """
    max_pairs = config.get_graph_max_cooccurrence_pairs()
    sql = (
        "SELECT b.source_id AS sibling_id, count(DISTINCT b.evidence_id) AS shared, "
        "       max(least(a.created_at, b.created_at)) AS last_shared_at "
        "FROM entity_relations a "
        "JOIN entity_relations b ON b.evidence_id = a.evidence_id AND b.user_id = a.user_id "
        "JOIN entities e ON e.entity_id = b.source_id "
        "WHERE a.source_id = %s AND a.user_id = %s AND b.source_id <> %s "
        "  AND (e.is_staged IS NOT TRUE) "
    )
    params: tuple = (entity_id, user_id, entity_id)
    if evidence_id is not None:
        sql += (
            "  AND b.source_id IN (SELECT DISTINCT source_id FROM entity_relations "
            "                      WHERE evidence_id = %s AND user_id = %s AND source_id <> %s) "
        )
        params += (evidence_id, user_id, entity_id)
    # Deterministic under the pair cap: keep the strongest pairs, ties by id.
    sql += "GROUP BY b.source_id ORDER BY shared DESC, b.source_id LIMIT %s"
    params += (max_pairs,)
    rows = ms.fetch_all(sql, params)
    return rows, len(rows) >= max_pairs


def _update_cooccurrence_edges(gs, entity_id: str, user_id: str, evidence_id: str | None) -> None:
    """Write RELATES_TO co_occurrence_count = distinct shared evidence (LUM-952).

    The count for a pair is the number of distinct ``evidence_id`` values both
    entities have in ``entity_relations`` (same user, sibling not staged). It is
    recomputed from Postgres, never incremented, so webhook redelivery,
    reconcile replays and two-sided projection of the same evidence all leave it
    unchanged.

    The write is MONOTONE: it only raises the stored value. Projections run on a
    4-worker pool (``webhook_queue.py``), and two of them can read Postgres at
    different moments; a plain SET would let the older, lower snapshot win.
    Lowering an inflated edge, or removing one with no shared source left, is
    ``graph.reconcile.recount_cooccurrence``'s job, which the daily pass runs.

    ``evidence_id`` given (webhook path): siblings are the entities co-mentioned
    in that evidence. ``None`` (reconcile, once per entity): siblings are every
    entity sharing any evidence with this one. Canonical direction is lower
    lumogis_id → higher (lexicographic); at most MAX_COOCCURRENCE_PAIRS pairs.
    """
    ms = config.get_metadata_store()
    max_pairs = config.get_graph_max_cooccurrence_pairs()
    try:
        siblings, _capped = _cooccurrence_siblings(ms, entity_id, user_id, evidence_id)
    except Exception:
        _log.exception(
            "Graph writer: failed to fetch co-occurring entities for entity_id=%s evidence_id=%r",
            entity_id,
            _preview(evidence_id) if evidence_id is not None else None,
        )
        return

    if len(siblings) >= max_pairs:
        _log.warning(
            "Graph writer: co-occurrence pair cap (%d) hit for entity_id=%s evidence_id=%r — "
            "some RELATES_TO edges may be missing",
            max_pairs,
            entity_id,
            _preview(evidence_id) if evidence_id is not None else None,
        )

    now = _now_iso()
    temporal_on = temporal_feature_enabled()
    ev_ts = (
        _evidence_recorded_ts(ms, evidence_id, user_id)
        if temporal_on and evidence_id is not None
        else None
    )
    for row in siblings:
        sibling_id: str = str(row["sibling_id"])
        count = int(row["shared"])
        a_id, b_id = (entity_id, sibling_id) if entity_id < sibling_id else (sibling_id, entity_id)
        try:
            cypher = (
                "MATCH (a) WHERE a.lumogis_id = $a_id AND a.user_id = $uid "
                "MATCH (b) WHERE b.lumogis_id = $b_id AND b.user_id = $uid "
                "MERGE (a)-[r:RELATES_TO]->(b) "
                "SET r.co_occurrence_count = CASE "
                "WHEN coalesce(r.co_occurrence_count, 0) < $count THEN $count "
                "ELSE r.co_occurrence_count END, "
                "    r.last_seen_at = $now, "
                "    r.user_id = $uid"
            )
            params_c: dict = {
                "a_id": a_id,
                "b_id": b_id,
                "uid": user_id,
                "now": now,
                "count": count,
            }
            if temporal_on:
                # LUM-104: temporal stamps + rule R1 with replay guard
                # (see suffix docstring).
                cypher += _TEMPORAL_RELATES_TO_SUFFIX
                params_c["ts"] = to_graph_ts(now_utc())
                # The R1 replay guard revives an invalidated edge only for
                # evidence recorded after the invalidation. On the reconcile
                # path (no single evidence) use the pair's latest shared
                # evidence time; never "now", which would revive every
                # invalidated edge on every pass.
                if ev_ts is not None:
                    params_c["ev_ts"] = ev_ts
                elif row.get("last_shared_at") is not None:
                    params_c["ev_ts"] = to_graph_ts(row["last_shared_at"])
                else:
                    params_c["ev_ts"] = ""
                params_c["edge_uid"] = uuid.uuid4().hex
            gs.query(cypher, params_c)
        except Exception:
            _log.exception("Graph writer: RELATES_TO update failed a=%s b=%s", a_id, b_id)


def _resolve_entity_names(names: list[str], user_id: str) -> list[str]:
    """Fallback: resolve entity names to entity_ids via Postgres (case-insensitive)."""
    if not names:
        return []
    ms = config.get_metadata_store()
    ids: list[str] = []
    for name in names:
        try:
            # SCOPE-EXEMPT: write-side projection helper resolving the user's
            # own personal entity names → ids before merging into FalkorDB.
            # Per plan §2.11 projection writes operate on personal-scope rows
            # only; narrowed with `AND scope = 'personal'`.
            row = ms.fetch_one(
                "SELECT entity_id FROM entities "
                # SCOPE-EXEMPT: personal-only name→id lookup (see comment above).
                "WHERE user_id = %s AND scope = 'personal' "
                "  AND lower(name) = lower(%s)",
                (user_id, name),
            )
            if row:
                ids.append(row["entity_id"])
        except Exception:
            _log.exception("Graph writer: name→id fallback failed (entity name omitted)")
    return ids


def _ts_pick(loser_val: object, existing_val: object, *, latest: bool) -> object:
    """Pick the earlier/later of two timestamp strings, preserving originals.

    Values may mix the fixed graph format and legacy bare isoformat, so
    lexicographic comparison is unsafe — parse through parse_graph_ts and
    return the ORIGINAL string of whichever side wins (never reformats
    non-temporal properties like last_seen_at). Unparseable values fall back
    to the existing/winner side.
    """
    if not loser_val:
        return existing_val
    if not existing_val:
        return loser_val
    try:
        p_loser = parse_graph_ts(str(loser_val))
        p_existing = parse_graph_ts(str(existing_val))
    except (ValueError, TypeError):
        return existing_val
    if latest:
        return loser_val if p_loser >= p_existing else existing_val
    return loser_val if p_loser <= p_existing else existing_val


def _reconcile_pair_props(loser: dict, existing: dict) -> dict:
    """Merge a loser edge's properties into the winner's edge for the same pair.

    LUM-104 collision semantics: keep the earliest valid_at/created_at, keep
    invalid_at only if BOTH edges carried it (any valid interval wins — mirrors
    rule R1's recurrence semantics), keep the winner-side edge_uid, keep the later
    last_seen_at/timestamp (original string). contradiction_count is
    increment-only history — keep the max, never reset. co_occurrence_count is a
    count of distinct shared evidence (LUM-952), so two of them cannot be added:
    keep the larger, a lower bound that the recount after the merge raises
    (LUM-569). Untracked keys (e.g. edge_quality): winner side wins.
    """
    final = {**loser, **existing}
    for key, latest in (
        ("valid_at", False),
        ("created_at", False),
        ("last_seen_at", True),
        ("timestamp", True),
    ):
        picked = _ts_pick(loser.get(key), existing.get(key), latest=latest)
        if picked is not None:
            final[key] = picked
    if loser.get("invalid_at") and existing.get("invalid_at"):
        final["invalid_at"] = _ts_pick(loser["invalid_at"], existing["invalid_at"], latest=True)
    else:
        final.pop("invalid_at", None)
    for key in ("co_occurrence_count", "contradiction_count"):
        if key in final:
            final[key] = max(int(loser.get(key) or 0), int(existing.get(key) or 0))
    return final


def _merge_pair_edge(
    gs, *, from_nid: int, to_nid: int, rel_type: str, loser_props: dict, user_id: str
) -> None:
    """Transfer one loser edge whose identity is (start, type, end).

    Every edge type without an ``evidence_id`` is MERGE'd by pair where it is
    written: RELATES_TO, DISCUSSED_IN and the typed entity edges. Deduplicating
    those on ``r.evidence_id`` never matches (``null = null`` is NULL in Cypher), so
    a CREATE would leave TWO edges for one pair, breaking the one-edge-one-interval
    invariant that edge_uid targeting, the min-rule and R1 depend on (LUM-569).

    The read has no ``user_id`` filter on the edge: it must see exactly the edge the
    MERGE will match, or an edge from before edges carried ``user_id`` would be
    overwritten by the loser's properties instead of reconciled.
    """
    ends = {"from_nid": from_nid, "to_nid": to_nid}
    final = dict(loser_props)
    for row in gs.query(
        f"MATCH (a)-[r:{rel_type}]->(b) WHERE id(a) = $from_nid AND id(b) = $to_nid "
        "RETURN properties(r) AS props",
        ends,
    ):
        final = _reconcile_pair_props(final, dict(row.get("props") or {}))
    final["user_id"] = user_id
    # Set or REMOVED (SET ... = NULL drops the property), so a dropped interval
    # cannot linger on the merged edge.
    final.setdefault("invalid_at", None)
    names, params = _safe_props(final, reserved=ends)
    gs.query(
        "MATCH (a) WHERE id(a) = $from_nid MATCH (b) WHERE id(b) = $to_nid "
        f"MERGE (a)-[r:{rel_type}]->(b) SET " + ", ".join(f"r.{n} = ${n}" for n in names),
        {**params, **ends},
    )


def _create_evidence_edge(
    gs, *, from_nid: int, to_nid: int, rel_type: str, props: dict, user_id: str
) -> None:
    """Transfer one loser edge keyed by ``evidence_id`` (MENTIONS), unless it exists.

    Carries the loser edge's FULL property map (LUM-104): dropping invalid_at would
    resurrect a superseded fact as valid, and dropping edge_uid would orphan
    SUPERSEDES pointers.
    """
    ends = {"from_nid": from_nid, "to_nid": to_nid}
    exists = gs.query(
        f"MATCH (a)-[r:{rel_type}]->(b) WHERE id(a) = $from_nid AND id(b) = $to_nid "
        "AND r.evidence_id = $evidence_id RETURN count(r) AS cnt",
        {**ends, "evidence_id": props["evidence_id"]},
    )
    if exists and exists[0].get("cnt", 0) > 0:
        return
    final = {"timestamp": _now_iso(), "user_id": user_id, **props}
    names, params = _safe_props(final, reserved=ends)
    gs.query(
        "MATCH (a) WHERE id(a) = $from_nid MATCH (b) WHERE id(b) = $to_nid "
        f"CREATE (a)-[:{rel_type} {{{', '.join(f'{n}: ${n}' for n in names)}}}]->(b)",
        {**params, **ends},
    )


def _safe_props(props: dict, *, reserved) -> tuple[list[str], dict]:
    """The property names safe to interpolate, and their parameters.

    ``reserved`` are the query's own parameter names: a graph-sourced property key
    must never clobber them (parameter-namespace injection).
    """
    names = [k for k in props if k not in reserved and _SAFE_PROP_KEY.match(str(k))]
    if len(names) != len(props):
        _log.warning("Graph writer: unsafe property key on edge transfer — skipped key")
    return names, {k: props[k] for k in names}


def _transfer_edges(gs, winner_id: str, loser_id: str, user_id: str, *, outgoing: bool) -> int:
    """Move the loser's edges in one direction to the winner, without duplicates.

    Returns how many edges should have moved but did not. Repeating the call is safe:
    an edge that already moved is merged into itself.

    Nodes are addressed by internal id. ``lumogis_id`` alone is not unique (a
    Document's is its file path, which two members can share), so matching the far
    end by it could attach the winner to another member's document.

    Data from before every write stamped ``user_id`` (LUM-569, pinned by test):
      * far end without ``user_id``: the edge is kept. The loser's own edge names
        that exact node, so there is nothing to guess.
      * far end owned by someone else: dropped with a warning.
      * edge without ``user_id``: kept and stamped with the member's id.
      * winner without a node of this member: nothing is moved, with a warning, and
        every edge counts as not moved. The reconcile creates the node.
    """
    pattern = "(loser)-[r]->(other)" if outgoing else "(loser)<-[r]-(other)"
    rows = gs.query(
        f"MATCH {pattern} WHERE loser.lumogis_id = $loser_id "
        "RETURN type(r) AS rel_type, id(other) AS other_nid, other.lumogis_id AS other_id, "
        "other.user_id AS other_uid, properties(r) AS props",
        {"loser_id": loser_id},
    )
    if not rows:
        return 0
    winner = gs.query(
        "MATCH (w) WHERE w.lumogis_id = $winner_id AND w.user_id = $uid "
        "RETURN id(w) AS nid ORDER BY nid LIMIT 1",
        {"winner_id": winner_id, "uid": user_id},
    )
    if not winner:
        _log.warning(
            "Graph writer: merge winner=%s has no node — %d edge(s) of loser=%s left to reconcile",
            winner_id,
            len(rows),
            loser_id,
        )
        return len(rows)
    winner_nid = winner[0]["nid"]
    failed = 0
    for row in rows:
        rel_type = row.get("rel_type")
        other_id = row.get("other_id")
        if other_id in (winner_id, loser_id):
            # It would relate the winner to itself (Postgres archives these too).
            continue
        if row.get("other_uid") not in (None, user_id):
            _log.warning(
                "Graph writer: %s edge of loser=%s ends at another member's node — not moved",
                rel_type,
                loser_id,
            )
            continue
        if not rel_type or not _SAFE_REL_TYPE.match(str(rel_type)):
            _log.warning("Graph writer: unsafe rel_type on edge transfer — skipped")
            continue
        props = dict(row.get("props") or {})
        from_winner = outgoing
        if rel_type == EdgeType.RELATES_TO:
            if not other_id:
                continue
            # Stored lower → higher lumogis_id (ADR-038), whichever way it was read.
            from_winner = winner_id < other_id
        ends = (winner_nid, row["other_nid"])
        from_nid, to_nid = ends if from_winner else ends[::-1]
        try:
            if props.get("evidence_id") and rel_type != EdgeType.RELATES_TO:
                _create_evidence_edge(
                    gs,
                    from_nid=from_nid,
                    to_nid=to_nid,
                    rel_type=rel_type,
                    props=props,
                    user_id=user_id,
                )
            else:
                _merge_pair_edge(
                    gs,
                    from_nid=from_nid,
                    to_nid=to_nid,
                    rel_type=rel_type,
                    loser_props=props,
                    user_id=user_id,
                )
        except Exception:
            _log.exception(
                "Graph writer: edge transfer failed winner=%s other=%s rel=%s",
                winner_id,
                other_id,
                rel_type,
            )
            failed += 1
    return failed


def _transfer_outgoing_edges(gs, winner_id: str, loser_id: str, user_id: str) -> int:
    return _transfer_edges(gs, winner_id, loser_id, user_id, outgoing=True)


def _transfer_incoming_edges(gs, winner_id: str, loser_id: str, user_id: str) -> int:
    return _transfer_edges(gs, winner_id, loser_id, user_id, outgoing=False)


def _transfer_all_edges(gs, winner_id: str, loser_id: str, user_id: str) -> bool:
    """Move the loser's edges both ways; True when the loser node may be deleted."""
    failed = _transfer_outgoing_edges(gs, winner_id, loser_id, user_id)
    failed += _transfer_incoming_edges(gs, winner_id, loser_id, user_id)
    if failed:
        _log.error(
            "Graph writer: merge winner=%s loser=%s: %d edge(s) not moved — loser node kept, "
            "the daily orphan GC retries",
            winner_id,
            loser_id,
            failed,
        )
    return not failed


def _stamp_graph_projected_at(
    table: str,
    id_col: str,
    id_val: str,
    user_id: str,
    ms=None,
    *,
    expect_entity_type: str | None = None,
    expect_version: int | None = None,
    expect_name: str | None = None,
    expect_published_from: str | None = None,
) -> None:
    """UPDATE graph_projected_at = NOW() on the source Postgres row after a successful write.

    ``expect_entity_type`` (``entities`` only, LUM-967): stamp only while the
    stored kind is still the one that was projected, so a kind change that commits
    between the row read and this stamp leaves the row stale and reconcile
    re-projects it under the new kind. ``expect_version`` closes the change-and-
    change-back (ABA) case the kind check alone cannot see: every kind change bumps
    ``version``, so a projection that read the row before either change cannot stamp
    after both. ``expect_name`` (LUM-1083) is the same guard for a shared row, which
    never bumps ``version``: the stamp holds only while the stored name is the one
    that was written. ``expect_published_from`` (LUM-1083) keeps a merge that
    re-points the shared row after the converge's re-check from being stamped over:
    the row stays stale and reconcile writes the new source. Each guard is its own
    clause, appended in the order kind, version, name, source.
    """
    allowed_tables = {"entities", "file_index", "sessions", "notes", "audio_memos"}
    if table not in allowed_tables:
        _log.error("Graph writer: _stamp called with unexpected table=%r", table)
        return
    try:
        store = ms if ms is not None else config.get_metadata_store()
        sql = (
            f"UPDATE {table} SET graph_projected_at = NOW() "  # noqa: S608 (table is allowlisted)
            f"WHERE {id_col} = %s AND user_id = %s"
        )
        params: tuple = (id_val, user_id)
        if table == "entities":
            if expect_entity_type is not None:
                sql += " AND entity_type IS NOT DISTINCT FROM %s"
                params += (expect_entity_type,)
            if expect_version is not None:
                sql += " AND version = %s"
                params += (expect_version,)
            if expect_name is not None:
                sql += " AND name IS NOT DISTINCT FROM %s"
                params += (expect_name,)
            if expect_published_from is not None:
                sql += " AND published_from::text IS NOT DISTINCT FROM %s"
                params += (expect_published_from,)
        store.execute(sql, params)
    except Exception:
        _log.exception(
            "Graph writer: failed to stamp graph_projected_at on %s where %s=%r",
            table,
            id_col,
            id_val,
        )


# --------------------------------------------------------------------------- #
# Code-structure projection (LUM-301)
# --------------------------------------------------------------------------- #
# Graph-internal provenance tag for structure-ingested rows (NOT a Postgres
# evidence_type / MCP evidence kind). Mirrors codegraph.models.
_CODE_STRUCTURE_EVIDENCE_TYPE = "CODE_STRUCTURE"

# Cypher-charset allowlist (^[A-Z_]+$) — rel_type is interpolated into the MERGE
# (Cypher cannot bind a relationship type as a parameter), so this frozenset is
# the injection control, enforced before any Cypher runs.
_CODE_STRUCTURE_RELS = frozenset({"CALLS", "DEPENDS_ON", "IMPLEMENTS"})


def project_code_structure(
    gs,
    *,
    components,
    edges,
    bank: str,
    user_id: str,
    ingest_run_id: str,
) -> tuple[int, int]:
    """Project code-structure Component/Library nodes and structural edges.

    Nodes MERGE on ``(lumogis_id, user_id)`` via ``create_node``. Edges MERGE on
    ``(a, b, rel_type, evidence_id)`` matched by ``lumogis_id`` (entity↔entity,
    not the document→MENTIONS→entity provenance pattern). Run-level properties
    (``user_id``, ``bank``, ``ingest_run_id``, ``evidence_type``, ``timestamp``)
    are stamped here. Returns ``(nodes_written, edges_written)``.

    Call order: project all nodes first, then edges, so cross-file edge
    endpoints (both matched by lumogis_id) exist before the MERGE.
    """
    now = _now_iso()
    nodes_written = 0
    for c in components:
        props = {k: v for k, v in (c.props or {}).items() if v is not None}
        props.update(
            {
                "lumogis_id": c.lumogis_id,
                "user_id": user_id,
                "bank": bank,
                "ingest_run_id": ingest_run_id,
                "evidence_type": _CODE_STRUCTURE_EVIDENCE_TYPE,
            }
        )
        # LUM-961: last, so a parser-supplied c.props["scope"] cannot override it.
        props["scope"] = PERSONAL_SCOPE
        gs.create_node(labels=[c.label], properties=props)
        nodes_written += 1

    edges_written = 0
    for e in edges:
        rel = e.rel_type
        if rel not in _CODE_STRUCTURE_RELS:
            raise ValueError(f"illegal code-structure rel_type {rel!r}")
        cypher = (
            "MATCH (a) WHERE a.lumogis_id = $from_id AND a.user_id = $uid "
            "MATCH (b) WHERE b.lumogis_id = $to_id AND b.user_id = $uid "
            f"MERGE (a)-[r:{rel} {{evidence_id: $eid}}]->(b) "
            "SET r.timestamp = $now, r.user_id = $uid, "
            "    r.ingest_run_id = $run, r.evidence_type = $etype "
            "RETURN 1 AS ok"
        )
        rows = gs.query(
            cypher,
            {
                "from_id": e.from_id,
                "to_id": e.to_id,
                "uid": user_id,
                "eid": e.evidence_id,
                "now": now,
                "run": ingest_run_id,
                "etype": _CODE_STRUCTURE_EVIDENCE_TYPE,
            },
        )
        edges_written += len(rows or [])  # 0 when an endpoint node is absent

    _log.debug(
        "Graph: code-structure projected nodes=%d edges=%d bank=%s run=%s",
        nodes_written,
        edges_written,
        bank,
        ingest_run_id,
    )
    return nodes_written, edges_written


def sweep_code_structure(gs, *, user_id: str, files: list[str], ingest_run_id: str) -> int:
    """Delete prior-run CODE_STRUCTURE Component nodes for the given files.

    Write-new-then-sweep-old: removes file-scoped nodes whose ``ingest_run_id``
    differs from the current run (DETACH DELETE also drops incident structural
    edges). Library nodes (no ``file`` prop, shared across files) are MERGEd and
    not file-swept; ``sweep_code_structure_run`` removes the unreferenced ones.
    Used when a run covers only part of the configured roots.
    Returns the number of files swept. Never raises — logs and continues.
    """
    swept = 0
    for file_rel in files:
        try:
            gs.query(
                "MATCH (n) WHERE n.user_id = $uid "
                "AND n.evidence_type = $etype AND n.file = $file "
                "AND n.ingest_run_id <> $run DETACH DELETE n",
                {
                    "uid": user_id,
                    "etype": _CODE_STRUCTURE_EVIDENCE_TYPE,
                    "file": file_rel,
                    "run": ingest_run_id,
                },
            )
            swept += 1
        except Exception:
            _log.warning("codegraph_sweep_failed file=%s run=%s", file_rel, ingest_run_id)
    return swept


def sweep_code_structure_run(
    gs, *, user_id: str, bank: str, keep_files: list[str], ingest_run_id: str
) -> bool:
    """Delete every CODE_STRUCTURE row an earlier run left in this bank (LUM-536).

    Only for a run that walked the full configured root set: whatever it did not
    stamp belongs to a deleted or renamed file, or to a call or import that is no
    longer in the source. ``keep_files`` are files that exist but were not indexed
    this time (unreadable, or over the size limit); their nodes and outgoing edges
    stay. Edges go first, so a Library is unreferenced by the time the last query
    looks. Never raises: returns False when a query failed, and the next full run
    finishes the job.
    """
    params = {
        "uid": user_id,
        "etype": _CODE_STRUCTURE_EVIDENCE_TYPE,
        "bank": bank,
        "run": ingest_run_id,
    }
    stale = (
        "n.user_id = $uid AND n.evidence_type = $etype "
        "AND n.bank = $bank AND n.ingest_run_id <> $run"
    )
    try:
        gs.query(
            "MATCH (n:Component)-[r]->() WHERE n.user_id = $uid AND n.bank = $bank "
            "AND r.evidence_type = $etype AND r.ingest_run_id <> $run "
            "AND NOT n.file IN $keep DELETE r",
            {**params, "keep": keep_files},
        )
        gs.query(
            f"MATCH (n:Component) WHERE {stale} AND NOT n.file IN $keep DETACH DELETE n",
            {**params, "keep": keep_files},
        )
        gs.query(f"MATCH (n:Library) WHERE {stale} AND NOT (n)<-[]-() DELETE n", params)
    except Exception:
        _log.warning("codegraph_full_sweep_failed run=%s", ingest_run_id, exc_info=True)
        return False
    return True
