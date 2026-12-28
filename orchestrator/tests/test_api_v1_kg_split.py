# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/kg`` split and split-suggestions routes (LUM-968).

The service is mocked; this file pins the HTTP contract (status codes, error
codes, request validation, CSRF). What the service and SQL do is proven in
``tests/integration/test_entity_split_live.py``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from datetime import timezone
from unittest.mock import patch

import pytest
import routes.api_v1.kg as kgmod
from auth import UserContext
from authz import require_user
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services import entity_edit
from services import entity_split

A = str(uuid.uuid4())
B = str(uuid.uuid4())
ORIGIN = {"Origin": "http://testserver"}
NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)
BODY = {"version": 4, "name": "Peter (neighbour)", "relation_ids": [101, 102]}


def _row(eid, name="Peter", version=4):
    return {
        "entity_id": eid,
        "name": name,
        "entity_type": "PERSON",
        "aliases": ["Pete"],
        "user_id": "alice",
        "scope": "personal",
        "published_from": None,
        "version": version,
        "summary": "",
    }


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(kgmod.router)
    ctx = UserContext(user_id="alice", is_authenticated=True, role="user", allows_shared=True)
    app.dependency_overrides[require_user] = lambda: ctx
    monkeypatch.setattr(kgmod, "get_user", lambda request: ctx)
    monkeypatch.setattr(kgmod, "_effective_allows_shared", lambda u: True)
    monkeypatch.setattr(kgmod, "_fetch_shared_entity_source_ids", lambda *a, **k: set())
    return TestClient(app)


def _post(client, **over):
    body = {**BODY, **over}
    return client.post(f"/api/v1/kg/entities/{A}/split", json=body, headers=ORIGIN)


def test_R1_split_200_returns_both_cards_moved_and_shared_copy(client):
    outcome = entity_edit.SplitOutcome(
        original_row=_row(A, version=5),
        new_row=_row(B, "Peter (neighbour)", version=1),
        moved=2,
        shared_copy=True,
        search_ready=False,
    )
    with patch.object(entity_edit, "split_entry", return_value=outcome) as m:
        resp = _post(client, other_names=["Petey"], remove_from_original=["Pete"])
    assert resp.status_code == 200
    data = resp.json()
    assert data["original"]["entity_id"] == A and data["new"]["entity_id"] == B
    assert data["moved"] == 2 and data["shared_copy"] is True and data["search_ready"] is False
    kw = m.call_args.kwargs
    assert kw["version"] == 4 and kw["name"] == "Peter (neighbour)"
    assert kw["relation_ids"] == [101, 102]
    assert kw["other_names"] == ["Petey"] and kw["remove_from_original"] == ["Pete"]


@pytest.mark.parametrize(
    "exc,status,code,extra",
    [
        (entity_edit.EntityNotFound(A), 404, "entity_not_found", {}),
        (entity_edit.EntityNotOwner(A), 403, "not_owner", {}),
        (
            entity_edit.EntityNotEditable("src-1"),
            403,
            "not_editable",
            {"source_entity_id": "src-1"},
        ),
        (entity_edit.EntityVersionConflict(9), 409, "version_conflict", {"current_version": 9}),
        (entity_edit.EntityStaged("this"), 422, "staged_entry", {}),
        (entity_edit.MentionsNotFound(), 422, "relation_not_found", {}),
        (
            entity_edit.EntityNameInUse(B, "Peter K", "Peter K", True),
            409,
            "name_in_use",
            {
                "conflicting_entity_id": B,
                "conflicting_name": "Peter K",
                "name": "Peter K",
                "conflicting_is_staged": True,
            },
        ),
        (entity_edit.EntityNameInvalid("empty_name"), 422, "empty_name", {}),
        (entity_edit.EntityNameInvalid("invalid_characters"), 422, "invalid_characters", {}),
        (entity_edit.EntityNameInvalid("too_many_aliases"), 422, "too_many_aliases", {}),
        (entity_edit.EntityNotAnOtherName("Peter"), 422, "not_an_other_name", {"name": "Peter"}),
        (entity_edit.EntitySplitTakesAll(), 422, "split_takes_all", {}),
        (entity_edit.EntityStoreUnavailable("x"), 503, "store_unavailable", {}),
    ],
)
def test_R2_each_service_error_maps_to_its_status_and_code(client, exc, status, code, extra):
    with patch.object(entity_edit, "split_entry", side_effect=exc):
        resp = _post(client)
    assert resp.status_code == status
    detail = resp.json()["detail"]
    assert detail["code"] == code and detail["error"] == code
    for k, v in extra.items():
        assert detail[k] == v


@pytest.mark.parametrize(
    "over",
    [
        {"relation_ids": []},
        {"relation_ids": list(range(1, 302))},
        {"relation_ids": [0]},
        {"relation_ids": [2147483648]},
        {"name": ""},
        {"name": "x" * 257},
        {"version": 0},
    ],
)
def test_R3_body_validation_is_422_and_never_reaches_the_service(client, over):
    with patch.object(entity_edit, "split_entry") as m:
        resp = _post(client, **over)
    assert resp.status_code == 422
    m.assert_not_called()


def test_R4_post_needs_same_origin_and_suggestions_do_not():
    from csrf import require_same_origin

    post = [r for r in kgmod.router.routes if r.path.endswith("/split")]
    get = [r for r in kgmod.router.routes if r.path.endswith("/split-suggestions")]
    assert len(post) == 1 and len(get) == 1
    assert require_same_origin in [d.dependency for d in post[0].dependencies]
    assert require_same_origin not in [d.dependency for d in get[0].dependencies]


def test_R5_suggestions_200_shape_and_404_403_mapping(client):
    from models.api_v1 import EntityMovableMention

    m1 = EntityMovableMention(
        kind="document", ref_id="1", title="Letter", mentioned_at=NOW, relation_id=7
    )
    out = {
        "groups": [{"items": [m1], "co_mentioned": ["Acme"], "first_at": NOW, "last_at": NOW}],
        "ungrouped": [],
        "total": 1,
        "truncated": False,
    }
    with patch.object(entity_split, "split_suggestions", return_value=out):
        resp = client.get(f"/api/v1/kg/entities/{A}/split-suggestions")
    assert resp.status_code == 200
    body = resp.json()
    assert body["groups"][0]["co_mentioned"] == ["Acme"]
    assert body["groups"][0]["items"][0]["relation_id"] == 7
    assert body["total"] == 1 and body["truncated"] is False
    for exc, status, code in [
        (entity_edit.EntityNotFound(A), 404, "entity_not_found"),
        (entity_edit.EntityNotOwner(A), 403, "not_owner"),
        (entity_edit.EntityNotEditable("s"), 403, "not_editable"),
        (entity_edit.EntityStaged("this"), 422, "staged_entry"),
        (entity_edit.EntityStoreUnavailable("x"), 503, "store_unavailable"),
    ]:
        with patch.object(entity_split, "split_suggestions", side_effect=exc):
            resp = client.get(f"/api/v1/kg/entities/{A}/split-suggestions")
        assert resp.status_code == status
        assert resp.json()["detail"]["code"] == code


def test_R6_unauthenticated_is_refused_when_auth_is_on(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    app = FastAPI()
    app.include_router(kgmod.router)
    c = TestClient(app)
    assert c.get(f"/api/v1/kg/entities/{A}/split-suggestions").status_code in (401, 403)
    assert c.post(f"/api/v1/kg/entities/{A}/split", json=BODY, headers=ORIGIN).status_code in (
        401,
        403,
    )
