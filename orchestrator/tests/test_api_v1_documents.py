# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Tests for /api/v1/documents (LUM-160)."""

from __future__ import annotations

from datetime import datetime
from datetime import timezone
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from models.api_v1 import DocumentDetail
from models.api_v1 import DocumentStatus
from models.api_v1 import DocumentSummary
from models.api_v1 import ReingestQueuedResponse
from services.document_purge import DocumentNotFoundError
from services.document_scope import VisibleDocument
from services.memory_purge import PurgeResult


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


def _summary(**kwargs) -> DocumentSummary:
    defaults = {
        "document_id": 1,
        "display_name": "doc.pdf",
        "file_path": "/uploads/default/doc.pdf",
        "file_type": ".pdf",
        "chunk_count": 3,
        "entity_count": 1,
        "scope": "personal",
        "status": DocumentStatus.indexed,
        "indexed_at": datetime.now(timezone.utc),
        "error_message": None,
    }
    defaults.update(kwargs)
    return DocumentSummary(**defaults)


def test_list_documents_empty(client):
    with patch("services.documents.list_document_page", return_value=([], False)):
        resp = client.get("/api/v1/documents")
    assert resp.status_code == 200
    assert resp.json()["documents"] == []


def test_list_documents_derived_indexed(client):
    with patch(
        "services.documents.list_document_page",
        return_value=([_summary(status=DocumentStatus.indexed, chunk_count=3)], False),
    ):
        resp = client.get("/api/v1/documents")
    body = resp.json()
    assert body["documents"][0]["status"] == "indexed"


def test_list_documents_derived_indexing(client):
    row = _summary(
        document_id=None,
        in_flight_job_id=42,
        status=DocumentStatus.indexing,
        chunk_count=0,
    )
    with patch("services.documents.list_document_page", return_value=([row], False)):
        resp = client.get("/api/v1/documents")
    body = resp.json()["documents"][0]
    assert body["document_id"] is None
    assert body["in_flight_job_id"] == 42
    assert body["status"] == "indexing"


def test_get_document_entities(client):
    detail = DocumentDetail(
        **_summary().model_dump(),
        file_hash="abc",
        entities=[
            {"entity_id": "ent-1", "name": "Ada", "entity_type": "PERSON"},
        ],
        source_available=True,
    )
    with patch("services.documents.get_document", return_value=detail):
        resp = client.get("/api/v1/documents/1")
    assert resp.status_code == 200
    assert len(resp.json()["entities"]) == 1


def test_delete_document_personal_only(client):
    with patch("services.documents.delete_document", side_effect=DocumentNotFoundError(2)):
        resp = client.delete("/api/v1/documents/2")
    assert resp.status_code == 404


def test_delete_document_two_user_isolation(client):
    with patch("services.documents.delete_document", side_effect=DocumentNotFoundError(1)):
        resp = client.delete("/api/v1/documents/1")
    assert resp.status_code == 404


def test_delete_returns_partial(client):
    with patch(
        "services.documents.delete_document",
        return_value=PurgeResult(postgres_deleted=True, qdrant_deleted=False, errors=["qdrant: x"]),
    ):
        resp = client.delete("/api/v1/documents/1")
    assert resp.status_code == 200
    assert resp.json()["partial"] is True


def test_delete_answers_503_without_database_text_when_nothing_was_deleted(client):
    failed = PurgeResult(errors=["postgres: could not connect to db-host as lumogis"])
    done = PurgeResult(
        postgres_deleted=True,
        qdrant_deleted=True,
        graph_deleted=True,
        qdrant_entities_deleted=True,
    )
    with patch("services.documents.delete_document", side_effect=[failed, done]):
        first = client.delete("/api/v1/documents/1")
        second = client.delete("/api/v1/documents/1")
    assert first.status_code == 503
    assert first.json() == {"detail": {"error": "document_delete_unavailable"}}
    assert second.status_code == 200 and second.json()["deleted"] is True


def test_reingest_source_unavailable(client):
    from services.documents import SourceUnavailableError

    with patch(
        "services.documents.reingest_document",
        side_effect=SourceUnavailableError("/missing.pdf"),
    ):
        resp = client.post("/api/v1/documents/1/reingest", json={"force": False})
    assert resp.status_code == 409
    assert resp.json()["detail"]["error"] == "source_unavailable"


def test_reingest_queued(client):
    with patch(
        "services.documents.reingest_document",
        return_value=ReingestQueuedResponse(document_id=1, job_id=9, queued=True),
    ):
        resp = client.post("/api/v1/documents/1/reingest", json={"force": True})
    assert resp.status_code == 202
    assert resp.json()["job_id"] == 9


def test_publish_document_queued(client):
    from models.api_v1 import ShareQueuedResponse

    with patch(
        "services.documents.share_document",
        return_value=ShareQueuedResponse(document_id=1, job_id=77, share_status="sharing"),
    ):
        resp = client.post("/api/v1/documents/1/publish", json={})
    assert resp.status_code == 202
    body = resp.json()
    assert body["job_id"] == 77
    assert body["share_status"] == "sharing"


def test_publish_foreign_document_404(client):
    with patch(
        "services.documents.share_document",
        side_effect=DocumentNotFoundError(2),
    ):
        resp = client.post("/api/v1/documents/2/publish", json={})
    assert resp.status_code == 404
    assert resp.json()["detail"]["error"] == "document_not_found"


