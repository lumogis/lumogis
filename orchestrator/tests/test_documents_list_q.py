# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``list_documents(q=)``: the Library picker's name search (LUM-1040). Fake store, no database."""

from __future__ import annotations

import pytest
from auth import UserContext
from fastapi.testclient import TestClient

import config
from services import documents


class _Ms:
    def __init__(self):
        self.queries: list[tuple[str, tuple]] = []

    def fetch_all(self, sql, params=()):
        self.queries.append((sql, params))
        return []

    def fetch_one(self, sql, params=()):
        return {"allows_shared": True}


def _list(monkeypatch, **kw):
    ms = _Ms()
    monkeypatch.setitem(config._instances, "metadata_store", ms)
    called = []
    monkeypatch.setattr(
        documents, "_fetch_inflight_jobs", lambda uid: called.append(uid) or [], raising=True
    )
    out = documents.list_documents(UserContext(user_id="a", allows_shared=True), **kw)
    return ms, called, out


def test_q_filters_by_name_through_the_visibility_filter(monkeypatch):
    ms, called, _ = _list(monkeypatch, q="  bath ")
    sql, params = ms.queries[0]
    assert "ILIKE %s ESCAPE" in sql and "scope" in sql  # visible_filter is still applied
    assert "%bath%" in params
    assert called == ["a"]  # for each row's status


def test_q_escapes_like_wildcards(monkeypatch):
    ms, _, _ = _list(monkeypatch, q="50%_off\\")
    # "_" and "\\" split words, so only "%" reaches a pattern.
    assert ms.queries[0][1][2:4] == ("%50\\%%", "%off%")


def test_without_q_nothing_changes(monkeypatch):
    ms, called, _ = _list(monkeypatch)
    sql, params = ms.queries[0]
    assert "ILIKE" not in sql and called == ["a"]
    assert params[-2:] == (51, 0)  # one extra row says whether more follow


def test_a_page_has_more_when_an_extra_row_comes_back(monkeypatch):
    ms = _Ms()
    monkeypatch.setitem(config._instances, "metadata_store", ms)
    monkeypatch.setattr(documents, "_fetch_inflight_jobs", lambda uid: [])
    user = UserContext(user_id="a", allows_shared=True)
    documents.list_document_page(user, limit=30, offset=60, shared_only=True)
    sql, params = ms.queries[0]
    assert "s.published_from = fi.id AND s.scope = 'shared'" in sql
    assert params[-2:] == (31, 60)


@pytest.mark.parametrize(("offset", "listed"), [(0, [7]), (30, [])])
def test_jobs_being_read_are_only_on_the_first_page(monkeypatch, offset, listed):
    monkeypatch.setitem(config._instances, "metadata_store", _Ms())
    job = {"job_id": 7, "path": "/u/a/new.pdf", "display_name": "new.pdf"}
    monkeypatch.setattr(documents, "_fetch_inflight_jobs", lambda uid: [job])
    user = UserContext(user_id="a", allows_shared=True)
    rows, _ = documents.list_document_page(user, limit=30, offset=offset)
    assert [r.in_flight_job_id for r in rows] == listed


class _OneRow(_Ms):
    def fetch_all(self, sql, params=()):
        if "FROM file_index fi" not in sql:
            return []
        return [
            {
                "id": 1,
                "file_path": "/u/a/cv.pdf",
                "file_type": "pdf",
                "chunk_count": 3,
                "user_id": "a",
                "scope": "personal",
                "updated_at": None,
                "published_from": None,
                "display_name": None,
                "entity_count": 0,
            }
        ]


@pytest.mark.parametrize("kw", [{"q": "cv"}, {"shared_only": True}])
def test_a_filtered_list_shows_a_file_being_read_again_as_indexing(monkeypatch, kw):
    monkeypatch.setitem(config._instances, "metadata_store", _OneRow())
    jobs = [
        {"job_id": 7, "path": "/u/a/cv.pdf", "display_name": "cv.pdf"},
        {"job_id": 8, "path": "/u/a/new.pdf", "display_name": "new.pdf"},
    ]
    monkeypatch.setattr(documents, "_fetch_inflight_jobs", lambda uid: jobs)
    user = UserContext(user_id="a", allows_shared=True)
    rows, _ = documents.list_document_page(user, limit=30, **kw)
    # The row's status knows of the job; the jobs themselves are not listed.
    assert [(r.document_id, r.status.value) for r in rows] == [(1, "indexing")]


class _Down(_Ms):
    def fetch_all(self, sql, params=()):
        raise ConnectionError("secret-dsn")


def test_a_database_failure_is_not_the_end_of_the_list(monkeypatch, caplog):
    import main

    monkeypatch.setenv("AUTH_ENABLED", "false")
    client = TestClient(main.app)
    monkeypatch.setitem(config._instances, "metadata_store", _Down())
    r = client.get("/api/v1/documents", params={"offset": 30})
    assert r.status_code == 503
    assert r.json()["detail"] == {"error": "documents_unavailable"}
    assert "ConnectionError" in caplog.text and "secret-dsn" not in caplog.text
    user = UserContext(user_id="a", allows_shared=True)
    assert documents.list_documents(user) == []


def test_route_rejects_a_long_q(monkeypatch):
    import main
    from tests._chat_turn_attachments import TurnEnv  # noqa: F401

    client = TestClient(main.app)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    r = client.get("/api/v1/documents", params={"q": "x" * 201})
    assert r.status_code == 422
