# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LLM provider key resolution via the per-user connector credentials substrate.

Translates ``config/models.yaml``'s ``api_key_env`` strings into the
``llm_*`` connector ids registered in :mod:`connectors.registry` and
resolves a user's plaintext API key via
:mod:`services.connector_credentials`. Domain errors raised by the
substrate (``ConnectorNotConfigured`` / ``CredentialUnavailable``) are
**re-raised unchanged** so the chat route can map them to the
424/503 OpenAI-compatible envelope without per-vendor branching.

Single source of truth
----------------------
:data:`LLM_CONNECTOR_BY_ENV` is the **only** place where the env-string
→ connector-id mapping lives. ``models.yaml``, the dashboard, the
migration script, and ``config.py`` all derive from it (directly via
the helpers below, or transitively via the registered connector ids in
:mod:`connectors.registry`).

Adding a new vendor
-------------------
1. ``config/models.yaml``: add the model entry with ``api_key_env``.
2. ``connectors/registry.py``: add the ``LLM_<VENDOR>`` constant and
   ``CONNECTORS`` entry.
3. This module: add the env-string → connector-id pair to
   :data:`LLM_CONNECTOR_BY_ENV` and the human label to
   :data:`_VENDOR_LABEL_BY_CONNECTOR`.
4. Tests: extend ``tests/test_llm_connector_map.py`` if a new shape lands.

The drift guard ``test_mapping_covers_models_yaml_envs`` enforces the
first three steps stay in sync.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from typing import Any

from auth import auth_enabled
from connectors.registry import LLM_ANTHROPIC
from connectors.registry import LLM_GEMINI
from connectors.registry import LLM_MISTRAL
from connectors.registry import LLM_OPENAI
from connectors.registry import LLM_PERPLEXITY
from connectors.registry import LLM_XAI
from services.connector_credentials import ConnectorNotConfigured  # re-exported for callers
from services.connector_credentials import CredentialUnavailable  # re-exported for callers
from services.credential_tiers import RuntimeTier

from services import connector_credentials as ccs
from services import credential_tiers as ct

_log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# env-string → connector-id mapping (single source of truth)
# ---------------------------------------------------------------------------

LLM_CONNECTOR_BY_ENV: dict[str, str] = {
    "ANTHROPIC_API_KEY": LLM_ANTHROPIC,
    "OPENAI_API_KEY": LLM_OPENAI,
    "XAI_API_KEY": LLM_XAI,
    "PERPLEXITY_API_KEY": LLM_PERPLEXITY,
    "GEMINI_API_KEY": LLM_GEMINI,
    "MISTRAL_API_KEY": LLM_MISTRAL,
}
"""Frozen at import time; new entries require the four-step add-a-vendor flow above."""


_VENDOR_LABEL_BY_CONNECTOR: dict[str, str] = {
    LLM_ANTHROPIC: "Anthropic",
    LLM_OPENAI: "OpenAI",
    LLM_XAI: "xAI",
    LLM_PERPLEXITY: "Perplexity",
    LLM_GEMINI: "Google Gemini",
    LLM_MISTRAL: "Mistral",
}


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------


def connector_for_api_key_env(api_key_env: str) -> str | None:
    """Return the registered connector id for ``api_key_env``, or ``None``.

    A return of ``None`` lets ``is_model_enabled`` treat unknown future
    cloud envs as "not migrated yet" without crashing on import. They
    read the environment variable only, under ``AUTH_ENABLED=false``, and
    are treated as ``connector_not_configured`` under ``AUTH_ENABLED=true``
    (LUM-928: ``app_settings`` is not a key source).
    """
    if not isinstance(api_key_env, str) or not api_key_env:
        return None
    return LLM_CONNECTOR_BY_ENV.get(api_key_env)


def vendor_label_for_connector(connector_id: str) -> str:
    """Return a human-readable vendor label (e.g. ``"Anthropic"``).

    Falls back to ``connector_id`` unchanged for unknown ids — defensive,
    should never happen because the connector id was just resolved from
    a known ``api_key_env``.
    """
    return _VENDOR_LABEL_BY_CONNECTOR.get(connector_id, connector_id)


_STORED_SERVING_TIERS: frozenset[str] = frozenset({"user", "household", "system"})


