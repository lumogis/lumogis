# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/admin/ollama/*`` — typed Ollama admin routes (LUM-451)."""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import MagicMock
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


def _auth_header(
    monkeypatch: pytest.MonkeyPatch, user_id: str, role: str = "admin"
) -> dict[str, str]:
    monkeypatch.setenv("AUTH_SECRET", "test-admin-ollama-v1-secret")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    from auth import mint_access_token

    tok = mint_access_token(user_id, role)
    return {"Authorization": f"Bearer {tok}"}


def test_discovery_401_without_auth(client, monkeypatch) -> None:
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-admin-ollama-401")
    r = client.get("/api/v1/admin/ollama/discovery")
    assert r.status_code == 401


def test_discovery_403_non_admin(client, monkeypatch) -> None:
    hdr = _auth_header(monkeypatch, "bob", "user")
    r = client.get("/api/v1/admin/ollama/discovery", headers=hdr)
    assert r.status_code == 403


def test_discovery_200_admin(client, monkeypatch) -> None:
    hdr = _auth_header(monkeypatch, "admin")
    payload = {
        "local": [],
        "catalog": [],
        "alias_map": {},
        "embedding_model": "nomic-embed-text",
        "default_model": "llama",
        "standard": {
            "model_id": "llama",
            "label": "Llama",
            "check_reason": "no_card",
            "card_too_small": False,
        },
    }
    with patch("services.admin_ollama.build_ollama_discovery", return_value=payload):
        r = client.get("/api/v1/admin/ollama/discovery", headers=hdr)
    assert r.status_code == 200
    assert r.json()["embedding_model"] == "nomic-embed-text"


def test_v1_discovery_json_matches_legacy(client, monkeypatch) -> None:
    hdr = _auth_header(monkeypatch, "admin")
    payload = {
        "local": [{"name": "llama3.2:3b", "display_name": "Llama 3.2"}],
        "catalog": [{"name": "phi3", "installed": False, "display_name": "Phi 3"}],
        "alias_map": {"llama3.2:3b": "llama"},
        "embedding_model": "nomic-embed-text",
        "default_model": "llama",
        "standard": {
            "model_id": "llama",
            "label": "Llama",
            "check_reason": "no_card",
            "card_too_small": False,
        },
        "suggestions": [],
    }
    with patch("services.admin_ollama.build_ollama_discovery", return_value=payload):
        legacy = client.get("/settings/ollama-discovery", headers=hdr)
        v1 = client.get("/api/v1/admin/ollama/discovery", headers=hdr)
    assert legacy.status_code == 200
    assert v1.status_code == 200
    assert legacy.json() == v1.json()


def test_pull_async_202_returns_job_id(client, monkeypatch) -> None:
    hdr = _auth_header(monkeypatch, "admin")
    with (
        patch("routes.admin_ollama.create_job", return_value="job-abc"),
        patch("routes.admin_ollama.run_pull_job"),
    ):
        r = client.post(
            "/api/v1/admin/ollama/pull/async",
            headers=hdr,
            json={"name": "tinyllama"},
        )
    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "started"
    assert body["job_id"] == "job-abc"


def test_pull_async_409_when_job_running(client, monkeypatch) -> None:
    from services.ollama_pull_jobs import JobAlreadyRunning

    hdr = _auth_header(monkeypatch, "admin")
    with patch("routes.admin_ollama.create_job", side_effect=JobAlreadyRunning):
        r = client.post(
            "/api/v1/admin/ollama/pull/async",
            headers=hdr,
            json={"name": "tinyllama"},
        )
    assert r.status_code == 409


def test_pull_async_409_during_startup_download(client, monkeypatch) -> None:
    """LUM-1009: the route Lumogis Web calls refuses while Core's start-up download runs."""
    hdr = _auth_header(monkeypatch, "admin")
    meta = MagicMock()
    meta.fetch_one.return_value = None  # no admin pull row
    with (
        patch("services.ollama_pull_jobs._meta", return_value=meta),
        patch("services.ollama_model_install.in_progress", return_value=True),
    ):
        r = client.post(
            "/api/v1/admin/ollama/pull/async",
            headers=hdr,
            json={"name": "tinyllama"},
        )
    assert r.status_code == 409


def test_pull_async_400_invalid_name(client, monkeypatch) -> None:
    hdr = _auth_header(monkeypatch, "admin")
    r = client.post(
        "/api/v1/admin/ollama/pull/async",
        headers=hdr,
        json={"name": "bad name!"},
    )
    assert r.status_code == 400


def test_pull_job_404_unknown(client, monkeypatch) -> None:
    hdr = _auth_header(monkeypatch, "admin")
    with patch("routes.admin_ollama.get_job", return_value=None):
        r = client.get("/api/v1/admin/ollama/pull/jobs/missing-id", headers=hdr)
    assert r.status_code == 404


