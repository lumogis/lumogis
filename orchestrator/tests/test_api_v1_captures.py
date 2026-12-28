# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Phase-5 capture API — **5B** CRUD + **5C** attachments + **5D** transcribe
(in-memory store). Every capture is a note chat can use (LUM-977).

Legacy ``POST /upload`` remains **501**. ``POST …/index`` is retired.
The recall rules themselves are in ``test_capture_recall.py``.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from datetime import timezone

import pytest
from fastapi.testclient import TestClient
from routes.api_v1.captures import _auto_transcribe as _REAL_AUTO_TRANSCRIBE
from services.point_ids import note_conversation_point_id
from tests.captures_memory_store import CapturesMemoryMetadataStore


def _inject_audio_attachment(
    captures_ms: CapturesMemoryMetadataStore,
    cap_id: str,
    user_id: str = "default",
) -> str:
    aid = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    captures_ms.attachments[aid] = {
        "id": uuid.UUID(aid),
        "capture_id": uuid.UUID(cap_id),
        "user_id": user_id,
        "attachment_type": "audio",
        "storage_key": f"{user_id}/{cap_id}/{aid}/blob.webm",
        "original_filename": "x.webm",
        "mime_type": "audio/webm",
        "size_bytes": 10,
        "sha256": None,
        "processing_status": "stored",
        "client_attachment_id": None,
        "created_at": now,
    }
    return aid


def _inject_transcript(
    captures_ms: CapturesMemoryMetadataStore,
    *,
    cap_id: str,
    att_id: str,
    user_id: str = "default",
    text: str = "spoken text",
) -> None:
    tid = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    captures_ms.transcripts[tid] = {
        "id": uuid.UUID(tid),
        "capture_id": uuid.UUID(cap_id),
        "attachment_id": uuid.UUID(att_id),
        "user_id": user_id,
        "provider": "p",
        "model": "m",
        "transcript_text": text,
        "transcript_status": "complete",
        "transcript_provenance": "server_stt",
        "language": None,
        "confidence": None,
        "error": None,
        "created_at": now,
        "updated_at": now,
    }


@pytest.fixture
def captures_ms(monkeypatch: pytest.MonkeyPatch) -> CapturesMemoryMetadataStore:
    """Swap the autouse mock for a store that understands capture SQL."""

    import config as cfg

    store = CapturesMemoryMetadataStore()
    cfg._instances["metadata_store"] = store
    return store


@pytest.fixture
def capture_media_root(tmp_path, monkeypatch: pytest.MonkeyPatch):
    import services.media_storage as mst

    root = tmp_path.resolve()
    monkeypatch.setattr(mst, "_CAPTURE_MEDIA_ROOT", root)
    return root


@pytest.fixture(autouse=True)
def auto_transcribe_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    """Record the background transcription instead of running it.

    TestClient runs background tasks before returning, which would transcribe
    every uploaded recording under the manual-transcribe tests.
    """
    import routes.api_v1.captures as cap_routes

    calls: list[tuple] = []
    monkeypatch.setattr(cap_routes, "_auto_transcribe", lambda *a: calls.append(a))
    return calls


@pytest.fixture
def real_auto_transcribe(auto_transcribe_calls, monkeypatch: pytest.MonkeyPatch) -> None:
    import routes.api_v1.captures as cap_routes

    monkeypatch.setattr(cap_routes, "_auto_transcribe", _REAL_AUTO_TRANSCRIBE)


@pytest.fixture
def client(captures_ms: CapturesMemoryMetadataStore, capture_media_root):
    import main

    with TestClient(main.app) as c:
        yield c


def _assert_501(resp):
    assert resp.status_code == 501
    body = resp.json()
    assert body["detail"]["error"] == "not_implemented"
    assert body["detail"]["since_phase"] == 5


# ── Create ───────────────────────────────────────────────────────────


def test_create_capture_201(client: TestClient):
    resp = client.post("/api/v1/captures", json={"text": "quick note"})
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "indexed"
    assert uuid.UUID(body["capture_id"])


def test_create_capture_with_url(client: TestClient):
    resp = client.post(
        "/api/v1/captures",
        json={"url": "https://example.com", "title": "A link"},
    )
    assert resp.status_code == 201


def test_create_empty_note_201(client: TestClient, mock_vector_store):  # E1
    resp = client.post("/api/v1/captures", json={})
    assert resp.status_code == 201
    assert resp.json()["status"] == "indexed"
    detail = client.get(f"/api/v1/captures/{resp.json()['capture_id']}").json()
    assert (detail["recall_state"], detail["note_id"]) == ("current", None)
    assert not mock_vector_store._collections.get("conversations")


def test_create_too_many_tags_422(client: TestClient):
    resp = client.post("/api/v1/captures", json={"tags": [f"t{i}" for i in range(21)]})
    assert resp.status_code == 422


def test_create_capture_invalid_url_scheme_422(client: TestClient):
    resp = client.post("/api/v1/captures", json={"url": "ftp://example.com/x"})
    assert resp.status_code == 422
    assert resp.json()["detail"]["error"] == "invalid_url_scheme"


def test_create_idempotent_replay_200(client: TestClient, monkeypatch: pytest.MonkeyPatch):  # E2
    from services import capture_recall

    syncs: list[str] = []
    real = capture_recall.sync_note_recall

    def spy(ms, **kw):
        syncs.append(kw["capture_id"])
        return real(ms, **kw)

    monkeypatch.setattr(capture_recall, "sync_note_recall", spy)
    cid = "00000000-0000-4000-8000-0000000000ab"
    payload = {"text": "idempotent note", "client_id": cid}
    r1 = client.post("/api/v1/captures", json=payload)
    assert r1.status_code == 201
    cap_id = r1.json()["capture_id"]
    r2 = client.post("/api/v1/captures", json=payload)
    assert r2.status_code == 200
    assert r2.json() == {"capture_id": cap_id, "status": "indexed"}
    assert syncs == [cap_id]


def test_create_idempotency_key_conflict_409(client: TestClient):
    cid = "00000000-0000-4000-8000-0000000000cd"
    r1 = client.post("/api/v1/captures", json={"text": "first", "client_id": cid})
    assert r1.status_code == 201
    r2 = client.post("/api/v1/captures", json={"text": "second", "client_id": cid})
    assert r2.status_code == 409
    assert r2.json()["detail"]["error"] == "idempotency_key_conflict"


_CID = "00000000-0000-4000-8000-0000000000e1"


def _miss_first_select(store: CapturesMemoryMetadataStore, monkeypatch, needle: str) -> None:
    """Make the first SELECT whose text holds ``needle`` find nothing (a lost race)."""
    real = store.fetch_one
    state = {"missed": False}

    def fetch_one(query, params=None):
        q = " ".join(query.split())
        if not state["missed"] and q.startswith("SELECT") and needle in q:
            state["missed"] = True
            return None
        return real(query, params)

    monkeypatch.setattr(store, "fetch_one", fetch_one)


def test_empty_create_replays_after_a_patch_200(client: TestClient):  # R1
    r1 = client.post("/api/v1/captures", json={"client_id": _CID})
    assert r1.status_code == 201
    cap_id = r1.json()["capture_id"]
    assert client.patch(f"/api/v1/captures/{cap_id}", json={"text": "x"}).status_code == 200
    r2 = client.post("/api/v1/captures", json={"client_id": _CID})
    assert r2.status_code == 200
    assert r2.json()["capture_id"] == cap_id


def test_empty_create_replays_after_a_photo_200(client: TestClient):  # R2
    cap_id = client.post("/api/v1/captures", json={"client_id": _CID}).json()["capture_id"]
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
    up = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("shot.png", png, "image/png")},
    )
    assert up.status_code == 201
    r2 = client.post("/api/v1/captures", json={"client_id": _CID})
    assert r2.status_code == 200
    assert r2.json()["capture_id"] == cap_id


def test_create_with_content_still_conflicts_409(client: TestClient):  # R3
    assert client.post("/api/v1/captures", json={"client_id": _CID, "text": "a"}).status_code == 201
    r = client.post("/api/v1/captures", json={"client_id": _CID, "text": "b"})
    assert r.status_code == 409
    assert r.json()["detail"]["error"] == "idempotency_key_conflict"


def test_empty_create_replays_a_note_created_with_content_200(client: TestClient):  # R3b
    r1 = client.post("/api/v1/captures", json={"client_id": _CID, "text": "a"})
    assert r1.status_code == 201
    r2 = client.post("/api/v1/captures", json={"client_id": _CID})
    assert r2.status_code == 200
    assert r2.json()["capture_id"] == r1.json()["capture_id"]


