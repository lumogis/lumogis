# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Repair links that merges before LUM-569 left in the graph (LUM-1122).

Started by an admin only: nothing schedules it or runs it after an update. The first
call is a preview; applying needs the ``plan`` code of a preview of the same links.

Two things can be told apart with certainty, because of how edges have always been
written:

* **Wrong link**: an edge between an entity and a node of a different member. Every
  writer binds both ends to one ``user_id``; only the old merge matched nodes by
  ``lumogis_id`` alone, and a Document's is its file path, which two members can
  share. ``DISCUSSED_IN`` is the exception: until LUM-1139 its writer found the session
  by id without an owner check, so old edges of that kind can be wrong, and an
  ownership change (``db_default_user_remap``) can also leave one. Those go only when
  the entity has the same edge to its own member's node.
* **Double link**: several edges with the same start, type, end, ``scope`` and
  ``evidence_id``. Every writer MERGEs on (part of) that key.

Everything else is counted and left alone: edges with an ownerless end, and an entity
linked to itself.
"""

from __future__ import annotations

import hashlib
import json
import logging

import config
from graph.schema import EdgeType
from graph.schema import NodeLabel
from graph.writer import _SAFE_REL_TYPE
from graph.writer import _reconcile_pair_props
from graph.writer import _safe_props

_log = logging.getLogger(__name__)

_LABELS = (*NodeLabel.ENTITY_LABELS, NodeLabel.SHARED_ENTITY)
_BATCH = 500
# NULL (an ownerless end) counts as "not another member's".
_OTHER_OWNER = "coalesce(e.user_id <> o.user_id, false)"


def _wrong_links(gs) -> tuple[list[dict], int]:
    """Edges to another member's node, and how many chat edges are undecidable."""
    found: dict[int, dict] = {}
    has_own_copy: set[int] = set()
    for label in _LABELS:
        for row in gs.query(
            f"MATCH (e:{label})-[r]-(o) WHERE {_OTHER_OWNER} "
            "RETURN id(r) AS rid, type(r) AS rel, id(startNode(r)) AS src, "
            "e.lumogis_id AS entity_id, e.user_id AS member, o.user_id AS other_member, "
            "labels(o)[0] AS other_kind"
        ):
            # Two entities: the edge is seen from both ends.
            found.setdefault(row["rid"], row)
        has_own_copy.update(
            row["rid"]
            for row in gs.query(
                f"MATCH (e:{label})-[r:{EdgeType.DISCUSSED_IN}]->(o) WHERE {_OTHER_OWNER} "
                f"MATCH (e)-[:{EdgeType.DISCUSSED_IN}]->(own) "
                "WHERE own.lumogis_id = o.lumogis_id AND own.user_id = e.user_id "
                "RETURN DISTINCT id(r) AS rid"
            )
        )
    wrong = [
        row
        for rid, row in sorted(found.items())
        if row["rel"] != EdgeType.DISCUSSED_IN or rid in has_own_copy
    ]
    return wrong, len(found) - len(wrong)


def _double_links(gs) -> list[dict]:
    """Groups of edges that share one MERGE key."""
    found: dict[tuple, dict] = {}
    for label in _LABELS:
        for pattern in (f"(e:{label})-[r]->(o)", f"(e:{label})<-[r]-(o)"):
            for row in gs.query(
                f"MATCH {pattern} WHERE id(e) <> id(o) AND NOT {_OTHER_OWNER} "
                "WITH id(startNode(r)) AS src, id(endNode(r)) AS dst, type(r) AS rel, "
                "coalesce(r.scope, '') AS scope, coalesce(r.evidence_id, '') AS evidence, "
                "e.lumogis_id AS entity_id, e.user_id AS member, labels(o)[0] AS other_kind, "
                "collect(id(r)) AS rids WHERE size(rids) > 1 "
                "RETURN src, dst, rel, scope, evidence, entity_id, member, other_kind, rids"
            ):
                key = tuple(row[k] for k in ("src", "dst", "rel", "scope", "evidence"))
                found.setdefault(key, {**row, "rids": sorted(row["rids"])})
    return [found[key] for key in sorted(found)]


def _count_left_alone(gs) -> dict:
    no_owner: set[int] = set()
    to_itself = 0
    for label in _LABELS:
        no_owner.update(
            row["rid"]
            for row in gs.query(
                f"MATCH (e:{label})-[r]-(o) WHERE e.user_id IS NULL OR o.user_id IS NULL "
                "RETURN DISTINCT id(r) AS rid"
            )
        )
        rows = gs.query(f"MATCH (e:{label})-[r]->(e) RETURN count(r) AS n")
        to_itself += rows[0]["n"] if rows else 0
    return {"owner_unknown": len(no_owner), "entity_to_itself": to_itself}


def _plan_code(wrong: list[dict], double: list[dict]) -> str:
    """Identifies exactly the edges a preview listed.

    Properties are left out on purpose: they change with every ingest, and the fold
    reads them again when it writes.
    """
    edges = [
        [[w["rid"], w["rel"], w["src"], w["member"], w["other_member"]] for w in wrong],
        [[d["src"], d["dst"], d["rel"], d["scope"], d["evidence"], d["rids"]] for d in double],
    ]
    return hashlib.sha256(json.dumps(edges).encode()).hexdigest()[:16]


