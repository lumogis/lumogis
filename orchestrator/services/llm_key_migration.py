# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Move LLM keys out of plaintext ``app_settings`` into the encrypted system tier.

With sign-in off, the legacy dashboard (``PUT /api/v1/admin/settings`` with
``api_keys``) stored vendor keys as plaintext ``app_settings`` rows keyed by the
``api_key_env`` name. The chat-time resolver
(:func:`services.llm_connector_map.effective_api_key`) never read them, so a
model could be shown as usable and then fail (LUM-928).

* :func:`move_legacy_llm_keys` runs once per start (``main.py``) on an install
  that ran without sign-in (LUM-31, see :func:`_sign_in_was_on`). It is
  idempotent (the rows themselves are the state) and fail-open.
  Where sign-in was already on, leftover rows stay: moving them would switch
  online models on for every member.
* :func:`save_legacy_llm_key` is what ``PUT /settings`` now does with each key.

The move never changes the key chat uses today, and never deletes the only
readable copy of a key:

* an existing system-tier key wins; the plaintext row is deleted only when the
  system key reads back equal;
* a plaintext key that differs from a usable environment key (which chat uses
  today) is left in place, unused, and logged; one equal to it is deleted and
  not moved, so the environment key keeps its place (a system key would
  outrank a later ``.env`` rotation);
* a vendor with no registered ``llm_*`` connector has no encrypted home: its
  row is left in place and logged once per start.

Log lines start with ``llm key move:`` and carry env-var names and exception
type names only — never a key value, never a driver message (which can echo
the statement and its parameters).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from dataclasses import field

from auth import env_asks_for_sign_in
from services._credential_internals import CredentialUnavailable
from services._credential_internals import _get_multifernet
from services.llm_connector_map import LLM_CONNECTOR_BY_ENV
from services.llm_connector_map import connector_for_api_key_env
from services.llm_connector_map import env_fallback_usable
from settings_store import get_setting

import config
from services import credential_tiers as ct

_log = logging.getLogger(__name__)

_SYSTEM_ACTOR = "system"


@dataclass(frozen=True)
class MoveReport:
    """What :func:`move_legacy_llm_keys` did, by env-var name (never values)."""

    moved: tuple[str, ...] = ()
    kept_existing: tuple[str, ...] = ()
    cleared_blank: tuple[str, ...] = ()
    left_unmapped: tuple[str, ...] = ()
    left_differs: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    skipped_reason: str | None = None


@dataclass
class _Tally:
    moved: list[str] = field(default_factory=list)
    kept_existing: list[str] = field(default_factory=list)
    cleared_blank: list[str] = field(default_factory=list)
    left_unmapped: list[str] = field(default_factory=list)
    left_differs: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)

    def report(self, skipped_reason: str | None = None) -> MoveReport:
        return MoveReport(
            moved=tuple(self.moved),
            kept_existing=tuple(self.kept_existing),
            cleared_blank=tuple(self.cleared_blank),
            left_unmapped=tuple(self.left_unmapped),
            left_differs=tuple(self.left_differs),
            failed=tuple(self.failed),
            skipped_reason=skipped_reason,
        )


def _delete_legacy_row(api_key_env: str, *, expected: str | None = None) -> None:
    """Delete the plaintext row; with ``expected``, only if it still holds that value."""
    store = config.get_metadata_store()
    if expected is None:
        store.execute("DELETE FROM app_settings WHERE key = %s", (api_key_env,))
    else:
        store.execute(
            "DELETE FROM app_settings WHERE key = %s AND value = %s",
            (api_key_env, expected),
        )


def _read_legacy(api_key_env: str) -> str | None:
    """The stored plaintext value, or ``None`` for no row (or a non-text value)."""
    raw = get_setting(api_key_env, config.get_metadata_store())
    return raw if isinstance(raw, str) else None


def save_legacy_llm_key(api_key_env: str, value: str, *, actor: str) -> None:
    """Store a key sent to the legacy ``PUT /settings`` in the system tier.

    A non-blank value is written encrypted; a blank one deletes the system key
    (the endpoint's old "empty string clears the key" meaning, now aimed at the
    key's only home). Any plaintext copy in ``app_settings`` is then deleted.
    Raises ``ValueError`` for an env var with no ``llm_*`` connector (the route
    checks first) and lets ``CredentialUnavailable`` through (no credential key).
    """
    connector = connector_for_api_key_env(api_key_env)
    if connector is None:
        raise ValueError(f"no llm_* connector for {api_key_env}")
    stripped = value.strip()
    if stripped:
        ct.system_put_payload(connector, {"api_key": stripped}, actor=actor)
    else:
        ct.system_delete_payload(connector, actor=actor)
    _delete_legacy_row(api_key_env)


