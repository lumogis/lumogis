# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Read side of "What Lumogis knows": the entry list, "Mentioned in" and
"Connections" (LUM-161, LUM-196).

Postgres only, identical in every ``GRAPH_MODE`` (ADR 263). Three member-facing
questions live here:

* :func:`list_entities` — the entries the viewer may see, grouped by kind, with
  counts and (for entries the viewer owns) how many items still mention them.
* :func:`list_mentions` — the documents, chats and AI-tool additions that
  mention one entry, **limited to items the viewer can open**. That filter is
  the privacy boundary: Bob viewing Alice's shared entry never sees Alice's
  personal documents or chats, only what she shared with the household.
* :func:`list_connections` — the other entries that appear in the same items as
  one entry, counted over items the viewer can open only.

The write side (rename, other names) is :mod:`services.entity_edit`.
"""

from __future__ import annotations

import logging
from typing import Literal
from typing import Optional

from auth import UserContext
from models.api_v1 import EntityConnection
from models.api_v1 import EntityConnectionCounts
from models.api_v1 import EntityConnectionExample
from models.api_v1 import EntityConnectionsResponse
from models.api_v1 import EntityKindCounts
from models.api_v1 import EntityListItem
from models.api_v1 import EntityListResponse
from models.api_v1 import EntityMention
from models.api_v1 import EntityMentionCounts
from models.api_v1 import EntityMentionsResponse
from models.api_v1 import EntityMovableMention
from visibility import not_hidden_sql
from visibility import visible_filter

import config

_log = logging.getLogger(__name__)

TITLE_MAX = 120

# Raw ``entity_type`` → one of five member-facing kinds. Everything that is not
# one of the four named types (FILE, the LUM-294 coding vocabulary, unknown,
# mixed-case variants once ``upper()`` has normalised them) is "other".
KIND_SQL = (
    "CASE upper(e.entity_type) "
    "WHEN 'PERSON' THEN 'person' "
    "WHEN 'ORG' THEN 'org' "
    "WHEN 'PROJECT' THEN 'project' "
    "WHEN 'CONCEPT' THEN 'concept' "
    "ELSE 'other' END"
)

# The number of items that mention an entry and still exist — the same set the
# owner's "Mentioned in" lists, NOT the ``entities.mention_count`` column (which
# counts extraction passes and grows on every re-ingest of the same file). The
# owner condition sits inside the lateral so other members' rows skip the scan
# (their counts are not exposed). ``sessions`` is compared as text: the legacy
# ``POST /entities/extract`` allows non-UUID SESSION evidence ids.
# Params: (caller_user_id,)
# SCOPE-EXEMPT: owner-only count of the caller's own personal rows (LUM-161).
OWN_MENTIONS_SQL = (
    "SELECT count(*)::int AS n, max(er.created_at) AS last_at "
    "FROM entity_relations er "
    "WHERE e.user_id = %s AND e.scope = 'personal' "
    "  AND er.source_id = e.entity_id AND er.user_id = e.user_id "
    "  AND ("
    "       er.evidence_type = 'MEMORY' "
    "    OR (er.evidence_type = 'DOCUMENT' AND EXISTS (SELECT 1 FROM file_index f "
    "          WHERE f.user_id = er.user_id AND f.file_path = er.evidence_id "
    "            AND f.published_from IS NULL)) "
    "    OR (er.evidence_type = 'SESSION' AND EXISTS (SELECT 1 FROM sessions s "
    "          WHERE s.user_id = er.user_id AND s.session_id::text = er.evidence_id "
    "            AND s.published_from IS NULL)) "
    # A learned note: NOTE evidence ids are ``captures.id``.
    "    OR (er.evidence_type = 'NOTE' AND EXISTS (SELECT 1 FROM captures c "
    "          WHERE c.user_id = er.user_id AND c.id::text = er.evidence_id))"
    "  )"
)

# `e` is shared with the viewer when it is a household/system row, or when it is
# a personal source that has a shared projection.
_IS_SHARED_SQL = (
    "(e.scope IN ('shared','system') OR EXISTS ("
    "SELECT 1 FROM entities p WHERE p.published_from = e.entity_id AND p.scope = 'shared'))"
)

# Fixed SQL per allowed value; never interpolated from input.
_SORT_SQL = {
    "mentions": "COALESCE(r.n, 0) DESC, lower(e.name), e.entity_id",
    "recent": "r.last_at DESC NULLS LAST, lower(e.name), e.entity_id",
    "name": "lower(e.name), e.entity_id",
}

_KINDS = ("person", "org", "project", "concept", "other")


class EntityStoreUnavailable(Exception):
    """The Postgres read/write behind a KG browser route failed (route → 503)."""


# ── share helpers (moved from routes/api_v1/kg.py; one copy) ──────────────────


def _fetch_shared_entity_source_ids(user_id: str, *, raise_on_error: bool = False) -> set[str]:
    """Source entity ids the caller currently has a shared projection for (LUM-581).

    Mirrors :func:`services.documents._fetch_shared_source_ids`. A shared
    projection row carries the publisher's ``user_id`` and a ``published_from``
    pointing at the personal source; this returns the set of those source ids so
    an owner's personal entity can be marked ``share_status='shared'``.

    By default a DB error is swallowed (returns ``set()``). The entry list passes
    ``raise_on_error=True``: an outage must be a 503, not every shared entry
    shown as personal (LUM-161).
    """
    ms = config.get_metadata_store()
    try:
        rows = ms.fetch_all(
            # SCOPE-EXEMPT: caller-owned shared entity projection sources.
            "SELECT DISTINCT published_from FROM entities "
            "WHERE user_id = %s AND scope = 'shared' AND published_from IS NOT NULL",
            (user_id,),
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning(
            "kg._fetch_shared_entity_source_ids: query failed user_id=%s",
            user_id,
            exc_info=True,
        )
        if raise_on_error:
            raise EntityStoreUnavailable("shared entity ids unavailable") from exc
        return set()
    return {str(r["published_from"]) for r in rows if r.get("published_from") is not None}


def _derive_entity_share_fields(
    row: dict,
    *,
    caller_user_id: str,
    shared_source_ids: set[str],
) -> tuple[str, bool]:
    """Return ``(share_status, is_owner)`` for an entity row (LUM-581).

    Synchronous analogue of :func:`services.documents._derive_share_fields`:
    entity publish has no background job, so only ``personal``/``shared`` occur.

    * A shared projection carries the *publisher's* ``user_id``. A member viewing
      another owner's projection (``scope='shared'`` and not the caller) →
      ``('shared', False)``.
    * The owner's personal source is ``shared`` when a projection exists for it
      (its id is in ``shared_source_ids``), else ``personal``.
    """
    is_owner = row.get("user_id") == caller_user_id
    scope = row.get("scope") or "personal"
    if scope == "shared" and not is_owner:
        return "shared", False
    if str(row.get("entity_id")) in shared_source_ids:
        return "shared", is_owner
    if scope == "shared" and is_owner:
        # A projection row the caller owns fetched directly by id (the list path
        # collapses these away; the single-fetch path may still hit one).
        return "shared", True
    return "personal", is_owner


# ── single visible entry ─────────────────────────────────────────────────────


def resolve_viewable_entity(user: UserContext, entity_id: str) -> Optional[dict]:
    """The entry row ``user`` may see, or ``None``. Raises on a DB error.

    Compares ``entity_id::text = %s`` exactly as the card route does:
    ``entities.entity_id`` is ``UUID`` and a non-UUID path segment compared as
    ``entity_id = %s`` raises ``22P02`` (a 503 on PATCH instead of a 404).
    """
    ms = config.get_metadata_store()
    where_clause, where_params = visible_filter(user, scope_filter=None)
    return ms.fetch_one(
        "SELECT entity_id, name, entity_type, aliases, context_tags, scope, user_id, "
        "       published_from, is_staged, version, summary "
        "FROM entities WHERE " + where_clause + " AND entity_id::text = %s LIMIT 1",
        (*where_params, str(entity_id)),
    )


# ── list ─────────────────────────────────────────────────────────────────────


def _viewable_entries_sql(user: UserContext) -> tuple[str, tuple]:
    """``WHERE`` conditions (on ``entities e``) for the entries ``user`` sees listed.

    Used by the list and the map, so the two cannot disagree about who sees what.
    """
    vis_clause, vis_params = visible_filter(user, scope_filter=None, qualifier="e")
    # LUM-966: an entry the caller hid is out of the list and out of the kind counts.
    hidden_clause, hidden_params = not_hidden_sql(user.user_id, qualifier="e")
    sql = (
        vis_clause + " AND " + hidden_clause + " AND (e.is_staged IS NOT TRUE) "
        # LUM-581 collapse: hide the caller's OWN shared projection rows so they
        # see one entry (the personal source, marked share_status 'shared').
        "AND NOT (e.published_from IS NOT NULL AND e.user_id = %s) "
    )
    return sql, (*vis_params, *hidden_params, user.user_id)


def list_entities(
    user: UserContext,
    *,
    kind: Optional[str] = None,
    shared: Optional[Literal["only", "exclude"]] = None,
    sort: Literal["mentions", "recent", "name"] = "mentions",
    limit: int = 50,
    offset: int = 0,
) -> EntityListResponse:
    """The entries ``user`` may see, with counts per kind. Raises on DB errors."""
    if sort not in _SORT_SQL:
        raise ValueError(f"invalid sort={sort!r}")
    if kind is not None and kind not in _KINDS:
        raise ValueError(f"invalid kind={kind!r}")
    if shared not in (None, "only", "exclude"):
        raise ValueError(f"invalid shared={shared!r}")

    caller = user.user_id
    where_sql, where_params = _viewable_entries_sql(user)

    base = "FROM entities e {lateral}WHERE " + where_sql
    if shared == "only":
        base += "AND " + _IS_SHARED_SQL + " "
    elif shared == "exclude":
        base += "AND NOT " + _IS_SHARED_SQL + " "

    items_sql = (
        "SELECT e.entity_id, e.name, e.entity_type, e.aliases[1:5] AS aliases, "
        "       coalesce(cardinality(e.aliases), 0) AS alias_count, e.scope, e.user_id, "
        "       e.published_from, " + KIND_SQL + " AS kind, "
        "       r.n AS own_mentions, r.last_at AS own_last_mentioned_at "
        + base.format(lateral="LEFT JOIN LATERAL (" + OWN_MENTIONS_SQL + ") r ON TRUE ")
    )
    # Params in SQL text order: lateral caller, then the viewable-entry filter.
    items_params: list = [caller, *where_params]
    if kind is not None:
        items_sql += "AND " + KIND_SQL + " = %s "
        items_params.append(kind)
    items_sql += "ORDER BY " + _SORT_SQL[sort] + " LIMIT %s OFFSET %s"
    items_params.extend([limit, offset])

    counts_sql = (
        "SELECT "
        + KIND_SQL
        + " AS kind, count(*)::int AS n "
        + base.format(lateral="")
        + "GROUP BY 1"
    )
    counts_params = where_params

    ms = config.get_metadata_store()
    try:
        rows = ms.fetch_all(items_sql, tuple(items_params))
        count_rows = ms.fetch_all(counts_sql, counts_params)
    except Exception as exc:  # noqa: BLE001
        _log.warning("kg.list_entities: query failed user_id=%s", caller, exc_info=True)
        raise EntityStoreUnavailable("entity list unavailable") from exc

    shared_source_ids = _fetch_shared_entity_source_ids(caller, raise_on_error=True)

    counts = {k: 0 for k in _KINDS}
    for c in count_rows:
        if c["kind"] in counts:
            counts[c["kind"]] = int(c["n"])
    total = counts[kind] if kind is not None else sum(counts.values())

    items: list[EntityListItem] = []
    for r in rows:
        share_status, is_owner = _derive_entity_share_fields(
            r, caller_user_id=caller, shared_source_ids=shared_source_ids
        )
        scope = r.get("scope") or "personal"
        owned_personal = is_owner and scope == "personal"
        # count(*) over an all-NULL lateral row is 0, not NULL: other members'
        # rows must read None (their counts and dates are not exposed).
        items.append(
            EntityListItem(
                entity_id=str(r["entity_id"]),
                name=r["name"],
                type=r.get("entity_type"),
                kind=r["kind"],
                aliases=list(r.get("aliases") or []),
                alias_count=int(r.get("alias_count") or 0),
                scope=scope,
                share_status=share_status,  # type: ignore[arg-type]
                is_owner=is_owner,
                mention_count=int(r["own_mentions"] or 0) if owned_personal else None,
                last_mentioned_at=r.get("own_last_mentioned_at") if owned_personal else None,
            )
        )
    return EntityListResponse(entities=items, counts=EntityKindCounts(**counts), total=total)


# ── mentions ─────────────────────────────────────────────────────────────────


def _truncate(text: str) -> str:
    return text[:TITLE_MAX]


def _mention_title(kind: str, row: dict) -> str:
    if kind == "document":
        from services.documents import display_name_for

        return _truncate(
            display_name_for(
                {"display_name": row.get("display_name"), "file_path": row.get("file_path") or ""}
            )
        )
    if kind == "chat":
        return _truncate((row.get("summary") or "").strip() or "Chat")
    if kind == "note":
        # The title, else the first line with words (``summary`` holds the text).
        title = (row.get("display_name") or "").strip()
        lines = (ln.strip() for ln in (row.get("summary") or "").splitlines())
        return _truncate(title or next((ln for ln in lines if ln), "Note"))
    return "Added by an AI tool"


# How an arm picks the relations: a source entry and that entry's owner. Constants,
# never input.
_ONE_SOURCE_SQL = "er.source_id = %s AND er.user_id = %s"
# The map: every pair in a ``heads`` CTE with columns ``n_source`` and ``owner``.
# ``IS TRUE`` keeps this a filter on the relations: pulled up into a join, the planner
# pairs every entry with every document of its owner first (minutes at 3,000 entries).
_ALL_HEADS_SQL = "((er.source_id, er.user_id) IN (SELECT n_source, owner FROM heads)) IS TRUE"


def _mention_arms(
    user: UserContext, *, source_id: str, owner: str, is_owner_view: bool
) -> tuple[str, tuple]:
    """:func:`_mention_arms_for` for one entry."""
    return _mention_arms_for(
        user,
        match_sql=_ONE_SOURCE_SQL,
        match_params=(source_id, owner),
        owner_arms=is_owner_view,
        owner_arm_viewer=None,
    )


def _mention_arms_for(
    user: UserContext,
    *,
    match_sql: str,
    match_params: tuple,
    owner_arms: bool,
    owner_arm_viewer: Optional[str],
) -> tuple[str, tuple]:
    """The ``UNION ALL`` of one arm per evidence kind, with its params.

    Every arm joins to the item the **viewer** can open (``visible_filter`` on
    that item); a relation whose item no longer exists or is not visible
    produces no row. The AI-tool arm has no item to join and is owner-only. So is
    the note arm: another member must not learn that a private note names an entry.

    ``owner_arms`` adds those two. For one entry the caller decides that from the
    entry's owner. The map matches entries of several owners at once, so it passes
    ``owner_arm_viewer``, which limits the two arms to that member's relations.

    Four callers read different columns of the rows (all arms carry all of them):
    :func:`list_mentions` reads ``kind, ref_id, display_name, file_path, summary,
    mentioned_at``; :func:`list_mentions_since` also reads ``relation_id``;
    :func:`list_connections` reads ``evidence_type`` and ``evidence_id`` to find the
    other entries recorded on the same item; the map reads ``source_id``.
    """
    fi_clause, fi_params = visible_filter(user, scope_filter=None, qualifier="fi")
    sv_clause, sv_params = visible_filter(user, scope_filter=None, qualifier="sv")
    arms = [
        # document: the viewer's own personal copy, else the shared copy.
        # SCOPE-EXEMPT: relations are read by (source entry, owner); the item
        # joins re-apply visible_filter for the viewer.
        "(SELECT DISTINCT ON (er.id) 'document'::text AS kind, fi.id::text AS ref_id, "
        "fi.display_name AS display_name, fi.file_path AS file_path, "
        "NULL::text AS summary, er.created_at AS mentioned_at, er.id AS relation_id, "
        "er.evidence_type AS evidence_type, er.evidence_id AS evidence_id, "
        "er.source_id AS source_id "
        "FROM entity_relations er "
        "JOIN file_index src ON src.user_id = er.user_id AND src.file_path = er.evidence_id "
        "  AND src.published_from IS NULL "
        "JOIN file_index fi ON (fi.id = src.id OR fi.published_from = src.id) AND "
        + fi_clause
        + " WHERE er.evidence_type = 'DOCUMENT' AND "
        + match_sql
        + " ORDER BY er.id, (fi.scope = 'personal') DESC)",
        # chat
        "(SELECT DISTINCT ON (er.id) 'chat'::text AS kind, sv.session_id::text AS ref_id, "
        "NULL::text AS display_name, NULL::text AS file_path, "
        "sv.summary AS summary, er.created_at AS mentioned_at, er.id AS relation_id, "
        "er.evidence_type AS evidence_type, er.evidence_id AS evidence_id, "
        "er.source_id AS source_id "
        "FROM entity_relations er "
        "JOIN sessions src ON src.session_id::text = er.evidence_id "
        "  AND src.user_id = er.user_id AND src.published_from IS NULL "
        "JOIN sessions sv ON (sv.session_id = src.session_id "
        "  OR sv.published_from = src.session_id) "
        "  AND " + sv_clause + " WHERE er.evidence_type = 'SESSION' "
        "AND " + match_sql + " "
        "ORDER BY er.id, (sv.scope = 'personal') DESC)",
    ]
    params: list = [
        *fi_params,
        *match_params,
        *sv_params,
        *match_params,
    ]
    if owner_arms:
        own_sql, own_params = match_sql, match_params
        if owner_arm_viewer is not None:
            own_sql += " AND er.user_id = %s"
            own_params = (*match_params, owner_arm_viewer)
        arms.append(
            "(SELECT 'ai_tool'::text AS kind, er.evidence_id AS ref_id, "
            "NULL::text AS display_name, NULL::text AS file_path, NULL::text AS summary, "
            "er.created_at AS mentioned_at, er.id AS relation_id, "
            "er.evidence_type AS evidence_type, er.evidence_id AS evidence_id, "
            "er.source_id AS source_id "
            "FROM entity_relations er "
            "WHERE er.evidence_type = 'MEMORY' AND " + own_sql + ")"
        )
        params.extend(own_params)
        arms.append(
            "(SELECT 'note'::text AS kind, c.id::text AS ref_id, "
            "c.title AS display_name, NULL::text AS file_path, "
            "left(c.text, 2000) AS summary, er.created_at AS mentioned_at, "
            "er.id AS relation_id, "
            "er.evidence_type AS evidence_type, er.evidence_id AS evidence_id, "
            "er.source_id AS source_id "
            "FROM entity_relations er "
            "JOIN captures c ON c.user_id = er.user_id AND c.id::text = er.evidence_id "
            "WHERE er.evidence_type = 'NOTE' AND " + own_sql + ")"
        )
        params.extend(own_params)
    return " UNION ALL ".join(arms), tuple(params)


def list_mentions(
    user: UserContext,
    entity_id: str,
    *,
    limit: int = 50,
    offset: int = 0,
) -> Optional[EntityMentionsResponse]:
    """Items that mention an entry and that ``user`` can open; ``None`` → 404.

    ``user`` should be the route's viewer context (``allows_shared`` already
    resolved) so the several ``visible_filter`` calls below read ``users`` once.
    """
    try:
        row = resolve_viewable_entity(user, entity_id)
    except Exception:  # noqa: BLE001 — head lookup failure answers 404, as get_entity
        _log.warning("kg.list_mentions: head lookup failed entity_id=%s", entity_id, exc_info=True)
        return None
    if row is None:
        return None

    source_id = str(row.get("published_from") or row["entity_id"])
    owner = row["user_id"]
    is_owner_view = owner == user.user_id
    arms_sql, arms_params = _mention_arms(
        user, source_id=source_id, owner=owner, is_owner_view=is_owner_view
    )

    ms = config.get_metadata_store()
    try:
        count_rows = ms.fetch_all(
            "WITH m AS (" + arms_sql + ") SELECT kind, count(*)::int AS n FROM m GROUP BY kind",
            arms_params,
        )
        rows = ms.fetch_all(
            "WITH m AS (" + arms_sql + ") "
            "SELECT kind, ref_id, display_name, file_path, summary, mentioned_at FROM m "
            "ORDER BY mentioned_at DESC, kind, ref_id LIMIT %s OFFSET %s",
            (*arms_params, limit, offset),
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("kg.list_mentions: query failed entity_id=%s", entity_id, exc_info=True)
        raise EntityStoreUnavailable("mentions unavailable") from exc

    counts = {"document": 0, "chat": 0, "ai_tool": 0, "note": 0}
    for c in count_rows:
        if c["kind"] in counts:
            counts[c["kind"]] = int(c["n"])
    mentions = [
        EntityMention(
            kind=r["kind"],
            ref_id=str(r["ref_id"]),
            title=_mention_title(r["kind"], r),
            mentioned_at=r["mentioned_at"],
        )
        for r in rows
    ]
    return EntityMentionsResponse(
        mentions=mentions,
        counts=EntityMentionCounts(**counts),
        total=sum(counts.values()),
    )


def list_mentions_since(
    user: UserContext,
    entity_id: str,
    *,
    after,
    exclude_relation_ids: list[int],
    limit: int = 200,
) -> list[EntityMovableMention]:
    """The owner's mentions of an entry recorded after ``after``, minus given rows.

    After an undo these are the mentions the survivor gained since the merge
    (``exclude_relation_ids`` holds the rows the merge itself moved), so the
    member can move any that belong to the restored entry. Owner-only: another
    member's view gets nothing. Never raises for a missing entry (returns
    ``[]``); a store failure raises :class:`EntityStoreUnavailable`.

    Known residual: an extraction already running when the merge started can
    write a mention whose ``created_at`` is earlier than the merge, which this
    list then misses. The mention stays on the survivor (no data loss); an id
    cut-off would not close the race, because sequence values are allocated
    before the foreign-key lock wait.
    """
    try:
        row = resolve_viewable_entity(user, entity_id)
    except Exception:  # noqa: BLE001
        _log.warning("kg.list_mentions_since: head lookup failed entity_id=%s", entity_id)
        return []
    if row is None or row["user_id"] != user.user_id:
        return []
    source_id = str(row.get("published_from") or row["entity_id"])
    arms_sql, arms_params = _mention_arms(
        user, source_id=source_id, owner=row["user_id"], is_owner_view=True
    )
    ms = config.get_metadata_store()
    try:
        rows = ms.fetch_all(
            "WITH m AS (" + arms_sql + ") "
            "SELECT kind, ref_id, display_name, file_path, summary, mentioned_at, relation_id "
            "FROM m WHERE mentioned_at > %s AND relation_id <> ALL(%s) "
            "ORDER BY mentioned_at DESC, relation_id DESC LIMIT %s",
            (*arms_params, after, list(exclude_relation_ids or []), limit),
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("kg.list_mentions_since: query failed entity_id=%s", entity_id, exc_info=True)
        raise EntityStoreUnavailable("mentions unavailable") from exc
    return [
        EntityMovableMention(
            kind=r["kind"],
            ref_id=str(r["ref_id"]),
            title=_mention_title(r["kind"], r),
            mentioned_at=r["mentioned_at"],
            relation_id=int(r["relation_id"]),
        )
        for r in rows
    ]


# ── connections ──────────────────────────────────────────────────────────────

CONNECTIONS_CAP = 50
CONNECTION_EXAMPLES = 3


def _connections_ctes(user: UserContext, row: dict) -> tuple[str, tuple]:
    """The shared ``WITH`` block of both connection queries, with its params.

    ``m`` is the head's items the viewer can open (:func:`_mention_arms`), ``hm``
    one row per item, ``pairs`` the other entries the **same member** recorded on
    the same item, ``nb`` each such entry mapped to the row the viewer sees. Built
    once so queries A and B cannot drift.

    The SQL is adjacent string literals: no ``--`` comments and no apostrophes in
    the text (a ``--`` would comment out the rest of the joined line).
    """
    head_id = str(row["entity_id"])
    source_id = str(row.get("published_from") or row["entity_id"])
    owner = row["user_id"]
    is_owner_view = owner == user.user_id
    m_sql, m_params = _mention_arms(
        user, source_id=source_id, owner=owner, is_owner_view=is_owner_view
    )
    vis, vis_p = visible_filter(user, scope_filter=None, qualifier="e")
    hid, hid_p = not_hidden_sql(user.user_id, qualifier="e")
    nb_where = "WHERE " + vis + " AND " + hid + " AND (e.is_staged IS NOT TRUE) "
    sql = (
        "WITH m AS (" + m_sql + "), "
        # One row per item the viewer can open; a head with two relation types on
        # one item is one row. Only short columns travel on from here.
        "hm AS (SELECT DISTINCT ON (m.kind, m.ref_id) "
        "m.kind, m.ref_id, m.evidence_type, m.evidence_id, m.mentioned_at "
        "FROM m WHERE m.kind IN ('document', 'chat', 'note') "
        "ORDER BY m.kind, m.ref_id, m.mentioned_at DESC), "
        # SCOPE-EXEMPT: relations read by (evidence item, owner); the item side is
        # filtered for the viewer by _mention_arms, the entry side by nb. Other
        # entries the same member recorded on the same item.
        "pairs AS (SELECT nr.source_id AS n_source, hm.kind, hm.ref_id, "
        "GREATEST(hm.mentioned_at, nr.created_at) AS shared_at "
        "FROM hm JOIN entity_relations nr "
        "ON nr.evidence_id = hm.evidence_id AND nr.evidence_type = hm.evidence_type "
        "AND nr.user_id = %s "
        "WHERE nr.source_id <> %s::uuid), "
        "ns AS (SELECT DISTINCT n_source FROM pairs), "
        # Each neighbour source as the row the viewer sees: the source row wins
        # (pref 0) over the household copy (pref 1), so an owner sees it once.
        "nb AS (SELECT DISTINCT ON (c.n_source) c.n_source, c.entity_id, c.name, "
        "c.entity_type, c.kind FROM ("
        "SELECT ns.n_source, e.entity_id, e.name, e.entity_type, "
        + KIND_SQL
        + " AS kind, 0 AS pref FROM ns JOIN entities e ON e.entity_id = ns.n_source "
        + nb_where
        + "UNION ALL "
        "SELECT ns.n_source, e.entity_id, e.name, e.entity_type, "
        + KIND_SQL
        + " AS kind, 1 AS pref FROM ns JOIN entities e "
        "ON e.published_from = ns.n_source AND e.scope = 'shared' "
        + nb_where
        # The viewer's own household copy is never shown (the list collapses it
        # too); a staged source must not bring it back as a fallback.
        + "AND e.user_id <> %s "
        ") c WHERE c.entity_id <> %s::uuid AND c.entity_id <> %s::uuid "
        "ORDER BY c.n_source, c.pref, c.entity_id) "
    )
    # Param order follows the SQL text: m, pairs (owner, source), nb twice (the
    # second with the viewer), head.
    viewer = user.user_id
    params = (
        *m_params,
        owner,
        source_id,
        *vis_p,
        *hid_p,
        *vis_p,
        *hid_p,
        viewer,
        head_id,
        source_id,
    )
    return sql, params


# Ordering is by shared items, then recency. If entries that appear everywhere (a
# household name in every document) push useful connections below the cap, add a
# live PMI term (one more aggregate: items per entry). Ordering by the graph's
# ``edge_scores`` was rejected: it varies with the graph mode and the week (LUM-196).
# This query runs live on every page view; if it passes about 50 ms at the 95th
# percentile on a real household, precompute per-member co-occurrence instead.
def list_connections(
    user: UserContext,
    entity_id: str,
    *,
    limit: int = 25,
) -> Optional[EntityConnectionsResponse]:
    """Entries that appear with this one in items ``user`` can open; ``None`` → 404.

    Counts only items the viewer can open, so an entry reachable only through
    another member's private item is not returned at all (its name cannot leak).
    Postgres only, identical in every ``GRAPH_MODE``. Raises
    :class:`EntityStoreUnavailable` when a query fails.
    """
    if not 1 <= limit <= CONNECTIONS_CAP:
        raise ValueError(f"invalid limit={limit!r}")
    try:
        row = resolve_viewable_entity(user, entity_id)
    except Exception:  # noqa: BLE001 — head lookup failure answers 404, as list_mentions
        _log.warning(
            "kg.list_connections: head lookup failed entity_id=%s", entity_id, exc_info=True
        )
        return None
    if row is None:
        return None

    ctes, ctes_params = _connections_ctes(user, row)
    ms = config.get_metadata_store()
    item_key = "p.kind || ':' || p.ref_id"
    try:
        rows = ms.fetch_all(
            ctes + "SELECT nb.n_source, nb.entity_id, nb.name, nb.entity_type, nb.kind, "
            f"count(DISTINCT {item_key}) FILTER (WHERE p.kind = 'document') AS document, "
            f"count(DISTINCT {item_key}) FILTER (WHERE p.kind = 'chat') AS chat, "
            f"count(DISTINCT {item_key}) FILTER (WHERE p.kind = 'note') AS note, "
            f"count(DISTINCT {item_key}) AS total_shared, "
            "max(p.shared_at) AS last_shared_at, count(*) OVER () AS total "
            "FROM pairs p JOIN nb ON nb.n_source = p.n_source "
            "GROUP BY nb.n_source, nb.entity_id, nb.name, nb.entity_type, nb.kind "
            "ORDER BY total_shared DESC, last_shared_at DESC NULLS LAST, "
            "lower(nb.name), nb.entity_id LIMIT %s",
            (*ctes_params, limit),
        )
        total = int(rows[0]["total"]) if rows else 0
        example_rows: list[dict] = []
        if rows:
            example_rows = ms.fetch_all(
                ctes + "SELECT x.n_source, x.kind, x.ref_id, x.shared_at, "
                "t.display_name, t.file_path, t.summary FROM ("
                "SELECT p.n_source, p.kind, p.ref_id, max(p.shared_at) AS shared_at, "
                "row_number() OVER (PARTITION BY p.n_source "
                "ORDER BY max(p.shared_at) DESC, p.kind, p.ref_id) AS rn "
                "FROM pairs p WHERE p.n_source = ANY(%s::uuid[]) "
                "GROUP BY p.n_source, p.kind, p.ref_id) x "
                "JOIN LATERAL (SELECT m.display_name, m.file_path, m.summary FROM m "
                "WHERE m.kind = x.kind AND m.ref_id = x.ref_id LIMIT 1) t ON true "
                "WHERE x.rn <= %s ORDER BY x.n_source, x.rn",
                (*ctes_params, [str(r["n_source"]) for r in rows], CONNECTION_EXAMPLES),
            )
    except Exception as exc:  # noqa: BLE001
        _log.warning("kg.list_connections: query failed entity_id=%s", entity_id, exc_info=True)
        raise EntityStoreUnavailable("connections unavailable") from exc

    examples: dict[str, list[EntityConnectionExample]] = {}
    for x in example_rows:
        examples.setdefault(str(x["n_source"]), []).append(
            EntityConnectionExample(
                kind=x["kind"],
                ref_id=str(x["ref_id"]),
                title=_mention_title(x["kind"], x),
                shared_at=x["shared_at"],
            )
        )
    connections = [
        EntityConnection(
            entity_id=str(r["entity_id"]),
            name=r["name"],
            type=r.get("entity_type"),
            kind=r["kind"],
            shared=EntityConnectionCounts(
                document=int(r["document"] or 0),
                chat=int(r["chat"] or 0),
                note=int(r["note"] or 0),
            ),
            total_shared=int(r["total_shared"]),
            last_shared_at=r.get("last_shared_at"),
            examples=examples.get(str(r["n_source"]), []),
        )
        for r in rows
    ]
    return EntityConnectionsResponse(
        connections=connections, total=total, truncated=total > len(connections)
    )
