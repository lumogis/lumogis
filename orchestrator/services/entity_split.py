# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Suggestions for splitting an entry that is really two (LUM-968). Read only.

The member picks what moves; this module only proposes a grouping. It lists the
newest mentions of the entry (documents, chats, notes, AI-tool additions) and
groups them by the *other* entries they mention: two mentions that name the same
third entry (an organisation, a person) probably talk about the same thing.

Limits, on purpose and stated so a change is deliberate:

- **Newest 300 mentions** (:data:`SUGGESTION_LIMIT`); ``truncated`` says more exist.
- **Single-linkage components**: one entry shared by two mentions joins them, and
  one bridging entry can join two groups (the member unticks). ``test_S9`` pins it.
- **Hub cut**: with at least :data:`HUB_MIN_ITEMS` mentions, an entry present in
  more than half of them says nothing about which belong together and is ignored.
- **Components of one mention are "not grouped"**, and at most :data:`MAX_GROUPS`
  groups are returned.

Revisit when members report wrong groups on real data: Jaccard or average-link
grouping, or document dates (considered, not filed; the member confirms every
move, so a weak suggestion costs clicks, not correctness).
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import Any

from auth import UserContext
from services.entity_browser import EntityStoreUnavailable

import config
from services import entity_browser
from services import entity_edit

_log = logging.getLogger(__name__)

SUGGESTION_LIMIT = 300
MAX_GROUPS = 20
HUB_MIN_ITEMS = 4
LABEL_NAMES = 3


def _newest_first(item: dict) -> tuple:
    # Newest first; ties by the larger relation id first (the listing's order).
    return (item["mentioned_at"], item["relation_id"])


