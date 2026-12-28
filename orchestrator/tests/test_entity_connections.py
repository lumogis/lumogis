# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``services/entity_browser.list_connections`` and its route (LUM-196).

Which neighbours a member may see, which items count, Hide, delete and the
answer in every graph mode are decided by the SQL and are proven against real
Postgres in ``tests/integration/test_entity_connections_live.py``. A SQL-substring
test alone would pass on a query that is wrong, so the substring checks here only
guard the house-style rules (no ``--``, one placeholder per param) and the order
of the params; the rest maps rows to the response and the route to its status codes.
"""

from __future__ import annotations

from datetime import datetime
from datetime import timezone

import pytest
from auth import UserContext
from fastapi.testclient import TestClient
from models.api_v1 import EntityConnection
from models.api_v1 import EntityConnectionCounts
from models.api_v1 import EntityConnectionsResponse
from services.entity_browser import EntityStoreUnavailable

import config as _config
from services import entity_browser

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
HEAD = "11111111-1111-4111-9111-111111111111"
SRC = "22222222-2222-4222-9222-222222222222"
N1 = "33333333-3333-4333-9333-333333333333"
N2 = "44444444-4444-4444-9444-444444444444"


class _Store:
    """Records the two connection queries and answers canned rows."""

    def __init__(self, head=None, a_rows=None, b_rows=None, fail_a=False):
        self.head = head
        self.a_rows = a_rows or []
        self.b_rows = b_rows or []
        self.fail_a = fail_a
        self.calls: list[tuple[str, tuple]] = []

    def ping(self) -> bool:
        return True

    def execute(self, query, params=None):
        pass

    def close(self):
        pass

    def fetch_one(self, sql, params=None):
        s = " ".join(sql.split())
        if "allows_shared" in s:
            return {"allows_shared": True}
        if "entity_id::text" in s:
            return self.head
        raise AssertionError(s)  # pragma: no cover

    def fetch_all(self, sql, params=None):
        s = " ".join(sql.split())
        self.calls.append((s, tuple(params or ())))
        if "count(*) OVER () AS total" in s:
            if self.fail_a:
                raise RuntimeError("db down")
            return self.a_rows
        if "ANY(%s::uuid[])" in s:
            return self.b_rows
        raise AssertionError(s)  # pragma: no cover


@pytest.fixture
def store():
    s = _Store(head=_head())
    _config._instances["metadata_store"] = s
    yield s
    _config._instances.clear()


def _head(**over):
    row = {
        "entity_id": HEAD,
        "name": "Ada",
        "entity_type": "PERSON",
        "aliases": [],
        "context_tags": [],
        "scope": "personal",
        "user_id": "alice",
        "published_from": None,
        "is_staged": False,
        "version": 1,
        "summary": None,
    }
    row.update(over)
    return row


def _a_row(n_source, entity_id, name, *, document=1, chat=0, note=0, total=1, **over):
    row = {
        "n_source": n_source,
        "entity_id": entity_id,
        "name": name,
        "entity_type": "ORG",
        "kind": "org",
        "document": document,
        "chat": chat,
        "note": note,
        "total_shared": document + chat + note,
        "last_shared_at": NOW,
        "total": total,
    }
    row.update(over)
    return row


def _b_row(n_source, kind, ref_id, **over):
    row = {
        "n_source": n_source,
        "kind": kind,
        "ref_id": ref_id,
        "shared_at": NOW,
        "display_name": "Plan.pdf",
        "file_path": "/data/Plan.pdf",
        "summary": "about the plan",
    }
    row.update(over)
    return row


def _alice():
    return UserContext(user_id="alice", allows_shared=True)


def _bob():
    return UserContext(user_id="bob", allows_shared=True)


# ── service ──────────────────────────────────────────────────────────────────


def test_connections_sql_filters_neighbour_visibility_and_hide(store):
    store.a_rows = [_a_row(N1, N1, "Clinic")]
    entity_browser.list_connections(_alice(), HEAD)
    sql, params = store.calls[0]
    assert "(e.scope = 'personal' AND e.user_id = %s) OR e.scope IN ('shared','system')" in sql
    assert "NOT EXISTS (SELECT 1 FROM entity_hidden h WHERE h.user_id = %s" in sql
    assert "e.is_staged IS NOT TRUE" in sql
    assert "nr.user_id = %s" in sql
    assert "m.kind IN ('document', 'chat', 'note')" in sql
    assert "--" not in sql
    assert sql.count("%s") == len(params)


def test_connections_params_in_order(store):
    """A swap of head and source id, or of owner and viewer, fails this."""
    # (i) Alice's personal head: head_id == source_id.
    store.a_rows = [_a_row(N1, N1, "Clinic")]
    entity_browser.list_connections(_alice(), HEAD)
    arms_sql, arms_params = entity_browser._mention_arms(
        _alice(), source_id=HEAD, owner="alice", is_owner_view=True
    )
    vis_p = ("alice",)
    hid_p = ("alice",)
    expected = (
        *arms_params,
        "alice",
        HEAD,
        *vis_p,
        *hid_p,
        *vis_p,
        *hid_p,
        "alice",
        HEAD,
        HEAD,
        25,
    )
    assert store.calls[0][1] == expected
    # Query B ends with the neighbour id list and the example count.
    assert store.calls[1][1][-2:] == ([N1], 3)

    # (ii) Bob viewing Alice's household copy H' of H.
    copy = "55555555-5555-4555-9555-555555555555"
    store.head = _head(entity_id=copy, scope="shared", published_from=HEAD)
    store.calls.clear()
    entity_browser.list_connections(_bob(), copy)
    _, arms_params = entity_browser._mention_arms(
        _bob(), source_id=HEAD, owner="alice", is_owner_view=False
    )
    vis_p = ("bob",)
    hid_p = ("bob",)
    expected = (
        *arms_params,
        "alice",
        HEAD,
        *vis_p,
        *hid_p,
        *vis_p,
        *hid_p,
        "bob",
        copy,
        HEAD,
        25,
    )
    assert store.calls[0][1] == expected


def test_connections_maps_rows_to_response(store):
    store.a_rows = [
        _a_row(N1, N1, "Clinic", document=2, chat=1, total=5),
        _a_row(N2, N2, "Bern", document=1, total=5),
    ]
    store.b_rows = [
        _b_row(N1, "document", "d1", shared_at=NOW),
        _b_row(N1, "document", "d2", shared_at=NOW, display_name="Other.pdf"),
        _b_row(
            N1, "chat", "s1", display_name=None, file_path=None, summary="Talk about the clinic"
        ),
        _b_row(N2, "document", "d3"),
    ]
    resp = entity_browser.list_connections(_alice(), HEAD)
    assert [c.name for c in resp.connections] == ["Clinic", "Bern"]
    first = resp.connections[0]
    assert first.shared == EntityConnectionCounts(document=2, chat=1, note=0)
    assert first.total_shared == 3
    assert [e.ref_id for e in first.examples] == ["d1", "d2", "s1"]
    assert first.examples[2].title == "Talk about the clinic"
    assert first.examples[0].title == "Plan.pdf"
    assert len(resp.connections[1].examples) == 1
    assert resp.total == 5
    assert resp.truncated is True


def test_connections_empty_skips_examples_query(store):
    resp = entity_browser.list_connections(_alice(), HEAD)
    assert resp.connections == [] and resp.total == 0 and resp.truncated is False
    assert len(store.calls) == 1  # query B never ran


@pytest.mark.parametrize("limit", [0, 51, -1])
def test_connections_limit_out_of_range_raises(store, limit):
    with pytest.raises(ValueError):
        entity_browser.list_connections(_alice(), HEAD, limit=limit)


def test_connections_none_when_not_visible(store):
    store.head = None
    assert entity_browser.list_connections(_alice(), HEAD) is None


def test_connections_head_lookup_error_returns_none(store, monkeypatch):
    def _boom(*_a, **_k):
        raise RuntimeError("db down")

    monkeypatch.setattr(entity_browser, "resolve_viewable_entity", _boom)
    assert entity_browser.list_connections(_alice(), HEAD) is None


def test_connections_query_error_raises_store_unavailable(store):
    store.fail_a = True
    with pytest.raises(EntityStoreUnavailable):
        entity_browser.list_connections(_alice(), HEAD)


# ── route ────────────────────────────────────────────────────────────────────


@pytest.fixture
def client(store):
    import main

    with TestClient(main.app) as c:
        yield c


def _patch(monkeypatch, result=None, exc=None, seen=None):
    def _fn(user, entity_id, **kw):
        if seen is not None:
            seen.update(kw)
        if exc is not None:
            raise exc
        return result

    monkeypatch.setattr(entity_browser, "list_connections", _fn)


def test_connections_route_200_shape(client, monkeypatch):
    conn = EntityConnection(
        entity_id=N1,
        name="Clinic",
        kind="org",
        shared=EntityConnectionCounts(document=1),
        total_shared=1,
        examples=[],
    )
    _patch(monkeypatch, EntityConnectionsResponse(connections=[conn], total=1, truncated=False))
    resp = client.get(f"/api/v1/kg/entities/{HEAD}/connections")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"connections", "total", "truncated"}
    assert set(body["connections"][0]) == {
        "entity_id",
        "name",
        "type",
        "kind",
        "shared",
        "total_shared",
        "last_shared_at",
        "examples",
    }


def test_connections_route_404_when_none(client, monkeypatch):
    _patch(monkeypatch, None)
    resp = client.get(f"/api/v1/kg/entities/{HEAD}/connections")
    assert resp.status_code == 404
    assert resp.json()["detail"] == {"error": "entity_not_found", "code": "entity_not_found"}


def test_connections_route_503_on_store_error(client, monkeypatch):
    _patch(monkeypatch, exc=EntityStoreUnavailable())
    resp = client.get(f"/api/v1/kg/entities/{HEAD}/connections")
    assert resp.status_code == 503
    assert resp.json()["detail"]["error"] == "store_unavailable"


def test_connections_route_limit_validation(client, monkeypatch):
    seen: dict = {}
    _patch(
        monkeypatch, EntityConnectionsResponse(connections=[], total=0, truncated=False), seen=seen
    )
    assert client.get(f"/api/v1/kg/entities/{HEAD}/connections?limit=0").status_code == 422
    assert client.get(f"/api/v1/kg/entities/{HEAD}/connections?limit=51").status_code == 422
    assert client.get(f"/api/v1/kg/entities/{HEAD}/connections").status_code == 200
    assert seen["limit"] == 25