def _remove_wrong(gs, rel: str, batch: list[dict]) -> int:
    # Internal ids are reused after a delete, so the condition is checked again here.
    rows = gs.query(
        f"MATCH (e)-[r:{rel}]->(o) WHERE id(e) IN $srcs AND id(r) IN $rids AND {_OTHER_OWNER} "
        "DELETE r RETURN count(r) AS n",
        {"srcs": sorted({w["src"] for w in batch}), "rids": [w["rid"] for w in batch]},
    )
    return int(rows[0]["n"]) if rows else 0


def _fold_double(gs, group: dict) -> int:
    """Keep the edge with the lowest id, with the group's reconciled properties."""
    ends = {"from_nid": group["src"], "to_nid": group["dst"]}
    between = (
        f"MATCH (a)-[r:{group['rel']}]->(b) WHERE id(a) = $from_nid AND id(b) = $to_nid "
        "AND coalesce(r.scope, '') = $match_scope "
        "AND coalesce(r.evidence_id, '') = $match_evidence "
    )
    match = {**ends, "match_scope": group["scope"], "match_evidence": group["evidence"]}
    rows = gs.query(
        between + "AND id(r) IN $rids RETURN id(r) AS rid, properties(r) AS props ORDER BY rid",
        {**match, "rids": group["rids"]},
    )
    if len(rows) < 2:
        return 0
    kept = dict(rows[0]["props"] or {})
    final = kept
    for row in rows[1:]:
        final = _reconcile_pair_props(dict(row["props"] or {}), final)
    # Only what differs is written; a dropped ``invalid_at`` is set to NULL (= removed).
    changes = {key: final.get(key) for key in {*kept, *final} if final.get(key) != kept.get(key)}
    names, params = _safe_props(changes, reserved={*match, "keep"})
    if names:
        gs.query(
            between + "AND id(r) = $keep SET " + ", ".join(f"r.{n} = ${n}" for n in names),
            {**params, **match, "keep": rows[0]["rid"]},
        )
    gs.query(
        between + "AND id(r) IN $drop DELETE r",
        {**match, "drop": [row["rid"] for row in rows[1:]]},
    )
    return len(rows) - 1


def _items(wrong: list[dict], double: list[dict]) -> list[dict]:
    """What the admin sees: ids and kinds. Never a name or a node's own id, because a
    Document's is its file path and the admin may not be allowed to see either."""
    shown = ("entity_id", "member", "rel", "other_kind")
    return [
        {"change": "remove", **{k: w[k] for k in shown}, "other_member": w["other_member"]}
        for w in wrong
    ] + [{"change": "fold", **{k: d[k] for k in shown}, "links": len(d["rids"])} for d in double]


def repair_merge_links(*, plan: str | None = None, max_items: int = 100) -> dict:
    """Preview the repair, or apply it when ``plan`` is the code of that preview.

    With a ``plan`` that no longer matches, nothing is changed: ``refused`` is true and
    the result is a new preview. A failed scan raises, so a broken graph never reads
    as "nothing to repair".
    """
    gs = config.get_graph_store()
    if gs is None:
        raise RuntimeError("graph store unavailable")
    wrong, undecided_chats = _wrong_links(gs)
    double = _double_links(gs)
    items = _items(wrong, double)
    out = {
        "plan": _plan_code(wrong, double),
        "applied": False,
        "refused": False,
        "wrong_links": len(wrong),
        "double_links": sum(len(d["rids"]) - 1 for d in double),
        "left_alone": {"other_members_chat": undecided_chats, **_count_left_alone(gs)},
        "items": items[:max_items],
        "items_not_shown": max(0, len(items) - max_items),
    }
    if plan is None:
        return out
    if plan != out["plan"]:
        return {**out, "refused": True}

    removed = folded = failed = 0
    for rel in sorted({w["rel"] for w in wrong}):
        links = [w for w in wrong if w["rel"] == rel]
        if not _SAFE_REL_TYPE.match(rel):
            failed += len(links)
            continue
        for start in range(0, len(links), _BATCH):
            batch = links[start : start + _BATCH]
            try:
                removed += _remove_wrong(gs, rel, batch)
            except Exception:
                _log.exception("Graph merge repair: removing %d %s link(s) failed", len(batch), rel)
                failed += len(batch)
    for group in double:
        try:
            if not _SAFE_REL_TYPE.match(group["rel"]):
                raise ValueError("unsafe relation type")
            folded += _fold_double(gs, group)
        except Exception:
            _log.exception("Graph merge repair: folding a %s link failed", group["rel"])
            failed += len(group["rids"]) - 1
    _log.info(
        "component=graph_merge_repair wrong_removed=%d double_removed=%d failed=%d",
        removed,
        folded,
        failed,
    )
    return {
        **out,
        "applied": True,
        "wrong_links_removed": removed,
        "double_links_removed": folded,
        "failed": failed,
    }