def group_by_co_mentions(
    items: list[dict], co_mentions: dict[str, set[str]], names: dict[str, str]
) -> tuple[list[dict], list[dict]]:
    """Group mentions that name the same other entries. Pure and deterministic.

    ``items`` are dicts with ``relation_id``, ``mentioned_at`` and ``evidence_key``;
    ``co_mentions`` maps ``evidence_key`` to the ids of the other entries in that
    evidence; ``names`` maps those ids to display names. Returns
    ``(groups, ungrouped)``: groups of at least two items, largest first, then
    newest, then smallest relation id, at most :data:`MAX_GROUPS`; the rest ungrouped.
    """
    ordered = sorted(items, key=_newest_first, reverse=True)
    present: list[set[str]] = [set(co_mentions.get(it["evidence_key"], ())) for it in ordered]
    if len(ordered) >= HUB_MIN_ITEMS:
        counts = Counter(eid for ids in present for eid in ids)
        hubs = {eid for eid, n in counts.items() if n * 2 > len(ordered)}
        present = [ids - hubs for ids in present]

    parent = list(range(len(ordered)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first_with: dict[str, int] = {}
    for idx, ids in enumerate(present):
        for eid in ids:
            if eid in first_with:
                parent[find(idx)] = find(first_with[eid])
            else:
                first_with[eid] = idx

    components: dict[int, list[int]] = {}
    for idx in range(len(ordered)):
        components.setdefault(find(idx), []).append(idx)

    groups: list[dict] = []
    ungrouped_idx: list[int] = []
    for members in components.values():
        if len(members) < 2:
            ungrouped_idx.extend(members)
            continue
        tally = Counter(eid for m in members for eid in present[m])
        labels = sorted(
            (eid for eid in tally if names.get(eid)),
            key=lambda eid: (-tally[eid], names[eid]),
        )
        group_items = [ordered[m] for m in sorted(members)]  # ordered is newest first
        groups.append(
            {
                "_idx": sorted(members),
                "items": group_items,
                "co_mentioned": [names[eid] for eid in labels[:LABEL_NAMES]],
                "first_at": min(it["mentioned_at"] for it in group_items),
                "last_at": max(it["mentioned_at"] for it in group_items),
            }
        )
    groups.sort(
        key=lambda g: (
            -len(g["items"]),
            -g["last_at"].timestamp(),
            min(it["relation_id"] for it in g["items"]),
        )
    )
    for extra in groups[MAX_GROUPS:]:
        ungrouped_idx.extend(extra["_idx"])
    groups = groups[:MAX_GROUPS]
    for g in groups:
        del g["_idx"]
    ungrouped = [ordered[i] for i in sorted(set(ungrouped_idx))]
    return groups, ungrouped


def split_suggestions(user: UserContext, entity_id: str) -> dict[str, Any]:
    """Suggested groups of the owner's mentions of an entry.

    Owner only (the head checks of :func:`services.entity_edit._resolve_own_personal_row`
    raise their exceptions); a staged entry raises ``EntityStaged``. Returns
    ``{groups, ungrouped, total, truncated}`` where items are
    :class:`models.api_v1.EntityMovableMention`. A store error raises
    :class:`EntityStoreUnavailable`.
    """
    from models.api_v1 import EntityMovableMention

    row = entity_edit._resolve_own_personal_row(user, entity_id)
    if row.get("is_staged"):
        raise entity_edit.EntityStaged("this")
    pk = str(row["entity_id"])
    user_id = user.user_id
    arms_sql, arms_params = entity_browser._mention_arms(
        user, source_id=pk, owner=user_id, is_owner_view=True
    )
    ms = config.get_metadata_store()
    try:
        rows = ms.fetch_all(
            "WITH m AS (" + arms_sql + ") "
            "SELECT kind, ref_id, display_name, file_path, summary, mentioned_at, relation_id "
            "FROM m ORDER BY mentioned_at DESC, relation_id DESC LIMIT %s",
            (*arms_params, SUGGESTION_LIMIT + 1),
        )
        total_row = ms.fetch_one(
            "WITH m AS (" + arms_sql + ") SELECT count(*) AS n FROM m", arms_params
        )
        total = int((total_row or {}).get("n") or 0)
        truncated = len(rows) > SUGGESTION_LIMIT
        rows = rows[:SUGGESTION_LIMIT]
        relation_ids = [int(r["relation_id"]) for r in rows]
        evidence = ms.fetch_all(
            "SELECT id, evidence_type, evidence_id FROM entity_relations "
            "WHERE id = ANY(%s) AND source_id = %s AND user_id = %s",
            (relation_ids, pk, user_id),
        )
        key_of = {int(e["id"]): f"{e['evidence_type']}:{e['evidence_id']}" for e in evidence}
        pairs = sorted({(e["evidence_type"], e["evidence_id"]) for e in evidence})
        co_rows = ms.fetch_all(
            "SELECT er.evidence_type, er.evidence_id, e.entity_id, e.name "
            "FROM entity_relations er "
            "JOIN entities e ON e.entity_id = er.source_id AND e.user_id = er.user_id "
            # SCOPE-EXEMPT: the caller's own personal rows only (scope, published_from and
            # staging are filtered below), so suggestions never name another member's entry.
            "WHERE er.user_id = %s "
            "  AND (er.evidence_type, er.evidence_id) IN "
            "      (SELECT * FROM unnest(%s::text[], %s::text[])) "
            "  AND e.entity_id <> %s AND e.scope = 'personal' "
            "  AND e.published_from IS NULL AND e.is_staged IS NOT TRUE",
            (user_id, [p[0] for p in pairs], [p[1] for p in pairs], pk),
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("entity_split: suggestions failed entity_id=%s", pk, exc_info=True)
        raise EntityStoreUnavailable("suggestions unavailable") from exc

    co: dict[str, set[str]] = {}
    names: dict[str, str] = {}
    for c in co_rows:
        co.setdefault(f"{c['evidence_type']}:{c['evidence_id']}", set()).add(str(c["entity_id"]))
        names[str(c["entity_id"])] = c["name"]
    items = [
        {
            "relation_id": int(r["relation_id"]),
            "mentioned_at": r["mentioned_at"],
            "evidence_key": key_of.get(int(r["relation_id"]), f"?:{r['relation_id']}"),
            "mention": EntityMovableMention(
                kind=r["kind"],
                ref_id=str(r["ref_id"]),
                title=entity_browser._mention_title(r["kind"], r),
                mentioned_at=r["mentioned_at"],
                relation_id=int(r["relation_id"]),
            ),
        }
        for r in rows
    ]
    groups, ungrouped = group_by_co_mentions(items, co, names)
    return {
        "groups": [
            {
                "items": [it["mention"] for it in g["items"]],
                "co_mentioned": g["co_mentioned"],
                "first_at": g["first_at"],
                "last_at": g["last_at"],
            }
            for g in groups
        ],
        "ungrouped": [it["mention"] for it in ungrouped],
        "total": total,
        "truncated": truncated or total > SUGGESTION_LIMIT,
    }
