# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``services.entity_map`` and the two ``/api/v1/kg/map`` routes.

Fakes only; what the SQL returns, and who may see it, is proven against real
Postgres in ``tests/integration/test_entity_map_live.py``.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import pytest
import routes.api_v1.kg as kgmod
from auth import UserContext
from authz import require_user
from fastapi import FastAPI
from fastapi.testclient import TestClient
from models.api_v1 import MapPlace

import config as _config
from services import entity_browser
from services import entity_map

NOW = datetime(2026, 12, 27, tzinfo=timezone.utc)
ORIGIN = {"Origin": "http://testserver"}
ALICE = UserContext(user_id="alice", allows_shared=True)


def _head(name: str, *, x=None, y=None) -> dict:
    eid = str(uuid.uuid5(uuid.NAMESPACE_DNS, name))
    return {
        "n_source": eid,
        "entity_id": eid,
        "name": name,
        "aliases": [],
        "kind": "person",
        "x": x,
        "y": y,
    }


def _item(ref: str, *heads, kind="document", age=0, totals=(0, 0)) -> dict:
    return {
        "kind": kind,
        "ref_id": ref,
        "read_at": NOW - timedelta(days=age),
        "sources": [h["n_source"] for h in heads],
        "display_name": ref + ".md",
        "file_path": "/data/" + ref + ".md",
        "summary": "text of " + ref,
        "entries_total": totals[0],
        "items_total": totals[1],
    }


class _Store:
    """Heads for the entry query, items for the item query (heads come ordered by name)."""

    def __init__(self):
        self.heads: list[dict] = []
        self.items: list[dict] = []
        self.calls: list[tuple[str, tuple]] = []
        self.fail = False

    def _call(self, sql, params):
        self.calls.append((" ".join(sql.split()), params))
        if self.fail:
            raise RuntimeError("db down")

    def fetch_all(self, sql, params=None):
        self._call(sql, params)
        if sql.startswith("WITH heads AS"):
            return self.items
        return sorted(self.heads, key=lambda h: h["name"].lower())

    def execute(self, sql, params=None):
        self._call(sql, params)

    @contextmanager
    def transaction(self):
        yield


@pytest.fixture
def store(monkeypatch):
    s = _Store()
    monkeypatch.setitem(_config._instances, "metadata_store", s)
    return s


# ── the arms ─────────────────────────────────────────────────────────────────


def test_single_head_arms_unchanged():
    _, fi = entity_browser.visible_filter(ALICE, scope_filter=None, qualifier="fi")
    _, sv = entity_browser.visible_filter(ALICE, scope_filter=None, qualifier="sv")
    one = ("src", "bob")
    owner_sql, owner_params = entity_browser._mention_arms(
        ALICE, source_id="src", owner="bob", is_owner_view=True
    )
    assert owner_params == (*fi, *one, *sv, *one, *one, *one)
    assert owner_sql.count("%s") == len(owner_params)
    other_sql, other_params = entity_browser._mention_arms(
        ALICE, source_id="src", owner="bob", is_owner_view=False
    )
    assert other_params == (*fi, *one, *sv, *one)
    assert other_sql.count("%s") == len(other_params)


def test_map_uses_parameters_only():
    for sql, params in (entity_map._heads_sql(ALICE), entity_map._items_sql(ALICE)):
        assert sql.count("%s") == len(params)
        assert "alice" not in sql


def test_owner_only_arms_of_the_map_are_the_viewers(store):
    """Entries of several owners are matched at once: notes stay with their owner."""
    sql, _ = entity_map._items_sql(ALICE)
    note_arm = sql[sql.index("SELECT 'note'::text") :]
    assert "IN (SELECT n_source, owner FROM heads)) IS TRUE AND er.user_id = %s)" in note_arm


# ── get_map ──────────────────────────────────────────────────────────────────


def test_map_groups_items_once(store):
    ada, bea = _head("Ada", x=4, y=-5), _head("Bea")
    store.heads = [bea, ada]
    # Two relation types on one item reach Python as the same source twice.
    store.items = [_item("d1", ada, ada, bea, totals=(2, 1))]
    out = entity_map.get_map(ALICE)
    assert [(e.name, e.x, e.y) for e in out.entries] == [("Ada", 4, -5), ("Bea", None, None)]
    assert [(i.ref_id, i.title, i.entries) for i in out.items] == [("d1", "d1.md", [0, 1])]
    assert (out.entries_total, out.items_total) == (2, 1)


def test_map_empty(store):
    out = entity_map.get_map(ALICE)
    assert out.entries == [] and out.items == []
    assert (out.entries_total, out.items_total) == (0, 0)


def test_map_caps(store, monkeypatch):
    monkeypatch.setattr(entity_map, "MAX_ENTRIES", 2)
    a, b, c, d = (_head(n) for n in ("Ada", "bea", "Cy", "Dot"))
    store.heads = [a, b, c, d]
    totals = (4, 9)
    store.items = [
        _item("only-c", c, age=0, totals=totals),
        _item("bd", b, d, age=1, totals=totals),
        _item("ab", a, b, age=2, totals=totals),
        _item("d", d, age=3, totals=totals),
    ]
    out = entity_map.get_map(ALICE)
    # bea and Dot have two items each (name order between them), the others one.
    assert [e.name for e in out.entries] == ["bea", "Dot"]
    assert [(i.ref_id, i.entries) for i in out.items] == [("bd", [0, 1]), ("ab", [0]), ("d", [1])]
    assert (out.entries_total, out.items_total) == (4, 9)
    # The item limit is applied in SQL.
    assert store.calls[-1][1][-1] == entity_map.MAX_ITEMS


