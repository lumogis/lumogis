# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1017 — ``GET /api/v1/ingest/limits``: one answer for both file pickers."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import config

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKSPACE_PATH", str(tmp_path / "workspace"))
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(tmp_path / "uploads"))
    monkeypatch.setenv("EXTRACTOR_OCR_ENABLED", "true")
    import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def auth(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "ingest-limits-test-secret-do-not-use")
    from auth import mint_access_token

    return {"Authorization": f"Bearer {mint_access_token('alice-limits', 'user')}"}


def test_limits_when_signed_in_then_documents_exclude_images_and_match_the_registry(client, auth):
    body = client.get("/api/v1/ingest/limits", headers=auth).json()
    registry = set(config.get_extractors())
    assert body["document_extensions"] == sorted(registry - IMAGE_SUFFIXES)
    assert IMAGE_SUFFIXES.isdisjoint(body["document_extensions"])
    assert ".pdf" in body["document_extensions"] and ".txt" in body["document_extensions"]
    assert body["image_extensions"] == [".jpg", ".jpeg", ".png", ".webp"]
    assert body["image_mime_types"] == ["image/jpeg", "image/png", "image/webp"]
    assert body["max_image_pixels"] == 40_000_000
    assert body["max_attachments_per_message"] == 10


def test_limits_when_ocr_enabled_then_ocr_enabled_true(client, auth):
    assert client.get("/api/v1/ingest/limits", headers=auth).json()["ocr_enabled"] is True


def test_limits_when_ocr_disabled_then_ocr_enabled_false_and_images_not_registered(
    monkeypatch, tmp_path, auth
):
    monkeypatch.setenv("WORKSPACE_PATH", str(tmp_path / "workspace"))
    monkeypatch.setenv("LUMOGIS_UPLOADS_PATH", str(tmp_path / "uploads"))
    monkeypatch.setenv("EXTRACTOR_OCR_ENABLED", "false")
    config._instances.pop("extractors", None)
    import main

    with TestClient(main.app) as c:
        body = c.get("/api/v1/ingest/limits", headers=auth).json()
    assert body["ocr_enabled"] is False
    assert IMAGE_SUFFIXES.isdisjoint(body["document_extensions"])


def test_limits_when_env_set_then_numbers_follow(client, auth, monkeypatch):
    monkeypatch.setenv("LUMOGIS_INBOX_MAX_FILE_MB", "7")
    monkeypatch.setenv("LUMOGIS_CHAT_ATTACHMENT_MAX_IMAGE_MB", "3")
    monkeypatch.setenv("LUMOGIS_CHAT_ATTACHMENT_OCR_MAX_PAGES", "5")
    body = client.get("/api/v1/ingest/limits", headers=auth).json()
    assert body["max_file_bytes"] == 7 * 1024 * 1024
    assert body["max_image_bytes"] == 3 * 1024 * 1024
    assert body["chat_ocr_max_pages"] == 5


def test_limits_when_not_signed_in_then_401(client, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "ingest-limits-test-secret-do-not-use")
    assert client.get("/api/v1/ingest/limits").status_code == 401
