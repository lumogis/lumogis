# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/admin/update`` routes (LUM-1088): auth, status mapping, error bodies.

The service is real where the route only maps its answers (the 401/403/422 and
"GitHub raises" cases); it is replaced by a fake that raises the service's own
exceptions where the test is about the mapping.
"""

from __future__ import annotations

import pytest
from csrf import require_same_origin
from fastapi.testclient import TestClient
from models.api_v1 import AdminAppUpdateState
from models.api_v1 import AppUpdateRun

from services import app_update
from services import update_check

BASE = "/api/v1/admin/update"
ROUTES = [("GET", ""), ("GET", "/run"), ("POST", "")]


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


def _hdr(monkeypatch: pytest.MonkeyPatch, role: str = "admin") -> dict[str, str]:
    monkeypatch.setenv("AUTH_SECRET", "test-app-update-secret-do-not-use-0123456789")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    from auth import mint_access_token

    user = "admin-1" if role == "admin" else "bob"
    return {"Authorization": f"Bearer {mint_access_token(user, role)}"}


def _call(client, method, suffix, headers=None, json=None):
    return client.request(method, BASE + suffix, headers=headers, json=json)


@pytest.fixture
def service_calls(monkeypatch):
    """Every route must stop at auth: the service is never reached."""
    calls: list[str] = []
    for name in ("build_state", "read_run", "start"):
        monkeypatch.setattr(app_update, name, lambda *a, _n=name, **k: calls.append(_n))
    return calls


@pytest.mark.parametrize(("method", "suffix"), ROUTES)
def test_anonymous_gets_401(client, monkeypatch, service_calls, method, suffix) -> None:
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-app-update-401-0123456789012345678")
    body = {"target_version": "0.18.0"} if method == "POST" else None
    assert _call(client, method, suffix, json=body).status_code == 401
    assert service_calls == []


@pytest.mark.parametrize(("method", "suffix"), ROUTES)
def test_member_gets_403_and_nothing_reaches_the_service(
    client, monkeypatch, service_calls, method, suffix
) -> None:
    body = {"target_version": "0.18.0"} if method == "POST" else None
    r = _call(client, method, suffix, headers=_hdr(monkeypatch, "user"), json=body)
    assert r.status_code == 403
    assert service_calls == []


def test_post_depends_on_require_same_origin() -> None:
    """Admin calls here use a Bearer token, which the Origin check skips by design, so
    the dependency is checked by introspection (as for the graph toggle, LUM-1003)."""
    from routes.api_v1 import admin_update

    route = next(r for r in admin_update.router.routes if r.path == BASE and "POST" in r.methods)
    assert require_same_origin in {d.call for d in route.dependant.dependencies}


def test_get_state_maps_the_service_answer(client, monkeypatch) -> None:
    hdr = _hdr(monkeypatch)
    state = AdminAppUpdateState(current_version="0.17.0", latest_version="0.18.0", can_update=True)
    monkeypatch.setattr(app_update, "build_state", lambda: state)
    r = client.get(BASE, headers=hdr)
    assert r.status_code == 200
    assert r.json()["can_update"] is True and r.json()["latest_version"] == "0.18.0"


def test_get_state_is_never_5xx_when_github_raises(client, monkeypatch) -> None:
    hdr = _hdr(monkeypatch)

    def boom(repo, timeout):
        raise RuntimeError("github is down")

    monkeypatch.setattr(update_check, "fetch_latest_release", boom)
    r = client.get(BASE, headers=hdr)
    assert r.status_code == 200
    assert r.json()["can_update"] is False and r.json()["refusal"] is None


def test_get_run_returns_the_last_run(client, monkeypatch) -> None:
    hdr = _hdr(monkeypatch)
    run = AppUpdateRun(run_id="0" * 16, phase="starting", target_version="0.18.0", started_at="t")
    monkeypatch.setattr(app_update, "read_run", lambda: run)
    assert client.get(BASE + "/run", headers=hdr).json()["run"]["phase"] == "starting"
    monkeypatch.setattr(app_update, "read_run", lambda: None)
    assert client.get(BASE + "/run", headers=hdr).json() == {"run": None}


def test_post_success_is_202_with_the_run_id_and_the_actor(client, monkeypatch) -> None:
    hdr = _hdr(monkeypatch)
    seen: dict = {}

    def fake_start(target, *, actor):
        seen.update(target=target, actor=actor)
        return "ab" * 8

    monkeypatch.setattr(app_update, "start", fake_start)
    r = client.post(BASE, headers=hdr, json={"target_version": "0.18.0"})
    assert (r.status_code, r.json()) == (202, {"run_id": "ab" * 8})
    assert seen == {"target": "0.18.0", "actor": "admin-1"}


@pytest.mark.parametrize(
    "body",
    [
        {"target_version": "latest"},
        {"target_version": "v0.18.0"},
        {"target_version": "01.2.3"},
        {"target_version": "0.18.0", "extra": 1},
        {},
    ],
)
def test_post_bad_body_is_422_and_never_starts(client, monkeypatch, service_calls, body) -> None:
    assert client.post(BASE, headers=_hdr(monkeypatch), json=body).status_code == 422
    assert service_calls == []


@pytest.mark.parametrize(
    ("exc", "status", "body"),
    [
        (app_update.Refused("auth_off"), 409, {"code": "auth_off"}),
        (app_update.Refused("image_pinned"), 409, {"code": "image_pinned"}),
        (app_update.InProgress(), 409, {"code": "in_progress"}),
        (
            app_update.TargetChanged("0.18.1"),
            409,
            {"code": "target_changed", "latest_version": "0.18.1"},
        ),
        (app_update.LaunchFailed("no_stack_control"), 503, {"code": "no_stack_control"}),
        (
            app_update.LaunchFailed("launch_failed", "image_missing"),
            502,
            {"code": "launch_failed", "detail_code": "image_missing"},
        ),
        (
            app_update.LaunchFailed("launch_failed", "stack_control_outdated"),
            502,
            {"code": "launch_failed", "detail_code": "stack_control_outdated"},
        ),
    ],
)
def test_post_error_bodies_are_app_update_errors(client, monkeypatch, exc, status, body) -> None:
    hdr = _hdr(monkeypatch)

    def fail(target, *, actor):
        raise exc

    monkeypatch.setattr(app_update, "start", fail)
    r = client.post(BASE, headers=hdr, json={"target_version": "0.18.0"})
    assert r.status_code == status
    got = {k: v for k, v in r.json().items() if v is not None}
    assert got == body


def test_openapi_declares_the_error_body_and_the_codes(client) -> None:
    spec = client.get("/openapi.json").json()
    post = spec["paths"][BASE]["post"]
    for code in ("409", "502", "503"):
        assert post["responses"][code]["content"]["application/json"]["schema"]["$ref"].endswith(
            "/AppUpdateError"
        )
