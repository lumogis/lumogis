# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/admin/text-cleaner`` and its row on the Apps page (LUM-1124)."""

from __future__ import annotations

import pytest
from csrf import require_same_origin
from tests.test_api_v1_admin_web_search import CombinedStore
from tests.test_api_v1_admin_web_search import _hdr
from tests.test_api_v1_admin_web_search import client  # noqa: F401 - fixture
from tests.test_text_cleaner_toggle import GIB
from tests.test_text_cleaner_toggle import CleanerInstall
from tests.test_text_cleaner_toggle import FakeCleaner

import config
from services import text_cleaner_toggle

BASE = "/api/v1/admin/text-cleaner"
ROUTES = [("GET", ""), ("POST", "/enable"), ("POST", "/disable")]


@pytest.fixture
def inst(tmp_path, monkeypatch) -> CleanerInstall:
    i = CleanerInstall(tmp_path, monkeypatch)
    i.store = CombinedStore()
    monkeypatch.setitem(config._instances, "metadata_store", i.store)
    return i


@pytest.fixture
def run_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(text_cleaner_toggle, "run", lambda op: calls.append(op))
    return calls


@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_only_admins(client, monkeypatch, inst, method, path):  # noqa: F811
    member = _hdr(monkeypatch, "user")
    assert client.request(method, BASE + path).status_code == 401
    assert client.request(method, BASE + path, headers=member).status_code == 403


@pytest.mark.parametrize("path", ["/enable", "/disable"])
def test_writes_need_the_same_origin(path):
    from routes.api_v1 import admin_text_cleaner

    route = next(r for r in admin_text_cleaner.router.routes if r.path == BASE + path)
    assert require_same_origin in {d.call for d in route.dependant.dependencies}


def test_status_and_turn_on(client, monkeypatch, inst, run_calls):  # noqa: F811
    hdr = _hdr(monkeypatch)
    body = client.get(BASE, headers=hdr).json()
    assert body["state"] == "off" and body["turn_on"]["available"] is True
    assert (body["needs_memory_gb"], body["has_memory_gb"]) == (14, 16)
    r = client.post(BASE + "/enable", headers=hdr)
    assert (r.status_code, r.json()) == (202, {"state": "starting"})
    assert run_calls == ["start"]
    r = client.post(BASE + "/enable", headers=hdr)
    assert (r.status_code, r.json()) == (409, {"detail": "busy"})
    assert run_calls == ["start"]


def test_turn_off(client, monkeypatch, inst, run_calls):  # noqa: F811
    inst.cleaner = FakeCleaner()
    r = client.post(BASE + "/disable", headers=_hdr(monkeypatch))
    assert (r.status_code, r.json()) == (202, {"state": "stopping"})
    assert run_calls == ["stop"]


@pytest.mark.parametrize(("memory", "block"), [(8 * GIB, "low_memory"), (None, "memory_unknown")])
def test_refused_without_the_memory(client, monkeypatch, inst, run_calls, memory, block):  # noqa: F811
    inst.memory = memory
    r = client.post(BASE + "/enable", headers=_hdr(monkeypatch))
    assert (r.status_code, r.json()) == (409, {"detail": "blocked", "block": block})
    assert run_calls == []


@pytest.mark.parametrize(
    ("state", "status"),
    [
        ("on", "on"),
        ("starting", "changing"),
        ("unreachable", "needs_attention"),
        ("off", "not_set_up"),
    ],
)
def test_apps_row(client, monkeypatch, inst, state, status):  # noqa: F811
    monkeypatch.setattr(text_cleaner_toggle, "status", lambda now=None: {"state": state})

    def rows():
        parts = client.get("/api/v1/admin/apps", headers=_hdr(monkeypatch)).json()["parts"]
        return {p["id"]: p["status"] for p in parts}

    assert rows()["text_cleaner"] == status