def test_concurrent_create_answers_200_not_500(  # R4
    client: TestClient, captures_ms: CapturesMemoryMetadataStore, monkeypatch: pytest.MonkeyPatch
):
    first = client.post("/api/v1/captures", json={"client_id": _CID})
    assert first.status_code == 201
    _miss_first_select(captures_ms, monkeypatch, "local_client_id = %s")
    r = client.post("/api/v1/captures", json={"client_id": _CID})
    assert r.status_code == 200
    assert r.json()["capture_id"] == first.json()["capture_id"]
    assert captures_ms.conflicts == ["captures"]
    assert len(captures_ms.captures) == 1


@pytest.mark.parametrize(
    ("sent", "stored"),
    [
        ("audio/webm;codecs=opus", "audio/webm"),
        ("audio/webm; codecs=opus", "audio/webm"),
        ("image/png; charset=x", "image/png"),
    ],
)
def test_upload_mime_parameters_are_dropped_201(  # R5
    client: TestClient, sent: str, stored: str
):
    cap_id = client.post("/api/v1/captures", json={"text": "x"}).json()["capture_id"]
    r = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("f.bin", b"bytes", sent)},
    )
    assert r.status_code == 201
    assert r.json()["mime_type"] == stored


def test_upload_unlisted_audio_type_still_415(client: TestClient):  # R5
    cap_id = client.post("/api/v1/captures", json={"text": "x"}).json()["capture_id"]
    r = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("f.ogg", b"bytes", "audio/ogg")},
    )
    assert r.status_code == 415


@pytest.mark.parametrize(
    ("mime", "limit"), [("image/png", 100), ("audio/webm;codecs=opus", 200), ("audio/ogg", 200)]
)
def test_upload_over_the_limit_is_413_before_it_is_read_whole(  # LUM-914
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    monkeypatch: pytest.MonkeyPatch,
    mime: str,
    limit: int,
):
    from services import media_storage
    from services import upload_storage

    monkeypatch.setattr(media_storage, "_IMAGE_MAX_BYTES", 100)
    monkeypatch.setattr(media_storage, "_AUDIO_MAX_BYTES", 200)
    asked: list[int] = []
    real = upload_storage.read_capped

    async def _spy(file, *, max_bytes):
        asked.append(max_bytes)
        return await real(file, max_bytes=max_bytes, chunk_bytes=16)

    monkeypatch.setattr(upload_storage, "read_capped", _spy)
    cap_id = client.post("/api/v1/captures", json={"text": "x"}).json()["capture_id"]
    url = f"/api/v1/captures/{cap_id}/attachments"
    over = client.post(url, files={"file": ("f", b"x" * (limit + 1), mime)})
    assert over.status_code == 413
    assert over.json()["detail"] == {"error": "file_too_large", "limit_bytes": limit}
    assert captures_ms.attachments == {}
    exact = client.post(url, files={"file": ("f", b"x" * limit, mime)})
    assert exact.status_code == (415 if mime == "audio/ogg" else 201)
    assert asked == [limit, limit]


def test_concurrent_attachment_upload_answers_200_and_leaves_one_file(  # R6
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    capture_media_root,
    monkeypatch: pytest.MonkeyPatch,
):
    cap_id = client.post("/api/v1/captures", json={"text": "x"}).json()["capture_id"]
    aid_client = "00000000-0000-4000-8000-00000000ab99"
    f = {"file": ("a.jpg", b"bytes", "image/jpeg")}
    r1 = client.post(
        f"/api/v1/captures/{cap_id}/attachments", data={"client_attachment_id": aid_client}, files=f
    )
    assert r1.status_code == 201
    _miss_first_select(captures_ms, monkeypatch, "client_attachment_id = %s")
    r2 = client.post(
        f"/api/v1/captures/{cap_id}/attachments", data={"client_attachment_id": aid_client}, files=f
    )
    assert r2.status_code == 200
    assert r2.json()["id"] == r1.json()["id"]
    assert captures_ms.conflicts == ["capture_attachments"]
    assert len(captures_ms.attachments) == 1
    assert len(list(capture_media_root.rglob("blob.jpg"))) == 1


def test_create_invalid_client_id_422(client: TestClient):
    resp = client.post(
        "/api/v1/captures",
        json={"text": "x", "client_id": "not-a-uuid"},
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["error"] == "invalid_client_id"


# ── Text alias ────────────────────────────────────────────────────────


def test_text_capture_alias_201(client: TestClient):
    resp = client.post(
        "/api/v1/captures/text",
        json={"text": "hello", "scope": "personal"},
    )
    assert resp.status_code == 201


def test_text_capture_scope_not_personal_422(client: TestClient):
    resp = client.post(
        "/api/v1/captures/text",
        json={"text": "hello", "scope": "shared"},
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["error"] == "capture_scope_not_supported"


# ── List ──────────────────────────────────────────────────────────────


def test_list_captures_pagination(client: TestClient):
    for i in range(3):
        assert client.post("/api/v1/captures", json={"text": f"n{i}"}).status_code == 201
    r = client.get("/api/v1/captures?limit=2&offset=0")
    assert r.status_code == 200
    data = r.json()
    assert data["total"] == 3
    assert len(data["captures"]) == 2
    assert data["limit"] == 2
    assert data["offset"] == 0


def test_list_captures_scope_shared_empty(client: TestClient):
    assert client.post("/api/v1/captures", json={"text": "solo"}).status_code == 201
    r = client.get("/api/v1/captures?scope=shared")
    assert r.status_code == 200
    assert r.json()["total"] == 0
    assert r.json()["captures"] == []


def test_list_captures_invalid_scope_422(client: TestClient):
    r = client.get("/api/v1/captures?scope=not_a_scope")
    assert r.status_code == 422


# ── Per-capture CRUD ────────────────────────────────────────────────────


def test_get_patch_delete_roundtrip(client: TestClient, captures_ms: CapturesMemoryMetadataStore):
    r = client.post("/api/v1/captures", json={"text": "orig", "tags": ["b", "a"]})
    cap_id = r.json()["capture_id"]
    g = client.get(f"/api/v1/captures/{cap_id}")
    assert g.status_code == 200
    assert g.json()["text"] == "orig"
    assert g.json()["tags"] == ["a", "b"]

    p = client.patch(
        f"/api/v1/captures/{cap_id}",
        json={"text": "updated", "tags": []},
    )
    assert p.status_code == 200
    assert p.json()["text"] == "updated"
    assert p.json()["tags"] == []

    d = client.delete(f"/api/v1/captures/{cap_id}")
    assert d.status_code == 204
    assert client.get(f"/api/v1/captures/{cap_id}").status_code == 404


def test_get_capture_not_found_404(client: TestClient):
    missing = "00000000-0000-4000-8000-00000000beef"
    assert client.get(f"/api/v1/captures/{missing}").status_code == 404


def test_get_capture_malformed_id_404(client: TestClient):
    assert client.get("/api/v1/captures/not-uuid").status_code == 404


def test_patch_clearing_text_and_url_is_allowed(client: TestClient):  # E3
    r = client.post("/api/v1/captures", json={"text": "only text"})
    cap_id = r.json()["capture_id"]
    resp = client.patch(f"/api/v1/captures/{cap_id}", json={"text": "", "url": ""})
    assert resp.status_code == 200
    assert (resp.json()["text"], resp.json()["url"]) == (None, None)


def test_cross_user_isolation_404(
    client: TestClient, captures_ms: CapturesMemoryMetadataStore, monkeypatch
):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "capture-route-test-secret-do-not-use")
    from auth import mint_access_token

    alice_h = {"Authorization": f"Bearer {mint_access_token('alice-cap', 'user')}"}
    bob_h = {"Authorization": f"Bearer {mint_access_token('bob-cap', 'user')}"}
    r = client.post("/api/v1/captures", json={"text": "alice only"}, headers=alice_h)
    assert r.status_code == 201
    cap_id = r.json()["capture_id"]
    assert client.get(f"/api/v1/captures/{cap_id}", headers=bob_h).status_code == 404


# VERIFY-PLAN: added — the empty-create replay (P10.1) must stay scoped to the member.
def test_empty_create_replay_never_returns_another_members_note(
    client: TestClient, captures_ms: CapturesMemoryMetadataStore, monkeypatch
):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "capture-route-test-secret-do-not-use")
    from auth import mint_access_token

    alice_h = {"Authorization": f"Bearer {mint_access_token('alice-cap', 'user')}"}
    bob_h = {"Authorization": f"Bearer {mint_access_token('bob-cap', 'user')}"}
    r1 = client.post("/api/v1/captures", json={"client_id": _CID}, headers=alice_h)
    assert r1.status_code == 201
    r2 = client.post("/api/v1/captures", json={"client_id": _CID}, headers=bob_h)
    assert r2.status_code == 201
    assert r2.json()["capture_id"] != r1.json()["capture_id"]
    assert len(captures_ms.captures) == 2


