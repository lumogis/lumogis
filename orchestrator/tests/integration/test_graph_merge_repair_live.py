# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Live proof of the repair of links left by old merges (LUM-1122).

Each test runs on its own throwaway FalkorDB graph. ``_old_transfer`` replays the
statement that merges used before LUM-569, so the damage is the real one.
"""

from __future__ import annotations

import importlib.util

import pytest
from tests.integration._kg_live import live_falkordb_store

if importlib.util.find_spec("plugins.graph") is None:
    pytest.skip("plugins.graph not in tree", allow_module_level=True)

from plugins.graph.merge_repair import repair_merge_links

import config

A, B = "lum1122-a", "lum1122-b"
PATH = "/d/salary-2026.pdf"


@pytest.fixture
def gs(monkeypatch):
    for store in live_falkordb_store("lum1122_"):
        monkeypatch.setattr(config, "get_graph_store", lambda *a, _s=store, **k: _s)
        yield store


def _node(gs, lid, uid=A, label="Person"):
    gs.query(
        f"CREATE (n:{label} {{lumogis_id: $l, name: $n}}) SET n.user_id = $u",
        {"l": lid, "n": f"name of {lid}", "u": uid},
    )


def _link(gs, a, rel, b, *, a_uid=A, b_uid=A, **props):
    items = ", ".join(f"{k}: ${k}" for k in props)
    gs.query(
        "MATCH (a {lumogis_id: $a, user_id: $a_uid}), (b {lumogis_id: $b, user_id: $b_uid}) "
        f"CREATE (a)-[:{rel} {{{items}}}]->(b)",
        {"a": a, "b": b, "a_uid": a_uid, "b_uid": b_uid, **props},
    )


def _old_transfer(gs, src, rel, dst, **props):
    """``_create_transferred_edge`` as it was: both ends by ``lumogis_id`` alone."""
    items = ", ".join(f"{k}: ${k}" for k in props)
    gs.query(
        "MATCH (from_node) WHERE from_node.lumogis_id = $from_id "
        "MATCH (to_node) WHERE to_node.lumogis_id = $to_id "
        f"CREATE (from_node)-[:{rel} {{{items}}}]->(to_node)",
        {"from_id": src, "to_id": dst, **props},
    )


def _links(gs):
    return [
        (r["au"], r["a"], r["rel"], r["b"], r["bu"], dict(r["p"]))
        for r in gs.query(
            "MATCH (a)-[r]->(b) RETURN a.user_id AS au, a.lumogis_id AS a, type(r) AS rel, "
            "b.lumogis_id AS b, b.user_id AS bu, properties(r) AS p ORDER BY au, a, rel, b, bu"
        )
    ]


def _apply():
    return repair_merge_links(plan=repair_merge_links()["plan"])


def _damaged(gs):
    """Both members have the same file; A's merge also linked A's entry to B's copy."""
    for uid, entity in ((A, "ea"), (B, "eb")):
        _node(gs, PATH, uid, "Document")
        _node(gs, entity, uid)
    _link(gs, PATH, "MENTIONS", "eb", a_uid=B, b_uid=B, evidence_id=PATH, user_id=B)
    _old_transfer(gs, PATH, "MENTIONS", "ea", evidence_id=PATH, user_id=A)
    _node(gs, "s1", label="Session")
    _link(gs, "ea", "DISCUSSED_IN", "s1", user_id=A, valid_at="2026-02-01T00:00:00Z", edge_uid="W")
    _old_transfer(
        gs, "ea", "DISCUSSED_IN", "s1", user_id=A, valid_at="2026-01-01T00:00:00Z", edge_uid="L"
    )


def test_preview_changes_nothing_and_shows_no_name_or_path(gs):
    _damaged(gs)
    before = _links(gs)
    preview = repair_merge_links()
    assert _links(gs) == before
    assert (preview["wrong_links"], preview["double_links"], preview["applied"]) == (1, 1, False)
    assert preview["items"] == [
        {
            "change": "remove",
            "entity_id": "ea",
            "member": A,
            "rel": "MENTIONS",
            "other_kind": "Document",
            "other_member": B,
        },
        {
            "change": "fold",
            "entity_id": "ea",
            "member": A,
            "rel": "DISCUSSED_IN",
            "other_kind": "Session",
            "links": 2,
        },
    ]
    assert "salary" not in str(preview) and "name of" not in str(preview)
    cut = repair_merge_links(max_items=1)
    assert (len(cut["items"]), cut["items_not_shown"], cut["plan"]) == (1, 1, preview["plan"])