@dataclass(frozen=True)
class CredentialSnapshot:
    """The stored-tier walk per ``llm_*`` connector for one user (LUM-928).

    ``tiers`` maps a connector id to what :func:`credential_tiers.runtime_tier_from_records`
    returns with the env tier off: ``"user"``, ``"household"``, ``"system"`` or
    ``"disabled"``. A connector that is absent reads ``"none"``. The env tier is
    left to :func:`key_tier`, which knows the ``api_key_env`` and the auth mode.

    It replaced a ``set`` of serving connectors, which could not tell a
    switched-off row from a missing one, so an env key under sign-in off
    brought a switched-off model back on the model-list path.
    """

    tiers: Mapping[str, RuntimeTier] = field(default_factory=dict)

    def tier(self, connector: str) -> RuntimeTier:
        return self.tiers.get(connector, "none")

    def __contains__(self, connector: object) -> bool:
        """True if a stored tier serves ``connector`` (env not included)."""
        return isinstance(connector, str) and self.tier(connector) in _STORED_SERVING_TIERS

    @classmethod
    def from_serving(cls, connectors: Iterable[str]) -> CredentialSnapshot:
        """A snapshot in which each connector is served from the user tier."""
        return cls({connector: "user" for connector in connectors})


def env_fallback_usable(api_key_env: str) -> bool:
    """True if the resolver's env tier would serve ``api_key_env``.

    Only under ``AUTH_ENABLED=false``, and only for a value that is not blank
    after ``strip()``: ``_resolve_env_fallback`` hands back a blank value, and
    :func:`effective_api_key` then raises ``ConnectorNotConfigured``.
    """
    if auth_enabled() or not api_key_env:
        return False
    return bool(os.environ.get(api_key_env, "").strip())


def household_view_user_id() -> str | None:
    """The user whose keys the household-view screens should count, or ``None``.

    For callers with no request user that show "the household's view": the
    dashboard settings and status page, the LibreChat model list, the household
    default model. Under ``AUTH_ENABLED=true`` this is ``None`` (they keep the
    household-toggle view). Under ``AUTH_ENABLED=false`` every request, chat
    included, runs as the single user ``"default"``, so these screens count the
    keys that user's chat can use (LUM-928).

    Never use it to build a provider: ``config.get_llm_provider(..., None)``
    keeps its ``_global`` slot and its own walk (ADR 244).
    """
    if auth_enabled():
        return None
    from auth import _DEV_USER_ID

    return _DEV_USER_ID


def _stored_tier(user_id: str | None, connector: str) -> RuntimeTier:
    """Where the resolver would stop among the stored tiers, from metadata only.

    The user tier is read only for a real ``user_id``; the shared tiers only
    when the user tier is absent (LUM-850: a disabled user row stops the walk).
    The env tier is not considered here — :func:`key_tier` adds it.

    An unexpected error reads as ``"none"`` rather than making every cloud model
    look available; under sign-in off an env key can still serve (K9, the one
    deliberate difference from the resolver, which would raise).
    """
    try:
        user_rec = ccs.get_record(user_id, connector) if user_id else None
        household = user_rec is None and ct.household_get_record(connector) is not None
        system = user_rec is None and not household and ct.system_get_record(connector) is not None
    except Exception:
        _log.exception(
            "key walk: unexpected error reading records user_id=%s connector=%s",
            user_id,
            connector,
        )
        return "none"
    return ct.runtime_tier_from_records(
        user_rec, household_present=household, system_present=system
    )


def key_tier(
    user_id: str | None,
    api_key_env: str,
    *,
    snapshot: CredentialSnapshot | None = None,
) -> RuntimeTier:
    """The tier :func:`effective_api_key` would use for this caller, from metadata only.

    The one key walk behind ``config.is_model_enabled`` / ``model_disabled_reason``,
    the model-list snapshot hint and the dashboard key status (LUM-928). It
    mirrors :func:`effective_api_key` branch by branch:

    * unmapped ``api_key_env`` → the env var under sign-in off, else nothing;
    * no user under sign-in on → ``"none"`` (``config.get_llm_provider`` raises
      ``TypeError`` for that caller before the resolver is reached);
    * otherwise user → household → system (the user tier only for a real user),
      then env under sign-in off; a switched-off user row stops the walk.

    ``snapshot`` is a per-user hint from :func:`get_user_credentials_snapshot`;
    it is ignored when ``user_id`` is ``None``. Metadata cannot see a stored key
    that fails to decrypt or is blank after strip; the resolver raises on both
    and this walk still names the tier (as with a record read error, K9).
    Kept equal to the resolver by
    ``tests/test_credential_tier_runtime_wiring.py::test_key_tier_agrees_with_the_resolver``.
    """
    connector = connector_for_api_key_env(api_key_env)
    env_ok = env_fallback_usable(api_key_env)
    if connector is None:
        return "env" if env_ok else "none"
    if not user_id and auth_enabled():
        return "none"
    if snapshot is not None and user_id:
        stored = snapshot.tier(connector)
    else:
        stored = _stored_tier(user_id, connector)
    if stored == "none" and env_ok:
        return "env"
    return stored