def test_delete_200_admin(client, monkeypatch) -> None:
    hdr = _auth_header(monkeypatch, "admin")
    with patch(
        "services.admin_ollama.delete_model",
        return_value={"status": "deleted", "name": "tinyllama"},
    ):
        r = client.post(
            "/api/v1/admin/ollama/delete",
            headers=hdr,
            json={"name": "tinyllama"},
        )
    assert r.status_code == 200
    assert r.json() == {"status": "deleted", "name": "tinyllama"}


def test_legacy_sync_pull_still_200(client, monkeypatch) -> None:
    hdr = _auth_header(monkeypatch, "admin")
    with patch(
        "services.admin_ollama.sync_pull_model",
        return_value={
            "status": "pulled",
            "name": "tinyllama",
            "qdrant_init_warning": None,
        },
    ):
        r = client.post("/settings/ollama-pull", headers=hdr, json={"name": "tinyllama"})
    assert r.status_code == 200
    assert r.json()["status"] == "pulled"


class TestAdminOllamaService(unittest.TestCase):
    def test_validate_model_name_rejects_empty(self):
        from services.admin_ollama import validate_model_name

        with self.assertRaises(Exception) as ctx:
            validate_model_name("  ")
        self.assertEqual(getattr(ctx.exception, "status_code", None), 400)

    def test_build_ollama_discovery_shape(self):
        from services.admin_ollama import build_ollama_discovery

        local_models = [{"name": "llama3.2:3b", "size": 1_000_000}]
        catalog = [{"name": "phi3", "description": "test"}]
        all_models = {
            "llama": {
                "model": "llama3.2:3b",
                "base_url": "http://ollama:11434",
            },
        }
        store = MagicMock()

        with (
            patch("ollama_client.list_local_models", return_value=local_models),
            patch("ollama_client.fetch_catalog", return_value=catalog),
            patch("config.get_all_models_config", return_value=all_models),
            patch("config.get_metadata_store", return_value=store),
            patch("services.default_model._stored_default", return_value="llama"),
            patch("services.default_model._safe_is_enabled", return_value=True),
            patch.dict(os.environ, {"EMBEDDING_MODEL": "nomic-embed-text"}),
        ):
            response = build_ollama_discovery()

        self.assertIn("embedding_model", response)
        self.assertIn("default_model", response)
        self.assertIn("alias_map", response)


# ── The standard model ──────────────────────────────────────────────


@pytest.fixture
def standard(monkeypatch):
    """A home with no standard model, with Gemma and a leftover llama installed."""
    from tests._standard_model_support import GEMMA_TAG
    from tests._standard_model_support import SMALL_TAG
    from tests._standard_model_support import Store
    from tests._standard_model_support import computer
    from tests._standard_model_support import ollama
    from tests._standard_model_support import record
    from tests._standard_model_support import set_choice
    from tests._standard_model_support import use_store

    computer(monkeypatch)
    installed = ollama(monkeypatch, GEMMA_TAG, SMALL_TAG)
    monkeypatch.setattr("actions.audit.write_audit", lambda entry: None)
    monkeypatch.setattr("ollama_client.fetch_catalog", lambda: [])
    set_choice(monkeypatch, None, "existing", False)
    store = use_store(Store(users=1, stored=record(None)))
    return {"store": store, "installed": installed}


def _put(client, hdr, body):
    return client.put("/api/v1/admin/ollama/standard", headers=hdr, json=body)


def test_standard_put_200_and_discovery_block(client, monkeypatch, standard) -> None:
    hdr = _auth_header(monkeypatch, "admin")
    r = _put(client, hdr, {"model_id": "gemma-standard"})
    assert r.status_code == 200
    body = r.json()
    assert (body["model_id"], body["label"], body["source"]) == (
        "gemma-standard",
        "Gemma 4 12B",
        "admin",
    )
    assert body["gemma_installed"] is True and "small_installed" not in body
    block = client.get("/api/v1/admin/ollama/discovery", headers=hdr).json()["standard"]
    assert block["model_id"] == "gemma-standard"
    assert block["check_reason"] == "ok"
    assert block["card_too_small"] is False
    assert "on_card_bytes" not in block and "chat_default_label" not in block


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("vram, too_small", [(3 * 2**30, True), (6 * 2**30, False), (0, True)])
def test_standard_discovery_reads_the_card_only_with_the_card_file(
    client, monkeypatch, standard, card, vram, too_small
) -> None:
    hdr = _auth_header(monkeypatch, "admin")
    if not card:
        monkeypatch.delenv("LUMOGIS_GRAPHICS_CARD")
    monkeypatch.setattr("ollama_client.loaded_vram_bytes", lambda name, timeout=2.0: vram)
    block = client.get("/api/v1/admin/ollama/discovery", headers=hdr).json()["standard"]
    assert block.get("on_card_bytes") == (vram if card else None)
    assert block["card_too_small"] is (card and too_small)