def test_require_user_401_when_auth_enabled(client: TestClient, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "capture-route-test-secret-do-not-use")
    assert client.post("/api/v1/captures", json={"text": "x"}).status_code == 401


# ── Attachments (5C) ────────────────────────────────────────────────────


def test_attachment_upload_detail_download_delete(client: TestClient, capture_media_root):
    cap = client.post("/api/v1/captures", json={"text": "has file"})
    assert cap.status_code == 201
    cap_id = cap.json()["capture_id"]
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
    up = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("shot.png", png, "image/png")},
    )
    assert up.status_code == 201
    body = up.json()
    att_id = body["id"]
    assert body["mime_type"] == "image/png"
    assert body["attachment_type"] == "image"
    detail = client.get(f"/api/v1/captures/{cap_id}")
    assert detail.status_code == 200
    assert len(detail.json()["attachments"]) == 1
    assert detail.json()["attachments"][0]["id"] == att_id
    assert detail.json()["capture_type"] == "mixed"

    dl = client.get(f"/api/v1/captures/{cap_id}/attachments/{att_id}")
    assert dl.status_code == 200
    assert dl.content.startswith(b"\x89PNG")
    assert "attachment" in (dl.headers.get("content-disposition") or "").lower()

    rm = client.delete(f"/api/v1/captures/{cap_id}/attachments/{att_id}")
    assert rm.status_code == 204
    assert not any(capture_media_root.rglob("blob.png"))


def test_attachment_upload_missing_capture_404(client: TestClient):
    missing = "00000000-0000-4000-8000-00000000cafe"
    r = client.post(
        f"/api/v1/captures/{missing}/attachments",
        files={"file": ("x.jpg", b"x", "image/jpeg")},
    )
    assert r.status_code == 404


def test_attachment_upload_mime_rejected_415(client: TestClient):
    cap = client.post("/api/v1/captures", json={"text": "x"})
    cap_id = cap.json()["capture_id"]
    r = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("x.bin", b"zzz", "application/octet-stream")},
    )
    assert r.status_code == 415


def test_attachment_upload_too_large_413(client: TestClient, monkeypatch):
    import services.media_storage as mst

    monkeypatch.setattr(mst, "_IMAGE_MAX_BYTES", 10)
    cap = client.post("/api/v1/captures", json={"text": "x"})
    cap_id = cap.json()["capture_id"]
    r = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("big.jpg", b"x" * 20, "image/jpeg")},
    )
    assert r.status_code == 413
    assert r.json()["detail"]["error"] == "file_too_large"


def test_attachment_idempotent_replay_200(client: TestClient):
    cap = client.post("/api/v1/captures", json={"text": "x"})
    cap_id = cap.json()["capture_id"]
    cid = "00000000-0000-4000-8000-00000000ab01"
    f = {"file": ("a.jpg", b"bytes", "image/jpeg")}
    r1 = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        data={"client_attachment_id": cid},
        files=f,
    )
    assert r1.status_code == 201
    aid = r1.json()["id"]
    r2 = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        data={"client_attachment_id": cid},
        files=f,
    )
    assert r2.status_code == 200
    assert r2.json()["id"] == aid


def test_attachment_invalid_client_id_422(client: TestClient):
    cap = client.post("/api/v1/captures", json={"text": "x"})
    cap_id = cap.json()["capture_id"]
    r = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        data={"client_attachment_id": "not-a-uuid"},
        files={"file": ("a.jpg", b"1", "image/jpeg")},
    )
    assert r.status_code == 422


def test_attachment_cross_user_404(client: TestClient, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "capture-route-test-secret-do-not-use")
    from auth import mint_access_token

    alice_h = {"Authorization": f"Bearer {mint_access_token('alice-att', 'user')}"}
    bob_h = {"Authorization": f"Bearer {mint_access_token('bob-att', 'user')}"}
    cap = client.post("/api/v1/captures", json={"text": "alice"}, headers=alice_h)
    cap_id = cap.json()["capture_id"]
    r = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        headers=bob_h,
        files={"file": ("x.jpg", b"x", "image/jpeg")},
    )
    assert r.status_code == 404


def test_attachments_can_be_added_to_and_removed_from_a_note(client: TestClient):  # E9
    cap = client.post("/api/v1/captures", json={"text": "x"})
    cap_id = cap.json()["capture_id"]
    assert client.get(f"/api/v1/captures/{cap_id}").json()["note_id"]  # a note in chat
    up = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("x.jpg", b"x", "image/jpeg")},
    )
    assert up.status_code == 201
    rm = client.delete(f"/api/v1/captures/{cap_id}/attachments/{up.json()['id']}")
    assert rm.status_code == 204


def test_attachment_download_missing_blob_404(client: TestClient, capture_media_root):
    cap = client.post("/api/v1/captures", json={"text": "x"})
    cap_id = cap.json()["capture_id"]
    up = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("x.jpg", b"hi", "image/jpeg")},
    )
    att_id = up.json()["id"]
    for p in capture_media_root.rglob("blob.jpg"):
        p.unlink()
    r = client.get(f"/api/v1/captures/{cap_id}/attachments/{att_id}")
    assert r.status_code == 404


def test_attachment_download_malformed_ids_404(client: TestClient):
    cap = client.post("/api/v1/captures", json={"text": "x"})
    cap_id = cap.json()["capture_id"]
    r = client.get(f"/api/v1/captures/{cap_id}/attachments/not-a-uuid")
    assert r.status_code == 404


# ── Transcribe (5D) ───────────────────────────────────────────────────────


def _pop_stt_adapter() -> None:
    import config as cfg

    for key in list(cfg._instances):
        if str(key).startswith("speech_to_text"):
            cfg._instances.pop(key, None)


def _auth_headers(monkeypatch: pytest.MonkeyPatch, user_sub: str) -> dict[str, str]:
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "capture-transcribe-test-secret-do-not-use")
    from auth import mint_access_token

    return {"Authorization": f"Bearer {mint_access_token(user_sub, 'user')}"}


def _upload_audio_attachment(
    client: TestClient,
    cap_id: str,
    *,
    body: bytes = b"fake-webm-audio",
    headers: dict[str, str] | None = None,
    **form,
) -> str:
    up = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("x.webm", body, "audio/webm")},
        data=dict(form),
        headers=headers or {},
    )
    assert up.status_code == 201, up.text
    return up.json()["id"]


