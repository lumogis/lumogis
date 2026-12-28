# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/admin/web-search`` — status, Turn on and Turn off (LUM-56)."""

from __future__ import annotations

import pytest
from csrf import require_same_origin
from fastapi.testclient import TestClient
from tests.test_privacy_mode import PrivacyFakeStore
from tests.test_web_search_service import web_privacy  # noqa: F401 - fixture
from tests.test_web_search_toggle import Install

import config
from services import web_search_toggle

BASE = "/api/v1/admin/web-search"


class CombinedStore(PrivacyFakeStore):
    """Privacy rows and the toggle's ``app_settings`` record in one fake."""

    def fetch_all(self, query, params=None):
        wanted = set(params[0]) if params else set()
        return [{"key": k, "value": v} for k, v in self.app_settings.items() if k in wanted]


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def inst(tmp_path, monkeypatch) -> Install:
    i = Install(tmp_path, monkeypatch)
    store = CombinedStore()
    store.app_settings["privacy_mode"] = "allow_lookups"
    monkeypatch.setitem(config._instances, "metadata_store", store)
    i.store = store
    i.cstore = store
    return i


@pytest.fixture
def run_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(web_search_toggle, "run", lambda op, **_k: calls.append(op))
    return calls


def _hdr(monkeypatch, role: str = "admin") -> dict[str, str]:
    monkeypatch.setenv("AUTH_SECRET", "test-web-search-toggle-secret-do-not-use")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    from auth import mint_access_token

    user = "admin-1" if role == "admin" else "bob"
    return {"Authorization": f"Bearer {mint_access_token(user, role)}"}


@pytest.mark.parametrize("path", ["/enable", "/disable"])
def test_anonymous_gets_401(client, monkeypatch, path):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-web-search-toggle-401")
    assert client.post(BASE + path, json={}).status_code == 401
    assert client.get(BASE).status_code == 401


@pytest.mark.parametrize("path", ["/enable", "/disable"])
def test_member_gets_403(client, monkeypatch, path):
    assert client.post(BASE + path, json={}, headers=_hdr(monkeypatch, "user")).status_code == 403
    assert client.get(BASE, headers=_hdr(monkeypatch, "user")).status_code == 403


@pytest.mark.parametrize("path", ["/enable", "/disable"])
def test_both_write_routes_depend_on_require_same_origin(client, path):
    from routes.api_v1 import admin_web_search

    route = next(r for r in admin_web_search.router.routes if r.path == BASE + path)
    assert require_same_origin in {d.call for d in route.dependant.dependencies}


def test_enable_confirmed_is_202_and_runs_start(client, monkeypatch, inst, run_calls):
    r = client.post(BASE + "/enable", json={"confirm": True}, headers=_hdr(monkeypatch))
    assert r.status_code == 202 and r.json() == {"state": "starting"}
    assert run_calls == ["start"]
    assert "WEB_SEARCH_SEARXNG_URL=http://searxng:8080" in inst.env_text()


def test_enable_without_confirm_is_409_needs_confirmation(client, monkeypatch, inst, run_calls):
    hdr = _hdr(monkeypatch)
    for body in ({}, {"confirm": False}):
        r = client.post(BASE + "/enable", json=body, headers=hdr)
        assert r.status_code == 409 and r.json() == {"detail": "needs_confirmation"}
    assert run_calls == [] and "WEB_SEARCH" not in inst.env_text()


@pytest.mark.parametrize(
    "body", [{"confirm": "yes"}, {"confirm": 1}, {"x": 1}, {"confirm": True, "x": 1}]
)
def test_enable_rejects_bad_bodies_with_422(client, monkeypatch, inst, run_calls, body):
    assert client.post(BASE + "/enable", json=body, headers=_hdr(monkeypatch)).status_code == 422
    assert run_calls == []


def test_enable_on_a_checkout_and_old_compose_are_blocked(client, monkeypatch, inst, run_calls):
    hdr = _hdr(monkeypatch)
    inst.compose.write_text("services: {}\n")
    r = client.post(BASE + "/enable", json={"confirm": True}, headers=hdr)
    assert r.status_code == 409 and r.json() == {"detail": "blocked", "block": "checkout"}
    inst.compose.write_text(
        "# lumogis-compose: 0123456789abcdef\nservices:\n  core:\n    image: x\n"
    )
    r = client.post(BASE + "/enable", json={"confirm": True}, headers=hdr)
    assert r.json() == {"detail": "blocked", "block": "compose_too_old"}