def _move_one(api_key_env: str, connector: str, raw: str, tally: _Tally) -> None:
    value = raw.strip()
    if not value:
        _delete_legacy_row(api_key_env)
        tally.cleared_blank.append(api_key_env)
        return

    if ct.system_get_record(connector) is not None:
        try:
            existing = ct.system_get_payload(connector)
        except Exception as exc:  # noqa: BLE001 — keep the only readable copy
            _log.error(
                "llm key move: %s not moved: the existing system-tier key cannot be read (%s)",
                api_key_env,
                type(exc).__name__,
            )
            tally.failed.append(api_key_env)
            return
        existing_key = (existing or {}).get("api_key")
        if isinstance(existing_key, str) and existing_key.strip() == value:
            _delete_legacy_row(api_key_env, expected=raw)
            tally.kept_existing.append(api_key_env)
            return
        _log.warning(
            "llm key move: %s in app_settings differs from the system-tier key, which chat "
            "uses; the app_settings copy was left in place and is not used. Delete it by "
            "saving the key again in the dashboard or under Connected services.",
            api_key_env,
        )
        tally.left_differs.append(api_key_env)
        return

    if env_fallback_usable(api_key_env):
        if os.environ.get(api_key_env, "").strip() != value:
            # Moving it would make the stale copy outrank the env key chat uses today.
            _log.warning(
                "llm key move: %s in app_settings differs from %s in the environment, which "
                "chat uses; the app_settings copy was left in place and is not used.",
                api_key_env,
                api_key_env,
            )
            tally.left_differs.append(api_key_env)
            return
        # Equal: the env key is the readable copy chat uses. Writing a system key
        # would pin it above .env, so a later .env rotation would stop working.
        _delete_legacy_row(api_key_env, expected=raw)
        _log.info("llm key move: %s matches the environment; plaintext copy removed", api_key_env)
        tally.kept_existing.append(api_key_env)
        return

    ct.system_put_payload(connector, {"api_key": value}, actor=_SYSTEM_ACTOR)
    if ct.system_get_payload(connector) != {"api_key": value}:
        raise RuntimeError("read-back mismatch")
    _delete_legacy_row(api_key_env, expected=raw)
    _log.info("llm key move: %s moved to the system tier", api_key_env)
    tally.moved.append(api_key_env)


def _warn_unmapped(tally: _Tally) -> None:
    envs = {
        cfg.get("api_key_env")
        for cfg in config._load_models_yaml().values()
        if isinstance(cfg, dict) and cfg.get("api_key_env")
    }
    for api_key_env in sorted(e for e in envs if e not in LLM_CONNECTOR_BY_ENV):
        raw = _read_legacy(api_key_env)
        if raw is not None and raw.strip():
            _log.warning(
                "llm key move: %s in app_settings is not used: no encrypted home exists for "
                "this vendor. Set %s in .env instead.",
                api_key_env,
                api_key_env,
            )
            tally.left_unmapped.append(api_key_env)


def _sign_in_was_on() -> bool:
    """Whether this install asked for sign-in before that became the only way.

    ``AUTH_ENABLED`` says so while the line is still in ``.env``. Without the line,
    existing accounts say it: somebody who tidies the line away later must not switch
    online models on for every member with a key left over from years ago.
    """
    if os.environ.get("AUTH_ENABLED", "").strip():
        return env_asks_for_sign_in()
    from services import users

    try:
        return users.count_users() > 0
    except Exception as exc:  # noqa: BLE001 — not known: leave the keys where they are
        _log.warning("llm key move: accounts could not be counted (%s)", type(exc).__name__)
        return True


def move_legacy_llm_keys() -> MoveReport:
    """Move mapped LLM keys from ``app_settings`` into the system tier.

    Never raises: Core must start whatever happens here.
    """
    if _sign_in_was_on():
        return MoveReport(skipped_reason="sign_in_was_on")
    tally = _Tally()
    try:
        found = {
            env: raw
            for env in sorted(LLM_CONNECTOR_BY_ENV)
            if (raw := _read_legacy(env)) is not None
        }
        if any(raw.strip() for raw in found.values()):
            try:
                _get_multifernet()
            except CredentialUnavailable:
                _log.warning(
                    "llm key move: LLM keys in app_settings were not moved: "
                    "LUMOGIS_CREDENTIAL_KEY is not set. Chat cannot use them either. "
                    "Set the key and restart."
                )
                return tally.report("no_credential_key")
        for api_key_env, raw in found.items():
            try:
                _move_one(api_key_env, LLM_CONNECTOR_BY_ENV[api_key_env], raw, tally)
            except Exception as exc:  # noqa: BLE001 — one vendor must not stop the rest
                _log.error("llm key move: %s not moved (%s)", api_key_env, type(exc).__name__)
                tally.failed.append(api_key_env)
        _warn_unmapped(tally)
    except Exception as exc:  # noqa: BLE001 — fail-open: never block start-up
        _log.error("llm key move: failed (%s); legacy keys left in place", type(exc).__name__)
    report = tally.report()
    if any(
        (
            report.moved,
            report.kept_existing,
            report.cleared_blank,
            report.left_unmapped,
            report.left_differs,
            report.failed,
        )
    ):
        _log.info(
            "llm key move: moved=%d kept=%d cleared=%d differs=%d unmapped=%d failed=%d",
            len(report.moved),
            len(report.kept_existing),
            len(report.cleared_blank),
            len(report.left_differs),
            len(report.left_unmapped),
            len(report.failed),
        )
    return report