def test_publish_invalid_scope_400(client):
    resp = client.post("/api/v1/documents/1/publish", json={"scope": "public"})
    assert resp.status_code == 400
    assert resp.json()["detail"]["error"] == "invalid_scope"


def test_unpublish_document_queued(client):
    from models.api_v1 import ShareQueuedResponse

    with patch(
        "services.documents.unshare_document",
        return_value=ShareQueuedResponse(document_id=1, job_id=88, share_status="unsharing"),
    ):
        resp = client.delete("/api/v1/documents/1/publish")
    assert resp.status_code == 202
    assert resp.json()["share_status"] == "unsharing"


def test_unpublish_not_shared_404(client):
    from services.documents import DocumentNotSharedError

    with patch(
        "services.documents.unshare_document",
        side_effect=DocumentNotSharedError(1),
    ):
        resp = client.delete("/api/v1/documents/1/publish")
    assert resp.status_code == 404
    assert resp.json()["detail"]["error"] == "document_not_found"


@pytest.mark.parametrize("bad_id", ["abc", "-1", "0"])
def test_invalid_document_id(client, bad_id):
    resp = client.get(f"/api/v1/documents/{bad_id}")
    assert resp.status_code == 422
    assert resp.json()["detail"]["error"] == "invalid_document_id"


@pytest.mark.parametrize("bad_limit", [0, 101])
def test_list_invalid_limit(client, bad_limit):
    resp = client.get(f"/api/v1/documents?limit={bad_limit}")
    assert resp.status_code == 422
    assert resp.json()["detail"]["error"] == "invalid_limit"


# ── Download original ───────────────────────────────────────────────────────

_STORED = "0123456789abcdef0123456789abcdef_"


def _download(client, path, document_id: int = 5):
    row = VisibleDocument(
        id=document_id,
        file_path=str(path),
        scope="personal",
        owner_user_id="default",
        chunk_count=1,
        display_name=None,
        file_type="pdf",
    )
    with patch("services.documents.visible_documents", return_value={document_id: row}):
        return client.get(f"/api/v1/documents/{document_id}/download")


def _assert_no_file(resp, error: str) -> None:
    assert resp.status_code == 404
    assert resp.json() == {"detail": {"error": error}}
    assert resp.headers["cache-control"] == "no-store"


def test_download_sends_the_file_under_its_display_name(client, tmp_path, monkeypatch):
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(tmp_path))
    (tmp_path / "default").mkdir()
    path = tmp_path / "default" / f"{_STORED}Mietvertrag Köln.pdf"
    path.write_bytes(b"%PDF-1.4 lease")
    resp = _download(client, path)
    assert resp.status_code == 200
    assert resp.content == b"%PDF-1.4 lease"
    disposition = resp.headers["content-disposition"]
    assert disposition == "attachment; filename*=utf-8''Mietvertrag%20K%C3%B6ln.pdf"
    assert resp.headers["content-type"] == "application/octet-stream"
    assert resp.headers["cache-control"] == "no-store"


def test_download_of_a_web_page_is_never_shown(client, tmp_path):
    path = tmp_path / "page.html"
    path.write_text("<script>alert(1)</script>")
    resp = _download(client, path)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/octet-stream"
    assert resp.headers["content-disposition"].startswith("attachment")


def test_download_unknown_document_404(client):
    with patch("services.documents.visible_documents", return_value={}):
        resp = client.get("/api/v1/documents/5/download")
    _assert_no_file(resp, "document_not_found")


def test_download_missing_file_404(client, tmp_path):
    resp = _download(client, tmp_path / "gone.pdf")
    _assert_no_file(resp, "source_unavailable")
    assert str(tmp_path) not in resp.text


def test_download_paperless_404(client):
    resp = _download(client, "paperless://1/documents/42")
    _assert_no_file(resp, "source_unavailable")


def test_download_refuses_a_link(client, tmp_path):
    other = tmp_path / "other.pdf"
    other.write_bytes(b"somebody else's")
    link = tmp_path / "mine.pdf"
    link.symlink_to(other)
    _assert_no_file(_download(client, link), "source_unavailable")


def test_a_folder_replaced_by_a_link_leads_nowhere(client, tmp_path):
    """Neither a download nor "Read again" may reach the file of the same name behind it."""
    from services import documents

    other = tmp_path / "private"
    other.mkdir()
    (other / "lease.pdf").write_bytes(b"somebody else's")
    folder = tmp_path / "docs"
    folder.symlink_to(other, target_is_directory=True)
    path = str(folder / "lease.pdf")

    _assert_no_file(_download(client, path), "source_unavailable")
    store = MagicMock()
    store.fetch_one.return_value = {"id": 5, "file_path": path}
    with (
        patch("services.documents.config.get_metadata_store", return_value=store),
        patch("services.batch_queue.enqueue") as enqueue,
        pytest.raises(documents.SourceUnavailableError),
    ):
        documents.reingest_document("anna", 5)
    enqueue.assert_not_called()


def test_download_unreadable_file_404(client, tmp_path):
    path = tmp_path / "locked.pdf"
    path.write_bytes(b"x")
    with patch("services.documents.os.access", return_value=False):
        resp = _download(client, path)
    _assert_no_file(resp, "source_unavailable")


def test_download_bad_id_422(client):
    resp = client.get("/api/v1/documents/abc/download")
    assert resp.status_code == 422
    assert resp.json()["detail"]["error"] == "invalid_document_id"


def test_download_needs_a_sign_in(client, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    assert client.get("/api/v1/documents/5/download").status_code == 401
