# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Shared seams for the standard-model tests: the store, the computer and Ollama.

The store fails as the real one does (a query raises), and Ollama as the real client
does: the listing returns ``[]`` when down, ``model_present`` raises.
"""

from __future__ import annotations

import json

import httpx
from tests.conftest import MockMetadataStore

import config
from services import standard_model

GIB = 1 << 30
GEMMA_TAG = "gemma4:12b-it-qat"
SMALL_TAG = "llama3.2:3b"


class Store(MockMetadataStore):
    def __init__(self, *, users=0, ledger="fresh", stored=None, default=None):
        super().__init__()
        self.users = users
        self.ledger = ledger  # "fresh" | "old" | "none"
        self.settings: dict[str, str] = {}
        if stored is not None:
            self.settings["standard_model"] = (
                stored if isinstance(stored, str) else json.dumps(stored)
            )
        if default is not None:
            self.settings["default_model"] = default
        self.broken = False

    def _check(self):
        if self.broken:
            raise RuntimeError("connection refused")

    def execute(self, query, params=None):
        self._check()
        if "INSERT INTO app_settings" in query:
            self.settings[params[0]] = params[1]

    def fetch_one(self, query, params=None):
        self._check()
        if "FROM app_settings" in query:
            if params[0] == "privacy_mode":
                return {"value": "allow_cloud"}
            value = self.settings.get(params[0])
            return None if value is None else {"value": value}
        if "COUNT(*) AS n FROM users" in query:
            return {"n": self.users}
        if "to_regclass('public.schema_migrations')" in query:
            return {"t": None if self.ledger == "none" else "schema_migrations"}
        if "FROM schema_migrations" in query:
            assert self.ledger != "none", "the real database raises: no such table"
            return {"old": self.ledger == "old"}
        return super().fetch_one(query, params)

    def choice(self) -> dict:
        return json.loads(self.settings["standard_model"])


def record(model, source="existing", reason=None, passed=False) -> dict:
    return {"model": model, "source": source, "reason": reason or source, "passed": passed}


def use_store(store: Store) -> Store:
    config._instances["metadata_store"] = store
    return store


def computer(monkeypatch, *, memory=32 * GIB, card=True, url="http://ollama:11434"):
    monkeypatch.setattr("services.graph_status.total_memory_bytes", lambda: memory)
    if card:
        monkeypatch.setenv("LUMOGIS_GRAPHICS_CARD", "nvidia")
    else:
        monkeypatch.delenv("LUMOGIS_GRAPHICS_CARD", raising=False)
    monkeypatch.setenv("OLLAMA_URL", url)


def ollama(monkeypatch, *tags, down=False):
    """The installed tags, newest first as ``/api/tags`` lists them."""
    installed = list(tags)

    def listing(timeout=5.0):
        return [] if down else [{"name": t, "size": 1} for t in installed]

    def present(name, timeout=5.0):
        if down:
            raise httpx.ConnectError("refused")
        return name in installed

    def raising_listing(timeout=5.0):
        if down:
            raise httpx.ConnectError("refused")
        return listing()

    monkeypatch.setattr("ollama_client.list_local_models", listing)
    monkeypatch.setattr("ollama_client.installed_models", raising_listing)
    monkeypatch.setattr("ollama_client.model_present", present)
    monkeypatch.setattr("ollama_client.loaded_vram_bytes", lambda name, timeout=2.0: None)
    monkeypatch.setattr("ollama_client.show_capabilities", lambda name, timeout=2.0: frozenset())
    return installed


def set_choice(monkeypatch, model, source="admin", passed=True) -> None:
    monkeypatch.setattr(
        standard_model, "_choice", standard_model.Choice(model, source, source, passed)
    )
    monkeypatch.setattr(standard_model, "_loaded", True)