@pytest.mark.parametrize("size", [3, 300])
def test_map_query_count_is_constant(store, size):
    store.heads = [_head(f"Entry {i}") for i in range(size)]
    store.items = [_item(f"d{i}", h) for i, h in enumerate(store.heads)]
    assert len(entity_map.get_map(ALICE).entries) == size
    assert len(store.calls) == 2


def test_map_store_failure(store):
    store.fail = True
    with pytest.raises(entity_map.EntityStoreUnavailable):
        entity_map.get_map(ALICE)


# ── save_places ──────────────────────────────────────────────────────────────


def _place(eid=None, x=1, y=2) -> MapPlace:
    return MapPlace(id=eid or uuid.uuid4(), x=x, y=y)


def test_save_places_first_of_a_repeated_id_wins(store):
    eid = uuid.uuid4()
    entity_map.save_places(ALICE, [_place(eid, 1, 2), _place(eid, 3, 4)], replace=False)
    ((sql, params),) = store.calls
    assert sql.startswith("INSERT INTO entity_map_places") and "ON CONFLICT DO NOTHING" in sql
    assert params[:4] == ("alice", [str(eid)], [1], [2])
    assert sql.count("%s") == len(params)


def test_save_places_replace_deletes_first_and_empty_only_forgets(store):
    entity_map.save_places(ALICE, [], replace=True)
    assert [(s.split()[0], p) for s, p in store.calls] == [("DELETE", ("alice",))]
    store.calls.clear()
    entity_map.save_places(ALICE, [_place()], replace=True)
    assert [s.split()[0] for s, _ in store.calls] == ["DELETE", "INSERT"]


def test_save_places_store_failure(store):
    store.fail = True
    with pytest.raises(entity_map.EntityStoreUnavailable):
        entity_map.save_places(ALICE, [_place()], replace=False)


# ── routes ───────────────────────────────────────────────────────────────────


@pytest.fixture
def client(monkeypatch, store):
    app = FastAPI()
    app.include_router(kgmod.router)
    ctx = UserContext(user_id="alice", is_authenticated=True, role="user", allows_shared=True)
    app.dependency_overrides[require_user] = lambda: ctx
    monkeypatch.setattr(kgmod, "get_user", lambda request: ctx)
    monkeypatch.setattr(kgmod, "_effective_allows_shared", lambda u: True)
    return TestClient(app)


def _put(client, places, **kw):
    kw.setdefault("headers", ORIGIN)
    body = {"places": places, **kw.pop("extra", {})}
    return client.put("/api/v1/kg/map/places", json=body, **kw)


def _raw(**over) -> dict:
    return {"id": str(uuid.uuid4()), "x": 1, "y": 2, **over}


def test_routes_ok(client, store):
    ada = _head("Ada")
    store.heads, store.items = [ada], [_item("d1", ada, totals=(1, 1))]
    resp = client.get("/api/v1/kg/map")
    assert resp.status_code == 200
    assert resp.json()["items"][0]["entries"] == [0]
    limit = entity_map.PLACE_LIMIT
    assert _put(client, [_raw(x=limit, y=-limit)]).status_code == 204
    assert _put(client, [], extra={"replace": True}).status_code == 204


@pytest.mark.parametrize(
    "places,extra",
    [
        ([_raw(x=entity_map.PLACE_LIMIT + 1)], {}),
        ([_raw(y=-entity_map.PLACE_LIMIT - 1)], {}),
        ([_raw(x=1.5)], {}),
        ([_raw(id="not-a-uuid")], {}),
        ([_raw(name="x")], {}),
        ([_raw()], {"other": 1}),
        ([_raw() for _ in range(3001)], {}),
    ],
    ids=["x-high", "y-low", "float", "bad-id", "extra-on-place", "extra-on-body", "too-many"],
)
def test_routes_422(client, store, places, extra):
    assert _put(client, places, extra=extra).status_code == 422
    assert store.calls == []


def test_routes_503(client, store):
    store.fail = True
    for resp in (client.get("/api/v1/kg/map"), _put(client, [_raw()])):
        assert resp.status_code == 503
        assert resp.json()["detail"]["code"] == "store_unavailable"


def test_routes_403_on_a_foreign_origin(client, store, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    resp = _put(client, [_raw()], headers={"Origin": "http://elsewhere.example"})
    assert resp.status_code == 403
    assert store.calls == []


def test_routes_401_without_sign_in(monkeypatch, store):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    app = FastAPI()
    app.include_router(kgmod.router)
    c = TestClient(app)
    assert c.get("/api/v1/kg/map").status_code == 401
    assert _put(c, [_raw()]).status_code == 401
    assert store.calls == []
