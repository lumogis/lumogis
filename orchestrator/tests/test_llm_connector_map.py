# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Unit tests for :mod:`services.llm_connector_map`.

Pinned by plan ``llm_provider_keys_per_user_migration`` §Implementation
sequence Pass 1.2.

Covers:

* The frozen env-string → connector-id mapping
  (:data:`LLM_CONNECTOR_BY_ENV`) and its drift guard against
  ``config/models.yaml``.
* :func:`vendor_label_for_connector` — known + fallback.
* :func:`key_tier` — the one key walk, on metadata (no decrypt); LUM-928.
* :func:`get_user_credentials_snapshot` — one query per tier, exact
  ``llm_`` prefix match.
* :func:`effective_api_key` — every branch in the exception contract:
  ``ConnectorNotConfigured`` for missing rows / blank values,
  ``CredentialUnavailable`` for malformed payloads / wrong shapes,
  env-fallback under ``AUTH_ENABLED=false`` reading the ``"value"``
  payload key, registered + auth-on path reading the ``"api_key"``
  payload key.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography.fernet import Fernet

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def fernet_key() -> str:
    return Fernet.generate_key().decode()


class _FakeStore:
    """Minimal MetadataStore stub for the queries this module issues.

    Recognises:

    * ``SELECT ciphertext FROM user_connector_credentials …`` (used by
      ``connector_credentials.resolve``).
    * ``SELECT user_id, connector, … FROM user_connector_credentials
      WHERE user_id = %s AND connector = %s`` (used by
      ``connector_credentials.get_record`` via ``key_tier``).
    * ``SELECT user_id, connector, … FROM user_connector_credentials
      WHERE user_id = %s ORDER BY connector ASC, instance ASC`` (used by
      ``connector_credentials.list_records`` via
      ``get_user_credentials_snapshot`` since LUM-850).
    """

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        self.fetch_all_calls: list[tuple[str, tuple]] = []

    def ping(self) -> bool:  # pragma: no cover — protocol completeness
        return True

    def execute(self, query: str, params: tuple | None = None) -> None:
        return None

    @staticmethod
    def _norm(query: str) -> str:
        return " ".join(query.split()).lower()

    def fetch_one(self, query: str, params: tuple | None = None) -> dict | None:
        q = self._norm(query)
        p = params or ()
        if q.startswith("select ciphertext from user_connector_credentials"):
            user_id, connector, instance = p
            row = self.rows.get((user_id, connector, instance))
            return {"ciphertext": row["ciphertext"]} if row else None
        if (
            q.startswith("select user_id, connector,")
            and "where user_id = %s and connector = %s and instance = %s" in q
        ):
            return self._project(*p)
        return None

    def _project(self, user_id: str, connector: str, instance: str) -> dict | None:
        row = self.rows.get((user_id, connector, instance))
        if row is None:
            return None
        return {
            "user_id": user_id,
            "connector": connector,
            "instance": instance,
            "ciphertext": row["ciphertext"],
            "key_version": row["key_version"],
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
            "created_by": row.get("created_by", "self"),
            "updated_by": row.get("updated_by", "self"),
        }

    def fetch_all(self, query: str, params: tuple | None = None) -> list[dict]:
        self.fetch_all_calls.append((query, params or ()))
        q = self._norm(query)
        p = params or ()
        # `list_records` — the snapshot's per-user read since LUM-850.
        if (
            q.startswith("select user_id, connector,")
            and "where user_id = %s order by connector asc, instance asc" in q
        ):
            (user_id,) = p
            return [self._project(*key) for key in sorted(self.rows) if key[0] == user_id]
        return []


@pytest.fixture
def store(monkeypatch, fernet_key):
    """Install a `_FakeStore`, seed AUTH_ENABLED=true + a fresh credential key."""
    import config as _config
    from services import connector_credentials as ccs

    monkeypatch.setenv("LUMOGIS_CREDENTIAL_KEY", fernet_key)
    monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEYS", raising=False)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    ccs.reset_for_tests()

    s = _FakeStore()
    _config._instances["metadata_store"] = s
    yield s
    _config._instances.pop("metadata_store", None)
    ccs.reset_for_tests()