def get_user_credentials_snapshot(user_id: str | None) -> CredentialSnapshot:
    """Snapshot of the stored-tier walk for every ``llm_*`` connector of ``user_id``.

    Used by ``routes/chat.py::list_models`` to avoid N point queries per
    ``/v1/models`` call. Returns an empty snapshot for ``user_id is None``.

    LUM-928: it records the tier, not just membership, so a switched-off user
    row (``"disabled"``) stops an env key under sign-in off, exactly where
    the resolver stops.

    **Cost contract (LUM-24).** Three constant-cost queries per call —
    one per tier — pinned by
    ``tests/test_llm_connector_map.py::test_snapshot_uses_single_query``.
    The property that matters is that the count does NOT scale with the
    number of models or connectors; it was one query when only the
    per-user tier was consulted, and adding household + system keeps it
    O(1). It must never become a point query per model.

    Household and system rows are keyed by ``(connector)`` alone, so they
    are identical for every member — which is exactly why they belong in
    this snapshot: without them a household LLM key resolves at chat time
    (see :func:`effective_api_key`) but its model is filtered out of
    ``/v1/models`` and never offered.

    **A disabled user row hides the model (LUM-850)**, household or system
    key notwithstanding: each connector goes through
    :func:`credential_tiers.runtime_tier_from_records`, the resolver's walk on
    metadata. That is why the per-user tier is read with
    :func:`connector_credentials.list_records` (whole records, ``enabled``
    included) rather than a ``WHERE enabled`` filter — filtering would turn a
    disabled row into an absent one and let the shared key through. It also
    keeps the SQL over ``user_connector_credentials`` inside the credential
    service. ``list_records`` returns every connector for the user (a handful
    of rows) and the ``llm_`` prefix is matched here, exactly, in Python.
    """
    if not user_id:
        return CredentialSnapshot()
    try:
        user_recs = {
            rec.connector: rec
            for rec in ccs.list_records(user_id)
            if rec.connector.startswith("llm_") and not rec.instance
        }
    except Exception:
        _log.exception(
            "get_user_credentials_snapshot: unexpected error for user_id=%s",
            user_id,
        )
        return CredentialSnapshot()

    # Household + system tiers. Each reader is one unparameterised list
    # query; failures degrade to "per-user only" rather than hiding the
    # user's own models behind a tier outage.
    shared: dict[str, set[str]] = {}
    for name, reader in (
        ("household", ct.household_list_records),
        ("system", ct.system_list_records),
    ):
        try:
            shared[name] = {rec.connector for rec in reader() if rec.connector.startswith("llm_")}
        except Exception:
            _log.exception(
                "get_user_credentials_snapshot: unexpected error reading %s for user_id=%s",
                reader.__name__,
                user_id,
            )
            shared[name] = set()

    candidates = set(user_recs) | shared["household"] | shared["system"]
    tiers: dict[str, RuntimeTier] = {}
    for connector in candidates:
        tier = ct.runtime_tier_from_records(
            user_recs.get(connector),
            household_present=connector in shared["household"],
            system_present=connector in shared["system"],
        )
        if tier != "none":
            tiers[connector] = tier
    return CredentialSnapshot(tiers)


