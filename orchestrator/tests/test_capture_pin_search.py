# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Pinned notes and the notes search at the API (LUM-977 step 3).

In-memory capture store. What Postgres really matches, orders and stamps is in
``tests/integration/test_capture_notes_search_live.py``.
"""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient
from models.api_v1 import CapturePatchRequest
from tests.captures_memory_store import CapturesMemoryMetadataStore

import config
from services import captures

ME = "default"


@pytest.fixture
def ms() -> CapturesMemoryMetadataStore:
    store = CapturesMemoryMetadataStore()
    config._instances["metadata_store"] = store
    return store


@pytest.fixture
def client(ms, tmp_path, monkeypatch: pytest.MonkeyPatch):
    import main
    import services.media_storage as mst

    monkeypatch.setattr(mst, "_CAPTURE_MEDIA_ROOT", tmp_path.resolve())
    with TestClient(main.app) as c:
        yield c


def _note(client: TestClient, text: str) -> str:
    return client.post("/api/v1/captures", json={"text": text}).json()["capture_id"]


def _patch(client: TestClient, cap_id: str, **fields):
    return client.patch(f"/api/v1/captures/{cap_id}", json=fields)


def test_A1_pin_on_and_A2_off(client, ms):
    cap_id = _note(client, "milk")
    assert client.get(f"/api/v1/captures/{cap_id}").json()["pinned"] is False

    r = _patch(client, cap_id, pinned=True)
    assert r.status_code == 200
    assert r.json()["pinned"] is True
    assert r.json()["recall_state"] == "current"
    assert client.get(f"/api/v1/captures/{cap_id}").json()["pinned"] is True

    assert _patch(client, cap_id, pinned=False).json()["pinned"] is False
    assert ms.captures[cap_id]["pinned_at"] is None


def test_A3_pin_null_is_rejected(client):
    cap_id = _note(client, "milk")
    assert _patch(client, cap_id, pinned=None).status_code == 422


def test_A4_pinning_twice_keeps_the_first_time(client, ms):
    cap_id = _note(client, "milk")
    _patch(client, cap_id, pinned=True)
    first = ms.captures[cap_id]["pinned_at"]
    assert first is not None
    _patch(client, cap_id, pinned=True)
    assert ms.captures[cap_id]["pinned_at"] == first


def test_a_pin_only_save_does_not_make_recall_due(client, ms):
    cap_id = _note(client, "milk")
    captures.patch_capture(ms, user_id=ME, capture_id=cap_id, body=CapturePatchRequest(pinned=True))
    assert ms.captures[cap_id]["recall_state"] == "current"


def test_A5_a_tick_still_resyncs_recall_and_A6_recall_keeps_ticks(client, ms):
    cap_id = _note(client, "- [ ] milk\n- [ ] eggs")
    assert ms.captures[cap_id]["recall_state"] == "current"

    captures.patch_capture(
        ms,
        user_id=ME,
        capture_id=cap_id,
        body=CapturePatchRequest(text="- [x] milk\n- [ ] eggs"),
    )

    assert ms.captures[cap_id]["recall_state"] == "catching_up"
    detail = captures.get_capture(ms, user_id=ME, capture_id=cap_id)
    assert "- [x] milk" in captures.capture_recall_text(detail).splitlines()


def test_A10_list_items_carry_pinned_and_pinned_comes_first(client):
    older = _note(client, "older")
    newer = _note(client, "newer")
    _patch(client, older, pinned=True)
    rows = client.get("/api/v1/captures").json()["captures"]
    assert [(r["id"], r["pinned"]) for r in rows] == [(older, True), (newer, False)]


def test_search_returns_only_matches_and_counts_them(client):
    hit = _note(client, "Buy oat milk")
    _note(client, "Buy bread")
    data = client.get("/api/v1/captures", params={"q": "  MIL "}).json()
    assert data["total"] == 1
    assert [r["id"] for r in data["captures"]] == [hit]


@pytest.mark.parametrize("q", [" a ", "", "   ", "a\x00", "\x00\x00"])
def test_A11_a_short_query_is_refused(client, q):
    r = client.get("/api/v1/captures", params={"q": q})
    assert r.status_code == 422
    assert r.json()["detail"] == {"error": "query_too_short"}


def test_A11_a_long_query_is_refused_and_nul_is_dropped(client):
    assert client.get("/api/v1/captures", params={"q": "m" * 201}).status_code == 422
    assert client.get("/api/v1/captures", params={"q": "m" * 200}).status_code == 200
    hit = _note(client, "milk")
    r = client.get("/api/v1/captures", params={"q": "mi\x00lk"})
    assert r.status_code == 200
    assert [row["id"] for row in r.json()["captures"]] == [hit]


def _touches(ms: CapturesMemoryMetadataStore, monkeypatch, *, fail: bool = False) -> list[str]:
    """Record (or, as a dropped connection would, raise on) the edit-time statement."""
    seen: list[str] = []
    real = ms.execute

    def execute(query, params=None):
        if " ".join(query.split()).startswith("UPDATE captures SET updated_at = now()"):
            seen.append(str(params[0]))
            if fail:
                raise ConnectionError("postgres went away")
        return real(query, params)

    monkeypatch.setattr(ms, "execute", execute)
    return seen


def _upload(client: TestClient, cap_id: str):
    return client.post(
        f"/api/v1/captures/{cap_id}/attachments",
        data={"client_attachment_id": "00000000-0000-4000-8000-00000000ab12"},
        files={"file": ("a.jpg", b"bytes", "image/jpeg")},
    )


def test_A12_a_new_upload_and_a_delete_move_the_edit_time_a_replay_does_not(
    client, ms, monkeypatch
):
    cap_id = _note(client, "x")
    seen = _touches(ms, monkeypatch)

    first = _upload(client, cap_id)
    assert first.status_code == 201
    assert seen == [cap_id]

    assert _upload(client, cap_id).status_code == 200
    assert seen == [cap_id]

    attachment_id = first.json()["id"]
    assert client.delete(f"/api/v1/captures/{cap_id}/attachments/{attachment_id}").is_success
    assert seen == [cap_id, cap_id]


def test_an_upload_still_succeeds_when_the_edit_time_cannot_move(client, ms, monkeypatch, caplog):
    cap_id = _note(client, "x")
    seen = _touches(ms, monkeypatch, fail=True)
    with caplog.at_level(logging.WARNING, logger="services.captures"):
        assert _upload(client, cap_id).status_code == 201
    assert seen == [cap_id]
    assert len(ms.attachments) == 1
    assert cap_id in caplog.text
