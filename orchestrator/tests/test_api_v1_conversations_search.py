# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Route tests for ``GET /api/v1/conversations/search`` (LUM-1049); the service is faked."""

from __future__ import annotations

import logging
import uuid

import pytest
from fastapi.testclient import TestClient
from models.api_v1 import ConversationSearchHit
from models.api_v1 import ConversationSearchMatch
from tests.sessions_memory_store import SessionsMemoryMetadataStore

import config
from services import chat_search as cs


@pytest.fixture
def client():
    import main

    config._instances["metadata_store"] = SessionsMemoryMetadataStore()
    with TestClient(main.app, raise_server_exceptions=False) as c:
        yield c
    config._instances.pop("metadata_store", None)


def _hit() -> ConversationSearchHit:
    return ConversationSearchHit(
        conversation_id=str(uuid.uuid4()),
        title="Roof",
        summary="",
        ended_at="2026-12-01T00:00:00+00:00",
        match=ConversationSearchMatch(field="title", snippet="Roof"),
    )


def test_R1_R8_ok_response_has_no_store_and_blank_summaries(client, monkeypatch):
    calls = []

    def fake(user, q, *, limit, cursor):
        calls.append((q, limit, cursor))
        return [_hit()], None

    monkeypatch.setattr(cs, "search_chats", fake)
    r = client.get("/api/v1/conversations/search?q=roof")
    assert r.status_code == 200
    assert calls == [("roof", 20, None)]
    assert r.headers["cache-control"] == "no-store"
    hit = r.json()["results"][0]
    assert hit["summary"] == "" and hit["shared_summary"] is None
    assert hit["match"]["field"] == "title"


def test_R2_search_is_not_read_as_a_conversation_id(client, monkeypatch):
    monkeypatch.setattr(cs, "search_chats", lambda *a, **k: ([], None))
    assert client.get("/api/v1/conversations/search?q=roof").status_code == 200
    r = client.get(f"/api/v1/conversations/{uuid.uuid4()}")
    assert r.status_code == 404


@pytest.mark.parametrize(
    "exc,status,body",
    [
        (cs.QueryTooShortError, 422, "query_too_short"),
        (cs.TooManyWordsError, 422, "too_many_words"),
        (cs.InvalidCursorError, 422, "invalid_cursor"),
        (cs.ChatSearchUnavailableError, 503, "search_unavailable"),
        (cs.ChatSearchBusyError, 503, "search_busy"),
    ],
)
def test_R3_R4_errors_map_by_class(client, monkeypatch, exc, status, body):
    def fake(*a, **k):
        raise exc("x")

    monkeypatch.setattr(cs, "search_chats", fake)
    r = client.get("/api/v1/conversations/search?q=roof")
    assert r.status_code == status and r.json() == {"detail": {"error": body}}
    if body == "search_busy":
        assert r.headers["retry-after"] == "1"


def test_R3_an_unrelated_value_error_is_a_500_not_a_422(client, monkeypatch):
    def fake(*a, **k):
        raise ValueError("other")

    monkeypatch.setattr(cs, "search_chats", fake)
    assert client.get("/api/v1/conversations/search?q=roof").status_code == 500


def test_R3_framework_validation(client):
    assert client.get("/api/v1/conversations/search").status_code == 422
    assert client.get("/api/v1/conversations/search?q=" + "a" * 201).status_code == 422
    assert client.get("/api/v1/conversations/search?q=roof&limit=0").status_code == 422
    assert client.get("/api/v1/conversations/search?q=roof&limit=51").status_code == 422


def test_R3_input_is_validated_before_any_store_call(client):
    class NoStore:
        def close(self):
            pass

        def __getattr__(self, name):
            raise AssertionError(f"store touched: {name}")

    config._instances["metadata_store"] = NoStore()
    r = client.get("/api/v1/conversations/search?q=roof&cursor=garbage")
    assert r.status_code == 422 and r.json()["detail"]["error"] == "invalid_cursor"
    r = client.get("/api/v1/conversations/search?q=a")
    assert r.status_code == 422 and r.json()["detail"]["error"] == "query_too_short"


def test_R6_the_search_word_is_never_logged(client, caplog):
    class Boom(SessionsMemoryMetadataStore):
        def fetch_all(self, *a, **k):
            raise RuntimeError("boom")

    config._instances["metadata_store"] = Boom()
    cs._index_present = True
    with caplog.at_level(logging.DEBUG):
        r = client.get("/api/v1/conversations/search?q=zebrafinch")
    assert r.status_code == 503
    ours = "\n".join(
        r.getMessage() for r in caplog.records if r.name.startswith("services.chat_search")
    )
    assert "chat_search" in ours and "RuntimeError" in ours
    assert "zebrafinch" not in ours


def test_R7_openapi_lists_the_route_and_documents_the_units(client):
    spec = client.get("/openapi.json").json()
    op = spec["paths"]["/api/v1/conversations/search"]["get"]
    assert "ConversationSearchResponse" in str(op["responses"]["200"])
    schemas = spec["components"]["schemas"]
    assert "code-point" in schemas["TextSpan"]["properties"]["start"]["description"]
    assert (
        "Always empty" in schemas["ConversationSearchHit"]["properties"]["summary"]["description"]
    )
