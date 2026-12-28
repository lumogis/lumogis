# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Graph reconciliation: replay stale Postgres rows into FalkorDB.

Stale detection
---------------
A row is stale when:
  graph_projected_at IS NULL       — never projected
  OR updated_at > graph_projected_at  — projected but Postgres row changed since

For tables without an updated_at trigger (e.g. file_index where updates are
handled by ingest.py explicitly), the same condition holds because ingest.py
sets updated_at=NOW() on every re-ingest.

Projection logic
----------------
All graph writes are delegated to the shared helpers in writer.py:
  project_document, project_entity, project_session, project_note, project_audio

This guarantees that reconciliation and live hook handlers use identical
graph-write code.

Entity reconciliation note
--------------------------
entity_relations holds one row per (entity_id, evidence_id) pair. To replay
the full ENTITY_CREATED projection unit for an entity, we need to know which
evidence source was used. We replay ALL entity_relations rows for that entity
(one call per relation row), each of which stamps the same entity node and
creates/updates the corresponding MENTIONS and RELATES_TO edges. The
graph_projected_at stamp on entities is written after each per-relation replay.
Graph writes are idempotent: nodes and edges are MERGEd, and RELATES_TO
co_occurrence_count is written from the distinct shared-evidence count in
Postgres, never incremented (LUM-952), so replays change nothing. The orphan
GC is guarded against mass deletion of personal nodes (see
garbage_collect_orphan_nodes).

Prune mark (LUM-968)
--------------------
Replay only adds. When mentions (or the typed links that came from them) move
from one entry to another, the entry that lost them keeps stale graph edges. A
member write that moves them sets ``entities.graph_prune_pending_at`` on that
entry (``entity_merge.move_mentions_in_transaction``: splitting an entry, moving
mentions by hand). ``reconcile_entities`` treats a marked entry as stale, prunes
it like a merge-involved one and clears the mark with a compare-and-clear, so a
second move during the pass is not lost. Residual, shared with a merge undo: the
household (shared) graph is not pruned beyond the retraction of a shared copy,
and non-zero co-occurrence counts on the first entry stay inflated until the recount.

Removing links (LUM-1178)
-------------------------
After the replay and the cleanup, ``recount_cooccurrence`` makes every counted
link match Postgres, and before the typed replay ``remove_archived_relations``
takes out relations no active row states.

