# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Hand the graph of an install without sign-in to the account that took it over (LUM-31).

Such an install kept everything under the user id ``default``. When its first
account is made, Core's ``db_default_user_remap.py`` moves the Postgres rows and
the search points; it cannot reach FalkorDB, which only this service talks to.
Left alone, the old nodes belong to nobody: personal reads filter on the member,
nothing marks the moved rows as stale, and the orphan pass would delete the nodes
because no row carries their old owner any more.

So both passes that delete orphans call :func:`adopt_default_nodes` first. It is
idempotent, and one cheap scan when there is nothing to move. Two passes may
overlap (the hourly sweep, the daily run, ``POST /kg/orphan-gc``).

A thing with a node under ``default`` and one under the member keeps only one. In the
first move the ``default`` node holds the history, so it stays. The move marks its
nodes ``moved_from_default``; once one of the member's nodes has that mark, whatever
turns up under ``default`` was written late, by work that read its row before Core
moved it, so the member's node stays.
"""

import logging

import config
from graph import paging

_log = logging.getLogger(__name__)

LEGACY_USER = "default"
_BATCH = 1000

# (table, id column) for every row a node stands for. ``file_index`` comes last:
# a file path can belong to several members, the other ids to exactly one.
_NODE_ROWS = (
    ("entities", "entity_id"),
    ("sessions", "session_id"),
    ("notes", "note_id"),
    ("audio_memos", "audio_id"),
    ("file_index", "file_path"),
)


def adopt_default_nodes() -> bool:
    """Re-tag ``default`` nodes and links to the member their Postgres rows moved to.

    Returns False when a graph could not be handled, so the caller keeps its orphan
    pass away from nodes that may still be needed. Never raises.
    """
    try:
        ms = config.get_metadata_store()
        return all([_adopt_in_bank(ms, bank) for bank in _banks(ms)])
    except Exception:
        _log.exception("Graph: moving nodes from the time without sign-in failed; will retry")
        return False


def _banks(ms) -> list[str | None]:
    """The household graph (``None``) and every bank a typed link was written to."""
    rows = ms.fetch_all("SELECT DISTINCT bank FROM entity_edges")
    return [None, *sorted({str(r["bank"]) for r in rows if r.get("bank")})]


def _adopt_in_bank(ms, bank: str | None) -> bool:
    try:
        gs = config.get_graph_store() if bank is None else config.get_graph_store(bank)
    except ValueError:
        # A bank name from an older version has no graph (``reconcile_entity_edges``
        # tolerates such rows too): nothing to move, and no reason to hold clean-up.
        return True
    if gs is None:
        return True
    old = _nodes_of(gs, LEGACY_USER)
    if not old:
        return True
    node_ids = [str(n["lid"]) for n in old if n.get("lid") is not None]
    target = _new_owner(ms, node_ids)
    if target is None:
        # Before the first account the rows are still ``default`` too: nothing to do.
        return True
    if _rows_still_to_move(ms, node_ids, target):
        # Core moves table by table, and retries a failed table at its next start.
        # Nodes ahead of their rows would be taken for orphans, so wait for all.
        _log.info("Graph: rows from the time without sign-in are still moving; will retry")
        return False

    # Two nodes for one thing would both be answered, so one of them goes. The daily
    # pass puts its links back from Postgres. Stamps first: a crash in between costs a
    # needless rebuild, never a lost link.
    mine = _nodes_of(gs, target)
    if any(n["moved"] for n in mine):
        # The member's node has the history, and the ``default`` one is a late write.
        stay, go, kept_owner, gone_owner = mine, old, target, LEGACY_USER
    else:
        # The first move: the old node holds facts that ended, which are not
        # projected again. The one saved since the account was made goes.
        stay, go, kept_owner, gone_owner = old, mine, LEGACY_USER, target
    # Ids are unique per thing, so the id alone matches: a node may carry an entry's
    # old kind (label), and the daily pass relabels the one that stays from its row.
    kept = {str(n["lid"]): n["nid"] for n in stay}
    # A node in both lists was moved by another pass between the reads: not a double.
    staying = {n["nid"] for n in stay}
    doubles = [  # (the node that goes, its twin that stays)
        (n["nid"], kept[str(n["lid"])])
        for n in go
        if str(n["lid"]) in kept and n["nid"] not in staying
    ]
    if doubles:
        _mark_for_rebuild(ms, target)
        for start in range(0, len(doubles), _BATCH):
            batch = doubles[start : start + _BATCH]
            # Another pass may have been here since the reads: a node goes only while
            # it and its twin still have these owners, checked in the query that deletes.
            gs.query(
                "MATCH (k) WHERE id(k) IN $kept AND k.user_id = $kept_owner "
                "WITH collect(k.lumogis_id) AS still "
                "MATCH (n) WHERE id(n) IN $gone AND n.user_id = $gone_owner "
                "AND n.lumogis_id IN still "
                "DETACH DELETE n",
                {
                    "gone": [nid for nid, _twin in batch],
                    "kept": [twin for _nid, twin in batch],
                    "gone_owner": gone_owner,
                    "kept_owner": kept_owner,
                },
            )

    params = {"old": LEGACY_USER, "uid": target}
    # Links first: the nodes are what the next run looks for if this one is cut short.
    gs.query("MATCH ()-[r]->() WHERE r.user_id = $old SET r.user_id = $uid", params)
    # A write under ``default`` that lands after the first read and before this rename
    # leaves the member two nodes for one thing. No later pass removes the second one,
    # but nothing is lost.
    gs.query(
        "MATCH (n) WHERE n.user_id = $old SET n.user_id = $uid, n.moved_from_default = true",
        params,
    )
    _log.info(
        "component=graph_adopt_default bank=%s user_id=%s moved=%d replaced=%d",
        bank or "household",
        target,
        len(old),
        len(doubles),
    )
    return True


def _nodes_of(gs, user_id: str) -> list[dict]:
    return paging.read_all(
        gs,
        "MATCH (n) WHERE n.user_id = $uid",
        "id(n) AS nid, n.lumogis_id AS lid, n.moved_from_default AS moved",
        by="n",
        params={"uid": user_id},
    )


def _new_owner(ms, node_ids: list[str]) -> str | None:
    """The one member who now owns these rows, or None when it is nobody or not clear.

    Core moves every row to the same member, so any table with a match answers.
    """
    for table, column in _NODE_ROWS:
        owners: set[str] = set()
        for start in range(0, len(node_ids), _BATCH):
            rows = ms.fetch_all(
                # SCOPE-EXEMPT: looks up who owns known ids; no row content is read.
                f"SELECT DISTINCT user_id FROM {table} "  # noqa: S608
                f"WHERE {column}::text = ANY(%s) AND user_id <> %s",
                (node_ids[start : start + _BATCH], LEGACY_USER),
            )
            owners |= {str(r["user_id"]) for r in rows}
        if len(owners) == 1:
            return owners.pop()
        if owners:
            _log.warning(
                "Graph: nodes from the time without sign-in match rows of %d members in %s; "
                "left as they are",
                len(owners),
                table,
            )
            return None
    return None


def _rows_still_to_move(ms, node_ids: list[str], target: str) -> bool:
    """Whether Core still has rows to move. A row whose new owner already has the same
    file stays behind for good, so it does not count."""
    for table, column in _NODE_ROWS:
        for start in range(0, len(node_ids), _BATCH):
            row = ms.fetch_one(
                # SCOPE-EXEMPT: asks whether known ids still have their old owner.
                f"SELECT 1 AS x FROM {table} t "  # noqa: S608
                f"WHERE t.{column}::text = ANY(%s) AND t.user_id = %s AND NOT EXISTS ("
                f"SELECT 1 FROM {table} o WHERE o.{column} = t.{column} AND o.user_id = %s) "
                "LIMIT 1",
                (node_ids[start : start + _BATCH], LEGACY_USER, target),
            )
            if row is not None:
                return True
    return False


def _mark_for_rebuild(ms, user_id: str) -> None:
    # SCOPE-EXEMPT: clears the member's own projection stamps; reads nothing.
    for table, _column in _NODE_ROWS:
        ms.execute(
            f"UPDATE {table} SET graph_projected_at = NULL WHERE user_id = %s",  # noqa: S608
            (user_id,),
        )
    ms.execute(
        # SCOPE-EXEMPT: the member's own rows, stamps only. Those Core has yet to
        # move are still ``default``, and their links go with a late node too.
        "UPDATE entity_edges SET graph_projected_at = NULL, reconcile_attempts = 0 "
        "WHERE user_id IN (%s, %s)",
        (user_id, LEGACY_USER),
    )
