# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Pure grouping rules for split suggestions (LUM-968)."""

from __future__ import annotations

import random
from datetime import datetime
from datetime import timedelta
from datetime import timezone

from services.entity_split import MAX_GROUPS
from services.entity_split import group_by_co_mentions

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
NAMES = {
    "X": "Acme",
    "Y": "Maria",
    "Z": "Zed",
    "H": "Hub",
    "A": "Anna",
    "B": "Bo",
    "C": "Cy",
    "D": "Di",
}


def _items(n: int, start: int = 1) -> list[dict]:
    return [
        {
            "relation_id": start + i,
            "mentioned_at": T0 + timedelta(days=start + i),
            "evidence_key": f"DOCUMENT:d{start + i}",
        }
        for i in range(n)
    ]


def _co(*per_item: set[str], start: int = 1) -> dict[str, set[str]]:
    return {f"DOCUMENT:d{start + i}": set(ids) for i, ids in enumerate(per_item)}


def _ids(group) -> set[int]:
    return {it["relation_id"] for it in group["items"]}


def test_S1_items_sharing_a_co_mentioned_entry_form_one_group():
    groups, ungrouped = group_by_co_mentions(_items(4), _co({"X"}, {"X"}, {"Y"}, {"Y"}), NAMES)
    assert [_ids(g) for g in groups] == [{4, 3}, {2, 1}] or [_ids(g) for g in groups] == [
        {1, 2},
        {3, 4},
    ]
    assert sorted(g["co_mentioned"][0] for g in groups) == ["Acme", "Maria"]
    assert ungrouped == []


def test_S2_hub_entry_in_more_than_half_is_ignored():
    co = _co({"H", "X"}, {"H", "X"}, {"H", "Y"}, {"H", "Y"}, {"H"}, {"Z"})
    groups, ungrouped = group_by_co_mentions(_items(6), co, NAMES)
    assert sorted(map(sorted, map(_ids, groups))) == [[1, 2], [3, 4]]
    assert all("Hub" not in g["co_mentioned"] for g in groups)
    assert {it["relation_id"] for it in ungrouped} == {5, 6}


def test_S3_no_hub_cut_below_four_items():
    groups, _ = group_by_co_mentions(_items(3), _co({"H"}, {"H"}, {"H"}), NAMES)
    assert len(groups) == 1 and _ids(groups[0]) == {1, 2, 3}


def test_S4_single_items_and_items_without_co_mentions_are_ungrouped():
    groups, ungrouped = group_by_co_mentions(_items(3), _co({"X"}, {"Y"}, set()), NAMES)
    assert groups == []
    assert {it["relation_id"] for it in ungrouped} == {1, 2, 3}


def test_S5_groups_sorted_by_size_then_recency_and_capped_at_20():
    items = _items(50)
    co = {f"DOCUMENT:d{i + 1}": {f"E{i // 2}"} for i in range(50)}
    names = {f"E{k}": f"E{k:02d}" for k in range(25)}
    groups, ungrouped = group_by_co_mentions(items, co, names)
    assert len(groups) == MAX_GROUPS == 20
    assert len(ungrouped) == 10
    # equal size: the newest group first
    assert groups[0]["last_at"] > groups[-1]["last_at"]


def test_S6_label_is_top_three_names_by_item_count_ties_by_name():
    # 6 items; A in 3 (exactly half, kept), B and C in 2, D in 1.
    co = _co({"A", "B", "C", "D"}, {"A", "B", "C"}, {"A"}, set(), set(), set())
    groups, _ = group_by_co_mentions(_items(6), co, NAMES)
    assert groups[0]["co_mentioned"] == ["Anna", "Bo", "Cy"]


def test_S7_first_and_last_dates_and_items_newest_first():
    groups, _ = group_by_co_mentions(_items(3), _co({"X"}, {"X"}, {"X"}), NAMES)
    g = groups[0]
    assert g["first_at"] == T0 + timedelta(days=1) and g["last_at"] == T0 + timedelta(days=3)
    assert [it["relation_id"] for it in g["items"]] == [3, 2, 1]


def test_S8_same_input_same_output():
    items = _items(6)
    co = _co({"X"}, {"X"}, {"Y"}, {"Y"}, {"Z"}, {"Z"})
    base = group_by_co_mentions(items, co, NAMES)
    shuffled = list(items)
    random.Random(7).shuffle(shuffled)
    assert group_by_co_mentions(shuffled, co, NAMES) == base


def test_S9_one_bridging_entry_joins_two_groups():
    co = _co({"X"}, {"X", "Z"}, {"Y", "Z"}, {"Y"})
    groups, _ = group_by_co_mentions(_items(4), co, NAMES)
    assert len(groups) == 1 and _ids(groups[0]) == {1, 2, 3, 4}


def test_S10_entry_in_exactly_half_is_not_cut():
    co = _co({"H"}, {"H"}, {"H"}, {"X"}, {"Y"}, {"Z"})
    groups, _ = group_by_co_mentions(_items(6), co, NAMES)
    assert len(groups) == 1 and _ids(groups[0]) == {1, 2, 3}


def test_S11_hub_cut_removing_the_only_shared_entry_leaves_items_ungrouped():
    groups, ungrouped = group_by_co_mentions(_items(4), _co({"H"}, {"H"}, {"H"}, {"H"}), NAMES)
    assert groups == [] and len(ungrouped) == 4