def test_stack_control_down_and_env_unwritable_block(client, monkeypatch, inst, run_calls):
    from services import graph_toggle
    from services import host_env

    hdr = _hdr(monkeypatch)
    monkeypatch.setattr(graph_toggle, "stack_control_reachable", lambda: False)
    r = client.post(BASE + "/enable", json={"confirm": True}, headers=hdr)
    assert r.json() == {"detail": "blocked", "block": "stack_control_unreachable"}
    monkeypatch.setattr(graph_toggle, "stack_control_reachable", lambda: True)
    monkeypatch.setattr(host_env, "writable", lambda path=None: False)
    r = client.post(BASE + "/enable", json={"confirm": True}, headers=hdr)
    assert r.json() == {"detail": "blocked", "block": "env_unwritable"}


def test_busy_during_a_graph_change_before_env_is_touched(client, monkeypatch, inst, run_calls):
    from datetime import datetime
    from datetime import timezone

    inst.cstore.app_settings["graph_toggle_op"] = "start"
    inst.cstore.app_settings["graph_toggle_started_at"] = datetime.now(timezone.utc).isoformat()
    r = client.post(BASE + "/enable", json={"confirm": True}, headers=_hdr(monkeypatch))
    assert r.status_code == 409 and r.json() == {"detail": "busy"}
    assert inst.env_text() == "A=1\nCOMPOSE_PROFILES=stt\n" and run_calls == []


def test_second_enable_is_busy_and_disable_when_off_is_blocked(
    client, monkeypatch, inst, run_calls
):
    hdr = _hdr(monkeypatch)
    assert client.post(BASE + "/disable", headers=hdr).json() == {
        "detail": "blocked",
        "block": "already_off",
    }
    assert client.post(BASE + "/enable", json={"confirm": True}, headers=hdr).status_code == 202
    r = client.post(BASE + "/enable", json={"confirm": True}, headers=hdr)
    assert r.status_code == 409 and r.json() == {"detail": "busy"}
    assert run_calls == ["start"]


def test_disable_when_on_is_202(client, monkeypatch, inst, run_calls):
    class P:
        def healthy(self):
            return True

    monkeypatch.setattr(config, "get_web_search_provider", lambda: P())
    r = client.post(BASE + "/disable", headers=_hdr(monkeypatch))
    assert r.status_code == 202 and r.json() == {"state": "stopping"}
    assert run_calls == ["stop"]


def test_stack_control_busy_is_recorded_as_failure_code(client, monkeypatch, inst):
    from tests.test_graph_toggle import FakeResponse

    from services import compose_toggle

    hdr = _hdr(monkeypatch)
    monkeypatch.setattr(
        compose_toggle.stack_control,
        "post",
        lambda path, *, json=None, timeout: FakeResponse(200, {"ok": False, "code": "busy"}),
    )
    assert client.post(BASE + "/enable", json={"confirm": True}, headers=hdr).status_code == 202
    body = client.get(BASE, headers=hdr).json()
    assert body["state"] == "start_failed" and body["failed_code"] == "busy"
    assert body["turn_on"]["available"] is True


@pytest.mark.parametrize(
    "household,expected",
    [(None, False), ("local_only", False), ("allow_lookups", True), ("allow_cloud", True)],
)
def test_status_household_level_allows(client, monkeypatch, inst, household, expected):
    if household is None:
        inst.cstore.app_settings.pop("privacy_mode", None)
    else:
        inst.cstore.app_settings["privacy_mode"] = household
    body = client.get(BASE, headers=_hdr(monkeypatch)).json()
    assert body["household_level_allows"] is expected
    assert set(body) == {
        "state",
        "install_kind",
        "turn_on",
        "turn_off",
        "failed_code",
        "config_written",
        "household_level_allows",
    }


def test_status_household_level_ignores_the_admins_own_choice(client, monkeypatch, inst):
    inst.cstore.app_settings["privacy_mode"] = "allow_lookups"
    inst.cstore.privacy_user["admin-1"] = "local_only"
    assert client.get(BASE, headers=_hdr(monkeypatch)).json()["household_level_allows"] is True


def test_status_fails_closed_when_the_level_cannot_be_read(client, monkeypatch, inst):
    def boom(query, params=None):
        raise RuntimeError("db down")

    monkeypatch.setattr(inst.cstore, "fetch_one", boom)
    r = client.get(BASE, headers=_hdr(monkeypatch))
    assert r.status_code == 200 and r.json()["household_level_allows"] is False
