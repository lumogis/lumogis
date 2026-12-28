# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Live two-member proof of "Connections" on an entry page (LUM-196).

Real Postgres, real SQL. **This file is the privacy gate** for
``GET /api/v1/kg/entities/{id}/connections``: a connection counts only items the
viewer can open, so a member never learns the name of an entry that is linked to
the one they are looking at only through another member's private item. It must
fail, not skip, when Postgres is unreachable (the ``live_pg`` fixture's
behaviour — do not add a skip).

Names carry a per-run suffix and assertions filter on it, because other suites
leave entries in the same database. Relations are seeded straight into
``entity_relations`` (``_rel``); the extraction that writes them is not under test.

Needs Postgres only. Gate: ``make test-env-integration``.
"""

# ruff: noqa: F811  (fixtures imported from _kg_live are used as test parameters)

from __future__ import annotations

from unittest.mock import patch

import pytest
from auth import UserContext
from tests.integration._kg_live import _as
from tests.integration._kg_live import _chat
from tests.integration._kg_live import _doc
from tests.integration._kg_live import _ent
from tests.integration._kg_live import _rel
from tests.integration._kg_live import _version
from tests.integration._kg_live import graph_mode  # noqa: F401 — fixture
from tests.integration._kg_live import kg_app  # noqa: F401 — fixture
from tests.integration._kg_live import live_pg  # noqa: F401 — fixture
from tests.integration._kg_live import world  # noqa: F401 — fixture

import config
from services import entity_edit

MISSING = "00000000-0000-4000-8000-000000000000"


@pytest.fixture
def cw(world):
    """``world`` plus clean-up of ``captures`` (``world`` does not cover them)."""
    yield world
    members = (world["alice"], world["bob"], world["nosharing"])
    world["ms"].execute("DELETE FROM captures WHERE user_id IN (%s, %s, %s)", members)


# ── seeding and reading ──────────────────────────────────────────────────────


def _note(ms, owner, title) -> str:
    row = ms.fetch_one(
        "INSERT INTO captures (user_id, status, title, text, updated_at) "
        "VALUES (%s, 'indexed', %s, 'body', now()) RETURNING id",
        (owner, title),
    )
    return str(row["id"])


def _shared(ms, entity_id, name, owner, *, etype="PERSON") -> str:
    """The household copy of ``entity_id``."""
    return _ent(ms, name, owner, etype=etype, scope="shared", published_from=entity_id)


def _share_doc(ms, owner, path, doc_id) -> int:
    return _doc(ms, owner, path, scope="shared", published_from=doc_id)


def _user(w, who) -> UserContext:
    return UserContext(user_id=w[who], allows_shared=True)


def _get(w, kg_app, monkeypatch, who, entity_id, **params):
    return _as(kg_app, monkeypatch, w[who]).get(
        f"/api/v1/kg/entities/{entity_id}/connections", params=params
    )


def _conns(resp):
    assert resp.status_code == 200, resp.text
    return resp.json()["connections"]


def _by_name(resp, name):
    found = [c for c in _conns(resp) if c["name"] == name]
    return found[0] if found else None


def _names(resp):
    return [c["name"] for c in _conns(resp)]


def _counts(c):
    s = c["shared"]
    return (s["document"], s["chat"], s["note"])


# ── L1: the owner's view ─────────────────────────────────────────────────────


def test_L1_owner_sees_connections_with_why(cw, kg_app, monkeypatch, graph_mode):
    ms, sfx, alice = cw["ms"], cw["sfx"], cw["alice"]
    a, b, c, d = (_ent(ms, f"{n} {sfx}", alice, etype="ORG") for n in "ABCD")
    d1_path, d2_path = f"/data/{sfx}/d1.md", f"/data/{sfx}/d2.md"
    d1 = _doc(ms, alice, d1_path)
    _doc(ms, alice, d2_path)
    s1 = _chat(ms, alice, "A talked to C")
    n1 = _note(ms, alice, "Note on A and B")
    _rel(ms, alice, a, d1_path)
    _rel(ms, alice, b, d1_path)
    _rel(ms, alice, a, s1, etype="SESSION")
    _rel(ms, alice, c, s1, etype="SESSION")
    _rel(ms, alice, a, n1, etype="NOTE")
    _rel(ms, alice, b, n1, etype="NOTE")
    _rel(ms, alice, b, d2_path)
    _rel(ms, alice, d, d2_path)

    resp = _get(cw, kg_app, monkeypatch, "alice", a)
    assert _names(resp) == [f"B {sfx}", f"C {sfx}"]  # most shared items first; D is not with A
    b_row, c_row = _conns(resp)
    assert _counts(b_row) == (1, 0, 1) and b_row["total_shared"] == 2
    assert _counts(c_row) == (0, 1, 0)
    assert {(e["kind"], e["ref_id"]) for e in b_row["examples"]} == {
        ("document", str(d1)),
        ("note", n1),
    }
    assert resp.json()["total"] == 2 and resp.json()["truncated"] is False


# ── L2/L3/L18/L19: what another member may learn ─────────────────────────────


def test_L2_household_member_sees_only_shared_items(cw, kg_app, monkeypatch):
    ms, sfx, alice = cw["ms"], cw["sfx"], cw["alice"]
    a, b, c = (_ent(ms, f"{n} {sfx}", alice) for n in "ABC")
    a2, b2 = _shared(ms, a, f"A {sfx}", alice), _shared(ms, b, f"B {sfx}", alice)
    d1_path = f"/data/{sfx}/d1.md"
    d1 = _doc(ms, alice, d1_path)
    d1_copy = _share_doc(ms, alice, d1_path, d1)
    s1 = _chat(ms, alice, "private chat")
    n1 = _note(ms, alice, "private note")
    _rel(ms, alice, a, d1_path)
    _rel(ms, alice, b, d1_path)
    _rel(ms, alice, a, s1, etype="SESSION")
    _rel(ms, alice, c, s1, etype="SESSION")
    _rel(ms, alice, a, n1, etype="NOTE")
    _rel(ms, alice, b, n1, etype="NOTE")

    resp = _get(cw, kg_app, monkeypatch, "bob", a2)
    rows = _conns(resp)
    assert [r["entity_id"] for r in rows] == [b2]  # the household copy, not Alice's own row
    assert _counts(rows[0]) == (1, 0, 0)
    assert [e["ref_id"] for e in rows[0]["examples"]] == [str(d1_copy)]
    assert f"C {sfx}" not in resp.text


def test_L3_private_only_link_does_not_leak_name(cw, kg_app, monkeypatch):
    ms, sfx, alice = cw["ms"], cw["sfx"], cw["alice"]
    a, e = _ent(ms, f"A {sfx}", alice), _ent(ms, f"Secret clinic {sfx}", alice)
    a2, e2 = _shared(ms, a, f"A {sfx}", alice), _shared(ms, e, f"Secret clinic {sfx}", alice)
    path = f"/data/{sfx}/d3.md"
    _doc(ms, alice, path)  # personal only: Bob cannot open it
    _rel(ms, alice, a, path)
    _rel(ms, alice, e, path)

    bob = _get(cw, kg_app, monkeypatch, "bob", a2)
    assert _conns(bob) == []
    assert f"Secret clinic {sfx}" not in bob.text and e2 not in bob.text
    assert f"Secret clinic {sfx}" in _names(_get(cw, kg_app, monkeypatch, "alice", a))


def test_L18_mixed_visible_and_private_items(cw, kg_app, monkeypatch):
    ms, sfx, alice = cw["ms"], cw["sfx"], cw["alice"]
    a, b = _ent(ms, f"A {sfx}", alice), _ent(ms, f"B {sfx}", alice)
    a2, b2 = _shared(ms, a, f"A {sfx}", alice), _shared(ms, b, f"B {sfx}", alice)
    d1_path, d2_path = f"/data/{sfx}/d1.md", f"/data/{sfx}/private-plan-{sfx}.md"
    d1 = _doc(ms, alice, d1_path)
    d1_copy = _share_doc(ms, alice, d1_path, d1)
    d2 = _doc(ms, alice, d2_path)
    for path in (d1_path, d2_path):
        _rel(ms, alice, a, path)
        _rel(ms, alice, b, path)

    bob = _get(cw, kg_app, monkeypatch, "bob", a2)
    (row,) = _conns(bob)
    assert row["entity_id"] == b2
    assert _counts(row) == (1, 0, 0) and row["total_shared"] == 1
    assert [e["ref_id"] for e in row["examples"]] == [str(d1_copy)]
    assert str(d2) not in [e["ref_id"] for e in row["examples"]]
    assert f"private-plan-{sfx}" not in bob.text
    alice_row = _by_name(_get(cw, kg_app, monkeypatch, "alice", b), f"A {sfx}")
    assert _counts(alice_row) == (2, 0, 0)


def test_L19_example_ref_id_is_the_viewers_copy(cw, kg_app, monkeypatch):
    ms, sfx, alice = cw["ms"], cw["sfx"], cw["alice"]
    a, b = _ent(ms, f"A {sfx}", alice), _ent(ms, f"B {sfx}", alice)
    a2, b2 = _shared(ms, a, f"A {sfx}", alice), _shared(ms, b, f"B {sfx}", alice)
    path = f"/data/{sfx}/d1.md"
    d1 = _doc(ms, alice, path)
    d1_copy = _share_doc(ms, alice, path, d1)
    _rel(ms, alice, a, path)
    _rel(ms, alice, b, path)

    (alice_row,) = _conns(_get(cw, kg_app, monkeypatch, "alice", a))
    (bob_row,) = _conns(_get(cw, kg_app, monkeypatch, "bob", a2))
    assert alice_row["examples"][0]["ref_id"] == str(d1)
    assert bob_row["examples"][0]["ref_id"] == str(d1_copy)
    assert bob_row["entity_id"] == b2

    ms.execute("DELETE FROM file_index WHERE id = %s", (d1_copy,))  # Alice unshares d1
    assert _conns(_get(cw, kg_app, monkeypatch, "bob", a2)) == []
    assert len(_conns(_get(cw, kg_app, monkeypatch, "alice", a))) == 1


def test_L17_same_file_path_does_not_pair_members(cw, kg_app, monkeypatch):
    ms, sfx, alice, bob = cw["ms"], cw["sfx"], cw["alice"], cw["bob"]
    a, z = _ent(ms, f"A {sfx}", alice), _ent(ms, f"Z {sfx}", alice)
    x, y = _ent(ms, f"X {sfx}", bob), _ent(ms, f"Y {sfx}", bob)
    path = f"/data/{sfx}/same.md"  # one string, two members' personal copies
    d_alice = _doc(ms, alice, path)
    _doc(ms, bob, path)
    for member, entities in ((alice, (a, z)), (bob, (x, y))):
        for e in entities:
            _rel(ms, member, e, path)

    # Controls: each member pairs with their own entries only.
    assert _names(_get(cw, kg_app, monkeypatch, "alice", a)) == [f"Z {sfx}"]
    assert _names(_get(cw, kg_app, monkeypatch, "bob", x)) == [f"Y {sfx}"]

    a2 = _shared(ms, a, f"A {sfx}", alice)
    _share_doc(ms, alice, path, d_alice)
    assert f"X {sfx}" not in _get(cw, kg_app, monkeypatch, "bob", a2).text
    z2 = _shared(ms, z, f"Z {sfx}", alice)
    assert _names(_get(cw, kg_app, monkeypatch, "bob", a2)) == [f"Z {sfx}"]
    assert _conns(_get(cw, kg_app, monkeypatch, "bob", a2))[0]["entity_id"] == z2
    assert _names(_get(cw, kg_app, monkeypatch, "bob", x)) == [f"Y {sfx}"]  # still not A'


# ── L4-L9, L16: what is left out of the list ─────────────────────────────────


def _pair_on_shared_doc(w):
    """A, B shared with copies A', B', on one shared document."""
    ms, sfx, alice = w["ms"], w["sfx"], w["alice"]
    a, b = _ent(ms, f"A {sfx}", alice), _ent(ms, f"B {sfx}", alice)
    a2, b2 = _shared(ms, a, f"A {sfx}", alice), _shared(ms, b, f"B {sfx}", alice)
    path = f"/data/{sfx}/d1.md"
    d1 = _doc(ms, alice, path)
    _share_doc(ms, alice, path, d1)
    _rel(ms, alice, a, path)
    _rel(ms, alice, b, path)
    return {"a": a, "b": b, "a2": a2, "b2": b2, "path": path}


def test_L4_hide_removes_neighbour_for_hider_only(cw, kg_app, monkeypatch):
    p = _pair_on_shared_doc(cw)
    assert [r["entity_id"] for r in _conns(_get(cw, kg_app, monkeypatch, "bob", p["a2"]))] == [
        p["b2"]
    ]
    entity_edit.hide_entry(_user(cw, "bob"), p["b2"])
    assert _conns(_get(cw, kg_app, monkeypatch, "bob", p["a2"])) == []
    assert len(_conns(_get(cw, kg_app, monkeypatch, "alice", p["a"]))) == 1


def test_L16_hidden_head_still_answers(cw, kg_app, monkeypatch):
    p = _pair_on_shared_doc(cw)
    entity_edit.hide_entry(_user(cw, "bob"), p["a2"])
    resp = _get(cw, kg_app, monkeypatch, "bob", p["a2"])  # Hide removes it from lists only
    assert [r["entity_id"] for r in _conns(resp)] == [p["b2"]]
    entity_edit.hide_entry(_user(cw, "bob"), p["b2"])
    assert _conns(_get(cw, kg_app, monkeypatch, "bob", p["a2"])) == []


def test_L5_deleted_neighbour_disappears(cw, kg_app, monkeypatch):
    ms, sfx, alice = cw["ms"], cw["sfx"], cw["alice"]
    a, c = _ent(ms, f"A {sfx}", alice), _ent(ms, f"C {sfx}", alice)
    path = f"/data/{sfx}/d1.md"
    _doc(ms, alice, path)
    _rel(ms, alice, a, path)
    _rel(ms, alice, c, path)
    assert _names(_get(cw, kg_app, monkeypatch, "alice", a)) == [f"C {sfx}"]
    entity_edit.delete_entry(_user(cw, "alice"), c, version=_version(ms, c))
    assert _conns(_get(cw, kg_app, monkeypatch, "alice", a)) == []


def test_L6_staged_neighbour_not_listed(cw, kg_app, monkeypatch):
    p = _pair_on_shared_doc(cw)
    assert len(_conns(_get(cw, kg_app, monkeypatch, "alice", p["a"]))) == 1
    cw["ms"].execute("UPDATE entities SET is_staged = TRUE WHERE entity_id = %s", (p["b"],))
    assert _conns(_get(cw, kg_app, monkeypatch, "alice", p["a"])) == []


def test_L7_not_visible_head_is_404(cw, kg_app, monkeypatch):
    ms, sfx, alice = cw["ms"], cw["sfx"], cw["alice"]
    a = _ent(ms, f"A {sfx}", alice)
    a2 = _shared(ms, a, f"A {sfx}", alice)
    assert _get(cw, kg_app, monkeypatch, "bob", a).status_code == 404  # Alice's personal
    assert _get(cw, kg_app, monkeypatch, "bob", MISSING).status_code == 404
    assert _get(cw, kg_app, monkeypatch, "bob", "not-a-uuid").status_code == 404
    assert _get(cw, kg_app, monkeypatch, "nosharing", a2).status_code == 404  # allows_shared=false
    assert _get(cw, kg_app, monkeypatch, "bob", a2).status_code == 200


def test_L8_owner_sees_neighbour_once_after_sharing(cw, kg_app, monkeypatch):
    p = _pair_on_shared_doc(cw)  # B' exists
    rows = _conns(_get(cw, kg_app, monkeypatch, "alice", p["a"]))
    assert [r["entity_id"] for r in rows] == [p["b"]]


def test_L9_own_household_copy_is_not_a_connection(cw, kg_app, monkeypatch):
    p = _pair_on_shared_doc(cw)
    for who, head in (("alice", p["a"]), ("bob", p["a2"])):
        ids = {r["entity_id"] for r in _conns(_get(cw, kg_app, monkeypatch, who, head))}
        assert not ids & {p["a"], p["a2"]}, who


def test_L10_two_relation_types_on_one_item_count_once(cw, kg_app, monkeypatch):
    p = _pair_on_shared_doc(cw)
    _rel(cw["ms"], cw["alice"], p["a"], p["path"], rtype="ALSO_IN_DOCUMENT")
    (row,) = _conns(_get(cw, kg_app, monkeypatch, "alice", p["a"]))
    assert _counts(row) == (1, 0, 0)


def test_L11_removed_item_stops_counting(cw, kg_app, monkeypatch):
    ms, sfx, alice = cw["ms"], cw["sfx"], cw["alice"]
    a, b = _ent(ms, f"A {sfx}", alice), _ent(ms, f"B {sfx}", alice)
    path = f"/data/{sfx}/d1.md"
    d1 = _doc(ms, alice, path)
    n1 = _note(ms, alice, "A and B")
    for e in (a, b):
        _rel(ms, alice, e, path)
        _rel(ms, alice, e, n1, etype="NOTE")
    (row,) = _conns(_get(cw, kg_app, monkeypatch, "alice", a))
    assert _counts(row) == (1, 0, 1)
    ms.execute("DELETE FROM file_index WHERE id = %s", (d1,))  # relations stay
    (row,) = _conns(_get(cw, kg_app, monkeypatch, "alice", a))
    assert _counts(row) == (0, 0, 1)


def test_L12_ai_tool_only_link_is_not_a_connection(cw, kg_app, monkeypatch):
    ms, sfx, alice = cw["ms"], cw["sfx"], cw["alice"]
    a, f = _ent(ms, f"A {sfx}", alice), _ent(ms, f"F {sfx}", alice)
    _rel(ms, alice, a, f"mcp:memory:{sfx}", etype="MEMORY")
    _rel(ms, alice, f, f"mcp:memory:{sfx}", etype="MEMORY")
    assert _conns(_get(cw, kg_app, monkeypatch, "alice", a)) == []


def test_L13_cap_and_truncation(cw, kg_app, monkeypatch):
    ms, sfx, alice = cw["ms"], cw["sfx"], cw["alice"]
    a = _ent(ms, f"A {sfx}", alice)
    head_path = f"/data/{sfx}/head.md"
    _doc(ms, alice, head_path)
    _rel(ms, alice, a, head_path)
    for i in range(30):
        n = _ent(ms, f"N{i:02d} {sfx}", alice)
        own_path = f"/data/{sfx}/n{i}.md"
        _doc(ms, alice, own_path)
        _rel(ms, alice, n, head_path)
        _rel(ms, alice, n, own_path)

    default = _get(cw, kg_app, monkeypatch, "alice", a)
    assert len(_conns(default)) == 25
    assert default.json()["total"] == 30 and default.json()["truncated"] is True
    full = _get(cw, kg_app, monkeypatch, "alice", a, limit=50)
    assert len(_conns(full)) == 30 and full.json()["truncated"] is False
    assert all(len(r["examples"]) <= 3 for r in _conns(full))
    assert _get(cw, kg_app, monkeypatch, "alice", a, limit=51).status_code == 422


# ── L14/L15: the graph side that ships with Connections ──────────────────────


def test_L14_weekly_job_scores_each_member(cw, monkeypatch):
    from services import edge_quality

    ms, sfx = cw["ms"], cw["sfx"]
    pairs = {}
    for who in ("alice", "bob"):
        e1, e2 = _ent(ms, f"{who}-1 {sfx}", cw[who]), _ent(ms, f"{who}-2 {sfx}", cw[who])
        for i in range(3):  # enough shared documents for a pair to be scored
            path = f"/data/{sfx}/{who}-{i}.md"
            _rel(ms, cw[who], e1, path)
            _rel(ms, cw[who], e2, path)
        pairs[who] = (e1, e2)

    # Only members still in ``users`` are scored (LUM-985: a deleted member's leftover
    # rows are skipped), and the ``world`` fixture creates no account for these two.
    for who in ("alice", "bob"):
        ms.execute(
            "INSERT INTO users (id, email, password_hash, role) VALUES (%s, %s, 'x', 'user')",
            (cw[who], f"{cw[who]}@home.lan"),
        )
    try:
        members = edge_quality._scoring_members(ms)
        assert cw["alice"] in members and cw["bob"] in members
        # Patched to the two members so the run cannot score other suites' members in the
        # shared test database; steps 2 and 3 are stubbed and must touch nothing.
        # VERIFY-PLAN: the member list and the pre-created dedup run rows are stubbed
        # too, so the job writes no deduplication_runs rows for other suites' members.
        monkeypatch.setattr(edge_quality, "_scoring_members", lambda _ms: [cw["alice"], cw["bob"]])
        monkeypatch.setattr(config, "get_graph_store", lambda *a, **k: None)
        with (
            patch("services.deduplication.entity_members", return_value=[cw["alice"], cw["bob"]]),
            patch("services.deduplication.start_dedup_runs", return_value=None),
            patch("services.deduplication.close_unfinished_runs"),
            patch("services.entity_constraints.check_orphan_entities", return_value=0),
            patch("services.entity_constraints.check_alias_uniqueness", return_value=0),
            patch("services.deduplication.run_deduplication_job", return_value={}),
        ):
            summary = edge_quality.run_weekly_quality_job()
    finally:
        ms.execute("DELETE FROM users WHERE id IN (%s, %s)", (cw["alice"], cw["bob"]))

    assert (summary["members_scored"], summary["members_failed"]) == (2, 0)
    for who, (e1, e2) in pairs.items():
        row = ms.fetch_one(
            "SELECT user_id FROM edge_scores WHERE entity_id_a = %s AND entity_id_b = %s",
            (min(e1, e2), max(e1, e2)),
        )
        assert row is not None and row["user_id"] == cw[who], who


def test_L15_graph_hidden_ids_cover_source_and_copy(cw, kg_app, monkeypatch):
    import plugins.graph.writer  # noqa: F401 — puts services/lumogis-graph on sys.path
    from plugins.graph.query import _hidden_entity_ids

    p = _pair_on_shared_doc(cw)
    assert _hidden_entity_ids(cw["bob"]) == set()  # nothing hidden: set(), not None
    entity_edit.hide_entry(_user(cw, "bob"), p["b2"])
    hidden = _hidden_entity_ids(cw["bob"])
    assert {p["b"], p["b2"]} <= hidden
    assert not {p["a"], p["a2"]} & hidden
    assert not {p["b"], p["b2"]} & _hidden_entity_ids(cw["alice"])
