# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/hidden-names``: the household's names to hide before a question goes online."""

from __future__ import annotations

import logging

import pytest
from auth import UserContext
from authz import require_user
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.test_privacy_mode import PrivacyFakeStore

import config

URL = "/api/v1/hidden-names"
ORIGIN = {"Origin": "http://testserver"}
KIM = UserContext(user_id="kim", is_authenticated=True, role="user")


@pytest.fixture
def store(monkeypatch):
    fake = PrivacyFakeStore()
    monkeypatch.setitem(config._instances, "metadata_store", fake)
    return fake


@pytest.fixture
def client(store, monkeypatch):
    import main

    monkeypatch.setenv("AUTH_ENABLED", "false")
    main.app.dependency_overrides[require_user] = lambda: KIM
    with TestClient(main.app) as c:
        yield c
    main.app.dependency_overrides.pop(require_user, None)


def _put(client, names):
    return client.put(URL, json={"names": names}, headers=ORIGIN)


def test_a_member_reads_and_replaces_the_list(client, store, caplog):
    caplog.set_level(logging.DEBUG)
    assert client.get(URL).json() == {"names": []}
    saved = _put(client, [" Annika ,, Anni, ", "", " , ", "Mia\u200b"])
    assert saved.status_code == 200
    assert saved.json() == {"names": ["Annika, Anni", "Mia"]}
    assert client.get(URL).json() == saved.json()
    assert store.app_settings["hidden_names"] == "Annika, Anni\nMia"
    assert _put(client, ["Bo\nLee"]).json() == {"names": ["Bo Lee"]}
    assert _put(client, []).json() == {"names": []}
    assert store.audit_rows == []
    assert "Annika" not in caplog.text and "Anni" not in caplog.text


def test_lines_that_share_a_name_are_read_back_as_saved(client):
    lines = ["Renate Kohl, Oma", "Ilse Braun, Oma"]
    assert _put(client, lines).json() == {"names": lines}
    assert client.get(URL).json() == {"names": lines}


@pytest.mark.parametrize("names", [["a"] * 201, ["a" * 201], ["ab, " * 60]])
def test_too_much_is_refused_and_nothing_is_saved(client, store, names):
    _put(client, ["Mia"])
    refused = _put(client, names)
    assert refused.status_code == 422
    assert "at most 200 lines" in refused.json()["detail"]["message"]
    assert store.app_settings["hidden_names"] == "Mia"


def test_the_limits_themselves_are_allowed(client):
    assert _put(client, ["a" * 200] * 200).status_code == 200


def test_signed_out_may_neither_read_nor_write(store, monkeypatch):
    import main

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-access-secret")
    monkeypatch.setenv("LUMOGIS_JWT_REFRESH_SECRET", "test-refresh-secret")
    with TestClient(main.app) as c:
        assert c.get(URL).status_code == 401
        assert _put(c, ["Mia"]).status_code == 401
    assert "hidden_names" not in store.app_settings


def test_another_website_cannot_write(store, monkeypatch):
    """A mini app: the real app answers 401 to a request with no Bearer before any route."""
    from routes.api_v1.hidden_names import router

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.delenv("LUMOGIS_PUBLIC_ORIGIN", raising=False)
    mini = FastAPI()
    mini.include_router(router)
    mini.dependency_overrides[require_user] = lambda: KIM
    c = TestClient(mini)
    r = c.put(URL, json={"names": ["Mia"]}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert "hidden_names" not in store.app_settings
    assert _put(c, ["Mia"]).status_code == 200