Log policy
----------
NEVER log raw user text. IDs, counts, and safe previews only.
"""

import logging
import os
import re
import time
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import config
from graph import evidence_cleanup
from graph import paging
from graph.legacy_owner import LEGACY_USER
from graph.schema import EVIDENCE_TYPE_LABEL_MAP
from graph.schema import PERSONAL_SCOPE
from graph.schema import TEMPORAL_EDGE_TYPES
from graph.schema import NodeLabel
from graph.temporal import PROP_TEMPORAL_RETRY
from graph.temporal import STATUS_BACKFILL
from graph.temporal import now_utc
from graph.temporal import parse_graph_ts
from graph.temporal import temporal_feature_enabled
from graph.temporal import to_graph_ts
from graph.temporal import write_edge_stamps

_log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Counter dataclass (plain dict for zero-dep simplicity)
# ---------------------------------------------------------------------------


def _empty_counter(projection_type: str) -> dict:
    return {
        "projection_type": projection_type,
        "scanned": 0,
        "projected_ok": 0,
        "projected_failed": 0,
        "stamped": 0,
        "duration_ms": 0,
    }


def _log_counter(c: dict) -> None:
    _log.info(
        "component=graph_reconcile projection_type=%s scanned=%d projected_ok=%d "
        "projected_failed=%d stamped=%d duration_ms=%d",
        c["projection_type"],
        c["scanned"],
        c["projected_ok"],
        c["projected_failed"],
        c["stamped"],
        c["duration_ms"],
    )


# ---------------------------------------------------------------------------
# Stale-row queries
# ---------------------------------------------------------------------------

_STALE_CONDITION = "graph_projected_at IS NULL OR updated_at > graph_projected_at"

# file_index has no updated_at trigger — but ingest.py writes updated_at=NOW()
# on every ingest, so the same condition is correct.
_STALE_CONDITION_FILE_INDEX = _STALE_CONDITION


def _stale_limit_clause(limit: int | None) -> str:
    return f"LIMIT {int(limit)}" if limit is not None else ""


def _pf(row: dict) -> str | None:
    """``published_from`` of a Postgres row as a string, or None when absent/NULL.

    The column is a UUID; psycopg2 returns ``str`` today (no ``register_uuid``),
    but a FalkorDB param must never receive a ``uuid.UUID`` and
    ``delete_session_projections`` matches by string equality (LUM-961).
    """
    val = row.get("published_from")
    return None if val is None else str(val)


# ---------------------------------------------------------------------------
# Per-type reconciliation functions
# ---------------------------------------------------------------------------


def reconcile_documents(limit: int | None = None) -> dict:
    """Reconcile stale file_index rows into FalkorDB Document nodes."""
    counter = _empty_counter("document")
    t0 = time.monotonic()

    gs = config.get_graph_store()
    if gs is None:
        _log.debug("Graph reconcile: graph store unavailable — skipping documents")
        counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
        return counter

    ms = config.get_metadata_store()
    lim = _stale_limit_clause(limit)
    # LUM-961: personal rows only. The shared projection row shares
    # (file_path, user_id) with the personal Document node; projecting it would
    # be meaningless and, if a writer ever took scope from the row, would expose
    # the personal node. Shared documents reach the graph via the LUM-586 entity
    # cascade. A shared row keeps graph_projected_at NULL until the personal row
    # is next projected; nothing reads it. (file_index.scope is NOT NULL, so no
    # NULL branch.)
    rows = ms.fetch_all(
        f"SELECT file_path, file_type, user_id FROM file_index "  # noqa: S608
        f"WHERE ({_STALE_CONDITION_FILE_INDEX}) AND (scope = 'personal') {lim}"
    )
    counter["scanned"] = len(rows)

    from graph.writer import project_document

    for row in rows:
        try:
            project_document(
                gs,
                file_path=row["file_path"],
                file_type=row.get("file_type", ""),
                user_id=row["user_id"],
                ms=ms,
            )
            counter["projected_ok"] += 1
            counter["stamped"] += 1
        except Exception:
            _log.exception(
                "Graph reconcile: document projection failed file_path=%r",
                row["file_path"][:80],
            )
            counter["projected_failed"] += 1

    counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
    _log_counter(counter)
    return counter


# Edge types the typed-edge prune must never touch: aggregate/derived edges
# written by other writers, and the code-structure edges. Grow this with
# ``graph/schema.py`` (LUM-965).
# Residual (LUM-968, considered, not filed): a split or a mention move changes such an
# edge in Postgres only, so the graph keeps a copy on the entry that lost it. These are
# the code graph's edges between code entities, which a member's split does not target.
_PRUNE_PROTECTED_EDGE_TYPES = frozenset(
    {
        "MENTIONS",
        "RELATES_TO",
        "DISCUSSED_IN",
        "DERIVED_FROM",
        "LINKS_TO",
        "TAGGED_WITH",
        "SUPERSEDES",
        "CALLS",
        "DEPENDS_ON",
        "IMPLEMENTS",
    }
)


def _default_graph_bank() -> str:
    """The bank ``config.get_graph_store()`` resolves with no argument.

    The graph service's ``config`` has the resolver; Core's (in-process builds)
    does not, so the same rule is read from the same environment variable.
    """
    resolver = getattr(config, "_resolve_graph_bank", None)
    if resolver is not None:
        return resolver(None)
    raw = os.environ.get("LUMOGIS_GRAPH_DEFAULT_BANK", "personal").strip() or "personal"
    return raw if raw in {"coding", "personal", "default"} else "personal"


def _entity_is_merge_involved(ms, entity_id: str, user_id: str) -> bool:
    """True when ``entity_id`` is named in one of the member's ``entity_merges`` rows.

    One of two gates for the prune; the other is the mark ``graph_prune_pending_at``
    (LUM-968: a split, or a mention move with no merge record, sets it on the entry
    that lost mentions). Every merge case that needs the prune involves such an entry:
    an undo (both sides),
    a mention move offered after an undo, and a lost ``ENTITY_MERGED`` webhook (the
    survivor). Renames, kind changes and new entries never do, so they pay one
    indexed read and no Cypher. A failing read (for example an old schema without
    the table) skips the prune.
    """
    try:
        row = ms.fetch_one(
            "SELECT 1 AS x FROM entity_merges "
            # SCOPE-EXEMPT: entity_merges is per-member (no scope column); user_id-bound.
            "WHERE user_id = %s AND (winner_id = %s::uuid OR loser_id = %s::uuid) LIMIT 1",
            (user_id, str(entity_id), str(entity_id)),
        )
    except Exception:
        _log.debug("Graph reconcile: merge-involvement read failed entity_id=%s", entity_id)
        return False
    return row is not None


def _prune_mark_column_present(ms) -> bool:
    """True when ``entities.graph_prune_pending_at`` exists (migration 100, LUM-968).

    Read once per ``reconcile_entities`` pass. An older schema, or a failing read,
    answers False: the pass then behaves as before the mark existed (merge gate only).
    """
    try:
        row = ms.fetch_one(
            "SELECT 1 AS x FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'entities' "
            "  AND column_name = 'graph_prune_pending_at'"
        )
    except Exception:
        _log.debug("Graph reconcile: prune-mark column check failed")
        return False
    return row is not None


def _clear_prune_mark(ms, entity_id: str, user_id: str, pending_at) -> None:
    """Clear the mark only if it still holds the value the pass read (compare-and-clear).

    A second move committing during the pass changes the mark, so this misses and the
    next pass prunes again. Does not touch ``updated_at``. A failure is logged and is
    not a prune failure: the next pass prunes again, harmlessly.
    """
    try:
        ms.execute(
            "UPDATE entities SET graph_prune_pending_at = NULL "
            "WHERE entity_id = %s AND user_id = %s AND graph_prune_pending_at = %s",
            (entity_id, user_id, pending_at),
        )
    except Exception:
        _log.warning("Graph reconcile: prune mark clear failed entity_id=%s", entity_id)


def _prune_merged_entity(
    gs, ms, *, entity_id: str, entity_type: str, user_id: str, keep_evidence: list[str]
) -> None:
    """Delete graph edges of a re-projected entry that Postgres no longer backs (LUM-965).

    Replay (``project_entity``) only ever adds. After an undo the survivor still
    carries MENTIONS, DISCUSSED_IN, typed and co-occurrence edges that now belong
    to the restored entry, so for a merge-involved personal entry these four are
    a function of Postgres. The same holds for an entry **marked** by a split or a
    mention move (LUM-968): prune (c) acts only on relation types present in the
    member's ``entity_edges``, and ``_PRUNE_PROTECTED_EDGE_TYPES`` covers the other
    writers, so the premise is not specific to merges. Do not narrow the gate back.

    * (a) ``MENTIONS`` whose ``evidence_id`` is not in ``keep_evidence`` (the
      replay list itself, including the synthetic ``ENTITY`` stub, so the prune
      and the replay can never disagree);
    * (b) ``DISCUSSED_IN`` to sessions whose non-empty ``entity_ids`` no longer
      name the entry. A session with empty ``entity_ids`` is never pruned:
      ``project_session`` resolves its edges by name, so Postgres has no id-level
      truth for it. Known residual: a legacy session's name-resolved edge that
      pointed at the survivor for the loser's name stays after undo;
    * (c) typed entity→entity edges (the ``entity_edges`` relation types, minus
      the protected set) with no backing active row in this graph's bank;
    * (d) zero-share ``RELATES_TO`` co-occurrence edges. Non-zero counts that the
      merge inflated stay until the daily ``recount_cooccurrence`` (projection
      only raises a count, LUM-952); typed ``RELATES_TO`` edges carry no count and
      are never touched.

    MENTIONS / DISCUSSED_IN writers (checked at plan time): the only MENTIONS
    writer onto an entity node is ``graph/writer.py::project_entity``; the only
    DISCUSSED_IN writer is ``project_session``. A new writer of an edge onto an
    Entity node without a Postgres row would be pruned: list it here.

    Every statement names the entity label and fixed edge types in its text;
    ids and keep-lists travel as parameters. FalkorDB has no indexes here, so an
    unlabelled match would scan every node. Raises on any failure; the caller
    unstamps the row so the next pass retries.
    """
    from graph.writer import _cooccurrence_siblings

    label = NodeLabel.for_entity_type(entity_type or "")
    if label not in NodeLabel.ENTITY_LABELS:
        return
    p = {"eid": str(entity_id), "uid": user_id}

    # (a) MENTIONS
    gs.query(
        f"MATCH (e:{label} {{lumogis_id: $eid, user_id: $uid}})<-[r:MENTIONS]-(s) "
        "WHERE NOT r.evidence_id IN $keep DELETE r",
        {**p, "keep": [str(k) for k in keep_evidence]},
    )

    # (b) DISCUSSED_IN: read the graph's sessions, decide in Postgres, delete.
    rows = gs.query(
        f"MATCH (e:{label} {{lumogis_id: $eid, user_id: $uid}})-[:DISCUSSED_IN]->(s:Session) "
        "RETURN s.lumogis_id AS sid",
        p,
    )
    graph_sessions = [str(r.get("sid") or r.get("_col0")) for r in rows if r]
    if graph_sessions:
        stale = ms.fetch_all(
            "SELECT session_id::text AS sid FROM sessions "
            # SCOPE-EXEMPT: the owning member's own session rows (user_id-bound).
            "WHERE user_id = %s AND session_id::text = ANY(%s) "
            "  AND coalesce(cardinality(entity_ids), 0) > 0 AND NOT (%s = ANY(entity_ids))",
            (user_id, graph_sessions, str(entity_id)),
        )
        prune = [str(r["sid"]) for r in stale]
        if prune:
            gs.query(
                f"MATCH (e:{label} {{lumogis_id: $eid, user_id: $uid}})"
                "-[r:DISCUSSED_IN]->(s:Session) "
                "WHERE s.lumogis_id IN $prune DELETE r",
                {**p, "prune": prune},
            )

    # (c) typed entity edges. ``reconcile_entities`` uses the default store, so the
    # bank is the one that store resolves (edges of other banks live on other graphs).
    bank = _default_graph_bank()
    type_rows = ms.fetch_all(
        "SELECT DISTINCT relation_type FROM entity_edges "
        # SCOPE-EXEMPT: entity_edges is per-member (no scope column); user_id-bound.
        "WHERE user_id = %s AND bank = %s AND relation_type <> 'RELATES_TO'",
        (user_id, bank),
    )
    typed = sorted(
        {r["relation_type"] for r in type_rows} - _PRUNE_PROTECTED_EDGE_TYPES,
    )
    if typed:
        active_rows = ms.fetch_all(
            "SELECT src_entity_id, dst_entity_id, relation_type FROM entity_edges "
            # SCOPE-EXEMPT: entity_edges is per-member (no scope column); user_id-bound.
            "WHERE user_id = %s AND bank = %s AND valid_until IS NULL "
            "  AND (src_entity_id = %s OR dst_entity_id = %s)",
            (user_id, bank, str(entity_id), str(entity_id)),
        )
        active = [
            f"{r['src_entity_id']}|{r['dst_entity_id']}|{r['relation_type']}" for r in active_rows
        ]
        gs.query(
            f"MATCH (e:{label} {{lumogis_id: $eid, user_id: $uid}})-[r]-(o) "
            "WHERE type(r) IN $typed "
            "  AND NOT (startNode(r).lumogis_id + '|' + endNode(r).lumogis_id + '|' + type(r)) "
            "      IN $active "
            "DELETE r",
            {**p, "typed": typed, "active": active},
        )

    # (d) zero-share co-occurrence edges (skipped when the sibling list is capped).
    siblings, capped = _cooccurrence_siblings(ms, str(entity_id), user_id, None)
    if not capped:
        gs.query(
            f"MATCH (e:{label} {{lumogis_id: $eid, user_id: $uid}})-[r:RELATES_TO]-(o) "
            "WHERE r.co_occurrence_count IS NOT NULL "
            "  AND (o.scope IS NULL OR o.scope = 'personal') "
            "  AND NOT o.lumogis_id IN $siblings DELETE r",
            {**p, "siblings": [str(r["sibling_id"]) for r in siblings]},
        )


def reconcile_entities(limit: int | None = None) -> dict:
    """Reconcile stale entities rows into FalkorDB entity nodes + edges.

    For each stale entity, replays all entity_relations rows so that every
    MENTIONS edge and RELATES_TO co-occurrence is (re-)created.
    """
    counter = _empty_counter("entity")
    t0 = time.monotonic()

    gs = config.get_graph_store()
    if gs is None:
        _log.debug("Graph reconcile: graph store unavailable — skipping entities")
        counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
        return counter

    ms = config.get_metadata_store()
    lim = _stale_limit_clause(limit)
    # LUM-586: personal-scope arm ONLY. Without this filter the personal writer
    # (graph/writer.py::project_entity) would (mis-)project scope='shared' rows
    # as type-labelled personal nodes and stamp graph_projected_at, starving the
    # shared-scope arm (reconcile_shared_entities) below of its stale rows.
    # LUM-968: a marked row (graph_prune_pending_at) is always stale, so a move
    # committing between the stale read and project_entity's stamp cannot leave a mark
    # that no later pass selects. Two literal statements, chosen by a boolean.
    mark_present = _prune_mark_column_present(ms)
    if mark_present:
        stale = ms.fetch_all(
            f"SELECT entity_id, name, entity_type, user_id, graph_prune_pending_at "  # noqa: S608
            f"FROM entities WHERE (({_STALE_CONDITION}) OR graph_prune_pending_at IS NOT NULL) "
            f"AND (is_staged IS NOT TRUE) "
            f"AND (scope = 'personal' OR scope IS NULL) {lim}"
        )
    else:
        stale = ms.fetch_all(
            f"SELECT entity_id, name, entity_type, user_id "  # noqa: S608
            f"FROM entities WHERE ({_STALE_CONDITION}) AND (is_staged IS NOT TRUE) "
            f"AND (scope = 'personal' OR scope IS NULL) {lim}"
        )
    counter["scanned"] = len(stale)

    from graph.writer import _update_cooccurrence_edges
    from graph.writer import project_entity

    for entity_row in stale:
        entity_id = entity_row["entity_id"]
        entity_type = entity_row["entity_type"]
        name = entity_row["name"]
        user_id = entity_row["user_id"]

        # Fetch all evidence relations for this entity
        relations = ms.fetch_all(
            "SELECT evidence_id, evidence_type FROM entity_relations "
            "WHERE source_id = %s AND user_id = %s",
            (entity_id, user_id),
        )

        has_evidence = bool(relations)
        if not relations:
            # Entity exists in Postgres but has no relations yet — project with
            # a synthetic stub so the node exists for future edge creation.
            relations = [{"evidence_id": entity_id, "evidence_type": "ENTITY"}]

        entity_ok = True
        for idx, rel in enumerate(relations):
            try:
                project_entity(
                    gs,
                    entity_id=entity_id,
                    entity_type=entity_type,
                    name=name,
                    evidence_id=rel["evidence_id"],
                    evidence_type=rel["evidence_type"],
                    user_id=user_id,
                    ms=ms,
                    is_staged=False,
                    # LUM-952: co-occurrence is computed once per entity below,
                    # not once per evidence row (that was quadratic in the
                    # entity's evidence count).
                    update_cooccurrence=False,
                    # LUM-967: relabel the node once per entity per pass, not
                    # once per evidence row.
                    converge_label=(idx == 0),
                )
            except Exception:
                _log.exception(
                    "Graph reconcile: entity projection failed entity_id=%s type=%s",
                    entity_id,
                    entity_type,
                )
                entity_ok = False
                if idx > 0:
                    # LUM-54: project_entity stamps graph_projected_at after
                    # EACH relation, so the relations replayed before this one
                    # have already stamped the row. Left stamped, the row is no
                    # longer stale and the remaining relations are never
                    # retried. Clear the stamp so the next pass replays the
                    # whole entity, as for any other stale row. Best-effort.
                    try:
                        ms.execute(
                            "UPDATE entities SET graph_projected_at = NULL "
                            "WHERE entity_id = %s AND user_id = %s",
                            (entity_id, user_id),
                        )
                    except Exception:
                        _log.warning(
                            "Graph reconcile: entity unstamp failed entity_id=%s", entity_id
                        )
                break  # stop replaying relations for this entity; leave unstamped

        prune_failed = False
        pending_at = entity_row.get("graph_prune_pending_at") if mark_present else None
        if entity_ok and (
            pending_at is not None or _entity_is_merge_involved(ms, entity_id, user_id)
        ):
            # LUM-965: replay only adds. Take away what Postgres no longer backs.
            try:
                _prune_merged_entity(
                    gs,
                    ms,
                    entity_id=entity_id,
                    entity_type=entity_type,
                    user_id=user_id,
                    keep_evidence=[rel["evidence_id"] for rel in relations],
                )
            except Exception:
                _log.warning(
                    "Graph reconcile: prune failed entity_id=%s — will retry",
                    entity_id,
                    exc_info=True,
                )
                counter["prune_failed"] = counter.get("prune_failed", 0) + 1
                prune_failed = True
                try:
                    # Same recovery as LUM-54: clear the stamp so the next pass
                    # replays and prunes again.
                    ms.execute(
                        "UPDATE entities SET graph_projected_at = NULL "
                        "WHERE entity_id = %s AND user_id = %s",
                        (entity_id, user_id),
                    )
                except Exception:
                    _log.warning("Graph reconcile: prune unstamp failed entity_id=%s", entity_id)
            else:
                if pending_at is not None:
                    _clear_prune_mark(ms, entity_id, user_id, pending_at)

        if entity_ok and has_evidence:
            # One aggregate over every entity sharing any evidence with this one.
            # Failures are logged inside and never unstamp the row: the nodes and
            # MENTIONS edges are in place. A pair missed this way is written by the
            # next projection that involves either endpoint (new evidence, a
            # webhook redelivery) or by POST /kg/recount-cooccurrence — not by the
            # next reconcile, since the row is now stamped.
            _update_cooccurrence_edges(gs, entity_id, user_id, None)
        if entity_ok:
            counter["projected_ok"] += 1
            if not prune_failed:  # a failed prune left the row unstamped
                counter["stamped"] += 1
        else:
            counter["projected_failed"] += 1

    counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
    _log_counter(counter)
    return counter


def reconcile_shared_entities(limit: int | None = None) -> dict:
    """Reconcile stale ``scope='shared'`` entity projections into the shared graph (LUM-586).

    The live path is the ``DOCUMENT_SHARED`` webhook
    (``graph.writer.on_document_shared``); this pass is the reconcile backstop for
    dropped webhooks and re-shares. Both go through the same converge step,
    ``graph.writer.converge_shared_entity_node`` (LUM-1083): the node is written from
    the shared **row** (name, kind, ``published_from``), the row is re-checked after
    the write, and ``graph_projected_at`` is stamped only while the written name and
    kind are still current. A row deleted after the stale read below is therefore not
    re-created: its node is removed instead.

    Stale detection uses the full ``_STALE_CONDITION``
    (``graph_projected_at IS NULL OR updated_at > graph_projected_at``): a dual
    share (LUM-581 direct + LUM-586 cascade) advances ``updated_at`` via the
    ``project_entity`` ``ON CONFLICT`` without re-stamping ``graph_projected_at``,
    so a bare ``IS NULL`` scan would never re-sweep such a conflict-updated row.

    Counters: ``projected_ok`` / ``stamped`` for a node written (``stamped`` means
    the guarded stamp was attempted), ``removed`` for a row that was gone by the
    time it was converged, ``projected_failed`` for a failure retried next pass.
    """
    counter = _empty_counter("shared_entity")
    t0 = time.monotonic()

    gs = config.get_graph_store()
    if gs is None:
        _log.debug("Graph reconcile: graph store unavailable — skipping shared entities")
        counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
        return counter

    ms = config.get_metadata_store()
    lim = _stale_limit_clause(limit)
    stale = ms.fetch_all(
        f"SELECT entity_id, published_from, user_id "  # noqa: S608
        f"FROM entities WHERE scope = 'shared' AND published_from IS NOT NULL "
        f"AND ({_STALE_CONDITION}) {lim}"
    )
    counter["scanned"] = len(stale)

    from graph import writer

    for row in stale:
        proj_entity_id = row["entity_id"]
        user_id = row["user_id"]
        if not row.get("published_from"):
            continue
        try:
            outcome = writer.converge_shared_entity_node(
                user_id=user_id,
                proj_entity_id=str(proj_entity_id),
                target_scope="shared",
                ms=ms,
            )
        except Exception:
            _log.exception(
                "Graph reconcile: shared entity projection failed entity_id=%s",
                proj_entity_id,
            )
            counter["projected_failed"] += 1
            continue
        if outcome == "written":
            counter["projected_ok"] += 1
            counter["stamped"] += 1
        elif outcome in ("removed", "absent"):
            counter["removed"] = counter.get("removed", 0) + 1
        else:
            counter["projected_failed"] += 1

    counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
    _log_counter(counter)
    return counter


def reconcile_sessions(limit: int | None = None) -> dict:
    """Reconcile stale sessions rows into FalkorDB Session nodes + DISCUSSED_IN edges."""
    counter = _empty_counter("session")
    t0 = time.monotonic()

    gs = config.get_graph_store()
    if gs is None:
        _log.debug("Graph reconcile: graph store unavailable — skipping sessions")
        counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
        return counter

    ms = config.get_metadata_store()
    lim = _stale_limit_clause(limit)
    rows = ms.fetch_all(
        f"SELECT session_id, summary, topics, entities, entity_ids, user_id, scope, "  # noqa: S608
        f"published_from "
        f"FROM sessions WHERE {_STALE_CONDITION} {lim}"
    )
    counter["scanned"] = len(rows)

    from graph.writer import project_session

    for row in rows:
        # Prefer UUID-based entity_ids (persisted since M2 close-out).
        # Fall back to name-string resolution for historical rows where the
        # column is empty (sessions recorded before this change was deployed).
        row_entity_ids = row.get("entity_ids") or []
        try:
            project_session(
                gs,
                session_id=row["session_id"],
                summary=row.get("summary", ""),
                topics=row.get("topics") or [],
                entities=row.get("entities") or [],
                entity_ids=row_entity_ids if row_entity_ids else None,
                user_id=row["user_id"],
                scope=row.get("scope", PERSONAL_SCOPE),
                published_from=_pf(row),
                ms=ms,
            )
            counter["projected_ok"] += 1
            counter["stamped"] += 1
        except Exception:
            _log.exception(
                "Graph reconcile: session projection failed session_id=%s",
                row["session_id"],
            )
            counter["projected_failed"] += 1

    counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
    _log_counter(counter)
    return counter


def reconcile_notes(limit: int | None = None) -> dict:
    """Reconcile stale notes rows into FalkorDB Note nodes."""
    counter = _empty_counter("note")
    t0 = time.monotonic()

    gs = config.get_graph_store()
    if gs is None:
        _log.debug("Graph reconcile: graph store unavailable — skipping notes")
        counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
        return counter

    ms = config.get_metadata_store()
    lim = _stale_limit_clause(limit)
    rows = ms.fetch_all(
        f"SELECT note_id, user_id, scope, published_from FROM notes "  # noqa: S608
        f"WHERE {_STALE_CONDITION} {lim}"
    )
    counter["scanned"] = len(rows)

    from graph.writer import project_note

    for row in rows:
        try:
            project_note(
                gs,
                note_id=row["note_id"],
                user_id=row["user_id"],
                scope=row.get("scope", PERSONAL_SCOPE),
                published_from=_pf(row),
                ms=ms,
            )
            counter["projected_ok"] += 1
            counter["stamped"] += 1
        except Exception:
            _log.exception("Graph reconcile: note projection failed note_id=%s", row["note_id"])
            counter["projected_failed"] += 1

    counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
    _log_counter(counter)
    return counter


def reconcile_audio(limit: int | None = None) -> dict:
    """Reconcile stale audio_memos rows into FalkorDB AudioMemo nodes."""
    counter = _empty_counter("audio")
    t0 = time.monotonic()

    gs = config.get_graph_store()
    if gs is None:
        _log.debug("Graph reconcile: graph store unavailable — skipping audio")
        counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
        return counter

    ms = config.get_metadata_store()
    lim = _stale_limit_clause(limit)
    rows = ms.fetch_all(
        f"SELECT audio_id, file_path, duration_seconds, user_id, scope, published_from "  # noqa: S608
        f"FROM audio_memos "
        f"WHERE {_STALE_CONDITION} {lim}"
    )
    counter["scanned"] = len(rows)

    from graph.writer import project_audio

    for row in rows:
        try:
            project_audio(
                gs,
                audio_id=row["audio_id"],
                file_path=row.get("file_path", ""),
                duration_seconds=float(row.get("duration_seconds") or 0.0),
                user_id=row["user_id"],
                scope=row.get("scope", PERSONAL_SCOPE),
                published_from=_pf(row),
                ms=ms,
            )
            counter["projected_ok"] += 1
            counter["stamped"] += 1
        except Exception:
            _log.exception("Graph reconcile: audio projection failed audio_id=%s", row["audio_id"])
            counter["projected_failed"] += 1

    counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
    _log_counter(counter)
    return counter


# ---------------------------------------------------------------------------
# Garbage collection: orphan FalkorDB nodes (ENTITY_MERGED webhook-loss
# recovery — no audit table available, see plan §"Webhook-loss recovery")
# ---------------------------------------------------------------------------


# Labels the orphan GC may touch (LUM-952). Shared/system projections carry
# ``:Entity``; personal entity nodes carry exactly one ENTITY_TYPE_MAP label
# (graph/writer.py::project_entity). NEVER widen this to a label-agnostic match:
# evidence nodes (Document, Session, Note, AudioMemo), code-structure nodes
# (Component, Library) and Memory nodes also carry ``lumogis_id`` + ``user_id``
# and no ``scope``, and none of them has an ``entities`` row. Evidence nodes are
# cleaned against their own tables by ``graph.evidence_cleanup`` (LUM-969).
_GC_ENTITY_LABEL = NodeLabel.SHARED_ENTITY
_GC_LABELS: tuple[str, ...] = (_GC_ENTITY_LABEL, *NodeLabel.ENTITY_LABELS)
_GC_DELETE_BATCH = 200


def _gc_label_predicate(var: str) -> str:
    """``(n:Entity OR n:Person OR …)`` for ``var``, built from constants only."""
    return "(" + " OR ".join(f"{var}:{label}" for label in _GC_LABELS) + ")"


def _gc_label_of(labels) -> str | None:
    for label in labels or ():
        if label in _GC_LABELS:
            return label
    return None


def _gc_guard_trips(personal_orphans: int, personal_scanned: int) -> bool:
    """Mass-delete guard over PERSONAL orphans (LUM-952).

    Refuse above an absolute cap, or above a ratio once a floor is reached so a
    single real merge loser in a tiny graph never trips the ratio rule.
    """
    if personal_orphans > config.get_gc_max_orphans():
        return True
    if personal_orphans < config.get_gc_min_orphans_for_ratio() or personal_scanned == 0:
        return False
    return personal_orphans / personal_scanned > config.get_gc_max_orphan_ratio()


def _finish_merges(ms, orphans: list[dict]) -> tuple[set, set]:
    """Finish merges whose loser node is still in the graph, before it is deleted.

    Chat links (DISCUSSED_IN) and temporal stamps are not replayed from Postgres after
    a merge, so deleting such a node would lose them. The survivor comes from the
    member's ``entity_merges`` record (a later merge re-points it there). Its row is
    unstamped afterwards, so the next pass prunes a mention that was moved off the
    survivor in the meantime.

    Returns the node ids that are gone and those to keep. An orphan without a record
    (a deleted entry) is in neither, except that one whose record is under another
    owner is kept: Core moves ``entities`` and ``entity_merges`` one after the other,
    so node and record can be apart for a while. A failed record read keeps every
    orphan.
    """
    if not orphans:
        return set(), set()
    try:
        rows = ms.fetch_all(
            "SELECT user_id, loser_id::text AS loser_id, winner_id::text AS winner_id "
            "FROM entity_merges "
            # SCOPE-EXEMPT: entity_merges is per-member (no scope column); the pair
            # (user_id, loser_id) is matched against the orphan below.
            "WHERE undone_at IS NULL AND loser_id::text = ANY(%s) ORDER BY merged_at",
            ([str(o["lid"]) for o in orphans],),
        )
    except Exception:
        _log.exception("Graph reconcile: merge-record read failed — personal orphans kept")
        return set(), {o["nid"] for o in orphans}
    winners = {(str(r["user_id"]), str(r["loser_id"])): str(r["winner_id"]) for r in rows}
    recorded_losers = {loser for _uid, loser in winners}

    from graph.writer import on_entity_merged_unknown_loser

    finished: set = set()
    held: set = set()
    for orphan in orphans:
        uid, lid = str(orphan["uid"]), str(orphan["lid"])
        winner_id = winners.get((uid, lid))
        if winner_id is None:
            # Recorded under another owner: the node or the record is still to move.
            # Entry ids are unique across members, so it is the same entry. A node that
            # never moves just stays, with no harm.
            if lid in recorded_losers:
                held.add(orphan["nid"])
            continue
        done = on_entity_merged_unknown_loser(
            winner_id=winner_id, loser_lumogis_id=lid, user_id=uid
        )
        (finished if done else held).add(orphan["nid"])
        if done:
            try:
                ms.execute(
                    "UPDATE entities SET graph_projected_at = NULL "
                    # SCOPE-EXEMPT: the survivor is the member's own personal row.
                    "WHERE entity_id = %s AND user_id = %s",
                    (winner_id, uid),
                )
            except Exception:
                _log.warning("Graph reconcile: unstamp failed entity_id=%s", winner_id)
    return finished, held


def garbage_collect_orphan_nodes(
    limit: int | None = None,
    *,
    dry_run: bool = False,
    force: bool = False,
    shared_only: bool = False,
) -> dict:
    """Delete FalkorDB entity nodes whose ``(user_id, lumogis_id)`` has no PG row.

    A ``default`` node whose id has a row under any member is kept, because
    ``adopt_default_nodes`` moves it.

    Background:
        Core's `services/entity_merge.py:apply_merge` deletes the loser
        `entities` row immediately after a merge. If the corresponding
        `ENTITY_MERGED` webhook was lost (KG offline), the loser FalkorDB
        node remains, no longer pointing at any PG row. Unshare and purge fire
        `ENTITY_UNSHARED` after their commit (LUM-1083), which removes the shared
        node at once; this pass is the backstop for a lost event.

    Scope (LUM-952):
        Nodes labelled `:Entity` (shared/system projections) or any
        `ENTITY_TYPE_MAP` label (personal entity nodes: `:Person`,
        `:Organisation`, `:Project`, `:Concept`). Nothing else — see
        `_GC_LABELS`.

    Three orphan groups, acted on in this order (LUM-1083):
        1. **scoped shared** — `:Entity` with `scope` `shared`/`system`. Each goes
           through `writer.teardown_shared_entity_node`, which re-reads the shared
           row under the per-entity lock, so a re-share between the scan and the
           delete keeps its node (`shared_kept`).
        2. **scope-less shared** — legacy `:Entity` with no `scope`. Today's
           id-based batch delete (full pass only; the shared-only pass skips them).
        3. **personal** — id-based batch delete with the mass-delete guard. A merged
           entry whose links did not all reach the survivor (lost webhook, failed
           move) is first finished by `_finish_merges`; while that fails its node is
           kept, because the links exist nowhere else.

    Strategy:
        1. Scan FalkorDB FIRST, then read the live `entities` set. An entity
           committed and projected during the pass is then in the PG read and
           is kept; the old PG-first order deleted it as an orphan, and its
           stamped `graph_projected_at` meant it was never re-projected.
        2. Guard: unless `force`, refuse to delete PERSONAL orphans when there
           are more than `GRAPH_GC_MAX_ORPHANS`, or when at least
           `GRAPH_GC_MIN_ORPHANS_FOR_RATIO` of them exceed
           `GRAPH_GC_MAX_ORPHAN_RATIO` of the personal nodes scanned. A wrong or
           truncated live set must not wipe the user graph. `:Entity` orphans
           are deleted as before, so shared-projection teardown is never held.
        3. `dry_run` counts without deleting.
        4. Groups 2 and 3 delete by internal id in batches, re-checking user, id
           and label so a reused id can never take a different node.

    Arguments:
        limit:       optional cap on orphans acted on per run (None = no cap), taken
                     in group order 1 → 2 → 3; every teardown call consumes one.
        dry_run:     count only.
        force:       ignore the guard.
        shared_only: scan `:Entity` only and act on group 1 alone. The Postgres read
                     is narrowed to shared/system rows; the empty-live-set guard then
                     asks `SELECT EXISTS (SELECT 1 FROM entities)` instead, so the last
                     shared entry being unshared does not trip it.

    Returns:
        Dict: `scanned`, `orphans_found`, `orphans_by_label`, `deleted_ok`,
        `deleted_failed`, `refused`, `dry_run`, `duration_ms`, plus the additive
        `shared_only`, `shared_kept` and `merges_finished` (also in `deleted_ok`).
    """
    counter: dict = {
        "scanned": 0,
        "orphans_found": 0,
        "orphans_by_label": {},
        "deleted_ok": 0,
        "deleted_failed": 0,
        "shared_kept": 0,
        "merges_finished": 0,
        "refused": False,
        "dry_run": bool(dry_run),
        "shared_only": bool(shared_only),
        "duration_ms": 0,
    }
    t0 = time.monotonic()

    def _done() -> dict:
        counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
        return counter

    gs = config.get_graph_store()
    if gs is None:
        _log.debug("Graph reconcile: graph store unavailable — skipping orphan GC")
        return _done()

    match = f"(e:{_GC_ENTITY_LABEL})" if shared_only else "(e)"
    where = "" if shared_only else f" WHERE {_gc_label_predicate('e')}"
    try:
        falkor_rows = paging.read_all(
            gs,
            f"MATCH {match}{where}",
            "id(e) AS nid, e.user_id AS uid, e.lumogis_id AS lid, labels(e) AS labels, "
            "e.scope AS scope",
            by="e",
        )
    except Exception:
        _log.exception("Graph reconcile: orphan-node MATCH failed — aborting pass")
        return _done()

    ms = config.get_metadata_store()
    try:
        if shared_only:
            rows = ms.fetch_all(
                "SELECT entity_id, user_id FROM entities WHERE scope IN ('shared','system')"
            )
        else:
            rows = ms.fetch_all("SELECT entity_id, user_id FROM entities")
    except Exception:
        _log.exception("Graph reconcile: failed to load PG entities for orphan GC — aborting pass")
        return _done()

    live_ids: set[tuple[str, str]] = {(str(r["user_id"]), str(r["entity_id"])) for r in rows}
    row_ids = {str(r["entity_id"]) for r in rows}
    counter["scanned"] = len(falkor_rows)

    # The guard asks "did the entities read come back empty although the graph
    # holds nodes?". A shared-only read is narrower, so an empty answer is only
    # suspicious when the table has no row at all.
    live_set_empty = not live_ids
    if shared_only and live_set_empty and counter["scanned"] > 0:
        try:
            any_row = ms.fetch_one("SELECT EXISTS (SELECT 1 FROM entities) AS any_row")
        except Exception:
            _log.exception("Graph reconcile: entities EXISTS check failed — aborting pass")
            return _done()
        live_set_empty = not (any_row and any_row.get("any_row"))

    scoped_orphans: list[dict] = []
    scopeless_orphans: list[dict] = []
    personal_orphans: list[dict] = []
    personal_scanned = 0
    for row in falkor_rows:
        uid, lid = row.get("uid"), row.get("lid")
        label = _gc_label_of(row.get("labels"))
        if label is None:
            continue
        is_personal = label != _GC_ENTITY_LABEL
        if shared_only and is_personal:
            continue  # the scan is `:Entity` only; never act on a personal node here
        personal_scanned += int(is_personal)
        if uid is None or lid is None or (str(uid), str(lid)) in live_ids:
            continue
        # The row already belongs to a member, so this node is waiting to be moved.
        # It is not an orphan.
        if str(uid) == LEGACY_USER and str(lid) in row_ids:
            continue
        counter["orphans_found"] += 1
        counter["orphans_by_label"][label] = counter["orphans_by_label"].get(label, 0) + 1
        orphan = {"nid": row.get("nid"), "uid": uid, "lid": lid}
        if is_personal:
            personal_orphans.append(orphan)
        elif row.get("scope") in ("shared", "system"):
            scoped_orphans.append({**orphan, "scope": row.get("scope")})
        elif row.get("scope") is None:
            scopeless_orphans.append(orphan)
        else:
            # An `:Entity` scope nothing writes. Never guess: count it, leave it.
            counter["deleted_failed"] += 1

    if not force and live_set_empty and counter["scanned"] > 0:
        # An empty live set against a non-empty graph is the "wrong database /
        # truncated read" failure the guard exists for. Shared nodes are exempt
        # from the ratio guard (unshare/purge teardown), but not from this.
        counter["refused"] = True
        _log.warning(
            "Graph reconcile: orphan GC refused: the entities read returned no rows while "
            "the graph holds %d entity nodes (force via POST /kg/orphan-gc after a dry run)",
            counter["scanned"],
        )
        scoped_orphans, scopeless_orphans, personal_orphans = [], [], []
    elif (
        personal_orphans and not force and _gc_guard_trips(len(personal_orphans), personal_scanned)
    ):
        counter["refused"] = True
        _log.warning(
            "Graph reconcile: orphan GC refused for personal nodes: personal_orphans=%d "
            "personal_scanned=%d (tune GRAPH_GC_MAX_ORPHANS / GRAPH_GC_MAX_ORPHAN_RATIO / "
            "GRAPH_GC_MIN_ORPHANS_FOR_RATIO, or run POST /kg/orphan-gc with force after a dry run)",
            len(personal_orphans),
            personal_scanned,
        )
        personal_orphans = []

    if dry_run:
        return _done()

    if shared_only:
        # Legacy scope-less nodes are left to the daily full pass: this pass reads
        # shared rows only, so it cannot tell them from a node with a live row.
        scopeless_orphans = []

    acted: list[tuple[str, dict]] = (
        [("scoped", o) for o in scoped_orphans]
        + [("id", o) for o in scopeless_orphans]
        + [("id", o) for o in personal_orphans]
    )
    if limit is not None:
        acted = acted[:limit]

    # Group 1: teardown re-reads the shared row under the per-entity lock.
    from graph import writer

    for kind, orphan in acted:
        if kind != "scoped":
            continue
        try:
            outcome = writer.teardown_shared_entity_node(
                user_id=str(orphan["uid"]),
                proj_entity_id=str(orphan["lid"]),
                target_scope=orphan["scope"],
                ms=ms,
            )
        except Exception:
            _log.exception("Graph reconcile: shared orphan teardown failed")
            counter["deleted_failed"] += 1
            continue
        if outcome == "removed":
            counter["deleted_ok"] += 1
        elif outcome == "kept":
            counter["shared_kept"] += 1
        elif outcome == "failed":
            counter["deleted_failed"] += 1

    to_delete = [o for kind, o in acted if kind == "id"]
    personal_nids = {o["nid"] for o in personal_orphans}
    finished, held = _finish_merges(ms, [o for o in to_delete if o["nid"] in personal_nids])
    counter["merges_finished"] = len(finished)
    counter["deleted_ok"] += len(finished)
    counter["deleted_failed"] += len(held)
    to_delete = [o for o in to_delete if o["nid"] not in finished | held]
    delete_cypher = (
        "UNWIND $rows AS r "
        f"MATCH (n) WHERE id(n) = r.nid AND n.user_id = r.uid AND n.lumogis_id = r.lid "
        f"AND {_gc_label_predicate('n')} "
        "WITH n, n.lumogis_id AS lid DETACH DELETE n RETURN count(lid) AS deleted"
    )
    for start in range(0, len(to_delete), _GC_DELETE_BATCH):
        batch = to_delete[start : start + _GC_DELETE_BATCH]
        try:
            res = gs.query(delete_cypher, {"rows": batch})
            # Count what FalkorDB actually deleted: a node that vanished or whose
            # id was reused since the scan fails the re-check and is not counted.
            deleted = int(res[0]["deleted"]) if res and "deleted" in res[0] else 0
            counter["deleted_ok"] += deleted
            counter["deleted_failed"] += len(batch) - deleted
        except Exception:
            _log.exception("Graph reconcile: orphan delete batch failed (rows=%d)", len(batch))
            counter["deleted_failed"] += len(batch)

    _log.info(
        "component=graph_reconcile projection_type=orphan_gc scanned=%d orphans_found=%d "
        "deleted_ok=%d deleted_failed=%d shared_kept=%d refused=%s shared_only=%s duration_ms=%d",
        counter["scanned"],
        counter["orphans_found"],
        counter["deleted_ok"],
        counter["deleted_failed"],
        counter["shared_kept"],
        counter["refused"],
        counter["shared_only"],
        int((time.monotonic() - t0) * 1000),
    )
    return _done()


# ---------------------------------------------------------------------------
# Hourly shared-node sweep (LUM-1083)
# ---------------------------------------------------------------------------

_SHARED_ORPHAN_SWEEP_JOB_ID = "graph_shared_orphan_sweep"
_SHARED_ORPHAN_SWEEP_FIRST_RUN_S = 60


def run_shared_orphan_sweep() -> None:
    """Remove shared nodes whose row is gone: the backstop for a lost ``ENTITY_UNSHARED``.

    Runs ``garbage_collect_orphan_nodes(shared_only=True)``, then
    ``evidence_cleanup.sweep_gone_items()`` for documents, chats, notes and audio
    memos (LUM-969), and never raises. A run
    that removed a node logs one WARNING, because a removal usually means an unshare
    event was lost (check the webhook secret, and that Core and the graph service run
    the same release; a merge that dropped a shared copy, or the first run after an
    upgrade, also lands here); a run that only kept or failed logs INFO; a quiet run logs nothing.
    """
    from graph.legacy_owner import adopt_default_nodes

    if not adopt_default_nodes():
        return  # their rows moved on without them: do not take them for orphans
    try:
        res = garbage_collect_orphan_nodes(shared_only=True)
    except Exception:
        _log.exception("Graph reconcile: shared orphan sweep failed")
        res = {}
    removed = int(res.get("deleted_ok", 0))
    kept = int(res.get("shared_kept", 0))
    failed = int(res.get("deleted_failed", 0))
    if removed:
        _log.warning("shared orphan sweep removed=%d kept=%d failed=%d", removed, kept, failed)
    elif kept or failed:
        _log.info("shared orphan sweep removed=%d kept=%d failed=%d", removed, kept, failed)
    try:
        evidence_cleanup.sweep_gone_items()
    except Exception as exc:
        _log.warning("Graph reconcile: item cleanup failed error=%s", type(exc).__name__)


def register_shared_orphan_sweep(scheduler) -> None:
    """Add the hourly shared-only orphan sweep to ``scheduler`` (first run 60 s later).

    One copy of the ``add_job`` options for both schedulers (the graph service and
    Core's in-process plugin). ``misfire_grace_time=None`` so a scheduler that is busy
    or starts late still runs the first sweep instead of dropping it; ``coalesce`` and
    ``max_instances=1`` from the scheduler defaults stop pile-ups.
    """
    scheduler.add_job(
        run_shared_orphan_sweep,
        trigger="interval",
        hours=1,
        next_run_time=datetime.now(timezone.utc)
        + timedelta(seconds=_SHARED_ORPHAN_SWEEP_FIRST_RUN_S),
        id=_SHARED_ORPHAN_SWEEP_JOB_ID,
        replace_existing=True,
        misfire_grace_time=None,
    )


def _is_uuid(value: object) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


_RECOUNT_CHUNK = 500
# Personal = scope absent (today's writer) or 'personal' (LUM-961 stamps it).
_PERSONAL_SCOPE = (
    "coalesce(a.scope, 'personal') = 'personal' AND coalesce(b.scope, 'personal') = 'personal'"
)


def recount_cooccurrence(user_id: str | None = None, *, dry_run: bool = False) -> dict:
    """Make every counted RELATES_TO link match Postgres (LUM-952, LUM-1178).

    The projection write only raises a count, so this is the only path that
    lowers one or removes a link with no shared source left. Each member's
    personal links come first, then the household copies of their entries, which
    are only lowered or removed: the owner's number includes private sources.
    A link of an entry Postgres does not know is left to the orphan cleanup.
    """
    out = dict.fromkeys(
        ("users", "edges_scanned", "edges_changed", "edges_removed", "skipped", "failed"), 0
    )
    gs = config.get_graph_store()
    if gs is None:
        return out
    ms = config.get_metadata_store()

    if user_id is None:
        try:
            users = [
                r["uid"]
                for r in gs.query(
                    "MATCH (a)-[r:RELATES_TO]->(b) WHERE r.co_occurrence_count IS NOT NULL "
                    "RETURN DISTINCT a.user_id AS uid",
                    {},
                )
                if r.get("uid") is not None
            ]
        except Exception:
            _log.exception("Graph reconcile: recount user scan failed")
            return out
    else:
        users = [user_id]

    for uid in users:
        out["users"] += 1
        _recount_round(gs, ms, uid, "lumogis_id", dry_run, out)
        _recount_round(gs, ms, uid, "published_from", dry_run, out)
    _log.info(
        "component=graph_reconcile projection_type=cooccurrence_recount users=%d edges_scanned=%d "
        "edges_changed=%d edges_removed=%d skipped=%d failed=%d dry_run=%s",
        out["users"],
        out["edges_scanned"],
        out["edges_changed"],
        out["edges_removed"],
        out["skipped"],
        out["failed"],
        dry_run,
    )
    return out


def _recount_scan(key: str) -> str:
    """The match for one member's counted links; ``key`` holds the entry id on a node.

    ``lumogis_id``: the member's personal links. ``published_from``: the household
    copies of their entries (count 0: the original had no count, such as a stated
    relation).
    """
    if key == "published_from":
        return (
            "MATCH (a:Entity)-[r:RELATES_TO]->(b:Entity) "
            "WHERE a.scope IN ['shared', 'system'] AND b.scope = a.scope "
            "AND a.published_from IS NOT NULL AND b.published_from IS NOT NULL "
            "AND a.published_from <> b.published_from "
            "AND r.co_occurrence_count IS NOT NULL "
        )
    personal = [label for label in _GC_LABELS if label != _GC_ENTITY_LABEL]
    a_pred = "(" + " OR ".join(f"a:{label}" for label in personal) + ")"
    b_pred = "(" + " OR ".join(f"b:{label}" for label in personal) + ")"
    return (
        f"MATCH (a)-[r:RELATES_TO]->(b) WHERE {a_pred} AND {b_pred} AND {_PERSONAL_SCOPE} "
        "AND a.lumogis_id <> b.lumogis_id AND r.co_occurrence_count IS NOT NULL "
    )


def _recount_round(gs, ms, uid: str, key: str, dry_run: bool, out: dict) -> None:
    try:
        links = paging.read_all(
            gs,
            _recount_scan(key) + "AND a.user_id = $uid AND b.user_id = $uid",
            "id(r) AS rid, id(a) AS src, id(b) AS dst, "
            f"a.{key} AS x, b.{key} AS y, r.co_occurrence_count AS c",
            by="r",
            params={"uid": uid},
        )
    except Exception:
        _log.exception("Graph reconcile: recount edge scan failed for user_id=%s", uid)
        out["failed"] += 1  # how many links it would have been is not known
        return
    out["edges_scanned"] += len(links)
    valid = [e for e in links if _is_uuid(e.get("x")) and _is_uuid(e.get("y"))]
    out["skipped"] += len(links) - len(valid)
    for start in range(0, len(valid), _RECOUNT_CHUNK):
        _recount_chunk(gs, ms, uid, key, valid[start : start + _RECOUNT_CHUNK], dry_run, out)


def _pair_truth(ms, uid: str, links: list[dict]) -> dict:
    """What Postgres says about each link's pair: ``{(x, y): (shared, stated)}``.

    ``shared`` is the number of sources both entries have, ``stated`` whether an
    active ``RELATES_TO`` row names the two. A pair has no line when one of its
    entries has no row. Rows still under ``default`` count: an install that is
    moving to its first account keeps some there for a while.
    """
    members = [uid, LEGACY_USER]
    rows = ms.fetch_all(
        "SELECT p.x::text AS x, p.y::text AS y, "
        "  (SELECT count(DISTINCT a.evidence_id) FROM entity_relations a "
        "   JOIN entity_relations b ON b.source_id = p.y AND b.evidence_id = a.evidence_id "
        "     AND b.user_id = a.user_id "
        "   WHERE a.source_id = p.x AND a.user_id = ANY(%s)) AS n, "
        # SCOPE-EXEMPT: entity_edges is per-member (no scope column); user_id-bound.
        "  EXISTS (SELECT 1 FROM entity_edges s WHERE s.user_id = ANY(%s) AND s.bank = %s "
        "    AND s.relation_type = 'RELATES_TO' AND s.valid_until IS NULL "
        "    AND s.src_entity_id IN (p.x::text, p.y::text) "
        "    AND s.dst_entity_id IN (p.x::text, p.y::text) "
        "    AND s.src_entity_id <> s.dst_entity_id) AS stated "
        "FROM unnest(%s::uuid[], %s::uuid[]) AS p(x, y) "
        # SCOPE-EXEMPT: asks only whether the member's own entry rows exist.
        "WHERE EXISTS (SELECT 1 FROM entities e WHERE e.entity_id = p.x AND e.user_id = ANY(%s)) "
        "  AND EXISTS (SELECT 1 FROM entities e WHERE e.entity_id = p.y AND e.user_id = ANY(%s))",
        (
            members,
            members,
            _default_graph_bank(),
            [str(e["x"]) for e in links],
            [str(e["y"]) for e in links],
            members,
            members,
        ),
    )
    return {(str(r["x"]), str(r["y"])): (int(r["n"]), bool(r["stated"])) for r in rows}


def _recount_chunk(gs, ms, uid: str, key: str, links: list[dict], dry_run: bool, out: dict) -> None:
    household = key == "published_from"
    try:
        truth = _pair_truth(ms, uid, links)
    except Exception:
        _log.exception("Graph reconcile: recount read failed for user_id=%s", uid)
        out["failed"] += len(links)
        return
    lower: list[tuple[dict, int | None]] = []  # (link, new count; None takes it off)
    drop: list[tuple[dict, None]] = []
    for e in links:
        line = truth.get((str(e["x"]), str(e["y"])))
        if line is None:
            out["skipped"] += 1
            continue
        shared, stated = line
        have = int(e.get("c") or 0)
        if shared == 0 and not stated:
            drop.append((e, None))
            continue
        if household:
            value = min(have, shared)
        else:
            value = shared or None
        if value != have:
            lower.append((e, value))

    if dry_run:
        out["edges_changed"] += len(lower)
        out["edges_removed"] += len(drop)
        return
    written: list[tuple[dict, int]] = []  # (link, the count it has now)
    for items, action, result in (
        (lower, "SET r.co_occurrence_count = row.v RETURN count(r) AS cnt", "edges_changed"),
        (drop, "WITH r, 1 AS one DELETE r RETURN count(one) AS cnt", "edges_removed"),
    ):
        if not items:
            continue
        try:
            out[result] += _write_links(gs, uid, key, items, action)
        except Exception:
            _log.exception("Graph reconcile: recount write failed for user_id=%s", uid)
            out["failed"] += len(items)
            continue
        written += [(e, value or 0) for e, value in items]
    if written:
        _put_back(gs, ms, uid, key, written)


def _write_links(gs, uid: str, key: str, items: list[tuple], action: str) -> int:
    """Run ``action`` on many links with one query; returns how many matched.

    Matched as in ``temporal.write_edge_stamps``, and again by both entry ids:
    FalkorDB reuses the internal ids of deleted edges.
    """
    res = gs.query(
        "MATCH (a) WHERE id(a) IN $srcs "
        "MATCH (a)-[r:RELATES_TO]->(b) "
        "WHERE id(r) IN $rids AND r.co_occurrence_count IS NOT NULL "
        "WITH a, r, b, $rows[toString(id(r))] AS row "
        "WHERE a.user_id = $uid AND b.user_id = $uid "
        f"AND a.{key} = row.x AND b.{key} = row.y "
        f"{action}",
        {
            "uid": uid,
            "srcs": sorted({e["src"] for e, _ in items}),
            "rids": [e["rid"] for e, _ in items],
            "rows": {
                str(e["rid"]): {"x": str(e["x"]), "y": str(e["y"]), "v": value}
                for e, value in items
            },
        },
    )
    return int((res or [{}])[0].get("cnt") or 0)


def _put_back(gs, ms, uid: str, key: str, written: list[tuple[dict, int]]) -> None:
    """Read the written pairs again and raise those a new source has reached meanwhile.

    A source saved after this read is projected after our write, so it is not lost.
    A household copy never gets more than it had before the pass.
    """
    try:
        truth = _pair_truth(ms, uid, [e for e, _ in written])
    except Exception:
        _log.exception("Graph reconcile: recount second read failed for user_id=%s", uid)
        return
    copy_scope = ", r.scope = a.scope" if key == "published_from" else ""
    for e, count in written:
        n = truth.get((str(e["x"]), str(e["y"])), (0, False))[0]
        if key == "published_from":
            n = min(n, int(e["c"]))
        if n <= count:
            continue
        try:
            gs.query(
                f"MATCH (a) WHERE id(a) = $src AND a.user_id = $uid AND a.{key} = $x "
                f"MATCH (b) WHERE id(b) = $dst AND b.user_id = $uid AND b.{key} = $y "
                "MERGE (a)-[r:RELATES_TO]->(b) "
                "SET r.co_occurrence_count = CASE "
                "WHEN coalesce(r.co_occurrence_count, 0) < $n THEN $n "
                "ELSE r.co_occurrence_count END, "
                f"r.user_id = $uid{copy_scope}",
                {
                    "src": e["src"],
                    "dst": e["dst"],
                    "x": str(e["x"]),
                    "y": str(e["y"]),
                    "uid": uid,
                    "n": n,
                },
            )
        except Exception:
            _log.exception("Graph reconcile: recount put-back failed for user_id=%s", uid)


# ---------------------------------------------------------------------------
# Temporal backfill (LUM-104) — idempotent, LLM-free, app-side normalised
# ---------------------------------------------------------------------------


def _normalised_backfill_valid_at(last_seen: object, ts: object) -> str:
    """Compute the backfill valid_at value in the fixed graph format.

    Sources, in order: RELATES_TO ``last_seen_at`` (legacy bare-isoformat
    values from ``_now_iso()`` included), MENTIONS/DISCUSSED_IN ``timestamp``,
    else now. ALWAYS normalised app-side through parse_graph_ts/to_graph_ts —
    a Cypher-side ``coalesce`` copy would seed a mixed-format corpus that
    silently breaks lexicographic ordering (the ``Z`` vs ``.`` byte).
    """
    for candidate in (last_seen, ts):
        if candidate:
            try:
                return to_graph_ts(parse_graph_ts(str(candidate)))
            except (ValueError, TypeError):
                _log.warning("temporal backfill: unparseable timestamp — using now")
    return to_graph_ts(now_utc())


def backfill_temporal_properties(gs=None, batch_size: int = 500) -> dict:
    """Backfill LUM-104 temporal properties onto pre-existing graph state.

    Two passes, both idempotent (re-runs match nothing):

    1. **Edges** — for each type in TEMPORAL_EDGE_TYPES, batch-read edges
       missing ``valid_at``, normalise a proxy value app-side (honest but
       coarse: last-seen time), and stamp ``valid_at`` / ``created_at`` /
       ``edge_uid`` / ``contradiction_count`` per edge. ``edge_uid`` is a
       fresh app-side uuid4 per matched edge, never generated in Cypher.
       ``last_seen_at`` itself is left untouched (not a temporal property).
    2. **Evidence nodes** — stamp ``temporal_checked_at`` +
       ``temporal_check_status='backfill'`` on every node missing the stamp,
       so the hourly sweep never LLM-churns the historical corpus.

    Edges are written one batch per query. A batch that fails, or stamps nothing,
    ends the pass for that edge type (the next run picks it up), so it cannot spin
    on the same rows. Returns a counter dict.
    """
    counter = {
        "edges_scanned": 0,
        "edges_stamped": 0,
        "edges_failed": 0,
        "evidence_stamped": 0,
        "duration_ms": 0,
    }
    t0 = time.monotonic()

    gs = gs if gs is not None else config.get_graph_store()
    if gs is None:
        _log.debug("temporal backfill: graph store unavailable — skipping")
        counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
        return counter

    for edge_type in TEMPORAL_EDGE_TYPES:
        while True:
            try:
                rows = gs.query(
                    f"MATCH (a)-[r:{edge_type}]->() WHERE r.valid_at IS NULL "
                    "RETURN id(r) AS rid, id(a) AS src, r.last_seen_at AS last_seen, "
                    "r.timestamp AS ts "
                    f"LIMIT {int(batch_size)}",
                    {},
                )
            except Exception:
                _log.exception("temporal backfill: read failed type=%s", edge_type)
                break
            if not rows:
                break
            counter["edges_scanned"] += len(rows)
            try:
                stamped = write_edge_stamps(
                    gs,
                    [
                        {
                            "rid": r["rid"],
                            "src": r["src"],
                            "v": _normalised_backfill_valid_at(r.get("last_seen"), r.get("ts")),
                        }
                        for r in rows
                    ],
                )
            except Exception:
                # The next read would return the same edges: leave this type to
                # the next run.
                _log.exception("temporal backfill: write failed type=%s", edge_type)
                counter["edges_failed"] += len(rows)
                break
            counter["edges_stamped"] += stamped
            if stamped == 0 or len(rows) < batch_size:
                break

    now_ts = to_graph_ts(now_utc())
    # Recency cutoff (verify-plan fix): "unstamped" is ALSO the pipeline's
    # sweep-retry marker — a transiently failed recent episode is deliberately
    # left unstamped so the hourly sweep re-drives it. Only nodes older than
    # the cutoff are backfill-stamped, so the nightly reconcile cannot convert
    # pending retries into permanently skipped episodes. Nodes with no
    # timestamp at all ('' sorts before any cutoff) are historical stubs and
    # are stamped. An episode an operator re-queued (retry_judge_failed) can be
    # old, so its marker keeps it for the sweep too.
    cutoff = to_graph_ts(now_utc() - timedelta(hours=24))
    for label in set(EVIDENCE_TYPE_LABEL_MAP.values()):
        while True:
            try:
                rows = gs.query(
                    f"MATCH (n:{label}) WHERE n.temporal_checked_at IS NULL "
                    "AND coalesce(n.created_at, n.ingested_at, n.transcribed_at, '') "
                    "< $cutoff "
                    f"AND n.{PROP_TEMPORAL_RETRY} IS NULL "
                    f"WITH n LIMIT {int(batch_size)} "
                    "SET n.temporal_checked_at = $now_ts, "
                    "n.temporal_check_status = $status "
                    "RETURN count(n) AS cnt",
                    {"now_ts": now_ts, "status": STATUS_BACKFILL, "cutoff": cutoff},
                )
            except Exception:
                _log.exception("temporal backfill: evidence stamp failed label=%s", label)
                break
            cnt = int((rows or [{}])[0].get("cnt") or 0)
            counter["evidence_stamped"] += cnt
            if cnt < batch_size:
                break

    counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
    _log.info(
        "component=graph_reconcile projection_type=temporal_backfill edges_scanned=%d "
        "edges_stamped=%d edges_failed=%d evidence_stamped=%d duration_ms=%d",
        counter["edges_scanned"],
        counter["edges_stamped"],
        counter["edges_failed"],
        counter["evidence_stamped"],
        counter["duration_ms"],
    )
    return counter


# ---------------------------------------------------------------------------
# Typed entity_edges replay (LUM-580)
# ---------------------------------------------------------------------------

# Relation labels are interpolated into Cypher (FalkorDB cannot bind a
# relationship type as a parameter). Values were validated against
# RELATION_TYPES at write time; this shape guard is defence-in-depth for the
# interpolation and is self-contained (the graph tree does not import the
# orchestrator's RELATION_TYPES allowlist).
_REL_TYPE_RE = re.compile(r"[A-Z_]+")

# LUM-599: how many replays that did not attach an edge gets before the pass
# stops scanning it. The reconcile runs daily (03:00), so the default is about a
# week of misses. The async node race the replay exists for resolves within
# seconds, and reconcile_entities (which runs first in the same pass) repairs a
# failed node MERGE, so an edge still unattached after a week points at a node
# that is not coming. Paths that give an edge a new chance reset the counter
# (see migration 080), and an operator can retry everything with
# ``UPDATE entity_edges SET reconcile_attempts = 0 WHERE graph_projected_at IS NULL``.
EDGE_MAX_ATTEMPTS_ENV = "GRAPH_RECONCILE_EDGE_MAX_ATTEMPTS"
DEFAULT_EDGE_MAX_ATTEMPTS = 7


def edge_max_attempts() -> int:
    """Read the LUM-599 attempt cap; a bad or < 1 value falls back to the default.

    Read per call (not at import) so an operator change applies on the next
    pass, and so tests can set it with ``monkeypatch.setenv``.
    """
    raw = os.environ.get(EDGE_MAX_ATTEMPTS_ENV, "").strip()
    if not raw:
        return DEFAULT_EDGE_MAX_ATTEMPTS
    try:
        value = int(raw)
    except ValueError:
        _log.warning(
            "Graph reconcile: %s=%r is not an integer — using %d",
            EDGE_MAX_ATTEMPTS_ENV,
            raw,
            DEFAULT_EDGE_MAX_ATTEMPTS,
        )
        return DEFAULT_EDGE_MAX_ATTEMPTS
    if value < 1:
        _log.warning(
            "Graph reconcile: %s=%d is below 1 — using %d",
            EDGE_MAX_ATTEMPTS_ENV,
            value,
            DEFAULT_EDGE_MAX_ATTEMPTS,
        )
        return DEFAULT_EDGE_MAX_ATTEMPTS
    return value


# The scan and the aged-out count share these clauses, and they match the
# predicate of idx_entity_edges_reconcile_stale (migration 080) word for word so
# the planner can use that partial index. Change all three together.
_EDGE_STALE_WHERE = (
    "graph_projected_at IS NULL AND valid_until IS NULL AND relation_type <> 'RELATES_TO' "
)


def remove_archived_relations() -> dict:
    """Remove stated relations from the graph once every row stating them is archived (LUM-1178).

    Core does this itself only where it holds a graph store. Only an edge without
    a count and without an ``evidence_id`` (the code graph's) is deleted. An
    edge with no row at all is left to the merge prune. ``RELATES_TO`` has no
    direction: it goes, both ways, only when the rows of both ways are archived.
    """
    out = {"scanned": 0, "removed": 0, "failed": 0}
    ms = config.get_metadata_store()
    keys = ms.fetch_all(
        # SCOPE-EXEMPT: entity_edges is per-member (no scope column); user_id is selected.
        "SELECT user_id, bank, "
        "  CASE WHEN relation_type = 'RELATES_TO' THEN LEAST(src_entity_id, dst_entity_id) "
        "    ELSE src_entity_id END AS src, "
        "  CASE WHEN relation_type = 'RELATES_TO' THEN GREATEST(src_entity_id, dst_entity_id) "
        "    ELSE dst_entity_id END AS dst, "
        "  relation_type AS rel "
        "FROM entity_edges "
        "GROUP BY 1, 2, 3, 4, 5 "
        "HAVING bool_and(valid_until IS NOT NULL)"
    )
    out["scanned"] = len(keys)
    groups: dict[tuple, list[list[str]]] = {}
    for row in keys:
        group = (str(row["bank"]), str(row["user_id"]), str(row["rel"]))
        groups.setdefault(group, []).append([str(row["src"]), str(row["dst"])])

    for (bank, uid, rel), pairs in groups.items():
        if not _REL_TYPE_RE.fullmatch(rel):
            continue
        try:
            gs = config.get_graph_store(bank)
        except Exception:
            _log.warning("Graph reconcile: archived relation unresolvable bank=%s — skipping", bank)
            continue
        if gs is None:
            continue
        for start in range(0, len(pairs), _RECOUNT_CHUNK):
            chunk = pairs[start : start + _RECOUNT_CHUNK]
            ways = chunk
            if rel == "RELATES_TO":
                ways = chunk + [[dst, src] for src, dst in chunk if src != dst]
            try:
                res = gs.query(
                    f"MATCH (a)-[r:{rel}]->(b) WHERE a.user_id = $uid AND b.user_id = $uid "
                    "AND r.evidence_id IS NULL AND r.co_occurrence_count IS NULL "
                    "AND [a.lumogis_id, b.lumogis_id] IN $pairs "
                    "WITH r, 1 AS one DELETE r RETURN count(one) AS cnt",
                    {"uid": uid, "pairs": ways},
                )
            except Exception:
                _log.exception("Graph reconcile: archived relation delete failed user_id=%s", uid)
                out["failed"] += len(chunk)
                continue
            removed = int((res or [{}])[0].get("cnt") or 0)
            out["removed"] += removed
            if not removed:
                continue
            # A relation stated again in the meantime goes back with the replay.
            try:
                ms.execute(
                    # SCOPE-EXEMPT: the member's own rows, stamps only.
                    "UPDATE entity_edges SET graph_projected_at = NULL, reconcile_attempts = 0 "
                    "WHERE user_id = %s AND bank = %s AND relation_type = %s "
                    "AND valid_until IS NULL AND (src_entity_id, dst_entity_id) IN "
                    "(SELECT * FROM unnest(%s::text[], %s::text[]))",
                    (uid, bank, rel, [p[0] for p in ways], [p[1] for p in ways]),
                )
            except Exception:
                _log.exception("Graph reconcile: archived relation unstamp failed user_id=%s", uid)
    _log.info(
        "component=graph_reconcile projection_type=archived_relations scanned=%d removed=%d "
        "failed=%d",
        out["scanned"],
        out["removed"],
        out["failed"],
    )
    return out


def reconcile_entity_edges(limit: int | None = None) -> dict:
    """Replay active, stale, non-``RELATES_TO`` typed ``entity_edges`` (LUM-580).

    A typed edge projects synchronously (``services/entity_edges.py::_project_edge``)
    but the entity NODE it attaches to is MERGE'd asynchronously
    (``fire_background``). On a first-mention entity the edge fires before the
    node exists, so the MATCH-only ``MERGE`` no-ops and the edge is dropped. This
    pass replays every edge the live path did not stamp.

    Correctness invariants:
      * **Stale = ``graph_projected_at IS NULL`` only.** ``entity_edges`` has no
        ``updated_at`` and a projected typed edge is immutable, so there is no
        "changed since projection" case (unlike the entities/file_index passes).
      * **Excludes ``RELATES_TO``.** FalkorDB ``MERGE (a)-[:RELATES_TO]->(b)``
        matches the single co-occurrence aggregate slot (owned by
        ``reconcile_entities`` / ``_update_cooccurrence_edges``); this pass never
        MERGEs, SETs, or reads that slot.
      * **Bank-scoped.** ``entity_edges`` carries a ``bank``; each edge projects
        onto ``get_graph_store(bank)`` — a ``coding`` edge MATCHes nothing on the
        default ``personal`` graph.
      * **Stamp only on attach.** The MATCH-only ``MERGE`` never raises when a
        node is absent, so attachment is read back via ``count(r)``. A row that
        did not attach is left unstamped (``skipped``) and retried next pass —
        never stamp a projection that did not attach.
      * **Bounded retries (LUM-599).** A row that did not attach has its
        ``reconcile_attempts`` incremented. Rows at :func:`edge_max_attempts`
        or above are left out of the scan and reported as ``aged_out``. The
        scan orders by ``reconcile_attempts`` so fresh misses come first when
        ``limit`` truncates it. A confirmed attach resets the counter to 0. Only
        a real miss counts: a FalkorDB error, an unresolvable bank or a disabled
        graph leaves the counter alone.
    """
    counter = _empty_counter("entity_edge")
    counter["skipped"] = 0  # node not yet present (async race) -> retried next pass
    counter["aged_out"] = 0  # LUM-599: retry budget spent -> no longer scanned
    t0 = time.monotonic()

    ms = config.get_metadata_store()
    max_attempts = edge_max_attempts()
    lim = _stale_limit_clause(limit)
    stale = ms.fetch_all(
        "SELECT id, user_id, bank, src_entity_id, dst_entity_id, relation_type "  # noqa: S608
        "FROM entity_edges "
        f"WHERE {_EDGE_STALE_WHERE}"
        "AND reconcile_attempts < %s "
        "ORDER BY reconcile_attempts, id "
        f"{lim}",
        (max_attempts,),
    )
    counter["scanned"] = len(stale)
    try:
        aged = ms.fetch_one(
            "SELECT count(*) AS n FROM entity_edges "  # noqa: S608
            f"WHERE {_EDGE_STALE_WHERE}"
            "AND reconcile_attempts >= %s",
            (max_attempts,),
        )
        counter["aged_out"] = int((aged or {}).get("n") or 0)
    except Exception:
        # Diagnostic only — never fail the pass over the count.
        _log.warning("Graph reconcile: entity_edge aged-out count failed", exc_info=True)

    gs_by_bank: dict = {}
    for row in stale:
        bank = str(row.get("bank") or "personal")
        if bank not in gs_by_bank:
            # get_graph_store validates the bank and RAISES on an unknown value.
            # Reconcile reads historical rows (predating write-time validation,
            # data migrations, direct writes), so a single malformed bank must
            # not abort the whole reconciliation run — skip the row and continue.
            try:
                gs_by_bank[bank] = config.get_graph_store(bank)
            except Exception:
                _log.warning("Graph reconcile: entity_edge unresolvable bank=%s — skipping", bank)
                gs_by_bank[bank] = None
        gs = gs_by_bank[bank]
        if gs is None:
            counter["skipped"] += 1
            continue

        rel = str(row.get("relation_type") or "").strip().upper()
        if not rel or rel == "RELATES_TO" or not _REL_TYPE_RE.fullmatch(rel):
            # RELATES_TO is excluded by the scan too; this is belt-and-braces so
            # the co-occurrence slot can never be touched even on a bad row.
            counter["skipped"] += 1
            continue

        try:
            rows = gs.query(
                # Shape-identical to services/entity_edges.py::_project_edge (the
                # canonical live projection), plus RETURN count(r) to read attach.
                "MATCH (a {lumogis_id: $src, user_id: $user_id}), "
                "(b {lumogis_id: $dst, user_id: $user_id}) "
                f"MERGE (a)-[r:{rel}]->(b) "
                "SET r.user_id = $user_id "
                "RETURN count(r) AS attached",
                {
                    "src": row["src_entity_id"],
                    "dst": row["dst_entity_id"],
                    "user_id": row["user_id"],
                },
            )
        except Exception:
            _log.warning(
                "Graph reconcile: entity_edge projection failed id=%s rel=%s",
                row.get("id"),
                rel,
            )
            counter["projected_failed"] += 1
            continue

        # Defensive parse (symmetric with _project_edge): an unexpected result
        # shape degrades to "not attached", never crashes the pass.
        attached = (
            isinstance(rows, (list, tuple))
            and bool(rows)
            and isinstance(rows[0], dict)
            and bool(rows[0].get("attached"))
        )
        if not attached:
            counter["skipped"] += 1
            # LUM-599: a real miss (the query ran, a node is absent) spends one
            # attempt. Best-effort: a failed increment only means one more retry.
            try:
                ms.execute(
                    "UPDATE entity_edges SET reconcile_attempts = reconcile_attempts + 1 "
                    "WHERE id = %s AND graph_projected_at IS NULL",
                    (row["id"],),
                )
            except Exception:
                _log.warning(
                    "Graph reconcile: entity_edge attempt increment failed id=%s", row.get("id")
                )
            continue

        counter["projected_ok"] += 1
        try:
            ms.execute(
                "UPDATE entity_edges SET graph_projected_at = now(), reconcile_attempts = 0 "
                "WHERE id = %s",
                (row["id"],),
            )
            counter["stamped"] += 1
        except Exception:
            _log.warning("Graph reconcile: entity_edge stamp failed id=%s", row.get("id"))

    counter["duration_ms"] = int((time.monotonic() - t0) * 1000)
    _log_counter(counter)
    # `skipped` (edges still waiting on an async node MERGE, or unresolvable
    # rows) and `aged_out` (LUM-599: retry budget spent, no longer scanned) are
    # the key diagnostics for this pass and are not in the shared _log_counter
    # format — surface them on their own line.
    _log.info(
        "component=graph_reconcile projection_type=entity_edge skipped=%d aged_out=%d "
        "max_attempts=%d",
        counter["skipped"],
        counter["aged_out"],
        max_attempts,
    )
    return counter


# ---------------------------------------------------------------------------
# Combined entry point (called by APScheduler and backfill endpoint)
# ---------------------------------------------------------------------------


def _guarded(step) -> dict | None:
    """Run one of the passes that remove links; a failure never stops the run."""
    try:
        return step()
    except Exception:
        _log.exception("Graph reconcile: pass failed")
        return None


def run_reconciliation(limit_per_type: int | None = None) -> dict:
    """Run all five reconciliation passes and return a combined summary dict.

    Safe to call repeatedly — all graph writes are idempotent.
    If the graph store is unavailable, all passes return with scanned=0
    and no errors are raised (the caller sees a valid result dict).

    Arguments:
        limit_per_type: optional cap on rows processed per table per run.
                        None = process all stale rows (default for scheduler).
                        Set a small value (e.g. 500) for incremental backfill.
    """
    t0 = time.monotonic()
    _log.info(
        "Graph reconciliation: starting (limit_per_type=%s)",
        limit_per_type if limit_per_type is not None else "unlimited",
    )

    # LUM-31: before every pass, so the replays find the nodes under their new owner
    # and the orphan pass does not delete them.
    from graph.legacy_owner import adopt_default_nodes

    adopted = adopt_default_nodes()

    results = {
        "documents": reconcile_documents(limit=limit_per_type),
        "entities": reconcile_entities(limit=limit_per_type),
        # LUM-586: shared-scope entity projection backstop. Kept OUT of the
        # summed _proj_keys totals below (own unit, like entity_edges/orphan_gc)
        # so existing total assertions stay stable.
        "shared_entities": reconcile_shared_entities(limit=limit_per_type),
        "sessions": reconcile_sessions(limit=limit_per_type),
        "notes": reconcile_notes(limit=limit_per_type),
        "audio": reconcile_audio(limit=limit_per_type),
        # LUM-1178: before the replay, which puts back what is stated again. Waits,
        # like the recount below, while old data still moves to its first account.
        "archived_relations": _guarded(remove_archived_relations) if adopted else None,
        # LUM-580: typed entity_edges replay. Kept OUT of the summed _proj_keys
        # totals below (it carries an extra `skipped` key and a distinct unit),
        # mirroring how orphan_gc reports its own shape.
        "entity_edges": reconcile_entity_edges(limit=limit_per_type),
        "orphan_gc": garbage_collect_orphan_nodes(limit=limit_per_type, dry_run=not adopted),
    }
    results["cooccurrence"] = _guarded(recount_cooccurrence) if adopted else None

    # LUM-104: temporal-property backfill rides the daily reconcile only when
    # the feature flag is on (idempotent — post-first-run passes match nothing).
    if temporal_feature_enabled():
        results["temporal_backfill"] = backfill_temporal_properties()

    # Per-projection counters use different key names; sum only the
    # projection passes (orphan_gc has its own deleted_* shape).
    _proj_keys = ("documents", "entities", "sessions", "notes", "audio")
    totals = {
        "scanned": sum(results[k]["scanned"] for k in _proj_keys),
        "projected_ok": sum(results[k]["projected_ok"] for k in _proj_keys),
        "projected_failed": sum(results[k]["projected_failed"] for k in _proj_keys),
        "stamped": sum(results[k]["stamped"] for k in _proj_keys),
        "orphans_deleted": results["orphan_gc"]["deleted_ok"],
        # LUM-952: a refused pass must be visible in the summary, not only the log.
        "orphan_gc_refused": bool(results["orphan_gc"].get("refused", False)),
        "duration_ms": int((time.monotonic() - t0) * 1000),
    }
    results["totals"] = totals

    _log.info(
        "component=graph_reconcile projection_type=ALL scanned=%d projected_ok=%d "
        "projected_failed=%d stamped=%d duration_ms=%d",
        totals["scanned"],
        totals["projected_ok"],
        totals["projected_failed"],
        totals["stamped"],
        totals["duration_ms"],
    )

    # Write completion timestamp to kg_settings for the job-status endpoint.
    try:
        ms = config.get_metadata_store()
        now_iso = datetime.now(timezone.utc).isoformat()
        ms.execute(
            "INSERT INTO kg_settings (key, value) VALUES ('_job_last_reconciliation', %s) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            (now_iso,),
        )
    except Exception:
        _log.warning(
            "run_reconciliation: failed to write _job_last_reconciliation timestamp to kg_settings",
            exc_info=True,
        )

    return results
