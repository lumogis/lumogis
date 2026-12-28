# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-31: the graph service requires sign-in whatever ``AUTH_ENABLED`` says.

The rest of this lane runs with ``auth._env_switch_for_tests`` set (conftest); these
tests take it away again.
"""

import auth
import pytest


@pytest.fixture(params=["false", "", " FALSE ", None])
def client(request, app_with_lifespan, monkeypatch):
    monkeypatch.setattr(auth, "_env_switch_for_tests", False)
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    if request.param is None:
        monkeypatch.delenv("AUTH_ENABLED", raising=False)
    else:
        monkeypatch.setenv("AUTH_ENABLED", request.param)
    with app_with_lifespan as c:
        yield c


def test_nothing_answers_without_a_token(client):
    for method, path in (
        ("GET", "/kg/settings"),
        ("POST", "/kg/trigger-weekly"),
        ("POST", "/graph/backfill"),
        ("POST", "/mcp/"),
    ):
        assert client.request(method, path, json={}).status_code == 401, path


def test_health_stays_open(client):
    assert client.get("/health").status_code != 401


def test_without_auth_secret_a_token_is_refused_not_trusted(client, monkeypatch):
    monkeypatch.delenv("AUTH_SECRET", raising=False)
    response = client.get("/kg/settings", headers={"Authorization": "Bearer x.y.z"})
    assert response.status_code == 401
