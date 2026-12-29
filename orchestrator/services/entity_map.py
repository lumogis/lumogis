# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The map: every entry and item a member may see, and where the entries stand.

Postgres only, identical in every ``GRAPH_MODE``. Who sees what is decided by the
same SQL as the entry list and "Mentioned in"
(:func:`services.entity_browser._viewable_entries_sql` and
:func:`services.entity_browser._mention_arms_for`), so the map and an entry's
"Connections" agree. The arrangement is worked out in the browser; the server only
remembers it, per viewer.

The answer holds the whole map and is capped (:data:`MAX_ENTRIES`,
:data:`MAX_ITEMS`). If households pass these limits, load by area instead.
"""

from __future__ import annotations

import logging

from auth import UserContext
from models.api_v1 import KnowledgeMapResponse
from models.api_v1 import MapEntry
from models.api_v1 import MapItem
from models.api_v1 import MapPlace
from services.entity_browser import EntityStoreUnavailable

import config
from services import entity_browser

_log = logging.getLogger(__name__)

MAX_ENTRIES = 3000
MAX_ITEMS = 10000
# A coordinate lies within +/- this.
PLACE_LIMIT = 1_000_000


def _heads_sql(user: UserContext) -> tuple[str, tuple]:
    """One row per source entry: the row the viewer sees for it, and its owner.

    The source row wins over the household copy, as in "Connections".
    """
    where_sql, where_params = entity_browser._viewable_entries_sql(user)
    source = "coalesce(e.published_from, e.entity_id)"
    sql = (
        "SELECT DISTINCT ON ("
        + source
        + ") e.entity_id, e.name, e.aliases[1:5] AS aliases, "
        + entity_browser.KIND_SQL
        + " AS kind, "
        + source
        + " AS n_source, e.user_id AS owner "
        "FROM entities e WHERE "
        + where_sql
        + "ORDER BY "
        + source
        + ", (e.published_from IS NOT NULL), e.entity_id"
    )
    return sql, where_params


def _items_sql(user: UserContext) -> tuple[str, tuple]:
    """The newest :data:`MAX_ITEMS` items with their entries, and both totals."""
    heads_sql, heads_params = _heads_sql(user)
    arms_sql, arms_params = entity_browser._mention_arms_for(
        user,
        match_sql=entity_browser._ALL_HEADS_SQL,
        match_params=(),
        owner_arms=True,
        owner_arm_viewer=user.user_id,
    )
    sql = (
        "WITH heads AS (" + heads_sql + "), "
        "m AS (" + arms_sql + "), "
        "pairs AS (SELECT m.source_id, m.kind, m.ref_id, max(m.mentioned_at) AS at "
        "FROM m WHERE m.kind IN ('document', 'chat', 'note') "
        "GROUP BY m.source_id, m.kind, m.ref_id), "
        "items AS (SELECT p.kind, p.ref_id, max(p.at) AS read_at, "
        "array_agg(p.source_id::text) AS sources FROM pairs p GROUP BY p.kind, p.ref_id), "
        "picked AS (SELECT * FROM items ORDER BY read_at DESC, kind, ref_id LIMIT %s), "
        # One row per item, so long texts are not repeated for every entry on it.
        "titles AS (SELECT DISTINCT ON (m.kind, m.ref_id) m.kind, m.ref_id, "
        "m.display_name, m.file_path, left(m.summary, 2000) AS summary "
        "FROM m WHERE m.kind IN ('document', 'chat', 'note') "
        "ORDER BY m.kind, m.ref_id) "
        "SELECT k.kind, k.ref_id, k.read_at, k.sources, t.display_name, t.file_path, "
        "t.summary, "
        "(SELECT count(*) FROM items) AS items_total, "
        "(SELECT count(DISTINCT source_id) FROM pairs) AS entries_total "
        "FROM picked k JOIN titles t ON t.kind = k.kind AND t.ref_id = k.ref_id "
        "ORDER BY k.read_at DESC, k.kind, k.ref_id"
    )
    return sql, (*heads_params, *arms_params, MAX_ITEMS)


def get_map(user: UserContext) -> KnowledgeMapResponse:
    """Everything on ``user``'s map. Raises :class:`EntityStoreUnavailable`.

    ``user`` should be the route's viewer context (``allows_shared`` resolved).
    """
    heads_sql, heads_params = _heads_sql(user)
    items_sql, items_params = _items_sql(user)
    ms = config.get_metadata_store()
    try:
        head_rows = ms.fetch_all(
            "SELECT h.n_source, h.entity_id, h.name, h.aliases, h.kind, pl.x, pl.y "
            "FROM (" + heads_sql + ") h "
            "LEFT JOIN entity_map_places pl ON pl.entity_id = h.entity_id AND pl.user_id = %s "
            "ORDER BY lower(h.name), h.entity_id",
            (*heads_params, user.user_id),
        )
        item_rows = ms.fetch_all(items_sql, items_params)
    except Exception as exc:  # noqa: BLE001
        _log.warning("entity_map: read failed user_id=%s", user.user_id, exc_info=True)
        raise EntityStoreUnavailable("map unavailable") from exc

    counts: dict[str, int] = {}
    for row in item_rows:
        for source in row["sources"]:
            key = str(source)
            counts[key] = counts.get(key, 0) + 1
    # Most mentioned first; the sort is stable, so equal counts stay in name order.
    kept = sorted(
        (h for h in head_rows if str(h["n_source"]) in counts),
        key=lambda h: -counts[str(h["n_source"])],
    )[:MAX_ENTRIES]
    number = {str(h["n_source"]): i for i, h in enumerate(kept)}

    items: list[MapItem] = []
    for row in item_rows:
        numbers = sorted({number[str(s)] for s in row["sources"] if str(s) in number})
        if not numbers:
            continue
        items.append(
            MapItem(
                kind=row["kind"],
                ref_id=str(row["ref_id"]),
                title=entity_browser._mention_title(row["kind"], row),
                read_at=row["read_at"],
                entries=numbers,
            )
        )
    totals = item_rows[0] if item_rows else {"entries_total": 0, "items_total": 0}
    return KnowledgeMapResponse(
        entries=[
            MapEntry(
                id=str(h["entity_id"]),
                name=h["name"],
                kind=h["kind"],
                aliases=list(h.get("aliases") or []),
                x=h.get("x"),
                y=h.get("y"),
            )
            for h in kept
        ],
        items=items,
        entries_total=int(totals["entries_total"]),
        items_total=int(totals["items_total"]),
    )


def save_places(user: UserContext, places: list[MapPlace], *, replace: bool) -> None:
    """Remember where entries stand on ``user``'s map. The first saved place wins.

    Ids the viewer does not see listed are skipped silently. ``replace`` forgets
    all of the viewer's places first. Raises :class:`EntityStoreUnavailable`.
    """
    first: dict[str, MapPlace] = {}
    for place in places:
        first.setdefault(str(place.id), place)
    where_sql, where_params = entity_browser._viewable_entries_sql(user)
    ms = config.get_metadata_store()
    try:
        with ms.transaction():
            if replace:
                # SCOPE-EXEMPT: entity_map_places is per viewer (no scope column).
                ms.execute("DELETE FROM entity_map_places WHERE user_id = %s", (user.user_id,))
            if first:
                ms.execute(
                    "INSERT INTO entity_map_places (user_id, entity_id, x, y) "
                    "SELECT %s, e.entity_id, p.x, p.y "
                    "FROM unnest(%s::uuid[], %s::int[], %s::int[]) AS p(id, x, y) "
                    "JOIN entities e ON e.entity_id = p.id WHERE "
                    + where_sql
                    + "ON CONFLICT DO NOTHING",
                    (
                        user.user_id,
                        list(first),
                        [p.x for p in first.values()],
                        [p.y for p in first.values()],
                        *where_params,
                    ),
                )
    except Exception as exc:  # noqa: BLE001
        _log.warning("entity_map: save failed user_id=%s", user.user_id, exc_info=True)
        raise EntityStoreUnavailable("map places unavailable") from exc
    _log.info("entity_map: saved places user_id=%s count=%d", user.user_id, len(first))
