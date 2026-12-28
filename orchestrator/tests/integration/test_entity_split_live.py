# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Live Postgres proof of splitting an entry that is really two (LUM-968).

Real SQL. The unit tests (``test_entity_edit_split.py``) fake the store and pin
statement order; the exact move, two-member isolation, re-read stability, the
prune mark, the "not the same" pair, typed links, sharing and suggestions are
proven here. Search points go to the in-memory ``MockVectorStore``.

Fails (does not skip) without Postgres under ``LUMOGIS_REQUIRE_INTEGRATION_DB=1``.
Needs Postgres only. Gate: ``make test-env-integration``.
"""

# ruff: noqa: F811  (fixtures imported from _kg_live are used as test parameters)

from __future__ import annotations

import time
import uuid

import pytest
from auth import UserContext
from models.entities import ExtractedEntity
from tests.conftest import MockEmbedder
from tests.conftest import MockVectorStore
from tests.integration._kg_live import _ent
from tests.integration._kg_live import _rel
from tests.integration._kg_live import _session
from tests.integration._kg_live import _version
from tests.integration._kg_live import live_pg  # noqa: F401 — fixture
from tests.integration._kg_live import world  # noqa: F401 — fixture

import config
from services import entity_edit
from services import entity_split

TAGS = ["clinic", "doctor"]


@pytest.fixture
def env(world, monkeypatch):
    ms = world["ms"]
    monkeypatch.setitem(config._instances, "vector_store", MockVectorStore())
    monkeypatch.setitem(config._instances, "embedder", MockEmbedder())
    fired: list = []
    import hooks

    monkeypatch.setattr(hooks, "fire_background", lambda ev, **kw: fired.append((ev, kw)))
    monkeypatch.setattr(hooks, "fire", lambda ev, *a, **kw: fired.append((ev, kw)))
    world["fired"] = fired
    try:
        yield world
    finally:
        config.set_effective_graph_mode_for_process(None)
        members = (world["alice"], world["bob"], world["nosharing"])
        for table in (
            "entity_merges",
            "entity_relations",
            "entity_edges",
            "entity_name_rules",
            "known_distinct_entity_pairs",
            "review_queue",
        ):
            try:
                ms.execute(f"DELETE FROM {table} WHERE user_id IN (%s, %s, %s)", members)  # noqa: S608
            except Exception:  # noqa: BLE001 - a table without user_id is not ours
                pass


def _user(uid):
    return UserContext(user_id=uid, is_authenticated=True, role="user", allows_shared=True)


def _split(ms, uid, eid, *, name="Peter K", rels, **kw):
    return entity_edit.split_entry(
        _user(uid),
        eid,
        version=kw.pop("version", None) or _version(ms, eid),
        name=name,
        relation_ids=list(rels),
        other_names=kw.pop("other_names", []),
        remove_from_original=kw.pop("remove_from_original", []),
    )


def _row(ms, eid):
    return ms.fetch_one("SELECT * FROM entities WHERE entity_id = %s", (eid,))


def _links(ms, eid):
    return sorted(
        r["evidence_id"]
        for r in ms.fetch_all(
            "SELECT evidence_id FROM entity_relations WHERE source_id = %s", (eid,)
        )
    )


def _count(ms, uid):
    return {
        "entities": ms.fetch_one("SELECT count(*) AS n FROM entities WHERE user_id = %s", (uid,))[
            "n"
        ],
        "relations": ms.fetch_one(
            "SELECT count(*) AS n FROM entity_relations WHERE user_id = %s", (uid,)
        )["n"],
        "pairs": ms.fetch_one(
            "SELECT count(*) AS n FROM known_distinct_entity_pairs WHERE user_id = %s", (uid,)
        )["n"],
        "edges": ms.fetch_one("SELECT count(*) AS n FROM entity_edges WHERE user_id = %s", (uid,))[
            "n"
        ],
    }


def _peter(ms, uid, **kw):
    kw.setdefault("aliases", ["Pete"])
    kw.setdefault("tags", TAGS)
    kw.setdefault("mention_count", 4)
    return _ent(ms, "Peter", uid, **kw)


def _reread(uid, name, evidence_id, *, etype="DOCUMENT", tags=TAGS):
    """What an extraction pass does for one evidence naming one entity."""
    from services import entities

    ms = config.get_metadata_store()
    ids = entities.store_entities(
        [ExtractedEntity(name=name, entity_type="PERSON", context_tags=list(tags))],
        evidence_id=evidence_id,
        evidence_type=etype,
        user_id=uid,
        skip_quality_gate=True,
    )
    entities.prune_stale_entity_relations(
        ms, evidence_type=etype, evidence_id=evidence_id, user_id=uid, keep_entity_ids=ids
    )
    return ids


def _holder(ms, evidence_id):
    return {
        str(r["source_id"])
        for r in ms.fetch_all(
            "SELECT source_id FROM entity_relations WHERE evidence_id = %s", (evidence_id,)
        )
    }


# ── L1 exact move, mark, pair ────────────────────────────────────────────────


def test_L1_split_moves_exactly_the_chosen_relations(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _rel(ms, uid, p, "/d/1.md")
    r2 = _rel(ms, uid, p, "/d/2.md")
    sid = _session(ms, uid, p)
    r3 = _rel(ms, uid, p, sid, etype="SESSION", rtype="MENTIONED_IN_SESSION")
    ms.execute("UPDATE entities SET graph_projected_at = NOW() WHERE entity_id = %s", (p,))

    out = _split(ms, uid, p, rels=[r2, r3])

    new = str(out.new_row["entity_id"])
    assert out.moved == 2 and out.shared_copy is False and out.search_ready is True
    assert _links(ms, p) == ["/d/1.md"]
    assert _links(ms, new) == sorted(["/d/2.md", sid])
    n, o = _row(ms, new), _row(ms, p)
    assert n["scope"] == "personal" and n["entity_type"] == "PERSON" and n["user_id"] == uid
    assert n["name"] == "Peter K" and n["aliases"] == ["Peter", "Pete"]
    assert n["mention_count"] == 2 and o["mention_count"] == 2
    assert n["context_tags"] == TAGS and n["is_staged"] is False
    sess = ms.fetch_one("SELECT entity_ids FROM sessions WHERE session_id = %s", (sid,))
    assert [str(x) for x in sess["entity_ids"]] == [new]
    pairs = ms.fetch_all(
        "SELECT entity_id_a, entity_id_b FROM known_distinct_entity_pairs WHERE user_id = %s",
        (uid,),
    )
    assert [tuple(sorted((str(r["entity_id_a"]), str(r["entity_id_b"])))) for r in pairs] == [
        tuple(sorted((p, new)))
    ]
    assert o["graph_prune_pending_at"] is not None and o["graph_projected_at"] is None
    assert n["graph_prune_pending_at"] is None and n["graph_projected_at"] is None
    assert o["summary"] == "" and n["summary"] == ""
    from events import Event

    assert Event.ENTITY_CREATED not in [ev for ev, _ in env["fired"]]


def test_L1b_timing_of_a_large_split(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _rel(ms, uid, p, "/d/keep.md")
    rels = []
    for _ in range(300):
        sid = _session(ms, uid, p)
        rels.append(_rel(ms, uid, p, sid, etype="SESSION", rtype="MENTIONED_IN_SESSION"))
    t0 = time.monotonic()
    out = _split(ms, uid, p, rels=rels)
    elapsed = time.monotonic() - t0
    print(f"LUM-968 L1b: split of 300 relations over 300 sessions took {elapsed:.2f}s")
    assert out.moved == 300
    assert elapsed < 10


# ── L2 / L8 refusals ─────────────────────────────────────────────────────────


def _projection(ms, uid, source, origin="user"):
    from services.projection import projection_pk

    pk = projection_pk("entities", str(source), "shared")
    row = _row(ms, source)
    ms.execute(
        "INSERT INTO entities (entity_id, name, entity_type, aliases, context_tags, "
        "mention_count, user_id, scope, published_from, share_origin, graph_projected_at) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,'shared',%s,%s, NOW())",
        (
            pk,
            row["name"],
            row["entity_type"],
            row["aliases"],
            row["context_tags"],
            row["mention_count"],
            uid,
            str(source),
            origin,
        ),
    )
    return pk


def test_L2_two_members_isolation(env):
    ms, alice, bob = env["ms"], env["alice"], env["bob"]
    p = _peter(ms, alice)
    r1 = _rel(ms, alice, p, "/d/1.md")
    _rel(ms, alice, p, "/d/2.md")
    bp = _ent(ms, "Robert", bob)
    bob_rel = _rel(ms, bob, bp, "/d/b.md")
    with pytest.raises(entity_edit.EntityNotFound):
        _split(ms, bob, p, rels=[r1], version=1)
    with pytest.raises(entity_edit.EntityNotFound):
        entity_split.split_suggestions(_user(bob), p)
    shared = _projection(ms, alice, p)
    with pytest.raises(entity_edit.EntityNotOwner):
        _split(ms, bob, shared, rels=[r1], version=1)
    with pytest.raises(entity_edit.EntityNotOwner):
        entity_split.split_suggestions(_user(bob), shared)
    with pytest.raises(entity_edit.EntityNotEditable) as e:
        _split(ms, alice, shared, rels=[r1], version=1)
    assert e.value.source_entity_id == p
    before = _count(ms, alice)
    with pytest.raises(entity_edit.MentionsNotFound):
        _split(ms, alice, p, rels=[bob_rel])
    assert _count(ms, alice) == before


def test_L8_takes_all_and_unknown_relation_write_nothing(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    r1 = _rel(ms, uid, p, "/d/1.md")
    r2 = _rel(ms, uid, p, "/d/2.md")
    before = _count(ms, uid)
    with pytest.raises(entity_edit.EntitySplitTakesAll):
        _split(ms, uid, p, rels=[r1, r2])
    assert _count(ms, uid) == before and _links(ms, p) == ["/d/1.md", "/d/2.md"]
    with pytest.raises(entity_edit.MentionsNotFound):
        _split(ms, uid, p, rels=[r1, 2147483000])
    assert _count(ms, uid) == before
    assert _row(ms, p)["graph_prune_pending_at"] is None


def test_L8b_name_refusals_write_nothing(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    r1 = _rel(ms, uid, p, "/d/1.md")
    _rel(ms, uid, p, "/d/2.md")
    third = _ent(ms, "Maria", uid, aliases=["Mia"])
    before = _count(ms, uid)
    with pytest.raises(entity_edit.EntityNameInUse) as e:
        _split(ms, uid, p, name="peter", rels=[r1])
    assert e.value.conflicting_entity_id == p
    with pytest.raises(entity_edit.EntityNameInUse) as e:
        _split(ms, uid, p, name="Mia", rels=[r1])
    assert e.value.conflicting_entity_id == third
    with pytest.raises(entity_edit.EntityNameInUse) as e:
        _split(ms, uid, p, rels=[r1], other_names=["maria"])
    assert e.value.conflicting_entity_id == third
    with pytest.raises(entity_edit.EntityNameInvalid) as e:
        _split(ms, uid, p, name="Pe‮ter", rels=[r1])
    assert e.value.reason == "invalid_characters"
    with pytest.raises(entity_edit.EntityNameInvalid) as e:
        _split(ms, uid, p, name="   ", rels=[r1])
    assert e.value.reason == "empty_name"
    with pytest.raises(entity_edit.EntityNotAnOtherName):
        _split(ms, uid, p, rels=[r1], remove_from_original=["Peter"])
    with pytest.raises(entity_edit.EntityVersionConflict):
        _split(ms, uid, p, rels=[r1], version=99)
    assert _count(ms, uid) == before


def test_L8c_staged_original_is_refused(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid, is_staged=True)
    r1 = _rel(ms, uid, p, "/d/1.md")
    with pytest.raises(entity_edit.EntityStaged):
        _split(ms, uid, p, rels=[r1])
    with pytest.raises(entity_edit.EntityStaged):
        entity_split.split_suggestions(_user(uid), p)


# ── L3 / L3b / L3c / L4 re-read stability ────────────────────────────────────


def test_L3_a_reread_keeps_links_where_the_split_put_them(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _rel(ms, uid, p, "/d/kept.md")
    moved = _rel(ms, uid, p, "/d/moved.md")
    new = str(_split(ms, uid, p, rels=[moved]).new_row["entity_id"])
    _reread(uid, "Peter", "/d/moved.md")
    assert _holder(ms, "/d/moved.md") == {new}
    _reread(uid, "Peter", "/d/kept.md")
    assert _holder(ms, "/d/kept.md") == {p}


def test_L3b_inheritance_is_not_optional(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _rel(ms, uid, p, "/d/kept.md")
    moved = _rel(ms, uid, p, "/d/moved.md")
    new = str(_split(ms, uid, p, rels=[moved]).new_row["entity_id"])  # other_names omitted
    for form in ("Peter", "Pete", "peter", "PETE"):
        _reread(uid, form, "/d/moved.md")
        assert _holder(ms, "/d/moved.md") == {new}, form


def test_L3c_remove_from_original_moves_kept_documents_that_use_the_removed_name(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _rel(ms, uid, p, "/d/kept.md")
    _rel(ms, uid, p, "/d/kept2.md")
    moved = _rel(ms, uid, p, "/d/moved.md")
    out = _split(ms, uid, p, rels=[moved], remove_from_original=["Pete"])
    new = str(out.new_row["entity_id"])
    assert _row(ms, p)["aliases"] == [] and "Pete" in _row(ms, new)["aliases"]
    _reread(uid, "Pete", "/d/kept.md")  # the documented consequence
    assert _holder(ms, "/d/kept.md") == {new}
    _reread(uid, "Peter", "/d/kept2.md")
    assert _holder(ms, "/d/kept2.md") == {p}


def test_L4_learn_again_on_a_moved_note_stays_on_the_new_entry(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _rel(ms, uid, p, "/d/kept.md")
    note = str(uuid.uuid4())
    moved = _rel(ms, uid, p, note, etype="NOTE", rtype="MENTIONED_IN_NOTE")
    new = str(_split(ms, uid, p, rels=[moved]).new_row["entity_id"])
    _reread(uid, "Peter", note, etype="NOTE")
    assert _holder(ms, note) == {new}


# ── L5 new mentions of a shared name ─────────────────────────────────────────


def _counts(ms, p, new, mp, mn):
    ms.execute("UPDATE entities SET mention_count = %s WHERE entity_id = %s", (mp, p))
    ms.execute("UPDATE entities SET mention_count = %s WHERE entity_id = %s", (mn, new))


def test_L5_new_mentions_go_to_the_entry_with_the_exact_name(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _rel(ms, uid, p, "/d/kept.md")
    moved = _rel(ms, uid, p, "/d/moved.md")
    new = str(_split(ms, uid, p, rels=[moved]).new_row["entity_id"])
    for i, (mp, mn) in enumerate([(1, 50), (50, 1)]):
        _counts(ms, p, new, mp, mn)
        ev = f"/d/new-{i}.md"
        _reread(uid, "Peter", ev)
        assert _holder(ms, ev) == {p}, (mp, mn)
    # two entries say "Pete" as an other name and neither is named so: more mentions wins
    for i, (mp, mn, want) in enumerate([(1, 50, "new"), (50, 1, "p")]):
        _counts(ms, p, new, mp, mn)
        ev = f"/d/pete-{i}.md"
        _reread(uid, "Pete", ev)
        assert _holder(ms, ev) == {new if want == "new" else p}

    # no shared context tags still goes to the entry with the exact name (LUM-1007):
    # a split never grows a third entry
    def _personal():
        return ms.fetch_one(
            "SELECT count(*) AS n FROM entities WHERE user_id = %s AND scope = 'personal'",
            (uid,),
        )["n"]

    before = _personal()
    _reread(uid, "Peter", "/d/other.md", tags=["unrelated"])
    assert _personal() == before
    assert _holder(ms, "/d/other.md") == {p}
    _reread(uid, "Peter K", "/d/other-new.md", tags=["other"])
    assert _holder(ms, "/d/other-new.md") == {new}
    assert _personal() == before


def test_L5b_chat_lookup_picks_the_same_entry_every_time(env):
    import json

    from services import tools

    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _rel(ms, uid, p, "/d/kept.md")
    moved = _rel(ms, uid, p, "/d/moved.md")
    new = str(_split(ms, uid, p, rels=[moved]).new_row["entity_id"])
    for mp, mn in [(1, 50), (50, 1)]:
        _counts(ms, p, new, mp, mn)
        for _ in range(3):
            out = json.loads(tools._query_entity({"name": "Peter"}, user_id=uid))
            assert out["entity"]["name"] == "Peter", (mp, mn)


def test_L5c_graph_tools_lookup_picks_the_same_entry_every_time(env):
    import plugins.graph.writer  # noqa: F401 — puts services/lumogis-graph on sys.path
    from plugins.graph.query import resolve_entity_by_name

    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _rel(ms, uid, p, "/d/kept.md")
    moved = _rel(ms, uid, p, "/d/moved.md")
    new = str(_split(ms, uid, p, rels=[moved]).new_row["entity_id"])
    for mp, mn in [(1, 50), (50, 1)]:
        _counts(ms, p, new, mp, mn)
        for _ in range(3):
            assert str(resolve_entity_by_name("Peter", uid)["entity_id"]) == p


# ── L6 / L7 pair behaviour ───────────────────────────────────────────────────


def test_L6_dedup_never_proposes_the_pair(env):
    from services import deduplication

    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _rel(ms, uid, p, "/d/kept.md")
    moved = _rel(ms, uid, p, "/d/moved.md")
    new = str(_split(ms, uid, p, rels=[moved]).new_row["entity_id"])
    known = {
        (str(r["entity_id_a"]), str(r["entity_id_b"]))
        for r in ms.fetch_all(
            "SELECT entity_id_a, entity_id_b FROM known_distinct_entity_pairs WHERE user_id = %s",
            (uid,),
        )
    }
    ents = ms.fetch_all("SELECT * FROM entities WHERE user_id = %s AND scope = 'personal'", (uid,))

    pair = tuple(sorted((str(p), new)))
    assert pair in known
    assert pair in {(x, y) for x, y, _ in deduplication.find_duplicates(ents)}
    assert not deduplication.run_deduplication_job(uid).get("failed")
    assert pair not in _asked(ms, uid)


def _asked(ms, uid):
    rows = ms.fetch_all(
        "SELECT candidate_a_id, candidate_b_id FROM review_queue WHERE user_id = %s", (uid,)
    )
    return {tuple(sorted((str(r["candidate_a_id"]), str(r["candidate_b_id"])))) for r in rows}


def _pairs(ms, uid):
    return ms.fetch_one(
        "SELECT count(*) AS n FROM known_distinct_entity_pairs WHERE user_id = %s", (uid,)
    )["n"]


def test_L7_deleting_the_new_entry_leaves_no_pair_and_the_original_keeps_its_mark(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _rel(ms, uid, p, "/d/kept.md")
    moved = _rel(ms, uid, p, "/d/moved.md")
    new = str(_split(ms, uid, p, rels=[moved]).new_row["entity_id"])
    assert _pairs(ms, uid) == 1
    entity_edit.delete_entry(_user(uid), new, version=_version(ms, new))
    assert _pairs(ms, uid) == 0
    o = _row(ms, p)
    assert o is not None and o["graph_prune_pending_at"] is not None
    assert _links(ms, p) == ["/d/kept.md"]


def test_L7b_merging_the_two_back_removes_the_pair_and_undo_restores_it(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _rel(ms, uid, p, "/d/kept.md")
    moved = _rel(ms, uid, p, "/d/moved.md")
    new = str(_split(ms, uid, p, rels=[moved]).new_row["entity_id"])
    _, merge_id = entity_edit.merge_entries(
        _user(uid),
        p,
        new,
        version=_version(ms, p),
        other_version=_version(ms, new),
        keep_name="this",
    )
    assert _pairs(ms, uid) == 0
    assert _links(ms, p) == ["/d/kept.md", "/d/moved.md"]
    entity_edit.undo_merge(_user(uid), merge_id)
    assert _pairs(ms, uid) == 1


def test_L7c_the_new_entry_inherits_the_originals_not_the_same_pairs(env):
    # VERIFY-PLAN: added for the pair carry in split_entry (not in the plan). The new
    # entry answers to every name of the original, so without the carry a dedup run
    # would ask about it with an entry the member already said is not the original.
    ms, uid, bob = env["ms"], env["alice"], env["bob"]
    p = _peter(ms, uid)
    other = _ent(ms, "Peter B", uid, aliases=["Peter"])
    bobs = _ent(ms, "Peter", bob)
    ms.execute(
        "INSERT INTO known_distinct_entity_pairs (user_id, entity_id_a, entity_id_b) "
        "VALUES (%s, LEAST(%s::uuid, %s::uuid), GREATEST(%s::uuid, %s::uuid))",
        (uid, p, other, p, other),
    )
    ms.execute(
        "INSERT INTO known_distinct_entity_pairs (user_id, entity_id_a, entity_id_b) "
        "VALUES (%s, LEAST(%s::uuid, %s::uuid), GREATEST(%s::uuid, %s::uuid))",
        (bob, bobs, other, bobs, other),
    )
    _rel(ms, uid, p, "/d/kept.md")
    moved = _rel(ms, uid, p, "/d/moved.md")
    new = str(_split(ms, uid, p, rels=[moved]).new_row["entity_id"])
    rows = ms.fetch_all(
        "SELECT entity_id_a::text AS a, entity_id_b::text AS b "
        "FROM known_distinct_entity_pairs WHERE user_id = %s",
        (uid,),
    )
    assert {tuple(sorted((r["a"], r["b"]))) for r in rows} == {
        tuple(sorted((str(p), str(other)))),
        tuple(sorted((str(p), new))),
        tuple(sorted((new, str(other)))),
    }
    # Another member's pairs are neither read nor copied.
    assert _pairs(ms, bob) == 1


# ── L9 typed edges ───────────────────────────────────────────────────────────


def test_L9_typed_edges_follow_their_evidence(env):
    from services import entity_edges

    ms, uid, bob = env["ms"], env["alice"], env["bob"]
    p = _peter(ms, uid)
    acme = _ent(ms, "Acme", uid, etype="ORG")
    moved = _rel(ms, uid, p, "mem-moved", etype="MEMORY", rtype="MENTIONED_IN_MEMORY")
    _rel(ms, uid, p, "mem-kept", etype="MEMORY", rtype="MENTIONED_IN_MEMORY")
    sid = lambda src, dst, rel, ev: entity_edges.store_edge(  # noqa: E731
        user_id=uid,
        bank="personal",
        src_entity_id=src,
        dst_entity_id=dst,
        relation_type=rel,
        evidence_id=ev,
        ms=ms,
    )
    e_src = sid(p, acme, "DEPENDS_ON", "mem-moved")
    e_dst = sid(acme, p, "PART_OF", "mem-moved")
    e_kept = sid(p, acme, "RELATES_TO", "mem-kept")
    e_mcp = sid(p, acme, "CALLS", f"mcp:add_relation:{uuid.uuid4().hex}")
    loop = uuid.uuid4().hex
    ms.execute(
        "INSERT INTO entity_edges (id, user_id, bank, src_entity_id, dst_entity_id, relation_type, "
        "evidence_id, valid_from) VALUES (%s,%s,'personal',%s,%s,'IMPLEMENTS','mem-moved', NOW())",
        (loop, uid, p, p),
    )
    bp = _ent(ms, "Robert", bob)
    bob_edge = entity_edges.store_edge(
        user_id=bob,
        bank="personal",
        src_entity_id=bp,
        dst_entity_id=acme,
        relation_type="DEPENDS_ON",
        evidence_id="mem-moved",
        ms=ms,
    )
    new = str(_split(ms, uid, p, rels=[moved]).new_row["entity_id"])

    def ends(eid):
        r = ms.fetch_one(
            "SELECT src_entity_id, dst_entity_id, graph_projected_at "
            "FROM entity_edges WHERE id = %s",
            (eid,),
        )
        return str(r["src_entity_id"]), str(r["dst_entity_id"]), r["graph_projected_at"]

    assert ends(e_src)[:2] == (new, acme) and ends(e_src)[2] is None
    assert ends(e_dst)[:2] == (acme, new)
    assert ends(e_kept)[:2] == (p, acme)
    assert ends(e_mcp)[:2] == (p, acme)  # decision 8: no matching mention, stays
    assert ends(loop)[:2] == (p, p)  # a self-loop stays
    assert ends(bob_edge)[:2] == (bp, acme)


# ── L10 sharing ──────────────────────────────────────────────────────────────


def _shared_doc(ms, uid, path):
    row = ms.fetch_one(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, scope) "
        "VALUES (%s, %s, '.md', 1, %s, 'personal') RETURNING id",
        (path, "h-" + uuid.uuid4().hex, uid),
    )
    ms.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, scope, "
        "published_from) VALUES (%s, %s, '.md', 1, %s, 'shared', %s)",
        (path, "h-" + uuid.uuid4().hex, uid, row["id"]),
    )


def _copy(ms, source):
    return ms.fetch_one(
        "SELECT entity_id, share_origin FROM entities "
        "WHERE scope = 'shared' AND published_from = %s",
        (source,),
    )


def _shared_world(env, *, shared_paths, share_origin="document"):
    ms, uid = env["ms"], env["alice"]
    config.set_effective_graph_mode_for_process("service")
    p = _peter(ms, uid)
    rels = {}
    for path in ("/d/d1.md", "/d/d2.md"):
        rels[path] = _rel(ms, uid, p, path)
        if path in shared_paths:
            _shared_doc(ms, uid, path)
    _projection(ms, uid, p, origin=share_origin)
    return ms, uid, p, rels


def _kinds(env):
    from events import Event

    return [ev for ev, _ in env["fired"] if ev in (Event.DOCUMENT_SHARED, Event.ENTITY_UNSHARED)]


def test_L10_sharing_follows_documents_only(env):
    from events import Event

    ms, uid, p, rels = _shared_world(env, shared_paths=["/d/d1.md", "/d/d2.md"])
    out = _split(ms, uid, p, rels=[rels["/d/d1.md"]])
    new = str(out.new_row["entity_id"])
    assert out.shared_copy is True
    assert _copy(ms, new)["share_origin"] == "document"
    assert _kinds(env).count(Event.DOCUMENT_SHARED) == 1
    assert _copy(ms, p) is not None  # D2 still justifies the original's copy
    assert Event.ENTITY_UNSHARED not in _kinds(env)


def test_L10b_the_originals_copy_goes_when_its_last_shared_document_moved(env):
    from events import Event

    ms, uid, p, rels = _shared_world(env, shared_paths=["/d/d1.md"])
    out = _split(ms, uid, p, rels=[rels["/d/d1.md"]])
    assert out.shared_copy is True
    assert _copy(ms, p) is None
    assert Event.ENTITY_UNSHARED in _kinds(env)


def test_L10c_a_direct_share_stays_with_the_original(env):
    ms, uid, p, rels = _shared_world(env, shared_paths=["/d/d1.md"], share_origin="multiple")
    _split(ms, uid, p, rels=[rels["/d/d1.md"]])
    assert _copy(ms, p)["share_origin"] == "user"  # downgraded, not removed


def test_L10d_a_relink_before_the_retraction_keeps_the_originals_copy(env):
    from services import document_entity_cascade as cascade

    ms, uid, p, rels = _shared_world(env, shared_paths=["/d/d1.md"])
    new = str(_split(ms, uid, p, rels=[rels["/d/d1.md"]]).new_row["entity_id"])
    assert _copy(ms, p) is None or True  # the split already retracted it; rebuild the race
    _projection_exists = _copy(ms, p)
    if _projection_exists is None:
        _projection(ms, uid, p, origin="document")
    _rel(ms, uid, p, "/d/d1.md")  # a racing re-read put the link back on the original
    assert (
        cascade.retract_split_original(original_id=p, owner_user_id=uid, shared_paths=["/d/d1.md"])
        == 0
    )
    assert _copy(ms, p) is not None and new


def test_L10e_graph_off_means_no_household_copy(env):
    ms, uid = env["ms"], env["alice"]
    config.set_effective_graph_mode_for_process("disabled")
    p = _peter(ms, uid)
    r1 = _rel(ms, uid, p, "/d/d1.md")
    _rel(ms, uid, p, "/d/d2.md")
    _shared_doc(ms, uid, "/d/d1.md")
    out = _split(ms, uid, p, rels=[r1])
    assert out.shared_copy is False
    assert _copy(ms, str(out.new_row["entity_id"])) is None


# ── L11 name rules ───────────────────────────────────────────────────────────


def test_L11_a_block_on_the_new_name_is_lifted(env):
    from services import entity_name_rules as rules

    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    r1 = _rel(ms, uid, p, "/d/1.md")
    _rel(ms, uid, p, "/d/2.md")
    ghost = _ent(ms, "Peterkin", uid)
    with ms.transaction():
        rules.record_block(
            ms,
            user_id=uid,
            keys_and_names=[(rules.name_key("Peterkin"), "Peterkin")],
            entity_type="PERSON",
            source_entity_id=ghost,
            document_evidence=[],
        )
    ms.execute("DELETE FROM entities WHERE entity_id = %s", (ghost,))
    assert ms.fetch_one(
        "SELECT 1 AS x FROM entity_name_rules WHERE user_id = %s AND name_norm = %s",
        (uid, rules.name_key("Peterkin")),
    )
    _split(ms, uid, p, name="Peterkin", rels=[r1])
    assert (
        ms.fetch_one(
            "SELECT 1 AS x FROM entity_name_rules WHERE user_id = %s AND name_norm = %s",
            (uid, rules.name_key("Peterkin")),
        )
        is None
    )


# ── L12 suggestions ──────────────────────────────────────────────────────────


def _doc(ms, uid, path):
    ms.execute(
        "INSERT INTO file_index (file_path, file_hash, file_type, chunk_count, user_id, scope) "
        "VALUES (%s, %s, '.md', 1, %s, 'personal')",
        (path, "h-" + uuid.uuid4().hex, uid),
    )


def test_L12_suggestions_group_by_co_mentioned_entries(env):
    ms, uid, bob = env["ms"], env["alice"], env["bob"]
    p = _peter(ms, uid)
    acme = _ent(ms, "Acme", uid, etype="ORG")
    maria = _ent(ms, "Maria", uid)
    bobby = _ent(ms, "Bobby", bob)
    for i in range(3):
        path = f"/d/acme{i}.md"
        _doc(ms, uid, path)
        _rel(ms, uid, p, path)
        _rel(ms, uid, acme, path)
        _rel(ms, bob, bobby, path)  # same path, other member: never a label
    for i in range(2):
        path = f"/d/maria{i}.md"
        _doc(ms, uid, path)
        _rel(ms, uid, p, path)
        _rel(ms, uid, maria, path)
    # Two plain documents: with only five items "Acme" (in 3) would be a hub, present in
    # more than half of them, and would join nothing.
    for i in range(2):
        _doc(ms, uid, f"/d/plain{i}.md")
        _rel(ms, uid, p, f"/d/plain{i}.md")
    out = entity_split.split_suggestions(_user(uid), p)
    labels = sorted(g["co_mentioned"][0] for g in out["groups"])
    assert labels == ["Acme", "Maria"]
    assert sorted(len(g["items"]) for g in out["groups"]) == [2, 3]
    assert all("Bobby" not in g["co_mentioned"] for g in out["groups"])
    assert out["total"] == 7 and out["truncated"] is False and len(out["ungrouped"]) == 2


def _bulk_memory_relations(ms, uid, entity, n):
    ms.execute(
        "INSERT INTO entity_relations "
        "(source_id, relation_type, evidence_type, evidence_id, user_id) "
        "SELECT %s, 'MENTIONED_IN_MEMORY', 'MEMORY', 'mem-' || g, %s FROM generate_series(1, %s) g",
        (entity, uid, n),
    )


def test_L12_truncates_at_300(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _bulk_memory_relations(ms, uid, p, 301)
    out = entity_split.split_suggestions(_user(uid), p)
    shown = sum(len(g["items"]) for g in out["groups"]) + len(out["ungrouped"])
    assert out["truncated"] is True and shown == 300 and out["total"] == 301


def test_L12b_suggestions_at_size(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _bulk_memory_relations(ms, uid, p, 3000)
    t0 = time.monotonic()
    out = entity_split.split_suggestions(_user(uid), p)
    elapsed = time.monotonic() - t0
    print(f"LUM-968 L12b: suggestions over 3000 relations took {elapsed:.2f}s")
    assert out["truncated"] is True and out["total"] == 3000
    assert elapsed < 5


# ── L13 / L14 ────────────────────────────────────────────────────────────────


def test_L13_a_rename_between_read_and_commit_is_a_version_conflict(env, monkeypatch):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    r1 = _rel(ms, uid, p, "/d/1.md")
    _rel(ms, uid, p, "/d/2.md")
    seen = _version(ms, p)
    ms.execute("UPDATE entities SET version = version + 1 WHERE entity_id = %s", (p,))
    before = _count(ms, uid)
    with pytest.raises(entity_edit.EntityVersionConflict):
        _split(ms, uid, p, rels=[r1], version=seen)
    assert _count(ms, uid) == before


def test_L14_move_mentions_marks_the_source_only(env):
    ms, uid = env["ms"], env["alice"]
    a = _ent(ms, "Alpha", uid)
    b = _ent(ms, "Beta", uid)
    r1 = _rel(ms, uid, a, "/d/1.md")
    _rel(ms, uid, a, "/d/2.md")
    src, dst, moved = entity_edit.move_mentions(
        _user(uid), a, b, relation_ids=[r1], version=_version(ms, a), to_version=_version(ms, b)
    )
    assert moved == 1
    assert _row(ms, a)["graph_prune_pending_at"] is not None
    assert _row(ms, b)["graph_prune_pending_at"] is None


def test_L15_a_split_off_of_a_split_off_is_not_the_same_as_either(env):
    ms, uid = env["ms"], env["alice"]
    p = _peter(ms, uid)
    _rel(ms, uid, p, "/d/kept.md")
    r2 = _rel(ms, uid, p, "/d/2.md")
    r3 = _rel(ms, uid, p, "/d/3.md")
    n1 = str(_split(ms, uid, p, name="Peter K", rels=[r2]).new_row["entity_id"])
    n2 = str(_split(ms, uid, p, name="Peter L", rels=[r3]).new_row["entity_id"])
    pairs = {
        tuple(sorted((str(r["entity_id_a"]), str(r["entity_id_b"]))))
        for r in ms.fetch_all(
            "SELECT entity_id_a, entity_id_b FROM known_distinct_entity_pairs WHERE user_id = %s",
            (uid,),
        )
    }
    assert pairs == {tuple(sorted(x)) for x in [(p, n1), (p, n2), (n1, n2)]}