def test_transcribe_success_persists_and_lists_on_detail(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    monkeypatch.setenv("STT_MAX_AUDIO_BYTES", "26214400")
    monkeypatch.setenv("STT_MAX_DURATION_SEC", "600")
    monkeypatch.setenv("FAKE_STT_OUTPUT", "hello capture")

    cap_id = client.post("/api/v1/captures", json={"text": "note"}).json()["capture_id"]
    att_id = _upload_audio_attachment(client, cap_id)

    r = client.post(
        f"/api/v1/captures/{cap_id}/transcribe",
        json={"attachment_id": att_id},
    )
    assert r.status_code == 200, r.text
    js = r.json()
    assert js["transcript_status"] == "complete"
    assert js["transcript_text"] == "hello capture"
    assert js["attachment_id"] == att_id

    det = client.get(f"/api/v1/captures/{cap_id}")
    assert det.status_code == 200
    ts = det.json()["transcripts"]
    assert len(ts) == 1
    assert ts[0]["id"] == js["id"]
    assert ts[0]["transcript_text"] == "hello capture"


def test_transcribe_idempotent_returns_existing_without_second_row(
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    monkeypatch: pytest.MonkeyPatch,
):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    monkeypatch.setenv("STT_MAX_AUDIO_BYTES", "26214400")
    monkeypatch.setenv("FAKE_STT_OUTPUT", "stable")

    cap_id = client.post("/api/v1/captures", json={"text": "n"}).json()["capture_id"]
    att_id = _upload_audio_attachment(client, cap_id, body=b"bytes-one")

    r1 = client.post(
        f"/api/v1/captures/{cap_id}/transcribe",
        json={"attachment_id": att_id},
    )
    assert r1.status_code == 200
    r2 = client.post(
        f"/api/v1/captures/{cap_id}/transcribe",
        json={"attachment_id": att_id},
    )
    assert r2.status_code == 200
    assert r2.json()["id"] == r1.json()["id"]
    assert len(captures_ms.transcripts) == 1


def test_transcribe_omitted_attachment_picks_first_pending_audio(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    monkeypatch.setenv("STT_MAX_AUDIO_BYTES", "26214400")
    monkeypatch.setenv("FAKE_STT_OUTPUT", "second only")

    cap_id = client.post("/api/v1/captures", json={"text": "n"}).json()["capture_id"]
    first_id = _upload_audio_attachment(client, cap_id, body=b"a1")
    second_id = _upload_audio_attachment(client, cap_id, body=b"a2")

    assert (
        client.post(
            f"/api/v1/captures/{cap_id}/transcribe",
            json={"attachment_id": first_id},
        ).status_code
        == 200
    )

    r = client.post(f"/api/v1/captures/{cap_id}/transcribe", json={})
    assert r.status_code == 200
    assert r.json()["attachment_id"] == second_id


def test_transcribe_all_audio_complete_returns_422(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    monkeypatch.setenv("STT_MAX_AUDIO_BYTES", "26214400")
    monkeypatch.setenv("FAKE_STT_OUTPUT", "done")

    cap_id = client.post("/api/v1/captures", json={"text": "n"}).json()["capture_id"]
    att_id = _upload_audio_attachment(client, cap_id)
    assert (
        client.post(
            f"/api/v1/captures/{cap_id}/transcribe",
            json={"attachment_id": att_id},
        ).status_code
        == 200
    )

    r = client.post(f"/api/v1/captures/{cap_id}/transcribe", json={})
    assert r.status_code == 422
    assert r.json()["detail"]["error"] == "capture_no_pending_audio"


def test_transcribe_no_audio_returns_422(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    cap_id = client.post("/api/v1/captures", json={"text": "solo"}).json()["capture_id"]
    r = client.post(f"/api/v1/captures/{cap_id}/transcribe", json={})
    assert r.status_code == 422
    assert r.json()["detail"]["error"] == "capture_no_pending_audio"


def test_transcribe_image_attachment_id_returns_422(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    cap_id = client.post("/api/v1/captures", json={"text": "n"}).json()["capture_id"]
    up = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("x.jpg", b"\xff\xd8\xff", "image/jpeg")},
    )
    assert up.status_code == 201
    att_id = up.json()["id"]
    r = client.post(
        f"/api/v1/captures/{cap_id}/transcribe",
        json={"attachment_id": att_id},
    )
    assert r.status_code == 422
    assert r.json()["detail"]["error"] == "attachment_not_audio"


def test_transcribe_missing_capture_404(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    missing = "00000000-0000-4000-8000-00000000beef"
    r = client.post(f"/api/v1/captures/{missing}/transcribe", json={})
    assert r.status_code == 404
    assert r.json()["detail"]["error"] == "capture_not_found"


def test_transcribe_malformed_capture_id_404(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    r = client.post("/api/v1/captures/not-uuid/transcribe", json={})
    assert r.status_code == 404
    assert r.json()["detail"]["error"] == "capture_not_found"


def test_transcribe_missing_attachment_404(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    cap_id = client.post("/api/v1/captures", json={"text": "n"}).json()["capture_id"]
    ghost = "00000000-0000-4000-8000-000000000099"
    r = client.post(
        f"/api/v1/captures/{cap_id}/transcribe",
        json={"attachment_id": ghost},
    )
    assert r.status_code == 404
    assert r.json()["detail"]["error"] == "attachment_not_found"


def test_transcribe_malformed_attachment_id_404(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    cap_id = client.post("/api/v1/captures", json={"text": "n"}).json()["capture_id"]
    r = client.post(
        f"/api/v1/captures/{cap_id}/transcribe",
        json={"attachment_id": "not-a-uuid"},
    )
    assert r.status_code == 404
    assert r.json()["detail"]["error"] == "attachment_not_found"


def test_transcribe_blob_missing_404(
    client: TestClient, capture_media_root, monkeypatch: pytest.MonkeyPatch
):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    cap_id = client.post("/api/v1/captures", json={"text": "n"}).json()["capture_id"]
    att_id = _upload_audio_attachment(client, cap_id)
    for p in capture_media_root.rglob("*"):
        if p.is_file():
            p.unlink()
    r = client.post(
        f"/api/v1/captures/{cap_id}/transcribe",
        json={"attachment_id": att_id},
    )
    assert r.status_code == 404
    assert r.json()["detail"]["error"] == "attachment_blob_missing"


def test_transcribe_cross_user_404(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    hdr_alice = _auth_headers(monkeypatch, "alice-tr")
    hdr_bob = _auth_headers(monkeypatch, "bob-tr")
    cap_id = client.post(
        "/api/v1/captures",
        json={"text": "alice"},
        headers=hdr_alice,
    ).json()["capture_id"]
    att_id = _upload_audio_attachment(client, cap_id, body=b"x", headers=hdr_alice)

    r = client.post(
        f"/api/v1/captures/{cap_id}/transcribe",
        json={"attachment_id": att_id},
        headers=hdr_bob,
    )
    assert r.status_code == 404
    assert r.json()["detail"]["error"] == "capture_not_found"


def test_transcribe_stt_disabled_503(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "none")
    cap_id = client.post("/api/v1/captures", json={"text": "n"}).json()["capture_id"]
    att_id = _upload_audio_attachment(client, cap_id)
    r = client.post(
        f"/api/v1/captures/{cap_id}/transcribe",
        json={"attachment_id": att_id},
    )
    assert r.status_code == 503
    assert r.json()["detail"]["code"] == "stt_disabled"


@pytest.mark.parametrize(
    "exc_name, code",
    [("SttModelMissing", "stt_model_missing"), ("SttUnreachable", "stt_unreachable")],
)
def test_capture_transcribe_503_new_codes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, exc_name: str, code: str
):
    """LUM-995: the capture route passes the new codes through, like the voice route."""
    import ports.speech_to_text as port

    from services import stt_model_readiness

    monkeypatch.setattr(stt_model_readiness, "note_model_missing", lambda: None)
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    monkeypatch.setenv("STT_MAX_AUDIO_BYTES", "26214400")

    import config as cfg

    class Engine:
        def ping(self) -> bool:
            return True

        def transcribe(self, *a, **k):
            raise getattr(port, exc_name)("x")

    cfg._instances["speech_to_text:fake_stt"] = Engine()
    cap_id = client.post("/api/v1/captures", json={"text": "n"}).json()["capture_id"]
    att_id = _upload_audio_attachment(client, cap_id)
    r = client.post(f"/api/v1/captures/{cap_id}/transcribe", json={"attachment_id": att_id})
    assert r.status_code == 503
    assert r.json()["detail"]["code"] == code


def test_transcribe_stt_processing_error_503(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    monkeypatch.setenv("STT_MAX_AUDIO_BYTES", "26214400")

    import config as cfg

    class Bad:
        def ping(self) -> bool:
            return True

        def transcribe(self, *a, **k):
            from services.speech_to_text import SttProcessingError

            raise SttProcessingError("boom")

    cfg._instances["speech_to_text:fake_stt"] = Bad()

    cap_id = client.post("/api/v1/captures", json={"text": "n"}).json()["capture_id"]
    att_id = _upload_audio_attachment(client, cap_id)
    r = client.post(
        f"/api/v1/captures/{cap_id}/transcribe",
        json={"attachment_id": att_id},
    )
    assert r.status_code == 503
    assert r.json()["detail"]["code"] == "stt_processing_error"


def test_transcribe_empty_stt_text_persists_failed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    monkeypatch.setenv("STT_MAX_AUDIO_BYTES", "26214400")

    from models.api_v1 import TranscriptionResult

    from services import captures as capture_svc

    def _tb(*_a, **_k):
        return TranscriptionResult(
            text="",
            language=None,
            duration_seconds=None,
            provider="fake_stt",
            model="fake",
            segments=[],
        )

    monkeypatch.setattr(capture_svc, "transcribe_blob", _tb)

    cap_id = client.post("/api/v1/captures", json={"text": "n"}).json()["capture_id"]
    att_id = _upload_audio_attachment(client, cap_id)
    r = client.post(
        f"/api/v1/captures/{cap_id}/transcribe",
        json={"attachment_id": att_id},
    )
    assert r.status_code == 200
    assert r.json()["transcript_status"] == "failed"
    assert r.json()["transcript_text"] is None


# ── Notes in chat (LUM-977) ─────────────────────────────────────────────


def _note(client: TestClient, body: dict, headers: dict | None = None) -> tuple[str, str]:
    """Create a note. Returns ``(capture_id, note_id)``."""
    cap_id = client.post("/api/v1/captures", json=body, headers=headers).json()["capture_id"]
    note_id = client.get(f"/api/v1/captures/{cap_id}", headers=headers).json()["note_id"]
    assert note_id
    return cap_id, note_id


def _patch(client: TestClient, cap_id: str, body: dict, **kw):
    return client.patch(f"/api/v1/captures/{cap_id}", json=body, **kw)


def _recall_points(mock_vector_store) -> list[dict]:
    return mock_vector_store._collections.get("conversations", [])


def _point_snapshot(mock_vector_store) -> list[tuple[str, str]]:
    return [(p["id"], p["payload"]["summary"]) for p in _recall_points(mock_vector_store)]


def _audit(captures_ms, action: str) -> list[dict]:
    return [a for a in captures_ms.audit_log if a["action_name"] == action]


def _alice_bob(monkeypatch: pytest.MonkeyPatch) -> tuple[dict, dict]:
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "capture-route-test-secret-do-not-use")
    from auth import mint_access_token

    return (
        {"Authorization": f"Bearer {mint_access_token('alice-n', 'user')}"},
        {"Authorization": f"Bearer {mint_access_token('bob-n', 'user')}"},
    )


def _embedder_down(mock_embedder, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(text):  # OllamaEmbedder raises (httpx) rather than returning empty
        raise RuntimeError("ollama down")

    monkeypatch.setattr(mock_embedder, "embed", down)


def _vector_delete_down(mock_vector_store, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(**kwargs):  # QdrantStore.delete raises when Qdrant is unreachable
        raise ConnectionError("qdrant down")

    monkeypatch.setattr(mock_vector_store, "delete", down)


@pytest.fixture
def embed_calls(mock_embedder, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    original = mock_embedder.embed

    def spy(text: str):
        calls.append(text)
        return original(text)

    monkeypatch.setattr(mock_embedder, "embed", spy)
    return calls


@pytest.fixture
def refresh_calls(captures_ms, monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Records household refreshes, with the lock state each one ran under."""
    from services import projection

    calls: list[dict] = []

    def spy(src, *, target_scope, actor):
        calls.append(
            {
                "src": src,
                "scope": target_scope,
                "actor": actor.user_id,
                "tx_depth": captures_ms.tx_depth,
                "last_lock": captures_ms.row_locks[-1] if captures_ms.row_locks else None,
                "locks": len(captures_ms.row_locks),
            }
        )
        return True

    monkeypatch.setattr(projection, "refresh_note_projection", spy)
    return calls


def _seed_household_copy(
    captures_ms: CapturesMemoryMetadataStore,
    note_id: str,
    *,
    scope: str = "shared",
    user_id: str = "default",
) -> str:
    pid = str(uuid.uuid4())
    captures_ms.notes[pid] = {
        "note_id": uuid.UUID(pid),
        "text": "household copy",
        "user_id": user_id,
        "scope": scope,
        "published_from": note_id,
    }
    return pid


def test_patch_replaces_recall_text(
    client: TestClient, captures_ms: CapturesMemoryMetadataStore, mock_vector_store
):
    cap_id, note_id = _note(client, {"text": "old words", "title": "T"})

    r = _patch(client, cap_id, {"text": "new words"})

    assert r.status_code == 200
    assert r.json()["status"] == "indexed"
    assert r.json()["recall_state"] == "current"  # E22: read after the sync
    note_text = captures_ms.notes[note_id]["text"]
    assert "new words" in note_text and "old words" not in note_text
    (point,) = _recall_points(mock_vector_store)
    assert point["id"] == note_conversation_point_id("default", note_id)
    assert point["payload"]["summary"] == note_text
    assert point["payload"]["note_id"] == note_id
    assert point["payload"]["scope"] == "personal"


def test_patch_tags_only_does_not_embed(
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    mock_vector_store,
    embed_calls,
    refresh_calls,
):
    cap_id, note_id = _note(client, {"text": "stays"})
    _seed_household_copy(captures_ms, note_id)
    embeds = len(embed_calls)
    before = _point_snapshot(mock_vector_store)

    r = _patch(client, cap_id, {"tags": ["x"]})

    assert r.status_code == 200
    assert r.json()["tags"] == ["x"]
    assert len(embed_calls) == embeds
    assert _point_snapshot(mock_vector_store) == before
    assert refresh_calls == []


def test_patch_same_text_no_embed(client: TestClient, embed_calls):
    cap_id, _ = _note(client, {"text": "same words"})
    embeds = len(embed_calls)

    r = _patch(client, cap_id, {"text": "  same words  "})

    assert r.status_code == 200
    assert len(embed_calls) == embeds


def test_patch_url_change_updates_recall(client: TestClient, mock_vector_store, embed_calls):
    cap_id, _ = _note(client, {"text": "a link", "url": "https://example.com/a"})
    embeds = len(embed_calls)

    r = _patch(client, cap_id, {"url": "https://example.com/b"})

    assert r.status_code == 200
    assert len(embed_calls) == embeds + 1
    (point,) = _recall_points(mock_vector_store)
    assert "URL: https://example.com/b" in point["payload"]["summary"]


def test_patch_with_embedder_down_saves_and_catches_up(  # E5
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    mock_vector_store,
    mock_embedder,
    monkeypatch: pytest.MonkeyPatch,
):
    cap_id, note_id = _note(client, {"text": "old words"})
    _embedder_down(mock_embedder, monkeypatch)

    r = _patch(client, cap_id, {"text": "new words"})

    assert r.status_code == 200
    assert r.json()["recall_state"] == "catching_up"
    assert captures_ms.captures[cap_id]["text"] == "new words"
    assert captures_ms.notes[note_id]["text"] == "new words"
    assert _recall_points(mock_vector_store) == []  # never the old wording


def test_patch_with_upsert_failing_removes_the_old_point(
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    mock_vector_store,
    monkeypatch: pytest.MonkeyPatch,
):
    cap_id, _ = _note(client, {"text": "old words"})

    def down(**kwargs):
        raise RuntimeError("qdrant down")

    monkeypatch.setattr(mock_vector_store, "upsert", down)

    r = _patch(client, cap_id, {"text": "new words"})

    assert r.status_code == 200
    assert r.json()["recall_state"] == "catching_up"
    assert _recall_points(mock_vector_store) == []
    assert captures_ms.captures[cap_id]["recall_error"] == "upsert_failed:RuntimeError"


def test_patch_still_200_when_the_sync_itself_raises(
    client: TestClient, captures_ms: CapturesMemoryMetadataStore, monkeypatch: pytest.MonkeyPatch
):
    cap_id, _ = _note(client, {"text": "old"})
    from services import capture_recall

    def boom(ms, **kw):
        raise RuntimeError("pg hiccup")

    monkeypatch.setattr(capture_recall, "sync_note_recall", boom)

    r = _patch(client, cap_id, {"text": "new"})

    assert r.status_code == 200
    assert r.json()["recall_state"] == "catching_up"  # left for the sweep
    assert captures_ms.captures[cap_id]["text"] == "new"


def test_patch_in_chat_only(
    client: TestClient, captures_ms: CapturesMemoryMetadataStore, mock_vector_store
):  # E4, E17
    cap_id, _ = _note(client, {"text": "secret words"})

    r = _patch(client, cap_id, {"in_chat": False})

    assert r.status_code == 200
    assert r.json()["in_chat"] is False
    assert r.json()["recall_state"] == "current"
    assert _recall_points(mock_vector_store) == []
    (entry,) = _audit(captures_ms, "capture_chat_switch")
    assert json.loads(entry["input_summary"]) == {"capture_id": cap_id}
    assert json.loads(entry["result_summary"]) == {"in_chat": False}

    assert _patch(client, cap_id, {"in_chat": False}).status_code == 200  # no change
    assert len(_audit(captures_ms, "capture_chat_switch")) == 1

    on = _patch(client, cap_id, {"in_chat": True})
    assert on.json()["recall_state"] == "current"
    assert [p["payload"]["summary"] for p in _recall_points(mock_vector_store)] == ["secret words"]


def test_patch_text_and_switch_off_is_one_sync_and_no_embed(  # E22
    client: TestClient, mock_vector_store, embed_calls, monkeypatch: pytest.MonkeyPatch
):
    from services import capture_recall

    cap_id, _ = _note(client, {"text": "old"})
    embeds = len(embed_calls)
    syncs: list[str] = []
    real = capture_recall.sync_note_recall

    def spy(ms, **kw):
        syncs.append(kw["capture_id"])
        return real(ms, **kw)

    monkeypatch.setattr(capture_recall, "sync_note_recall", spy)

    r = _patch(client, cap_id, {"text": "new", "in_chat": False})

    assert r.status_code == 200
    assert syncs == [cap_id]
    assert len(embed_calls) == embeds
    assert _recall_points(mock_vector_store) == []


def test_patch_in_chat_null_422(client: TestClient):  # E22
    cap_id, _ = _note(client, {"text": "old"})
    assert _patch(client, cap_id, {"in_chat": None}).status_code == 422


def test_saves_write_no_audit_row_and_fire_no_note_captured(  # E17, E18
    client: TestClient, captures_ms: CapturesMemoryMetadataStore, monkeypatch: pytest.MonkeyPatch
):
    import hooks
    from events import Event

    fired: list = []
    monkeypatch.setattr(hooks, "fire", lambda event, *a, **k: fired.append(event))
    monkeypatch.setattr(hooks, "fire_background", lambda event, *a, **k: fired.append(event))

    cap_id, _ = _note(client, {"text": "old secret"})
    assert _patch(client, cap_id, {"text": "new secret"}).status_code == 200

    assert Event.NOTE_CAPTURED not in fired
    assert captures_ms.audit_log == []


def test_patch_cross_user_404(
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    mock_vector_store,
    monkeypatch: pytest.MonkeyPatch,
):  # E8
    alice_h, bob_h = _alice_bob(monkeypatch)
    cap_id, note_id = _note(client, {"text": "alice words"}, headers=alice_h)
    before = _point_snapshot(mock_vector_store)

    r = _patch(client, cap_id, {"text": "bob words", "in_chat": False}, headers=bob_h)

    assert r.status_code == 404
    assert captures_ms.captures[cap_id]["text"] == "alice words"
    assert captures_ms.captures[cap_id]["in_chat"] is True
    assert captures_ms.notes[note_id]["text"] == "alice words"
    assert _point_snapshot(mock_vector_store) == before


def test_patch_refreshes_household_copy_only_if_present(
    client: TestClient, captures_ms: CapturesMemoryMetadataStore, refresh_calls
):
    cap_id, note_id = _note(client, {"text": "old"})
    assert _patch(client, cap_id, {"text": "unshared edit"}).status_code == 200
    assert refresh_calls == []

    _seed_household_copy(captures_ms, note_id)
    # Someone else's row pointing at this note is not ours to refresh.
    _seed_household_copy(captures_ms, note_id, scope="system", user_id="other")

    assert _patch(client, cap_id, {"text": "shared edit"}).status_code == 200

    (call,) = refresh_calls
    assert call["scope"] == "shared"
    assert call["actor"] == "default"
    assert call["src"] == {"note_id": note_id}
    # Its own short transaction, holding the capture row lock again, so
    # refreshes cannot overtake edits.
    assert call["tx_depth"] == 1
    assert call["last_lock"] == cap_id


def test_patch_household_refresh_error_still_200_and_catching_up(
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    from services import projection

    cap_id, note_id = _note(client, {"text": "old"})
    _seed_household_copy(captures_ms, note_id, scope="shared")
    _seed_household_copy(captures_ms, note_id, scope="system")
    tried: list[str] = []

    def boom(src, *, target_scope, actor):
        # As the real refresh fails: the row UPDATE has run, then the upsert raises.
        tried.append(target_scope)
        for row in captures_ms.notes.values():
            if str(row.get("published_from")) == note_id and row["scope"] == target_scope:
                row["text"] = "new"
        raise RuntimeError("qdrant down")

    monkeypatch.setattr(projection, "refresh_note_projection", boom)

    with caplog.at_level(logging.ERROR, logger="services.capture_recall"):
        r = _patch(client, cap_id, {"text": "new"})

    assert r.status_code == 200
    assert r.json()["recall_state"] == "catching_up"
    assert captures_ms.notes[note_id]["text"] == "new"
    assert sorted(tried) == ["shared", "system"]  # one failure does not skip the next
    # The failure must not roll the copies back to the old text.
    copies = [n["text"] for n in captures_ms.notes.values() if n.get("published_from")]
    assert copies == ["new", "new"]
    errors = [m for m in caplog.records if "household refresh failed" in m.getMessage()]
    assert len(errors) == 2 and all(m.levelno == logging.ERROR for m in errors)


def test_patch_clearing_all_words_of_a_photo_note(
    client: TestClient, captures_ms: CapturesMemoryMetadataStore, mock_vector_store
):
    cap_id = client.post("/api/v1/captures", json={}).json()["capture_id"]
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
    up = client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("shot.png", png, "image/png")},
    )
    assert up.status_code == 201
    assert _patch(client, cap_id, {"title": "A photo"}).status_code == 200
    assert len(_recall_points(mock_vector_store)) == 1

    r = _patch(client, cap_id, {"title": None})

    assert r.status_code == 200
    assert r.json()["recall_state"] == "current"
    assert r.json()["capture_type"] == "photo"
    assert captures_ms.notes[r.json()["note_id"]]["text"] == ""
    assert _recall_points(mock_vector_store) == []


@pytest.mark.parametrize("missing", ["link_cleared", "row_gone"])
def test_patch_recreates_a_missing_note_row(
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    mock_vector_store,
    missing: str,
):
    cap_id, note_id = _note(client, {"text": "old"})
    del captures_ms.notes[note_id]
    if missing == "link_cleared":  # ON DELETE SET NULL
        captures_ms.captures[cap_id]["note_id"] = None

    r = _patch(client, cap_id, {"text": "new"})

    assert r.status_code == 200
    assert captures_ms.notes[r.json()["note_id"]]["text"] == "new"
    assert r.json()["note_id"] != note_id


@pytest.mark.parametrize("kind", ["voice", "photo"])
def test_patch_keeps_photo_and_voice_capture_type(
    client: TestClient, captures_ms: CapturesMemoryMetadataStore, kind: str
):
    cap_id = client.post("/api/v1/captures", json={"text": "start"}).json()["capture_id"]
    captures_ms.captures[cap_id]["capture_type"] = kind

    r = _patch(client, cap_id, {"text": "changed"})

    assert r.status_code == 200
    assert r.json()["capture_type"] == kind


def test_updated_at_moves_only_on_content_changes(  # E25
    client: TestClient, captures_ms: CapturesMemoryMetadataStore
):
    from services.captures import mark_recall_due

    from services import capture_recall

    cap_id, _ = _note(client, {"text": "words"})
    stamp = captures_ms.captures[cap_id]["updated_at"]

    assert _patch(client, cap_id, {"in_chat": False}).status_code == 200
    mark_recall_due(captures_ms, user_id="default", capture_id=cap_id)
    assert capture_recall.sweep_recall_catch_up(captures_ms) == 1
    assert captures_ms.captures[cap_id]["updated_at"] == stamp

    assert _patch(client, cap_id, {"text": "other words"}).status_code == 200
    assert captures_ms.captures[cap_id]["updated_at"] > stamp


# ── Delete ──────────────────────────────────────────────────────────────


def test_delete_a_note_removes_it_everywhere(  # E6
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    mock_vector_store,
    capture_media_root,
):
    from services.projection import projection_point_id

    cap_id, note_id = _note(client, {"text": "to be deleted"})
    _seed_household_copy(captures_ms, note_id)
    mock_vector_store.upsert(
        "conversations",
        projection_point_id("conversations", note_id, "shared"),
        [0.0],
        {"summary": "to be deleted"},
    )
    client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("x.jpg", b"x", "image/jpeg")},
    )
    assert list(capture_media_root.rglob("blob.jpg"))

    r = client.delete(f"/api/v1/captures/{cap_id}")

    assert r.status_code == 204
    assert captures_ms.captures == {} and captures_ms.notes == {}
    assert captures_ms.attachments == {}
    assert _recall_points(mock_vector_store) == []
    assert not list(capture_media_root.rglob("blob.jpg"))
    (entry,) = _audit(captures_ms, "capture_delete")
    assert json.loads(entry["result_summary"]) == {"had_note": True}
    assert "deleted" not in entry["input_summary"] + entry["result_summary"]


def test_delete_when_the_point_cannot_be_deleted_503_changes_nothing(  # E7
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    mock_vector_store,
    capture_media_root,
    monkeypatch: pytest.MonkeyPatch,
):
    cap_id, note_id = _note(client, {"text": "stays"})
    client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("x.jpg", b"x", "image/jpeg")},
    )
    _vector_delete_down(mock_vector_store, monkeypatch)

    r = client.delete(f"/api/v1/captures/{cap_id}")

    assert r.status_code == 503
    assert r.json()["detail"] == {"error": "note_delete_unavailable"}
    assert cap_id in captures_ms.captures and note_id in captures_ms.notes
    assert list(capture_media_root.rglob("blob.jpg"))
    assert _audit(captures_ms, "capture_delete") == []


def test_delete_a_note_with_nothing_in_recall_while_vectors_are_down(  # E23
    client: TestClient, mock_vector_store, monkeypatch: pytest.MonkeyPatch
):
    empty = client.post("/api/v1/captures", json={}).json()["capture_id"]
    off, _ = _note(client, {"text": "out of chat"})
    assert _patch(client, off, {"in_chat": False}).status_code == 200
    _vector_delete_down(mock_vector_store, monkeypatch)

    assert client.delete(f"/api/v1/captures/{empty}").status_code == 204
    assert client.delete(f"/api/v1/captures/{off}").status_code == 204


def test_delete_failing_after_the_point_delete_marks_catching_up(  # E23
    captures_ms: CapturesMemoryMetadataStore,
    client: TestClient,
    mock_vector_store,
    monkeypatch: pytest.MonkeyPatch,
):
    from services import capture_recall

    cap_id, note_id = _note(client, {"text": "keep me"})
    real_execute = captures_ms.execute

    def execute(query, params=None):
        if query.startswith("DELETE FROM notes"):
            raise RuntimeError("pg down")
        return real_execute(query, params)

    monkeypatch.setattr(captures_ms, "execute", execute)

    with pytest.raises(RuntimeError, match="pg down"):
        capture_recall.delete_note(captures_ms, user_id="default", capture_id=cap_id)

    assert note_id in captures_ms.notes
    assert captures_ms.captures[cap_id]["recall_state"] == "catching_up"
    assert _recall_points(mock_vector_store) == []

    captures_ms.captures[cap_id]["recall_next_at"] = None
    assert capture_recall.sweep_recall_catch_up(captures_ms) == 1
    assert [p["payload"]["summary"] for p in _recall_points(mock_vector_store)] == ["keep me"]


def test_delete_cross_user_404(
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    mock_vector_store,
    monkeypatch: pytest.MonkeyPatch,
):  # E8
    alice_h, bob_h = _alice_bob(monkeypatch)
    cap_id, note_id = _note(client, {"text": "alice words"}, headers=alice_h)
    before = _point_snapshot(mock_vector_store)

    assert client.delete(f"/api/v1/captures/{cap_id}", headers=bob_h).status_code == 404

    assert cap_id in captures_ms.captures and note_id in captures_ms.notes
    assert _point_snapshot(mock_vector_store) == before


def test_delete_malformed_id_404(client: TestClient):
    assert client.delete("/api/v1/captures/not-a-uuid").status_code == 404


# ── Voice and attachments on a note ─────────────────────────────────────


def _fake_stt(monkeypatch: pytest.MonkeyPatch, output: str = "spoken words") -> None:
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "fake_stt")
    monkeypatch.setenv("STT_MAX_AUDIO_BYTES", "26214400")
    monkeypatch.setenv("FAKE_STT_OUTPUT", output)


def _failing_stt() -> None:
    from ports.speech_to_text import SttUnreachable

    import config as cfg

    class Engine:
        def ping(self) -> bool:
            return True

        def transcribe(self, *a, **k):
            raise SttUnreachable("x")

    cfg._instances["speech_to_text:fake_stt"] = Engine()


def test_upload_schedules_auto_transcribe_for_audio_only(
    client: TestClient, auto_transcribe_calls
):  # E9
    cap_id, _ = _note(client, {"text": "x"})
    client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("x.jpg", b"x", "image/jpeg")},
    )
    assert auto_transcribe_calls == []
    cid = "00000000-0000-4000-8000-00000000ab02"
    att_id = _upload_audio_attachment(client, cap_id, client_attachment_id=cid)
    assert auto_transcribe_calls == [("default", cap_id, att_id)]
    replay = client.post(  # 200 replay: not transcribed again
        f"/api/v1/captures/{cap_id}/attachments",
        files={"file": ("x.webm", b"a", "audio/webm")},
        data={"client_attachment_id": cid},
    )
    assert replay.status_code == 200
    assert len(auto_transcribe_calls) == 1


def test_auto_transcribe_puts_the_transcript_in_recall(  # E10
    client: TestClient, mock_vector_store, real_auto_transcribe, monkeypatch: pytest.MonkeyPatch
):
    _fake_stt(monkeypatch)
    cap_id, _ = _note(client, {"text": "typed"})

    _upload_audio_attachment(client, cap_id)

    (point,) = _recall_points(mock_vector_store)
    assert point["payload"]["summary"] == "typed\n\nspoken words"


def test_auto_transcribe_with_stt_off_keeps_no_transcript(  # E10
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    real_auto_transcribe,
    monkeypatch: pytest.MonkeyPatch,
):
    _pop_stt_adapter()
    monkeypatch.setenv("STT_BACKEND", "none")
    cap_id, _ = _note(client, {"text": "typed"})

    _upload_audio_attachment(client, cap_id)

    assert captures_ms.transcripts == {}


def test_auto_transcribe_failure_keeps_a_failed_row_and_a_retry_updates_it(  # E10
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    mock_vector_store,
    real_auto_transcribe,
    monkeypatch: pytest.MonkeyPatch,
):
    _fake_stt(monkeypatch)
    _failing_stt()
    cap_id, _ = _note(client, {"text": "typed"})

    att_id = _upload_audio_attachment(client, cap_id)

    (row,) = captures_ms.transcripts.values()
    assert (row["transcript_status"], row["error"]) == ("failed", "stt_unreachable")

    _fake_stt(monkeypatch)
    r = client.post(f"/api/v1/captures/{cap_id}/transcribe", json={"attachment_id": att_id})
    assert r.status_code == 200
    (row,) = captures_ms.transcripts.values()
    assert row["transcript_status"] == "complete"
    (point,) = _recall_points(mock_vector_store)  # E12
    assert point["payload"]["summary"] == "typed\n\nspoken words"


def test_auto_and_manual_transcribe_store_one_transcript(  # E19
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    mock_vector_store,
    monkeypatch: pytest.MonkeyPatch,
):
    from models.api_v1 import TranscriptionResult

    from services import captures as capture_svc

    cap_id, _ = _note(client, {"text": "typed"})
    att_id = _upload_audio_attachment(client, cap_id)
    result = TranscriptionResult(
        text="spoken once",
        language=None,
        duration_seconds=None,
        provider="p",
        model="m",
        segments=[],
    )
    raced: list[bool] = []

    def stt(*_a, **_k):
        if not raced:  # the other run lands while this one is still in the engine
            raced.append(True)
            capture_svc.transcribe_attachment(
                captures_ms, user_id="default", capture_id=cap_id, attachment_id=att_id
            )
        return result

    monkeypatch.setattr(capture_svc, "transcribe_blob", stt)

    r = client.post(f"/api/v1/captures/{cap_id}/transcribe", json={"attachment_id": att_id})

    assert r.status_code == 200
    assert [t["transcript_status"] for t in captures_ms.transcripts.values()] == ["complete"]
    (point,) = _recall_points(mock_vector_store)
    assert point["payload"]["summary"].count("spoken once") == 1


def test_a_late_failure_does_not_overwrite_a_finished_transcript(  # E19
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    monkeypatch: pytest.MonkeyPatch,
):
    from models.api_v1 import TranscriptionResult
    from services.speech_to_text import SttProcessingError

    from services import captures as capture_svc

    cap_id, _ = _note(client, {"text": "typed"})
    att_id = _upload_audio_attachment(client, cap_id)
    raced: list[bool] = []

    def stt(*_a, **_k):
        if raced:
            return TranscriptionResult(
                text="spoken once",
                language=None,
                duration_seconds=None,
                provider="p",
                model="m",
                segments=[],
            )
        raced.append(True)
        capture_svc.transcribe_attachment(  # the other run succeeds first
            captures_ms, user_id="default", capture_id=cap_id, attachment_id=att_id
        )
        raise SttProcessingError("then this one times out")

    monkeypatch.setattr(capture_svc, "transcribe_blob", stt)

    r = client.post(f"/api/v1/captures/{cap_id}/transcribe", json={"attachment_id": att_id})

    assert r.status_code == 503
    (row,) = captures_ms.transcripts.values()
    assert (row["transcript_status"], row["transcript_text"]) == ("complete", "spoken once")


def test_deleting_a_recording_removes_its_transcript_from_recall(  # E11
    client: TestClient, captures_ms: CapturesMemoryMetadataStore, mock_vector_store
):
    cap_id, _ = _note(client, {"text": "typed"})
    aid = _inject_audio_attachment(captures_ms, cap_id)
    _inject_transcript(captures_ms, cap_id=cap_id, att_id=aid, text="said hello")
    assert _patch(client, cap_id, {"text": "typed more"}).status_code == 200
    assert "said hello" in _recall_points(mock_vector_store)[0]["payload"]["summary"]
    # The real FK cascades the transcript; the fake does not, so drop it here.
    captures_ms.transcripts.clear()

    r = client.delete(f"/api/v1/captures/{cap_id}/attachments/{aid}")

    assert r.status_code == 204
    (point,) = _recall_points(mock_vector_store)
    assert point["payload"]["summary"] == "typed more"


# ── Retired index route ─────────────────────────────────────────────────


def test_index_is_retired_409(client: TestClient):  # E13
    cap_id, _ = _note(client, {"text": "x"})
    r = client.post(f"/api/v1/captures/{cap_id}/index")
    assert r.status_code == 409
    assert r.json()["detail"]["error"] == "capture_indexed"


def test_index_switches_a_legacy_pending_row_into_chat(  # E21
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    mock_vector_store,
    monkeypatch: pytest.MonkeyPatch,
):
    import hooks
    from events import Event

    fired: list = []
    monkeypatch.setattr(hooks, "fire", lambda event, *a, **k: fired.append(event))
    cap_id = client.post("/api/v1/captures", json={}).json()["capture_id"]
    # As an older image writes it: pending, new columns at their defaults.
    captures_ms.captures[cap_id].update(status="pending", text="from the old app")

    r = client.post(f"/api/v1/captures/{cap_id}/index")

    assert r.status_code == 200
    assert (r.json()["status"], r.json()["in_chat"]) == ("indexed", True)
    assert r.json()["recall_state"] == "current"
    (point,) = _recall_points(mock_vector_store)
    assert point["payload"]["summary"] == "from the old app"
    assert Event.NOTE_CAPTURED not in fired


def test_index_cross_user_404(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    alice_h, bob_h = _alice_bob(monkeypatch)
    cap_id, _ = _note(client, {"text": "a"}, headers=alice_h)
    assert client.post(f"/api/v1/captures/{cap_id}/index", headers=bob_h).status_code == 404


def test_index_malformed_capture_id_404(client: TestClient):
    assert client.post("/api/v1/captures/not-a-uuid/index").status_code == 404


# ── Older notes ─────────────────────────────────────────────────────────


def test_older_notes_offer_routes(
    client: TestClient,
    captures_ms: CapturesMemoryMetadataStore,
    mock_vector_store,
    monkeypatch: pytest.MonkeyPatch,
):  # E14, E15, E8
    alice_h, bob_h = _alice_bob(monkeypatch)
    cap_id = client.post("/api/v1/captures", json={}, headers=alice_h).json()["capture_id"]
    # As migration 096 leaves a note that was waiting in the Inbox.
    captures_ms.captures[cap_id].update(text="older", in_chat=False, older_note_offer=True)

    got = client.get("/api/v1/captures/older-notes", headers=alice_h)
    assert (got.status_code, got.json()) == (200, {"count": 1})
    assert client.get("/api/v1/captures/older-notes", headers=bob_h).json() == {"count": 0}
    bob = client.post("/api/v1/captures/older-notes", json={"use_in_chat": True}, headers=bob_h)
    assert bob.json() == {"count": 0}
    assert captures_ms.captures[cap_id]["older_note_offer"] is True
    assert client.post("/api/v1/captures/older-notes", json={}, headers=alice_h).status_code == 422

    used = client.post("/api/v1/captures/older-notes", json={"use_in_chat": True}, headers=alice_h)

    assert (used.status_code, used.json()) == (200, {"count": 1})
    # The background batch ran after the response.
    assert [p["payload"]["summary"] for p in _recall_points(mock_vector_store)] == ["older"]
    assert client.get("/api/v1/captures/older-notes", headers=alice_h).json() == {"count": 0}


# ── Publish guard ───────────────────────────────────────────────────────


def test_publish_guard_refuses_out_of_chat_and_empty_notes(  # E16, E24
    client: TestClient, captures_ms: CapturesMemoryMetadataStore, monkeypatch: pytest.MonkeyPatch
):
    from routes import scope

    published: list[str] = []

    def project(src, *, target_scope, actor):
        published.append(str(src["note_id"]))
        return {"note_id": src["note_id"], "scope": target_scope}

    monkeypatch.setitem(scope._RESOURCE_REGISTRY["notes"], "project", project)
    monkeypatch.setitem(
        scope._RESOURCE_REGISTRY["notes"],
        "fetch",
        lambda pk, user_id: dict(captures_ms.notes[pk]),
    )
    off, off_note = _note(client, {"text": "private"})
    assert _patch(client, off, {"in_chat": False}).status_code == 200
    empty, empty_note = _note(client, {"text": "soon empty"})
    assert _patch(client, empty, {"text": ""}).status_code == 200
    _, ok_note = _note(client, {"text": "fine"})

    r = client.post(f"/api/v1/notes/{off_note}/publish", json={})
    assert (r.status_code, r.json()["detail"]) == (409, {"error": "note_out_of_chat"})
    r = client.post(f"/api/v1/notes/{empty_note}/publish", json={})
    assert (r.status_code, r.json()["detail"]) == (409, {"error": "note_empty"})
    assert client.post(f"/api/v1/notes/{ok_note}/publish", json={}).status_code == 200
    assert published == [ok_note]


# ── Stub routes (501) ───────────────────────────────────────────────────


def test_legacy_post_upload_returns_501(client: TestClient):
    resp = client.post("/api/v1/captures/upload")
    _assert_501(resp)


# ── LUM-1102: links saved in notes ───────────────────────────────────


def test_detail_and_list_carry_the_link_fields_and_never_page_text(client):
    """The detail has ``links`` and ``links_pending``; the list has the first-link fields."""
    created = client.post("/api/v1/captures", json={"text": "plain"}).json()
    detail = client.get(f"/api/v1/captures/{created['capture_id']}").json()
    assert detail["links"] == [] and detail["links_pending"] is False
    row = client.get("/api/v1/captures").json()["captures"][0]
    assert row["link_page_title"] is None and row["link_not_read"] is False
    assert "page_text" not in repr(detail)


def test_links_read_route_answers_404_429_and_503(client, monkeypatch):
    import routes.api_v1.captures as caps
    from services.privacy_mode import PrivacyLevelUnreadable

    from services import note_links as nl

    cap, link = str(uuid.uuid4()), str(uuid.uuid4())
    url = f"/api/v1/captures/{cap}/links/{link}/read"
    # an unknown note and link are 404s with their own codes
    r = client.post(url)
    assert r.status_code == 404 and r.json()["detail"] == {"error": "capture_not_found"}

    monkeypatch.setattr(nl, "request_read", lambda *a, **k: "queued")
    assert client.post(url).json() == {"status": "queued"}
    assert client.post(url).status_code == 202

    def unreadable(*a, **k):
        raise PrivacyLevelUnreadable("RuntimeError")

    monkeypatch.setattr(nl, "request_read", unreadable)
    r = client.post(url)
    assert r.status_code == 503 and r.json()["detail"] == {"error": "note_links_unavailable"}

    monkeypatch.setattr(nl, "request_read", lambda *a, **k: "nothing_to_read")
    caps._link_read_limiter._store.clear()
    codes = [client.post(url).status_code for _ in range(12)]
    assert codes[:10] == [202] * 10 and codes[10:] == [429, 429]
    assert client.post(url).json()["detail"] == {"error": "rate_limited"}
    caps._link_read_limiter._store.clear()


def test_create_and_patch_schedule_but_never_fail_on_a_schedule_error(client, monkeypatch):
    from services import note_links as nl

    calls = []
    monkeypatch.setattr(nl, "schedule_link_read", lambda *a, **k: calls.append(k["capture_id"]))
    created = client.post("/api/v1/captures", json={"text": "a https://example.org/x"})
    assert created.status_code == 201
    cap = created.json()["capture_id"]
    assert client.patch(f"/api/v1/captures/{cap}", json={"text": "b"}).status_code == 200
    assert calls == [cap, cap]

    def boom(*a, **k):
        raise RuntimeError("queue down")

    monkeypatch.setattr(nl, "schedule_link_read", boom)
    assert client.post("/api/v1/captures", json={"text": "c"}).status_code == 201
    assert client.patch(f"/api/v1/captures/{cap}", json={"text": "d"}).status_code == 200
