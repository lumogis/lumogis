# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Hard limits, undeclared writes and capped uploads in the Core API (LUM-914).

The feed and page half of the same work is in ``test_outbound_signal_fetch.py``, the
mailbox test's codes in ``test_email_setup_test_route.py``.
"""

from __future__ import annotations

import asyncio
import io

import permissions
import pytest
from fastapi import UploadFile
from tests.test_per_user_connector_permissions import _booted_client
from tests.test_per_user_connector_permissions import _create_user
from tests.test_per_user_connector_permissions import _hdr
from tests.test_per_user_connector_permissions import _stub_capability_registry
from tests.test_per_user_connector_permissions import _stub_registry
from tests.test_per_user_connector_permissions import auth_env  # noqa: F401 — fixture
from tests.test_per_user_connector_permissions import perm_store  # noqa: F401 — fixture

from services import upload_storage

# --- hard limits hold in every mode -----------------------------------------


@pytest.fixture
def mode(monkeypatch):
    monkeypatch.setattr(permissions, "log_action", lambda **k: None)

    def _set(value: str) -> None:
        monkeypatch.setattr(permissions, "get_connector_mode", lambda **k: value)

    return _set


@pytest.mark.parametrize("value", ["ASK", "DO"])
@pytest.mark.parametrize("approved", [False, True])
def test_a_hard_limited_write_is_refused_in_every_mode(value, approved, mode):
    mode(value)
    assert not permissions.check_permission(
        "bank", "financial_transaction", True, user_id="u", approved=approved
    )


def test_do_still_runs_an_ordinary_write_and_any_read(mode):
    mode("DO")
    assert permissions.check_permission("smtp", "email_send", True, user_id="u")
    assert permissions.check_permission("bank", "financial_transaction", False, user_id="u")


# --- and such a connector cannot be put in Do --------------------------------


def _permission_routes(connector: str) -> list[tuple[str, str]]:
    return [
        (f"/api/v1/me/permissions/{connector}", "alice"),
        (f"/api/v1/admin/users/alice/permissions/{connector}", "root"),
        (f"/permissions/{connector}", "root"),
    ]


@pytest.fixture
def household(perm_store, auth_env, monkeypatch):  # noqa: F811
    _create_user(perm_store, user_id="alice", email="a@home.lan", role="user")
    _create_user(perm_store, user_id="root", email="r@home.lan", role="admin")
    _stub_registry(monkeypatch, [])
    _stub_capability_registry(monkeypatch, ["bank"], write_tools=["financial_transaction"])
    with _booted_client() as client:
        yield client


def test_the_speaker_settings_refuse_do_and_save_nothing(household, monkeypatch):
    from services.speaker import settings as speaker_settings

    from services import permission_connectors

    saved: list = []
    monkeypatch.setattr(permission_connectors, "do_mode_refused", lambda c: c == "homeassistant")
    monkeypatch.setattr(speaker_settings, "set_off_limits_entities", saved.append)
    refused = household.put(
        "/api/v1/admin/house/speaker-settings",
        headers=_hdr("root", "admin"),
        json={"operate_mode": "DO", "off_limits_entities": []},
    )
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["error"] == "hard_limited_connector"
    assert saved == []


@pytest.mark.parametrize("path,caller", _permission_routes("capability.bank"))
def test_no_route_puts_a_hard_limited_connector_in_do(path, caller, household):
    role = "admin" if caller == "root" else "user"
    refused = household.put(path, headers=_hdr(caller, role), json={"mode": "DO"})
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["error"] == "hard_limited_connector"
    # A connector an older version left in Do can still be put back.
    assert household.put(path, headers=_hdr(caller, role), json={"mode": "ASK"}).status_code == 200


def test_a_refused_do_leaves_the_scopes_alone(household):
    path = "/api/v1/me/permissions/capability.bank"
    body = {"mode": "DO", "scopes": ["bank:read"]}
    assert household.put(path, headers=_hdr("alice"), json=body).status_code == 403
    assert household.get(path, headers=_hdr("alice")).json()["scopes"] == []
    only_scopes = household.put(path, headers=_hdr("alice"), json={"scopes": ["bank:read"]})
    assert only_scopes.json()["scopes"] == ["bank:read"]


def test_an_ordinary_write_connector_can_still_be_put_in_do(household, monkeypatch):
    _stub_capability_registry(monkeypatch, ["notes"], write_tools=["notes_write"])
    resp = household.put(
        "/api/v1/me/permissions/capability.notes", headers=_hdr("alice"), json={"mode": "DO"}
    )
    assert resp.status_code == 200, resp.text


# --- a tool that does not say whether it writes counts as a write ------------


def test_a_tool_without_is_write_is_a_write():
    from models.capability import CapabilityTool

    raw = {
        "name": "x.y",
        "description": "d",
        "license_mode": "community",
        "input_schema": {},
        "output_schema": {},
    }
    assert CapabilityTool.model_validate(raw).is_write is True
    assert CapabilityTool.model_validate(raw | {"is_write": False}).is_write is False


def test_every_mcp_manifest_tool_says_it_only_reads():
    from mcp_server import MCP_TOOLS_FOR_MANIFEST

    assert all(t.is_write is False for t in MCP_TOOLS_FOR_MANIFEST)


# --- uploads stop at the limit -----------------------------------------------


class _CountingFile(io.BytesIO):
    """Counts what was really read, so "stops at the limit" is measured."""

    consumed = 0

    def read(self, size=-1):
        data = super().read(size)
        self.consumed += len(data)
        return data


def _read(size: int, *, limit: int, chunk: int = 10) -> tuple[_CountingFile, bytes | None]:
    source = _CountingFile(b"x" * size)
    try:
        body = asyncio.run(
            upload_storage.read_capped(
                UploadFile(source, filename="f"), max_bytes=limit, chunk_bytes=chunk
            )
        )
    except upload_storage.UploadTooLarge:
        return source, None
    return source, body


def test_an_upload_over_the_limit_is_not_read_to_its_end():
    source, body = _read(10_000, limit=95)
    assert body is None
    assert source.consumed <= 95 + 10


@pytest.mark.parametrize("size", [0, 1, 94, 95])
def test_an_upload_up_to_the_limit_arrives_whole(size):
    assert _read(size, limit=95)[1] == b"x" * size
