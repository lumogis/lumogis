# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``app_settings`` rows on top of the credential-tier fake store (LUM-928).

The LLM key move reads plaintext ``app_settings`` rows and writes the encrypted
system tier, so its tests need one store that serves both. ``_RoutesFakeStore``
serves the tier and audit SQL; this subclass adds the four ``app_settings``
statements the code issues and records every ``DELETE`` it sees.
"""

from __future__ import annotations

from tests.test_credential_tiers_routes import _RoutesFakeStore


def _norm(query: str) -> str:
    return " ".join(query.split()).lower()


class AppSettingsTiersStore(_RoutesFakeStore):
    def __init__(self) -> None:
        super().__init__()
        self.app_settings: dict[str, str] = {}
        self.app_settings_deletes: list[tuple] = []

    def fetch_one(self, query: str, params=None):
        q = _norm(query)
        if q.startswith("select value from app_settings where key"):
            v = self.app_settings.get(params[0])
            return {"value": v} if v is not None else None
        return super().fetch_one(query, params)

    def execute(self, query: str, params=None):
        q = _norm(query)
        if q.startswith("insert into app_settings") and "on conflict" in q:
            key, value = params
            self.app_settings[key] = value
            return None
        if q == "delete from app_settings where key = %s":
            self.app_settings_deletes.append(tuple(params))
            self.app_settings.pop(params[0], None)
            return None
        if q == "delete from app_settings where key = %s and value = %s":
            self.app_settings_deletes.append(tuple(params))
            key, value = params
            if self.app_settings.get(key) == value:
                del self.app_settings[key]
            return None
        return super().execute(query, params)