def effective_api_key(user_id: str | None, api_key_env: str) -> str:
    """Resolve the per-user (or env-fallback) API key as a stripped string.

    Branches on :func:`auth.auth_enabled`:

    * ``AUTH_ENABLED=true``: registry-strict ``resolve(user_id, connector)``;
      env fallback is forbidden (the substrate ignores ``fallback_env``
      under auth-on by design — see ``connector_credentials.resolve``).
      Reads ``payload["api_key"]``.
    * ``AUTH_ENABLED=false``: substrate may fall back to
      ``os.environ[api_key_env]`` and return ``{"value": <env-val>}``;
      reads ``payload["value"]``.

    Exception contract:

    * :class:`ConnectorNotConfigured` — no row, no usable env fallback,
      OR the resolved key is the empty string after ``.strip()`` (covers
      both the per-user-row branch and the env-fallback branch — operator-
      identical from the user's POV).
    * :class:`CredentialUnavailable` — Fernet decrypt failed (propagated
      unchanged from the substrate) OR the decrypted payload is
      structurally malformed (missing or non-string ``api_key`` /
      ``value``). Folding the malformed-payload case into the existing
      503 vocabulary keeps the chat-route try/except shape simple at
      exactly two domain types.

    Unmapped envs (``connector_for_api_key_env`` returns ``None``):

    * ``AUTH_ENABLED=false``: read directly from ``os.environ[api_key_env]``;
      empty-after-strip raises :class:`ConnectorNotConfigured`. Preserves
      legacy behaviour for cloud envs that have not been added to the
      registry yet.
    * ``AUTH_ENABLED=true``: raises :class:`ConnectorNotConfigured`
      immediately; without a registered connector there is no way to
      produce a per-user key.
    """
    connector = connector_for_api_key_env(api_key_env)

    if connector is None:
        if auth_enabled():
            raise ConnectorNotConfigured(
                f"no llm_* connector registered for api_key_env={api_key_env!r}"
            )
        env_val = os.environ.get(api_key_env, "").strip()
        if not env_val:
            raise ConnectorNotConfigured(
                f"env var {api_key_env!r} is unset or blank under AUTH_ENABLED=false"
            )
        return env_val

    # LUM-24: user → household → system → env. The env tier keeps the
    # `{"value": ...}` shape documented above, so this is a drop-in for
    # the former `ccs.resolve(...)` (per-user + env only).
    #
    # LUM-834 chunk B — there is deliberately NO `is_disabled` guard in this
    # function, and the absence is the design rather than an oversight.
    #
    # The other five env-fallback branches in this codebase read `get_payload`
    # and fall through to an env var themselves, so each needs its own check.
    # This one does not: for a real user it delegates to
    # `resolve_runtime_credential`, whose tier-1 second read raises before its
    # tier-4 env fallback is ever consulted. The two env reads that DO live
    # here are unguardable by construction — the `connector is None` branch
    # above has no registered connector to ask about, and the `else` branch
    # below has no user, so a per-user flag has no meaning.
    #
    # llm's protection is therefore the tier-1 check. Adding a redundant guard
    # here would also break the mutation-check pair, which relies on "remove
    # one loader guard" and "remove the tier-1 check" being distinct edits.
    if user_id:
        payload = ct.resolve_runtime_credential(
            user_id, connector, fallback_env=api_key_env
        ).payload
    else:
        # No user context — the auth-off global slot
        # (``config.get_llm_provider(..., user_id=None)``). The resolver
        # rejects an empty ``caller_user_id`` outright rather than
        # quietly querying for one, so the shared tiers are walked
        # explicitly here. Household and system rows are keyed by
        # ``(connector)`` alone and so are perfectly well-defined
        # without a caller; only the per-user tier is meaningless.
        payload = ct.household_get_payload(connector)
        if payload is None:
            payload = ct.system_get_payload(connector)
        if payload is None:
            # Raises ConnectorNotConfigured when the env is unusable too,
            # which is the terminal behaviour callers already expect.
            payload = ccs.resolve("", connector, fallback_env=api_key_env)
    # Substrate guarantees dict; defence-in-depth in case of programming error.
    if not isinstance(payload, dict):
        raise CredentialUnavailable(
            f"payload for connector={connector!r} is not a JSON object "
            f"(got {type(payload).__name__})"
        )

    # Auth-on per-user-row payload uses {"api_key": ...}; auth-off env-fallback
    # uses the substrate's documented {"value": ...} shape.
    payload_key = "value" if "value" in payload and not auth_enabled() else "api_key"
    try:
        api_key: Any = payload[payload_key]
    except KeyError as exc:
        raise CredentialUnavailable(
            f"payload for connector={connector!r} is missing required key {payload_key!r}"
        ) from exc
    if not isinstance(api_key, str):
        raise CredentialUnavailable(
            f"payload[{payload_key!r}] for connector={connector!r} is not a string "
            f"(got {type(api_key).__name__})"
        )

    api_key = api_key.strip()
    if not api_key:
        raise ConnectorNotConfigured(
            f"resolved api_key for connector={connector!r} is empty after strip "
            f"(user_id={user_id!r}, env={api_key_env!r})"
        )
    return api_key