def test_standard_status_asks_an_unreachable_ollama_once(client, monkeypatch, standard) -> None:
    from services.admin_ollama import build_standard_status

    calls = []

    def refused(name, timeout=5.0):
        calls.append(name)
        raise httpx.ConnectError("refused")

    monkeypatch.setenv("LUMOGIS_GRAPHICS_CARD", "nvidia")
    monkeypatch.setattr("ollama_client.model_present", refused)
    monkeypatch.setattr(
        "ollama_client.loaded_vram_bytes", lambda name, timeout=2.0: calls.append("ps")
    )
    status = build_standard_status({"gemma-standard": {"model": "g"}, "llama": {"model": "l"}})
    assert (status.gemma_installed, status.on_card_bytes) == (None, None)
    # The tag comes from models.yaml, not from the list (which leaves out an unchosen Gemma).
    assert calls == ["gemma4:12b-it-qat"]


def test_standard_put_409_not_installed(client, monkeypatch, standard) -> None:
    standard["installed"].remove("gemma4:12b-it-qat")
    r = _put(client, _auth_header(monkeypatch, "admin"), {"model_id": "gemma-standard"})
    assert (r.status_code, r.json()) == (409, {"detail": "not_installed"})
    assert standard["store"].choice()["model"] is None


def test_standard_put_503_ollama_down(client, monkeypatch, standard) -> None:
    def refused(name, timeout=5.0):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr("ollama_client.model_present", refused)
    r = _put(client, _auth_header(monkeypatch, "admin"), {"model_id": "gemma-standard"})
    assert (r.status_code, r.json()) == (503, {"detail": "ollama_unreachable"})
    assert standard["store"].choice()["model"] is None


@pytest.mark.parametrize("body", [{"model_id": "claude"}, {"model_id": "llama", "force": True}, {}])
def test_standard_put_422(client, monkeypatch, standard, body) -> None:
    assert _put(client, _auth_header(monkeypatch, "admin"), body).status_code == 422


def test_standard_put_member_403_and_no_sign_in_401(client, monkeypatch, standard) -> None:
    member = _auth_header(monkeypatch, "bob", "user")
    assert _put(client, member, {"model_id": "gemma-standard"}).status_code == 403
    assert _put(client, {}, {"model_id": "gemma-standard"}).status_code == 401
    assert standard["store"].choice()["model"] is None


@pytest.mark.parametrize("path", ["/api/v1/admin/ollama/delete", "/settings/ollama-delete"])
@pytest.mark.parametrize(
    "current, tag, refused",
    [
        (None, "llama3.2:3b", False),
        (None, "LLAMA3.2:3B", False),
        (None, "gemma4:12b-it-qat", False),
        ("gemma-standard", "gemma4:12b-it-qat", True),
        ("gemma-standard", "GEMMA4:12B-IT-QAT", True),
        ("gemma-standard", "llama3.2:3b", False),
    ],
)
def test_the_standard_model_cannot_be_removed(
    client, monkeypatch, standard, path, current, tag, refused
) -> None:
    from tests._standard_model_support import set_choice

    deleted = []
    monkeypatch.setattr("ollama_client.delete_model", deleted.append)
    monkeypatch.setattr("routes.admin._sync_librechat_config", lambda: None)
    set_choice(monkeypatch, current)
    r = client.post(path, headers=_auth_header(monkeypatch, "admin"), json={"name": tag})
    if refused:
        assert (r.status_code, r.json()) == (409, {"detail": "standard_model"})
        assert deleted == []
    else:
        assert r.status_code == 200
        assert deleted == [tag]


def test_removing_a_model_loads_the_choice_first(client, monkeypatch, standard) -> None:
    from tests._standard_model_support import record

    from services import standard_model

    standard["store"].settings["standard_model"] = json.dumps(record("gemma-standard", "admin"))
    monkeypatch.setattr(standard_model, "_choice", None)
    monkeypatch.setattr(standard_model, "_loaded", False)
    monkeypatch.setattr("ollama_client.delete_model", lambda name: pytest.fail("removed"))
    r = client.post(
        "/api/v1/admin/ollama/delete",
        headers=_auth_header(monkeypatch, "admin"),
        json={"name": "gemma4:12b-it-qat"},
    )
    assert r.status_code == 409


def test_loaded_vram_bytes_reads_api_ps(monkeypatch) -> None:
    import ollama_client

    models = [{"name": "gemma4:12b-it-qat", "model": "gemma4:12b-it-qat", "size_vram": 7}]

    def get(url, timeout):
        assert url.endswith("/api/ps")
        return httpx.Response(200, json={"models": models}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    assert ollama_client.loaded_vram_bytes("gemma4:12b-it-qat") == 7
    assert ollama_client.loaded_vram_bytes("llama3.2:3b") is None

    def down(url, timeout):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "get", down)
    assert ollama_client.loaded_vram_bytes("gemma4:12b-it-qat") is None
