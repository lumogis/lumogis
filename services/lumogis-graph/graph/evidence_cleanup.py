# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Take the nodes of deleted and unshared items out of the graph (LUM-969, ADR 412).

An "item" node stands for a document, chat, note or audio memo (the labels in
``EVIDENCE_TYPE_LABEL_MAP``), keyed ``(lumogis_id, user_id)``; a household copy
also carries ``published_from``. Postgres is the authority: a node whose row is
gone is deleted, a node whose row exists is kept, and a row read that fails
deletes nothing. Entry nodes are not handled here (``reconcile``).

Nodes are deleted by label, member and own id, never by internal id (FalkorDB
reuses those). An item that comes back under the same id between the row read and
the delete loses its node until it next changes; only a document path can, the
window is milliseconds, and the document and its search are unaffected.

Ids and paths are never logged: a document's id is its file path.
"""

import logging

import config
from graph import paging
from graph.schema import EVIDENCE_TYPE_LABEL_MAP
from graph.schema import NodeLabel

_log = logging.getLogger(__name__)

# Which rows make a node of each label "exist". A new item kind with a node needs
# an entry here. ``legacy_owner._NODE_ROWS`` is a similar list for another job
# (whose row moved).
_LIVE_SQL: dict[str, str] = {
    # A Paperless or emailed document can be live and searchable without a
    # Library (``file_index``) row, so its own record counts too.
    NodeLabel.DOCUMENT: (
        "SELECT file_path AS id, user_id FROM file_index "
        "WHERE scope = 'personal' AND file_path = ANY(%s) "
        "UNION ALL SELECT logical_path AS id, user_id FROM external_documents "
        "WHERE purged_at IS NULL AND removed_upstream_at IS NULL AND logical_path = ANY(%s) "
        "UNION ALL SELECT logical_path AS id, user_id FROM email_attachment_ingest_log "
        "WHERE skipped_reason IS NULL AND reversed_at IS NULL AND purged_at IS NULL "
        "AND logical_path = ANY(%s)"
    ),
    NodeLabel.SESSION: (
        "SELECT session_id::text AS id, user_id FROM sessions WHERE session_id::text = ANY(%s)"
    ),
    # A Learn keys its Note node by the capture id.
    NodeLabel.NOTE: (
        "SELECT note_id::text AS id, user_id FROM notes WHERE note_id::text = ANY(%s) "
        "UNION ALL SELECT id::text AS id, user_id FROM captures WHERE id::text = ANY(%s)"
    ),
    NodeLabel.AUDIO_MEMO: (
        "SELECT audio_id::text AS id, user_id FROM audio_memos WHERE audio_id::text = ANY(%s)"
    ),
}

_DELETE_BATCH = 200

# What the last pass found without a row: ``(label, user_id, lumogis_id)``. A node
# can exist for a moment before its row is saved, so a pass deletes only what the
# one before it saw too. Per process: the graph runs as one.
_seen_gone: set[tuple[str, str, str]] = set()


def _key(label: str, item_id) -> str:
    """The id as Postgres prints it: UUIDs in lower case, a document's path as it is."""
    return str(item_id) if label == NodeLabel.DOCUMENT else str(item_id).lower()


def _live(ms, label: str, ids) -> set[tuple[str, str]]:
    """``{(user_id, key)}`` of the ids that have a row. Raises on a read failure."""
    if not ids:
        return set()
    sql = _LIVE_SQL[label]
    wanted = sorted({_key(label, i) for i in ids})
    # SCOPE-EXEMPT: asks only whether rows of known ids exist, and whose they are.
    rows = ms.fetch_all(sql, (wanted,) * sql.count("%s"))
    return {(str(r["user_id"]), _key(label, r["id"])) for r in rows}


def _delete(gs, label: str, user_id: str, ids: list[str]) -> int:
    cypher = (
        f"MATCH (n:{label}) WHERE n.user_id = $uid AND n.lumogis_id IN $ids "
        "WITH n, 1 AS one DETACH DELETE n RETURN count(one) AS deleted"
    )
    deleted = 0
    for start in range(0, len(ids), _DELETE_BATCH):
        res = gs.query(cypher, {"uid": user_id, "ids": ids[start : start + _DELETE_BATCH]})
        deleted += int(res[0]["deleted"]) if res else 0
    return deleted


def remove_if_gone(gs, ms, *, evidence_type: str, evidence_id: str, user_id: str) -> int:
    """Delete the member's nodes of one item (own and household copies) that have no row.

    Returns how many were deleted. Raises on a graph or row read failure.
    """
    label = EVIDENCE_TYPE_LABEL_MAP.get(str(evidence_type).upper())
    if label is None:
        _log.warning("graph item cleanup: unknown kind, skipped")
        return 0
    if label == NodeLabel.DOCUMENT:
        match = "n.lumogis_id = $id OR n.published_from = $id"
    else:
        match = "toLower(n.lumogis_id) = $id OR toLower(n.published_from) = $id"
    found = gs.query(
        f"MATCH (n:{label}) WHERE n.user_id = $uid AND ({match}) RETURN n.lumogis_id AS lid",
        {"uid": user_id, "id": _key(label, evidence_id)},
    )
    ids = [r["lid"] for r in found]
    live = _live(ms, label, ids)
    gone = [i for i in ids if (str(user_id), _key(label, i)) not in live]
    return _delete(gs, label, user_id, gone) if gone else 0


def sweep_gone_items() -> int:
    """Delete item nodes that this pass and the one before found without a row.

    The backstop for a lost ``EVIDENCE_REMOVED`` event, for removals that send
    none, and for what older versions left behind. Returns how many were deleted.
    """
    global _seen_gone
    gs = config.get_graph_store()
    if gs is None:
        return 0
    ms = config.get_metadata_store()
    accounts = ms.fetch_one("SELECT EXISTS (SELECT 1 FROM users) AS any_row")
    if not (accounts and accounts.get("any_row")):
        _log.warning("graph item cleanup refused: the database has no accounts")
        return 0

    seen: set[tuple[str, str, str]] = set()
    removed: dict[str, int] = {}
    for label in _LIVE_SQL:
        try:
            # The graph first, then the rows: an item saved in between is kept.
            nodes = [
                (str(n["uid"]), n["lid"])
                for n in paging.read_all(
                    gs, f"MATCH (n:{label})", "n.user_id AS uid, n.lumogis_id AS lid", by="n"
                )
                if n.get("uid") is not None and n.get("lid") is not None
            ]
            live = _live(ms, label, [lid for _, lid in nodes])
            gone = {(label, uid, lid) for uid, lid in nodes if (uid, _key(label, lid)) not in live}
            twice: dict[str, list[str]] = {}
            for _, uid, lid in gone & _seen_gone:
                twice.setdefault(uid, []).append(lid)
            for uid, ids in twice.items():
                count = _delete(gs, label, uid, ids)
                if count:
                    removed[label] = removed.get(label, 0) + count
                gone -= {(label, uid, lid) for lid in ids}
            seen |= gone
        except Exception as exc:
            _log.warning("graph item cleanup failed kind=%s error=%s", label, type(exc).__name__)
            seen |= {s for s in _seen_gone if s[0] == label}
    _seen_gone = seen

    if removed:
        _log.warning(
            "graph item cleanup removed %s",
            " ".join(f"{label}={count}" for label, count in removed.items()),
        )
    return sum(removed.values())
