# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-31: sign-in is always required; no environment value switches it off.

The rest of the unit lane runs with ``auth._env_switch_for_tests`` set (conftest),
so every test here takes the seam away again: this file is the product's behaviour.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import auth
import main
import pytest
from fastapi.testclient import TestClient
from tests._route_walk import _iter_api_routes

pytest_plugins = ("tests.test_auth_phase1",)

_ORCHESTRATOR = Path(auth.__file__).resolve().parent
_REPO = _ORCHESTRATOR.parent
_FOREIGN = {"Host": "evil.example", "Origin": "http://evil.example"}


@pytest.fixture(autouse=True)
def _product_behaviour(monkeypatch):
    monkeypatch.setattr(auth, "_env_switch_for_tests", False)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("AUTH_SECRET", "a-real-access-secret-for-this-test")


@pytest.fixture
def client(users_store):
    # No lifespan: the middleware decides before any handler or store is needed.
    return TestClient(main.app, raise_server_exceptions=False)


@pytest.mark.parametrize("value", ["false", "0", "", " FALSE ", "no", "off", "true", None])
def test_no_environment_value_switches_sign_in_off(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("AUTH_ENABLED")
    else:
        monkeypatch.setenv("AUTH_ENABLED", value)
    assert auth.auth_enabled() is True


def test_nothing_outside_test_code_sets_the_seam():
    """The seam must stay out of reach of settings, plugins and scripts."""
    pattern = re.compile(r"_env_switch_for_tests")
    hits = []
    for root in (_ORCHESTRATOR, _REPO / "services", _REPO / "clients", _REPO / "scripts"):
        for path in root.rglob("*.py"):
            rel = path.relative_to(_REPO)
            if {"tests", "node_modules", ".venv"} & set(rel.parts) or path.name == "conftest.py":
                continue
            if pattern.search(path.read_text(encoding="utf-8", errors="ignore")):
                hits.append(str(rel))
    assert sorted(hits) == ["orchestrator/auth.py", "services/lumogis-graph/auth.py"]
    for rel in hits:
        text = (_REPO / rel).read_text(encoding="utf-8")
        assignments = re.findall(r"^\s*_env_switch_for_tests\b[^\n]*=[^\n]*$", text, re.M)
        assert assignments == ["_env_switch_for_tests: bool = False"], rel


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/auth/me"),
        ("GET", "/api/v1/me/mcp-tokens"),
        ("POST", "/api/v1/me/mcp-tokens"),
        ("GET", "/api/v1/admin/users"),
        ("POST", "/backup"),
        ("POST", "/settings/restart"),
        ("POST", "/kg/trigger-weekly"),
        ("POST", "/api/v1/auth/refresh"),
        ("POST", "/api/v1/setup/claim"),
        ("POST", "/mcp/"),
    ],
)
def test_another_website_gets_nothing(client, method, path):
    """Audit finding ID-003: these answered as admin while sign-in could be off."""
    response = client.request(method, path, headers=_FOREIGN, json={})
    assert response.status_code in (401, 403), response.text


def test_every_route_outside_the_bypass_list_needs_a_credential(client):
    """Also the check for routes added later, such as new speaker or webhook paths."""
    checked = 0
    open_routes = []
    for route in _iter_api_routes(main.app):
        path = re.sub(r"\{[^}]+\}", "x", route.path)
        if auth._path_is_bypassed(path):
            continue
        for method in sorted(route.methods or ()):
            checked += 1
            if client.request(method, path).status_code != 401:
                open_routes.append(f"{method} {route.path}")
    assert checked > 300  # an empty walk would pass without looking
    assert open_routes == []


def test_the_legacy_mcp_token_is_refused(client, monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "shared-secret")
    response = client.post("/mcp/", headers={"Authorization": "Bearer shared-secret"}, json={})
    assert response.status_code == 401


# --- what the log tells an install that ran without sign-in ---------------------


def _retired_warnings(caplog) -> str:
    caplog.set_level(logging.WARNING, logger="main")
    main._warn_retired_sign_in_off()
    return "\n".join(r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)


def test_ignored_settings_are_named_without_their_values(monkeypatch, caplog):
    for name in ("MCP_AUTH_TOKEN", "EMAIL_IMAP_USERNAME", "NTFY_TOKEN", "OPENAI_API_KEY"):
        monkeypatch.setenv(name, "value-that-must-not-be-logged")
    text = _retired_warnings(caplog)
    for name in (
        "AUTH_ENABLED",
        "MCP_AUTH_TOKEN",
        "EMAIL_IMAP_USERNAME",
        "NTFY_TOKEN",
        "OPENAI_API_KEY",
    ):
        assert name in text
    assert "PAPERLESS_TOKEN" not in text  # not set, not mentioned
    assert "value-that-must-not-be-logged" not in text


def test_no_warning_where_sign_in_was_already_on(monkeypatch, caplog):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("MCP_AUTH_TOKEN", "x")
    assert _retired_warnings(caplog) == ""


# --- nobody is left without an admin ---------------------------------------------


