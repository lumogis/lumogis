# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The household default model: the one model new chats start with (LUM-1061).

Stored as ``app_settings.default_model``. This module is the one place that
resolves it (legacy ``GET /settings``, admin Ollama discovery, ``GET
/api/v1/models``) and the v1 writer of it. The legacy ``PUT /settings`` keeps its
own "Unknown model" check.

The household default is **a configured model**, not "a model everyone can
use": under sign-in AI keys are per person, so an online model is off for
``user_id=None`` (``no_credentials``) whoever holds a key. Whether a member can
use the default is decided per member (Lumogis Web's ``pickStartModel`` over
that member's ``enabled`` flags).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from datetime import timezone
from typing import Any

from settings_store import get_setting
from settings_store import put_settings

import config

_log = logging.getLogger(__name__)

SETTING_KEY = "default_model"
# LUM-878: chat "Auto" (``services.routing.AUTO_MODEL_ID``) is a valid household default.
# It is not a configured model, so it is accepted by name, before the model-list checks.
AUTO_MODEL_ID = "auto"
AUDIT_ACTION = "household_default_model.changed"


class DefaultModelError(ValueError):
    """A refused household default. ``code`` is ``unknown_model`` or ``model_disabled``."""

    def __init__(self, code: str, reason: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.reason = reason


def read_stored_default() -> str | None:
    """The stored value as it is; ``None`` when unset. Raises when the store fails."""
    value = (get_setting(SETTING_KEY, config.get_metadata_store()) or "").strip()
    return value or None  # an empty stored value is "unset"


def _stored_default() -> str | None:
    try:
        return read_stored_default()
    except Exception as exc:  # noqa: BLE001 - callers fall back; say why once per read
        # Type name only: store errors can carry SQL or parameters in the message.
        _log.warning("default_model: household default unreadable — %s", type(exc).__name__)
        return None


def _current_name(stored: str | None, all_models: dict) -> str | None:
    """``stored`` under the name the model has now (a pulled Gemma was renamed)."""
    if not stored or stored == AUTO_MODEL_ID or stored in all_models:
        return stored  # no second Ollama listing
    return config.canonical_model_name(stored)


def _safe_is_enabled(name: str) -> bool:
    # LUM-928: sign-in on → None (household toggle view); sign-in off → the
    # single user "default", whose keys chat uses.
    from services.llm_connector_map import household_view_user_id

    try:
        return config.is_model_enabled(name, user_id=household_view_user_id())
    except Exception:
        return False


def household_default_model(all_models: dict | None = None, *, fallback: bool = True) -> str | None:
    """The household default model id.

    The stored value if it is a configured model; else (``fallback=True``) the
    first model enabled for no particular user, else the first configured model,
    else ``None``. ``fallback=False`` returns ``None`` instead of walking
    enablement (``GET /api/v1/models`` loads on every chat page; the client
    applies the same fallback per member).

    ``all_models`` is an already-loaded ``config.get_all_models_config()`` so a
    caller holding one does not trigger a second dynamic Ollama listing.
    """
    if all_models is None:
        all_models = config.get_all_models_config()
    stored = _current_name(_stored_default(), all_models)
    if stored == AUTO_MODEL_ID:
        return stored
    if stored and stored in all_models:
        return stored
    if not fallback:
        return None
    names = list(all_models.keys())
    for name in names:
        if _safe_is_enabled(name):
            return name
    return names[0] if names else None


def validate_default_model(name: str, *, admin_user_id: str | None) -> str:
    """Return the stripped name, or raise :class:`DefaultModelError`.

    The admin can only pick a model they can use themselves: the same list
    their own chat picker shows.
    """
    cleaned = (name or "").strip()
    if cleaned == AUTO_MODEL_ID:
        return cleaned  # Auto: every member can start on it (local first)
    if not cleaned or cleaned not in config.get_all_models_config():
        raise DefaultModelError("unknown_model")
    try:
        reason = config.model_disabled_reason(cleaned, user_id=admin_user_id)
    except config.UnknownModelError as exc:
        # A dynamic Ollama model removed between the listing and this lookup.
        raise DefaultModelError("unknown_model") from exc
    if reason is not None:
        raise DefaultModelError("model_disabled", reason)
    return cleaned


def audit(user_id: str, summary: dict[str, Any], *, action: str = AUDIT_ACTION) -> None:
    """One ``audit_log`` row; failures are logged, never raised (as ``graph_toggle._audit``)."""
    try:
        from actions.audit import AuditEntry
        from actions.audit import write_audit

        write_audit(
            AuditEntry(
                action_name=action,
                connector="admin",
                mode="system",
                input_summary=json.dumps(summary, default=str),
                result_summary=json.dumps({}, default=str),
                executed_at=datetime.now(timezone.utc),
                user_id=user_id,
            )
        )
    except Exception:
        _log.exception("default_model: audit write failed for %s", action)


def set_household_default_model(name: str, *, actor_user_id: str) -> str:
    """Validate, store and audit a new household default. Returns the stored id."""
    cleaned = validate_default_model(name, admin_user_id=actor_user_id)
    previous = _stored_default()
    put_settings(config.get_metadata_store(), {SETTING_KEY: cleaned})
    audit(actor_user_id, {"model_id": cleaned, "previous": previous})
    return cleaned


def stored_default_names_ollama_model(tag: str, all_models: dict | None = None) -> str | None:
    """The stored default if it names Ollama model ``tag`` (the tag itself, or an
    alias whose ``model`` is the tag), else ``None``.

    Call it **before** the model is removed: a dynamic alias disappears from the
    model list with the model.
    """
    stored = _stored_default()
    if not stored:
        return None
    if same_tag(stored, tag):
        return stored
    if all_models is None:
        try:
            all_models = config.get_all_models_config()
        except Exception:
            return None
    name = _current_name(stored, all_models)
    # The standard is not listed once the home stopped using it, but its tag is still its.
    cfg = all_models.get(name) or config._load_models_yaml().get(name) or {}
    model = cfg.get("model")
    return stored if isinstance(model, str) and same_tag(model, tag) else None


def same_tag(a: str, b: str) -> bool:
    """Ollama treats ``mistral`` and ``mistral:latest`` as one model."""

    def norm(t: str) -> str:
        t = t.strip()
        return t[: -len(":latest")] if t.endswith(":latest") else t

    return norm(a) == norm(b)


def clear_household_default(*, actor_user_id: str, previous: str, reason: str) -> None:
    """Clear the stored default (the model behind it was removed) and audit it."""
    put_settings(config.get_metadata_store(), {SETTING_KEY: ""})
    _log.info("default_model: household default %r cleared (%s)", previous, reason)
    audit(actor_user_id, {"model_id": None, "previous": previous, "reason": reason})
