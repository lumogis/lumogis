# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Live two-member proof of the map (``GET /api/v1/kg/map`` and its places) and of
what is new on it (``GET /api/v1/kg/new``).

Real Postgres, real SQL. **This file is the privacy gate** for the map: it shows a
member only items they can open, and must agree with "Connections" and
"Mentioned in". It must fail, not skip, when Postgres is unreachable (the
``live_pg`` fixture's behaviour, so do not add a skip).

Names carry a per-run suffix and assertions filter on it, because other suites
leave entries in the same database.

Needs Postgres only. Gate: ``make test-env-integration``.
"""

# ruff: noqa: F811  (fixtures imported from _kg_live are used as test parameters)

from __future__ import annotations

from datetime import datetime

import pytest
from auth import UserContext
from services.projection import unproject_entity
from tests.integration._kg_live import _as
from tests.integration._kg_live import _chat
from tests.integration._kg_live import _doc
from tests.integration._kg_live import _ent
from tests.integration._kg_live import _rel
from tests.integration._kg_live import _version
from tests.integration._kg_live import graph_mode  # noqa: F401 (fixture)
from tests.integration._kg_live import kg_app  # noqa: F401 (fixture)
from tests.integration._kg_live import live_pg  # noqa: F401 (fixture)
from tests.integration._kg_live import world  # noqa: F401 (fixture)

from services import entity_edit
from services import entity_map

ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture
def mw(world):
    """``world`` plus a second household reader and clean-up of notes and places."""
    world["carol"] = f"map-carol-{world['sfx']}"
    yield world
    members = [world[who] for who in ("alice", "bob", "carol", "nosharing")]
    for table in ("captures", "entities", "file_index", "sessions", "entity_map_places"):
        world["ms"].execute(f"DELETE FROM {table} WHERE user_id = ANY(%s)", (members,))  # noqa: S608
    world["ms"].execute("DELETE FROM entity_hidden WHERE user_id = ANY(%s)", (members,))


def _note(ms, owner, title) -> str:
    row = ms.fetch_one(
        "INSERT INTO captures (user_id, status, title, text, updated_at) "
        "VALUES (%s, 'indexed', %s, 'body', now()) RETURNING id",
        (owner, title),
    )
    return str(row["id"])


def _shared(ms, entity_id, name, owner) -> str:
    """The household copy of ``entity_id``."""
    return _ent(ms, name, owner, scope="shared", published_from=entity_id)


def _user(w, who) -> UserContext:
    return UserContext(user_id=w[who], allows_shared=True)


def _house(w) -> dict:
    """Two members, shared and private entries and items of every kind.

    Alice: ``ada``, ``bea`` (shared entries), ``own`` (not shared, but named in a
    shared document), ``secret`` (shared entry, named only in private things) and
    ``hush`` (not shared, named only in private things). Bob: ``rob``, ``sue``.
    """
    ms, sfx, alice, bob = w["ms"], w["sfx"], w["alice"], w["bob"]
    p: dict = {}
    for key in ("ada", "bea", "own", "secret", "hush"):
        p[key] = _ent(ms, f"{key} {sfx}", alice)
    for key in ("ada", "bea", "secret"):
        p[key + "2"] = _shared(ms, p[key], f"{key} {sfx}", alice)
    for key in ("rob", "sue"):
        p[key] = _ent(ms, f"{key} {sfx}", bob)

    shared_path, private_path = f"/data/{sfx}/shared.md", f"/data/{sfx}/private-plan.md"
    d_shared = _doc(ms, alice, shared_path)
    p["shared_doc_copy"] = str(
        _doc(ms, alice, shared_path, scope="shared", published_from=d_shared)
    )
    _doc(ms, alice, private_path)
    for key in ("ada", "bea", "own"):
        _rel(ms, alice, p[key], shared_path)
    # Two relation types on one item are still one item.
    _rel(ms, alice, p["ada"], shared_path, rtype="WORKS_ON")
    for key in ("ada", "secret", "hush"):
        _rel(ms, alice, p[key], private_path)

    private_chat = _chat(ms, alice, f"private chat {sfx}")
    private_note = _note(ms, alice, f"private note {sfx}")
    for key in ("ada", "bea", "hush"):
        _rel(ms, alice, p[key], private_chat, etype="SESSION")
        _rel(ms, alice, p[key], private_note, etype="NOTE")
    _rel(ms, alice, p["ada"], f"tool-{sfx}", etype="MEMORY")

    bob_path = f"/data/{sfx}/bob.md"
    _doc(ms, bob, bob_path)
    _rel(ms, bob, p["rob"], bob_path)
    _rel(ms, bob, p["sue"], bob_path)
    bob_note = _note(ms, bob, f"bob note {sfx}")
    _rel(ms, bob, p["rob"], bob_note, etype="NOTE")
    p.update(private_note=private_note, private_chat=private_chat, shared_path=shared_path)
    return p


def _client(w, kg_app, monkeypatch, who):
    return _as(kg_app, monkeypatch, w[who])


def _map(w, kg_app, monkeypatch, who):
    resp = _client(w, kg_app, monkeypatch, who).get("/api/v1/kg/map")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _mine(w, answer) -> dict:
    """This run's entries of a map answer, by first word of the name."""
    return {e["name"].split()[0]: e for e in answer["entries"] if e["name"].endswith(w["sfx"])}


def _items_of(answer, entry_id) -> list[dict]:
    index = next(i for i, e in enumerate(answer["entries"]) if e["id"] == entry_id)
    return [it for it in answer["items"] if index in it["entries"]]


def _companions(answer, entry_id) -> dict:
    """``{other id: (documents, chats, notes)}``, as the web client derives it."""
    out: dict = {}
    for item in _items_of(answer, entry_id):
        for n in item["entries"]:
            other = answer["entries"][n]["id"]
            if other != entry_id:
                counts = out.setdefault(other, {"document": 0, "chat": 0, "note": 0})
                counts[item["kind"]] += 1
    return {k: (v["document"], v["chat"], v["note"]) for k, v in out.items()}


def _places(ms, user_id) -> dict:
    rows = ms.fetch_all(
        "SELECT entity_id::text AS id, x, y FROM entity_map_places WHERE user_id = %s", (user_id,)
    )
    return {r["id"]: (r["x"], r["y"]) for r in rows}


def _rows_for(ms, entity_id) -> int:
    return ms.fetch_one(
        "SELECT count(*)::int AS n FROM entity_map_places WHERE entity_id = %s", (entity_id,)
    )["n"]


def _put(w, kg_app, monkeypatch, who, places, replace=False):
    body = {"places": [{"id": i, "x": x, "y": y} for i, (x, y) in places.items()]}
    resp = _client(w, kg_app, monkeypatch, who).put(
        "/api/v1/kg/map/places", json={**body, "replace": replace}, headers=ORIGIN
    )
    assert resp.status_code == 204, resp.text


# ── the map and the entry page agree ─────────────────────────────────────────


def test_map_equals_connections(mw, kg_app, monkeypatch, graph_mode):
    _house(mw)
    seen = 0
    for who in ("alice", "bob"):
        answer = _map(mw, kg_app, monkeypatch, who)
        for entry in _mine(mw, answer).values():
            resp = _client(mw, kg_app, monkeypatch, who).get(
                f"/api/v1/kg/entities/{entry['id']}/connections", params={"limit": 50}
            )
            assert resp.status_code == 200, resp.text
            connections = {
                c["entity_id"]: (c["shared"]["document"], c["shared"]["chat"], c["shared"]["note"])
                for c in resp.json()["connections"]
            }
            assert _companions(answer, entry["id"]) == connections, (who, entry["name"])
            seen += len(connections)
    assert seen > 10  # the comparison is not empty
    # The other way round: an entry that is not on the map has no connections to show.
    assert set(_mine(mw, _map(mw, kg_app, monkeypatch, "alice"))) == {
        "ada",
        "bea",
        "own",
        "secret",
        "hush",
    }
    assert set(_mine(mw, _map(mw, kg_app, monkeypatch, "bob"))) == {"ada", "bea", "rob", "sue"}


def test_titles_equal_mentions(mw, kg_app, monkeypatch):
    _house(mw)
    for who in ("alice", "bob"):
        answer = _map(mw, kg_app, monkeypatch, who)
        for entry in _mine(mw, answer).values():
            resp = _client(mw, kg_app, monkeypatch, who).get(
                f"/api/v1/kg/entities/{entry['id']}/mentions"
            )
            mentions = {
                (m["kind"], m["ref_id"]): m["title"]
                for m in resp.json()["mentions"]
                if m["kind"] != "ai_tool"  # not on the map
            }
            on_map = {(i["kind"], i["ref_id"]): i["title"] for i in _items_of(answer, entry["id"])}
            assert on_map == mentions, (who, entry["name"])


# ── privacy ──────────────────────────────────────────────────────────────────


def test_private_never_shows(mw, kg_app, monkeypatch, graph_mode):
    ms, sfx, alice = mw["ms"], mw["sfx"], mw["alice"]
    before = _map(mw, kg_app, monkeypatch, "bob")
    p = _house(mw)
    resp = _client(mw, kg_app, monkeypatch, "bob").get("/api/v1/kg/map")
    answer = resp.json()

    mine = _mine(mw, answer)
    assert set(mine) == {"ada", "bea", "rob", "sue"}
    assert mine["ada"]["id"] == p["ada2"]  # the household copy, not Alice's own row
    for hidden in (
        f"hush {sfx}",
        f"secret {sfx}",
        f"own {sfx}",
        "private-plan",
        f"private chat {sfx}",
        f"private note {sfx}",
        p["private_chat"],
        p["private_note"],
        p["hush"],
    ):
        assert hidden not in resp.text, hidden
    assert [(i["kind"], i["ref_id"]) for i in _items_of(answer, p["ada2"])] == [
        ("document", p["shared_doc_copy"])
    ]
    # Totals count the four entries and three items Bob can open, nothing more.
    assert answer["entries_total"] - before["entries_total"] == 4
    assert answer["items_total"] - before["items_total"] == 3

    # More private things of Alice's change nothing for Bob.
    note = _note(ms, alice, f"another {sfx}")
    _rel(ms, alice, p["ada"], note, etype="NOTE")
    again = _map(mw, kg_app, monkeypatch, "bob")
    assert (again["entries_total"], again["items_total"]) == (
        answer["entries_total"],
        answer["items_total"],
    )


def test_a_member_without_sharing_sees_none_of_it(mw, kg_app, monkeypatch):
    _house(mw)
    assert _mine(mw, _map(mw, kg_app, monkeypatch, "nosharing")) == {}


# ── places ───────────────────────────────────────────────────────────────────


def test_places(mw, kg_app, monkeypatch):
    p = _house(mw)
    ms, alice, bob = mw["ms"], mw["alice"], mw["bob"]
    _put(mw, kg_app, monkeypatch, "alice", {p["ada"]: (1, 2), p["bea"]: (3, 4)})
    _put(mw, kg_app, monkeypatch, "alice", {p["ada"]: (9, 9), p["own"]: (5, 6)})  # first wins
    assert _places(ms, alice) == {p["ada"]: (1, 2), p["bea"]: (3, 4), p["own"]: (5, 6)}

    # Ids Bob does not see listed are skipped: private, another's source row, unknown.
    missing = "00000000-0000-4000-8000-000000000000"
    _put(
        mw,
        kg_app,
        monkeypatch,
        "bob",
        {p["hush"]: (1, 1), p["ada"]: (1, 1), missing: (1, 1), p["ada2"]: (7, 8)},
    )
    assert _places(ms, bob) == {p["ada2"]: (7, 8)}

    _put(mw, kg_app, monkeypatch, "alice", {p["ada"]: (10, 11)}, replace=True)
    assert _places(ms, alice) == {p["ada"]: (10, 11)}
    assert _places(ms, bob) == {p["ada2"]: (7, 8)}  # replace is only the caller's

    mine = _mine(mw, _map(mw, kg_app, monkeypatch, "alice"))
    assert (mine["ada"]["x"], mine["ada"]["y"]) == (10, 11)
    assert (mine["bea"]["x"], mine["bea"]["y"]) == (None, None)

    _put(mw, kg_app, monkeypatch, "alice", {}, replace=True)
    assert _places(ms, alice) == {}


def test_two_members_keep_their_own_places_for_one_row(mw, kg_app, monkeypatch):
    p = _house(mw)
    _put(mw, kg_app, monkeypatch, "bob", {p["ada2"]: (7, 8)})
    carol = _mine(mw, _map(mw, kg_app, monkeypatch, "carol"))["ada"]
    assert carol["id"] == p["ada2"] and (carol["x"], carol["y"]) == (None, None)
    _put(mw, kg_app, monkeypatch, "carol", {p["ada2"]: (-1, -2)})
    bob = _mine(mw, _map(mw, kg_app, monkeypatch, "bob"))["ada"]
    assert (bob["x"], bob["y"]) == (7, 8)


# ── things that leave the map leave no place behind ──────────────────────────


def _placed(mw, kg_app, monkeypatch) -> dict:
    """The house, with every entry of every map placed."""
    p = _house(mw)
    for who in ("alice", "bob"):
        ids = [e["id"] for e in _mine(mw, _map(mw, kg_app, monkeypatch, who)).values()]
        _put(mw, kg_app, monkeypatch, who, {i: (1, 1) for i in ids})
    return p


def test_hide_removes_only_own_place(mw, kg_app, monkeypatch):
    p = _placed(mw, kg_app, monkeypatch)
    ms, alice, bob = mw["ms"], mw["alice"], mw["bob"]
    _put(mw, kg_app, monkeypatch, "carol", {p["ada2"]: (2, 2)})
    entity_edit.hide_entry(_user(mw, "bob"), p["ada2"])
    assert "ada" not in _mine(mw, _map(mw, kg_app, monkeypatch, "bob"))
    assert p["ada2"] not in _places(ms, bob)
    assert p["bea2"] in _places(ms, bob)
    assert p["ada2"] in _places(ms, mw["carol"])
    assert p["ada"] in _places(ms, alice)


def test_staged_is_not_shown_or_placed(mw, kg_app, monkeypatch):
    p = _house(mw)
    ms, alice = mw["ms"], mw["alice"]
    draft = _ent(ms, f"draft {mw['sfx']}", alice, is_staged=True)
    _rel(ms, alice, draft, p["shared_path"])
    assert "draft" not in _mine(mw, _map(mw, kg_app, monkeypatch, "alice"))
    _put(mw, kg_app, monkeypatch, "alice", {draft: (1, 1)})
    assert _rows_for(ms, draft) == 0


def test_deleted_unshared_and_merged_leave_no_place(mw, kg_app, monkeypatch):
    p = _placed(mw, kg_app, monkeypatch)
    ms = mw["ms"]
    assert _rows_for(ms, p["own"]) == 1 and _rows_for(ms, p["bea2"]) == 1

    entity_edit.delete_entry(_user(mw, "alice"), p["own"], version=_version(ms, p["own"]))
    assert "own" not in _mine(mw, _map(mw, kg_app, monkeypatch, "alice"))
    assert _rows_for(ms, p["own"]) == 0

    unproject_entity(p["bea"], "shared")
    assert "bea" not in _mine(mw, _map(mw, kg_app, monkeypatch, "bob"))
    assert _rows_for(ms, p["bea2"]) == 0
    assert _rows_for(ms, p["bea"]) == 1  # Alice's own entry stays where it was

    entity_edit.merge_entries(
        _user(mw, "alice"),
        p["ada"],
        p["bea"],
        version=_version(ms, p["ada"]),
        other_version=_version(ms, p["bea"]),
    )
    assert "bea" not in _mine(mw, _map(mw, kg_app, monkeypatch, "alice"))
    assert _rows_for(ms, p["bea"]) == 0
    assert _rows_for(ms, p["ada"]) == 1


# ── what is new this week ────────────────────────────────────────────────────


def _new(w, kg_app, monkeypatch, who) -> dict:
    resp = _client(w, kg_app, monkeypatch, who).get("/api/v1/kg/new")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _fresh(w, answer) -> dict:
    """This run's new entries, by first word of the name."""
    return {e["name"].split()[0]: e for e in answer["entries"] if e["name"].endswith(w["sfx"])}


def _age(ms, table, column, value, days) -> None:
    ms.execute(
        f"UPDATE {table} SET created_at = now() - make_interval(days => %s) "  # noqa: S608
        f"WHERE {column} = %s",
        (days, value),
    )


def test_new_entry_names_the_item_it_was_first_found_in(mw, kg_app, monkeypatch, graph_mode):
    ms, sfx, alice = mw["ms"], mw["sfx"], mw["alice"]
    before = _new(mw, kg_app, monkeypatch, "alice")
    nia = _ent(ms, f"nia {sfx}", alice)
    lease = f"/data/{sfx}/lease.md"
    _doc(ms, alice, lease)
    first = _rel(ms, alice, nia, lease)
    _age(ms, "entity_relations", "id", first, 2)
    note = _note(ms, alice, f"later note {sfx}")
    _rel(ms, alice, nia, note, etype="NOTE")

    answer = _new(mw, kg_app, monkeypatch, "alice")
    entry = _fresh(mw, answer)["nia"]
    assert (entry["id"], entry["kind"], entry["items"]) == (nia, "person", 2)
    assert (entry["source_kind"], entry["source_title"]) == ("document", "lease.md")
    read_at = ms.fetch_one("SELECT created_at FROM entity_relations WHERE id = %s", (first,))
    assert datetime.fromisoformat(entry["found_at"]) == read_at["created_at"]
    assert answer["total"] - before["total"] == 1
    assert answer["counts"]["person"] - before["counts"]["person"] == 1


def test_new_leaves_out_an_old_row_read_again(mw, kg_app, monkeypatch):
    ms, sfx, alice = mw["ms"], mw["sfx"], mw["alice"]
    old = _ent(ms, f"old {sfx}", alice)
    _age(ms, "entities", "entity_id", old, 8)
    path = f"/data/{sfx}/again.md"
    _doc(ms, alice, path)
    _rel(ms, alice, old, path)  # read today, the only mention there is
    assert old in [e["id"] for e in _map(mw, kg_app, monkeypatch, "alice")["entries"]]
    assert _fresh(mw, _new(mw, kg_app, monkeypatch, "alice")) == {}


def test_new_leaves_out_a_split_of_old_knowledge(mw, kg_app, monkeypatch):
    """A new row whose first item was read long ago."""
    ms, sfx, alice = mw["ms"], mw["sfx"], mw["alice"]
    split = _ent(ms, f"split {sfx}", alice)
    path = f"/data/{sfx}/old.md"
    _doc(ms, alice, path)
    _age(ms, "entity_relations", "id", _rel(ms, alice, split, path), 8)
    _rel(ms, alice, split, _note(ms, alice, f"today {sfx}"), etype="NOTE")
    assert _fresh(mw, _new(mw, kg_app, monkeypatch, "alice")) == {}


def test_new_counts_from_the_earliest_mention_in_one_item(mw, kg_app, monkeypatch):
    """A second relation type recorded today does not make an old mention new."""
    ms, sfx, alice = mw["ms"], mw["sfx"], mw["alice"]
    twice = _ent(ms, f"twice {sfx}", alice)
    path = f"/data/{sfx}/twice.md"
    _doc(ms, alice, path)
    _age(ms, "entity_relations", "id", _rel(ms, alice, twice, path), 8)
    _rel(ms, alice, twice, path, rtype="WORKS_ON")
    assert _fresh(mw, _new(mw, kg_app, monkeypatch, "alice")) == {}


def test_new_leaves_out_an_old_entry_shared_today(mw, kg_app, monkeypatch):
    ms, sfx, alice = mw["ms"], mw["sfx"], mw["alice"]
    ann = _ent(ms, f"ann {sfx}", alice)
    _age(ms, "entities", "entity_id", ann, 30)
    path = f"/data/{sfx}/house.md"
    own = _doc(ms, alice, path)
    _doc(ms, alice, path, scope="shared", published_from=own)
    _age(ms, "entity_relations", "id", _rel(ms, alice, ann, path), 30)
    copy = _shared(ms, ann, f"ann {sfx}", alice)  # the household row is new
    assert copy in [e["id"] for e in _map(mw, kg_app, monkeypatch, "bob")["entries"]]
    assert _fresh(mw, _new(mw, kg_app, monkeypatch, "bob")) == {}


def test_new_shows_another_member_only_what_they_can_open(mw, kg_app, monkeypatch, graph_mode):
    sfx = mw["sfx"]
    before = _new(mw, kg_app, monkeypatch, "bob")["total"]
    p = _house(mw)
    resp = _client(mw, kg_app, monkeypatch, "bob").get("/api/v1/kg/new")
    answer = resp.json()
    mine = _fresh(mw, answer)
    assert set(mine) == {"ada", "bea", "rob", "sue"}
    assert len([e for e in answer["entries"] if e["name"] == f"ada {sfx}"]) == 1
    ada = mine["ada"]
    # The shared row, the shared document only, and none of her private items.
    assert (ada["id"], ada["items"]) == (p["ada2"], 1)
    assert (ada["source_kind"], ada["source_title"]) == ("document", "shared.md")
    assert answer["total"] - before == 4
    for hidden in (
        f"hush {sfx}",
        f"secret {sfx}",
        f"own {sfx}",
        "private-plan",
        f"private chat {sfx}",
        f"private note {sfx}",
        p["private_chat"],
        p["private_note"],
        p["hush"],
        p["secret"],
        p["own"],
    ):
        assert hidden not in resp.text, hidden
    assert _fresh(mw, _new(mw, kg_app, monkeypatch, "nosharing")) == {}
    assert _new(mw, kg_app, monkeypatch, "nosharing")["appears_with"] == []


def test_new_leaves_out_hidden_staged_and_tool_only(mw, kg_app, monkeypatch):
    p = _house(mw)
    ms, sfx, alice = mw["ms"], mw["sfx"], mw["alice"]
    draft = _ent(ms, f"draft {sfx}", alice, is_staged=True)
    _rel(ms, alice, draft, p["shared_path"])
    tool = _ent(ms, f"tool {sfx}", alice)
    _rel(ms, alice, tool, f"only-tool-{sfx}", etype="MEMORY")
    mine = set(_fresh(mw, _new(mw, kg_app, monkeypatch, "alice")))
    assert mine == {"ada", "bea", "own", "secret", "hush"}
    entity_edit.hide_entry(_user(mw, "bob"), p["ada2"])
    assert "ada" not in _fresh(mw, _new(mw, kg_app, monkeypatch, "bob"))


def test_new_ids_are_on_the_same_members_map(mw, kg_app, monkeypatch):
    _house(mw)
    for who in ("alice", "bob", "carol"):
        answer = _new(mw, kg_app, monkeypatch, who)
        on_map = {e["id"] for e in _map(mw, kg_app, monkeypatch, who)["entries"]}
        named = {e["id"] for e in answer["entries"]} | {e["id"] for e in answer["appears_with"]}
        assert named and named <= on_map, who


def test_new_order_highlight_and_whole_counts(mw, kg_app, monkeypatch):
    # A member with sharing off, so that entries other suites shared stay out.
    ms, sfx, member = mw["ms"], mw["sfx"], mw["nosharing"]
    paths = [f"/data/{sfx}/{i}.md" for i in range(3)]
    for path in paths:
        _doc(ms, member, path)

    def add(name, etype, items):
        entry = _ent(ms, f"{name} {sfx}", member, etype=etype)
        for path in paths[:items]:
            _rel(ms, member, entry, path)
        return entry

    add("misc", "FILE", 3)  # most items, but "other" comes last
    add("idea", "CONCEPT", 2)
    add("club", "ORG", 2)
    add("zoe", "PERSON", 1)
    top = add("lena", "PERSON", 2)
    for i in range(22):
        add(f"p{i:02d}", "PROJECT", 1)

    answer = _new(mw, kg_app, monkeypatch, "nosharing")
    assert [e["name"].split()[0] for e in answer["entries"][:4]] == ["lena", "club", "idea", "zoe"]
    assert len(answer["entries"]) == entity_map.MAX_NEW
    assert answer["counts"] == {"person": 2, "org": 1, "project": 22, "concept": 1, "other": 1}
    assert answer["total"] == 27
    assert len(answer["appears_with"]) == 3
    assert top not in [c["id"] for c in answer["appears_with"]]