def test_apply_removes_the_wrong_link_folds_the_double_one_and_keeps_the_rest(gs):
    _damaged(gs)
    result = _apply()
    assert (result["wrong_links_removed"], result["double_links_removed"]) == (1, 1)
    assert result["failed"] == 0
    assert _links(gs) == [
        (A, PATH, "MENTIONS", "ea", A, {"evidence_id": PATH, "user_id": A}),
        (
            A,
            "ea",
            "DISCUSSED_IN",
            "s1",
            A,
            {"user_id": A, "valid_at": "2026-01-01T00:00:00Z", "edge_uid": "W"},
        ),
        (B, PATH, "MENTIONS", "eb", B, {"evidence_id": PATH, "user_id": B}),
    ]
    again = repair_merge_links()
    assert (again["wrong_links"], again["double_links"], again["items"]) == (0, 0, [])


def test_a_plan_that_no_longer_matches_changes_nothing(gs):
    _damaged(gs)
    plan = repair_merge_links()["plan"]
    # An ordinary write does not make the preview stale; another wrong link does.
    gs.query("MATCH ()-[r:DISCUSSED_IN]->() SET r.timestamp = '2026-03-01T00:00:00Z'")
    assert repair_merge_links()["plan"] == plan
    _node(gs, "e2")
    _link(gs, PATH, "MENTIONS", "e2", a_uid=B, evidence_id=PATH, user_id=A)
    before = _links(gs)
    result = repair_merge_links(plan=plan)
    assert result["refused"] and not result["applied"] and result["wrong_links"] == 2
    assert _links(gs) == before


def test_links_that_cannot_be_told_apart_are_counted_and_kept(gs):
    _node(gs, "ea")
    _node(gs, "ghost", None)
    gs.query(
        "MATCH (a {lumogis_id: 'ea'}), (g {lumogis_id: 'ghost'}) CREATE (a)-[:RELATES_TO]->(g)"
    )
    _link(gs, "ea", "WORKS_WITH", "ea", user_id=A)
    # A chat from before the sign-in owner changed: no copy under the new owner.
    _node(gs, "s-old", "default", "Session")
    _link(gs, "ea", "DISCUSSED_IN", "s-old", b_uid="default", user_id=A)
    before = _links(gs)
    result = _apply()
    assert result["left_alone"] == {
        "other_members_chat": 1,
        "owner_unknown": 1,
        "entity_to_itself": 1,
    }
    assert (result["wrong_links"], result["double_links"]) == (0, 0)
    assert _links(gs) == before


def test_a_chat_link_goes_when_the_entry_has_its_own_copy(gs):
    _node(gs, "ea")
    for uid in ("default", A):
        _node(gs, "s1", uid, "Session")
        _link(gs, "ea", "DISCUSSED_IN", "s1", b_uid=uid, user_id=A)
    assert _apply()["wrong_links_removed"] == 1
    assert [(x[1], x[3], x[4]) for x in _links(gs)] == [("ea", "s1", A)]


def test_links_that_only_look_double_are_kept(gs):
    for lid in ("ea", "x"):
        _node(gs, lid)
    _node(gs, "n1", label="Note")
    for evidence in ("n1", "n2"):
        _link(gs, "n1", "MENTIONS", "ea", evidence_id=evidence, user_id=A)
    for a, rel, b in (
        ("ea", "WORKS_WITH", "x"),
        ("x", "WORKS_WITH", "ea"),
        ("ea", "KNOWS", "x"),
        ("ea", "RELATES_TO", "x"),
    ):
        _link(gs, a, rel, b, user_id=A)
    before = _links(gs)
    assert _apply()["double_links_removed"] == 0
    assert _links(gs) == before


def test_folding_keeps_a_fact_current_when_either_link_is(gs):
    """Reads already showed it through the valid link, so folding must not hide it; two
    superseded links stay superseded."""
    for lid in ("ea", "x", "y"):
        _node(gs, lid)
    old = {"user_id": A, "invalid_at": "2026-03-01T00:00:00Z"}
    _link(gs, "ea", "WORKS_WITH", "x", **old)
    _link(gs, "ea", "WORKS_WITH", "x", user_id=A, co_occurrence_count=2)
    _link(gs, "ea", "WORKS_WITH", "x", user_id=A, evidence_id="", co_occurrence_count=5)
    for _ in range(2):
        _link(gs, "ea", "WORKS_WITH", "y", **old)
    assert _apply()["double_links_removed"] == 3
    x, y = (link[5] for link in _links(gs))
    assert "invalid_at" not in x and x["co_occurrence_count"] == 5
    assert y == old
