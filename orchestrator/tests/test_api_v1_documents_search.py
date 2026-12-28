# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``GET /api/v1/documents/search`` and the paged list (LUM-173): codes and shapes."""

# ruff: noqa: F811  (fixtures imported by name)

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from tests._document_search_fakes import PROJECT
from tests._document_search_fakes import install

URL = "/api/v1/documents/search"


@pytest.fixture
def env(monkeypatch):
    import main

    with TestClient(main.app) as client:
        main.app.state.embedding_ready = True
        store, vectors = install(monkeypatch)
        store.me = "default"  # the signed-in user of the unit lane
        yield client, store, vectors


def test_a_search_answers_with_one_row_per_document_and_no_store(env):
    client, store, vectors = env
    row = store.add("CV.pdf", owner="default")
    vectors.add(row, "cv")
    resp = client.get(URL, params={"q": " cv "})
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert body["degraded"] is False and body["reason"] is None
    (hit,) = body["hits"]
    assert hit["display_name"] == "CV.pdf" and hit["file_path"] == row["file_path"]


@pytest.mark.parametrize("q", [" a ", "", "  "])
def test_a_query_under_two_characters_is_422(env, q):
    resp = env[0].get(URL, params={"q": q})
    assert resp.status_code == 422
    assert resp.json() == {"detail": {"error": "query_too_short"}}


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"limit": 51}, {"q": "x" * 513}, {"q": None, "limit": 10}]
)
def test_out_of_range_parameters_are_422(env, params):
    query = {k: v for k, v in {"q": "cv", **params}.items() if v is not None}
    assert env[0].get(URL, params=query).status_code == 422


def test_unknown_malformed_and_invisible_projects_answer_alike(env):
    client = env[0]
    answers = []
    for pid in ("22222222-2222-4222-9222-222222222222", "nonsense", ""):
        resp = client.get(URL, params={"q": "cv", "project_id": pid})
        answers.append((resp.status_code, resp.json()))
    assert answers == [(404, {"detail": {"error": "project_not_found"}})] * 3
    assert client.get(URL, params={"q": "cv", "project_id": PROJECT}).status_code == 200


def test_a_store_outage_is_503(env):
    client, store, _ = env
    store.down = True
    resp = client.get(URL, params={"q": "cv"})
    assert resp.status_code == 503
    assert resp.json() == {"detail": {"error": "search_unavailable"}}


def test_without_sign_in_it_is_401(env, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    assert env[0].get(URL, params={"q": "cv"}).status_code == 401


@pytest.mark.parametrize("params", [{"offset": -1}, {"offset": 100_001}])
def test_the_list_refuses_an_offset_out_of_range(env, params):
    assert env[0].get("/api/v1/documents", params=params).status_code == 422


def test_the_list_passes_paging_and_the_shared_filter_on(env, monkeypatch):
    seen = {}

    def page(user, **kw):
        seen.update(kw)
        return [], True

    monkeypatch.setattr("services.documents.list_document_page", page)
    body = env[0].get("/api/v1/documents", params={"offset": 50, "shared": "true"}).json()
    assert body == {"documents": [], "has_more": True}
    assert seen == {"limit": 50, "offset": 50, "q": None, "shared_only": True}
