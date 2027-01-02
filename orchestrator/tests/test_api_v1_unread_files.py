# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The routes for files Lumogis has no document for (``/api/v1/documents/unread``)."""

from __future__ import annotations

from datetime import datetime
from datetime import timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from models.api_v1 import UnreadFile
from services.unread_files import UnreadFileError


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


_FILE = UnreadFile(
    id=3,
    name="scan.pdf",
    folder="",
    area="upload",
    reason="no_text",
    size_bytes=10,
    noted_at=datetime.now(timezone.utc),
    can_delete=True,
)


def test_unread_is_not_taken_for_a_document_id(client):
    with patch("services.unread_files.list_page", return_value=([_FILE], False)) as listed:
        resp = client.get("/api/v1/documents/unread")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    assert resp.json()["files"][0]["name"] == "scan.pdf"
    assert listed.call_args.args[1] == 200


@pytest.mark.parametrize(("limit", "code"), [(1, 200), (10_000, 200), (0, 422), (10_001, 422)])
def test_the_limit(client, limit, code):
    with patch("services.unread_files.list_page", return_value=([], False)):
        assert client.get(f"/api/v1/documents/unread?limit={limit}").status_code == code


def test_a_list_that_cannot_be_read_is_503(client):
    with patch("services.unread_files.list_page", side_effect=RuntimeError("/secret/path")):
        resp = client.get("/api/v1/documents/unread")
    assert resp.status_code == 503
    assert "secret" not in resp.text


def test_delete(client):
    with patch("services.unread_files.delete_upload") as delete:
        assert client.delete("/api/v1/documents/unread/3").status_code == 204
    assert delete.call_args.args[1] == 3


def test_a_refused_delete_keeps_its_code(client):
    with patch(
        "services.unread_files.delete_upload",
        side_effect=UnreadFileError(409, "used_in_chat"),
    ):
        resp = client.delete("/api/v1/documents/unread/3")
    assert resp.status_code == 409
    assert resp.json()["detail"] == {"error": "used_in_chat"}


def test_both_routes_ask_for_a_sign_in(client, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "unread-files-route-tests-0123456789abcdef")
    assert client.get("/api/v1/documents/unread").status_code == 401
    assert client.delete("/api/v1/documents/unread/3").status_code == 401