@pytest.fixture
def boot_gate(monkeypatch, auth_env):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.delenv(
        "_LUMOGIS_TEST_SKIP_AUTH_CONSISTENCY_DO_NOT_SET_IN_PRODUCTION", raising=False
    )
    return main._enforce_auth_consistency


def test_a_missing_enabled_admin_is_reported_with_the_way_back(users_store, boot_gate, caplog):
    import services.users as users_svc

    users_svc.create_user("a@home.lan", "verylongpassword12", "user")
    caplog.set_level(logging.WARNING, logger="main")
    boot_gate()
    assert "--make-admin" in caplog.text


def test_an_enabled_admin_is_not_reported(users_store, boot_gate, caplog):
    import services.users as users_svc

    users_svc.create_user("a@home.lan", "verylongpassword12", "admin")
    caplog.set_level(logging.WARNING, logger="main")
    boot_gate()
    assert "--make-admin" not in caplog.text


@pytest.mark.parametrize("make_admin", [True, False])
def test_reset_password_make_admin(users_store, make_admin):
    import services.users as users_svc
    from scripts.reset_password import main as reset_main

    user = users_svc.create_user("a@home.lan", "verylongpassword12", "user")
    users_svc.set_disabled(user.id, True)
    argv = ["--email", "a@home.lan", "--password", "anotherpassword12"]
    assert reset_main(argv + (["--make-admin"] if make_admin else [])) == 0
    after = users_svc.get_user_by_id(user.id)
    assert (after.role, after.disabled) == (("admin", False) if make_admin else ("user", True))
    signed_in = users_svc.verify_credentials("a@home.lan", "anotherpassword12")
    assert (signed_in is not None) is make_admin


def test_reset_password_takes_the_account_from_whoever_made_it(users_store, monkeypatch):
    """The invites, push subscriptions and address of the previous owner end too."""
    import services.users as users_svc
    from scripts.reset_password import main as reset_main

    seen = {}
    real = users_svc.revoke_credentials_in_transaction

    def spy(ms, user_id, **kwargs):
        seen.update(kwargs)
        return real(ms, user_id, **{**kwargs, "revoke_invites": False, "revoke_push": False})

    monkeypatch.setattr(users_svc, "revoke_credentials_in_transaction", spy)
    user = users_svc.create_user("stranger@home.lan", "verylongpassword12", "admin")
    users_svc.create_user("taken@home.lan", "verylongpassword12", "user")
    argv = ["--email", "stranger@home.lan", "--password", "anotherpassword12", "--new-email"]

    assert reset_main(argv + ["taken@home.lan"]) == 2
    assert reset_main(argv + ["not an address"]) == 2
    assert users_svc.verify_credentials("stranger@home.lan", "verylongpassword12") is not None

    assert reset_main(argv[:-1]) == 0  # a forgotten password: the owner's devices stay
    assert (seen["revoke_invites"], seen["revoke_push"]) == (True, False)

    assert reset_main(argv + ["me@home.lan"]) == 0
    assert (seen["revoke_invites"], seen["revoke_push"]) == (True, True)
    assert users_svc.get_user_by_email("stranger@home.lan") is None
    assert users_svc.verify_credentials("me@home.lan", "anotherpassword12").id == user.id


def test_the_old_compose_address_is_not_put_into_invite_links(monkeypatch):
    from services.user_invites import build_invite_url

    monkeypatch.setenv("LUMOGIS_PUBLIC_ORIGIN", "http://localhost")
    assert build_invite_url("tok") == "/invite?token=tok"
    monkeypatch.setenv("LUMOGIS_PUBLIC_ORIGIN", "http://192.168.1.20")
    assert build_invite_url("tok") == "http://192.168.1.20/invite?token=tok"


# --- owner settings that still say "default" -------------------------------------


def test_liveness_survives_a_database_that_is_away(monkeypatch):
    import services.users as users_svc
    from services.ingest import watcher_status

    def down():
        raise RuntimeError("database down")

    monkeypatch.setenv("INBOX_OWNER_USER_ID", "default")
    monkeypatch.setattr(users_svc, "first_admin_id", down)
    assert watcher_status()["inbox_watcher"] == "degraded"


def test_owner_default_means_the_first_admin(users_store, monkeypatch):
    import services.users as users_svc

    import config

    monkeypatch.setenv("INBOX_OWNER_USER_ID", "default")
    monkeypatch.setenv("INGEST_PATHS_OWNER_USER_ID", "default")
    monkeypatch.setattr(users_svc, "first_admin_id", lambda: None)
    assert config.get_inbox_owner_user_id() == ""
    assert config.get_ingest_paths_owner_user_id() == ""
    monkeypatch.setattr(users_svc, "first_admin_id", lambda: "admin-id")
    assert config.get_inbox_owner_user_id() == "admin-id"
    assert config.get_ingest_paths_owner_user_id() == "admin-id"
    monkeypatch.setenv("INGEST_PATHS_OWNER_USER_ID", "someone")
    assert config.get_ingest_paths_owner_user_id() == "someone"