def _seed_payload(store: _FakeStore, *, user_id: str, connector: str, payload: dict) -> None:
    """Encrypt ``payload`` with the live MultiFernet and seed a row."""
    from services.connector_credentials import _current_key_version
    from services.connector_credentials import _encrypt_payload

    store.rows[(user_id, connector, "")] = {
        "ciphertext": _encrypt_payload(payload),
        "key_version": _current_key_version(),
    }


# ---------------------------------------------------------------------------
# Mapping + drift guard
# ---------------------------------------------------------------------------


def test_mapping_contains_all_six_known_envs():
    from services.llm_connector_map import LLM_CONNECTOR_BY_ENV

    assert set(LLM_CONNECTOR_BY_ENV) == {
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "XAI_API_KEY",
        "PERPLEXITY_API_KEY",
        "GEMINI_API_KEY",
        "MISTRAL_API_KEY",
    }


def test_mapping_values_match_registry_constants():
    from connectors.registry import LLM_ANTHROPIC
    from connectors.registry import LLM_GEMINI
    from connectors.registry import LLM_MISTRAL
    from connectors.registry import LLM_OPENAI
    from connectors.registry import LLM_PERPLEXITY
    from connectors.registry import LLM_XAI
    from services.llm_connector_map import LLM_CONNECTOR_BY_ENV

    assert LLM_CONNECTOR_BY_ENV["ANTHROPIC_API_KEY"] == LLM_ANTHROPIC
    assert LLM_CONNECTOR_BY_ENV["OPENAI_API_KEY"] == LLM_OPENAI
    assert LLM_CONNECTOR_BY_ENV["XAI_API_KEY"] == LLM_XAI
    assert LLM_CONNECTOR_BY_ENV["PERPLEXITY_API_KEY"] == LLM_PERPLEXITY
    assert LLM_CONNECTOR_BY_ENV["GEMINI_API_KEY"] == LLM_GEMINI
    assert LLM_CONNECTOR_BY_ENV["MISTRAL_API_KEY"] == LLM_MISTRAL


def test_mapping_covers_models_yaml_envs():
    """Drift guard: every ``api_key_env`` in models.yaml is mapped here.

    Catches the case where a new cloud model is added to ``models.yaml``
    without registering its env-string → connector-id pair, which would
    silently leave the new vendor on the legacy app_settings/env path.
    """
    from services.llm_connector_map import LLM_CONNECTOR_BY_ENV

    candidates = [
        Path(__file__).parent.parent.parent / "config" / "models.yaml",
        Path("/opt/lumogis/config/models.yaml"),
    ]
    yaml_path = next((p for p in candidates if p.is_file()), None)
    if yaml_path is None:
        pytest.skip("models.yaml not found in any known location")

    data = yaml.safe_load(yaml_path.read_text())
    envs = {
        entry["api_key_env"]
        for entry in data.get("models", {}).values()
        if isinstance(entry, dict) and "api_key_env" in entry
    }
    missing = envs - set(LLM_CONNECTOR_BY_ENV)
    assert not missing, (
        f"models.yaml lists api_key_env values that LLM_CONNECTOR_BY_ENV does not "
        f"map: {sorted(missing)}. Add them to services/llm_connector_map.py + "
        f"connectors/registry.py."
    )


def test_connector_for_api_key_env_returns_none_for_unmapped():
    from services.llm_connector_map import connector_for_api_key_env

    assert connector_for_api_key_env("FUTURE_VENDOR_KEY") is None
    assert connector_for_api_key_env("") is None
    assert connector_for_api_key_env(None) is None  # type: ignore[arg-type]


def test_vendor_label_known_and_fallback():
    from connectors.registry import LLM_ANTHROPIC
    from services.llm_connector_map import vendor_label_for_connector

    assert vendor_label_for_connector(LLM_ANTHROPIC) == "Anthropic"
    assert vendor_label_for_connector("llm_unknown_future") == "llm_unknown_future"


# ---------------------------------------------------------------------------
# key_tier — the one key walk (LUM-928). The tier readers are replaced by
# lookups; the real substrate is exercised by the agreement tests in
# ``test_credential_tier_runtime_wiring.py``.
# ---------------------------------------------------------------------------


class _Rec:
    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled


@pytest.fixture
def tiers(monkeypatch):
    """Swap the three record readers for dicts the test fills in."""
    from services import llm_connector_map as m

    state: dict[str, dict] = {"user": {}, "household": {}, "system": {}}
    monkeypatch.setattr(m.ccs, "get_record", lambda uid, c: state["user"].get((uid, c)))
    monkeypatch.setattr(m.ct, "household_get_record", lambda c: state["household"].get(c))
    monkeypatch.setattr(m.ct, "system_get_record", lambda c: state["system"].get(c))
    for var in ("ANTHROPIC_API_KEY", "CUSTOM_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    return state


def _auth(monkeypatch, on: bool) -> None:
    monkeypatch.setenv("AUTH_ENABLED", "true" if on else "false")


@pytest.mark.parametrize(
    ("auth_on", "env", "expected"),
    [(False, "sk-c", "env"), (False, None, "none"), (True, "sk-c", "none")],
)
def test_key_tier_unmapped_env_reads_the_environment_only(
    tiers, monkeypatch, auth_on, env, expected
):
    """K1 — mirrors ``effective_api_key``'s unmapped branch; ``app_settings`` is never read."""
    from services.llm_connector_map import key_tier

    _auth(monkeypatch, auth_on)
    if env:
        monkeypatch.setenv("CUSTOM_API_KEY", env)
    assert key_tier("default", "CUSTOM_API_KEY") == expected


def test_key_tier_no_user_under_auth_on_is_none_even_with_a_shared_key(tiers, monkeypatch):
    """K2 — ``get_llm_provider`` refuses this caller before the resolver runs."""
    from services.llm_connector_map import key_tier

    _auth(monkeypatch, True)
    tiers["household"]["llm_anthropic"] = object()
    assert key_tier(None, "ANTHROPIC_API_KEY") == "none"


@pytest.mark.parametrize(
    ("household", "system", "env", "expected"),
    [
        (True, True, True, "household"),
        (False, True, True, "system"),
        (False, False, True, "env"),
        (False, False, False, "none"),
    ],
)
def test_key_tier_no_user_under_auth_off_walks_the_shared_tiers_then_env(
    tiers, monkeypatch, household, system, env, expected
):
    """K3 — the ``effective_api_key(None, …)`` walk; the user tier is not read."""
    from services import llm_connector_map as m

    _auth(monkeypatch, False)
    if household:
        tiers["household"]["llm_anthropic"] = object()
    if system:
        tiers["system"]["llm_anthropic"] = object()
    if env:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    monkeypatch.setattr(
        m.ccs, "get_record", lambda *a: (_ for _ in ()).throw(AssertionError("user tier read"))
    )
    assert m.key_tier(None, "ANTHROPIC_API_KEY") == expected


@pytest.mark.parametrize(
    ("user_row", "system", "expected"),
    [
        ("disabled", False, "disabled"),
        ("disabled", True, "disabled"),
        (None, False, "env"),
        ("enabled", False, "user"),
        (None, True, "system"),
    ],
)
def test_key_tier_user_under_auth_off(tiers, monkeypatch, user_row, system, expected):
    """K4 — a switched-off row stops the walk even with an env key (LUM-928 gap 1)."""
    from services.llm_connector_map import key_tier

    _auth(monkeypatch, False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    if user_row:
        tiers["user"][("default", "llm_anthropic")] = _Rec(enabled=user_row == "enabled")
    if system:
        tiers["system"]["llm_anthropic"] = object()
    assert key_tier("default", "ANTHROPIC_API_KEY") == expected


def test_key_tier_auth_on_never_counts_the_environment(tiers, monkeypatch):
    """K5."""
    from services.llm_connector_map import key_tier

    _auth(monkeypatch, True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    assert key_tier("alice", "ANTHROPIC_API_KEY") == "none"


def test_key_tier_uses_the_snapshot_without_reading_records(tiers, monkeypatch):
    """K6 — and a disabled tier in the snapshot still stops an env key."""
    from services import llm_connector_map as m

    _auth(monkeypatch, False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    monkeypatch.setattr(
        m, "_stored_tier", lambda *a: (_ for _ in ()).throw(AssertionError("records read"))
    )
    snap = m.CredentialSnapshot({"llm_anthropic": "disabled"})
    assert m.key_tier("default", "ANTHROPIC_API_KEY", snapshot=snap) == "disabled"
    assert m.key_tier("default", "ANTHROPIC_API_KEY", snapshot=m.CredentialSnapshot()) == "env"


def test_key_tier_ignores_a_snapshot_for_no_user(tiers, monkeypatch):
    """K7 — a snapshot is one user's view; the no-user walk reads the shared tiers."""
    from services import llm_connector_map as m

    _auth(monkeypatch, False)
    tiers["system"]["llm_anthropic"] = object()
    snap = m.CredentialSnapshot({"llm_anthropic": "disabled"})
    assert m.key_tier(None, "ANTHROPIC_API_KEY", snapshot=snap) == "system"


def test_key_tier_blank_env_value_does_not_count(tiers, monkeypatch):
    """K8 — ``effective_api_key`` raises on a value that is blank after strip."""
    from services.llm_connector_map import key_tier

    _auth(monkeypatch, False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "   ")
    assert key_tier("default", "ANTHROPIC_API_KEY") == "none"


def test_key_tier_record_error_reads_none_and_logs(tiers, monkeypatch, caplog):
    """K9 — the one deliberate difference from the resolver: a DB error degrades
    to "none" (then env under sign-in off) instead of raising."""
    from services import llm_connector_map as m

    def boom(*_a):
        raise RuntimeError("db down")

    monkeypatch.setattr(m.ccs, "get_record", boom)
    _auth(monkeypatch, True)
    assert m.key_tier("alice", "ANTHROPIC_API_KEY") == "none"
    assert "unexpected error reading records" in caplog.text
    _auth(monkeypatch, False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    assert m.key_tier("alice", "ANTHROPIC_API_KEY") == "env"


def test_household_view_user_id(monkeypatch):
    """K10."""
    from services.llm_connector_map import household_view_user_id

    _auth(monkeypatch, True)
    assert household_view_user_id() is None
    _auth(monkeypatch, False)
    assert household_view_user_id() == "default"


# ---------------------------------------------------------------------------
# get_user_credentials_snapshot
# ---------------------------------------------------------------------------


def test_snapshot_returns_set_of_llm_connectors(store):
    from services.llm_connector_map import get_user_credentials_snapshot

    _seed_payload(store, user_id="alice", connector="llm_anthropic", payload={"api_key": "x"})
    _seed_payload(store, user_id="alice", connector="llm_openai", payload={"api_key": "y"})
    # Non-llm row must NOT appear.
    _seed_payload(
        store, user_id="alice", connector="ntfy", payload={"url": "https://n", "topic": "t"}
    )
    # Nor one that shares the letters but not the ``llm_`` namespace. The
    # LIKE scan needed an escaped ``_`` for this; the Python prefix match
    # that replaced it (LUM-850) is exact, and this row keeps it so.
    _seed_payload(store, user_id="alice", connector="llmbroker", payload={"api_key": "z"})

    snap = get_user_credentials_snapshot("alice")
    assert dict(snap.tiers) == {"llm_anthropic": "user", "llm_openai": "user"}
    assert "llm_anthropic" in snap and "ntfy" not in snap and "llmbroker" not in snap


def test_snapshot_empty_for_unknown_user(store):
    from services.llm_connector_map import CredentialSnapshot
    from services.llm_connector_map import get_user_credentials_snapshot

    assert get_user_credentials_snapshot("nobody") == CredentialSnapshot()


def test_snapshot_empty_for_none_user(store):
    from services.llm_connector_map import CredentialSnapshot
    from services.llm_connector_map import get_user_credentials_snapshot

    assert get_user_credentials_snapshot(None) == CredentialSnapshot()


def test_snapshot_uses_single_query(store):
    """One constant-cost query per tier, and never one per model.

    LUM-24 raised this from 1 to 3 by adding the household and system
    tiers -- without them a household LLM key resolves at chat time but
    its model is filtered out of ``/v1/models`` and never offered.

    The invariant being defended is **not** the literal number: it is
    that the count is independent of how many models or connectors exist.
    If a future change makes this a point query per model, this assertion
    is what should catch it -- so raise the bound deliberately, and only
    for another O(1) tier read.
    """
    from services.llm_connector_map import get_user_credentials_snapshot

    # Several rows, so a per-connector point query would show in the count.
    for connector in ("llm_anthropic", "llm_openai", "llm_mistral"):
        _seed_payload(store, user_id="alice", connector=connector, payload={"api_key": "x"})

    assert len(get_user_credentials_snapshot("alice").tiers) == 3
    assert len(store.fetch_all_calls) == 3
    sql, params = store.fetch_all_calls[0]
    # LUM-850: the per-user tier is `ccs.list_records` (whole records, so
    # `enabled` is visible to the tier walk), not a hand-written scan.
    assert "FROM user_connector_credentials WHERE user_id = %s ORDER BY" in sql
    assert params == ("alice",)


# ---------------------------------------------------------------------------
# effective_api_key — happy paths
# ---------------------------------------------------------------------------


def test_effective_api_key_per_user_row_under_auth_on(store):
    from services.llm_connector_map import effective_api_key

    _seed_payload(
        store, user_id="alice", connector="llm_anthropic", payload={"api_key": "  sk-secret  "}
    )
    assert effective_api_key("alice", "ANTHROPIC_API_KEY") == "sk-secret"


def test_effective_api_key_env_fallback_under_auth_off(monkeypatch, store):
    """Auth off, no per-user row, env var present → returns env value."""
    from services.llm_connector_map import effective_api_key

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-key-value")
    assert effective_api_key("alice", "ANTHROPIC_API_KEY") == "env-key-value"


def test_effective_api_key_unmapped_env_under_auth_off_reads_environ(monkeypatch, store):
    from services.llm_connector_map import effective_api_key

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("FUTURE_VENDOR_KEY", "future-secret")
    assert effective_api_key("alice", "FUTURE_VENDOR_KEY") == "future-secret"


# ---------------------------------------------------------------------------
# effective_api_key — ConnectorNotConfigured (424)
# ---------------------------------------------------------------------------


def test_effective_api_key_missing_row_under_auth_on_raises_not_configured(store):
    from services.connector_credentials import ConnectorNotConfigured
    from services.llm_connector_map import effective_api_key

    with pytest.raises(ConnectorNotConfigured):
        effective_api_key("alice", "ANTHROPIC_API_KEY")


def test_effective_api_key_unmapped_env_under_auth_on_raises_not_configured(monkeypatch, store):
    from services.connector_credentials import ConnectorNotConfigured
    from services.llm_connector_map import effective_api_key

    monkeypatch.setenv("FUTURE_VENDOR_KEY", "ignored-because-unmapped")
    with pytest.raises(ConnectorNotConfigured):
        effective_api_key("alice", "FUTURE_VENDOR_KEY")


def test_effective_api_key_unmapped_env_under_auth_off_blank_raises_not_configured(
    monkeypatch, store
):
    from services.connector_credentials import ConnectorNotConfigured
    from services.llm_connector_map import effective_api_key

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.delenv("FUTURE_VENDOR_KEY", raising=False)
    with pytest.raises(ConnectorNotConfigured):
        effective_api_key("alice", "FUTURE_VENDOR_KEY")


def test_effective_api_key_blank_after_strip_raises_not_configured(store):
    from services.connector_credentials import ConnectorNotConfigured
    from services.llm_connector_map import effective_api_key

    _seed_payload(store, user_id="alice", connector="llm_anthropic", payload={"api_key": "    "})
    with pytest.raises(ConnectorNotConfigured):
        effective_api_key("alice", "ANTHROPIC_API_KEY")


def test_effective_api_key_env_fallback_blank_raises_not_configured(monkeypatch, store):
    from services.connector_credentials import ConnectorNotConfigured
    from services.llm_connector_map import effective_api_key

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ConnectorNotConfigured):
        effective_api_key("alice", "ANTHROPIC_API_KEY")


# ---------------------------------------------------------------------------
# effective_api_key — CredentialUnavailable (503)
# ---------------------------------------------------------------------------


def test_effective_api_key_missing_api_key_field_raises_unavailable(store):
    from services.connector_credentials import CredentialUnavailable
    from services.llm_connector_map import effective_api_key

    _seed_payload(
        store, user_id="alice", connector="llm_anthropic", payload={"wrong_field": "sk-x"}
    )
    with pytest.raises(CredentialUnavailable):
        effective_api_key("alice", "ANTHROPIC_API_KEY")


def test_effective_api_key_non_string_api_key_raises_unavailable(store):
    from services.connector_credentials import CredentialUnavailable
    from services.llm_connector_map import effective_api_key

    _seed_payload(store, user_id="alice", connector="llm_anthropic", payload={"api_key": 12345})
    with pytest.raises(CredentialUnavailable):
        effective_api_key("alice", "ANTHROPIC_API_KEY")
