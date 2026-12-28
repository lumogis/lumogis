# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Which of the two local models is this home's standard.

Two fixed ``models.yaml`` entries, ``gemma-standard`` and ``llama``, and one stored
choice (``app_settings.standard_model``) that names one of them. A new home gets the
bigger model only when this computer can run it; a home that already exists keeps the
small one until an admin changes it, so an update never switches a model by itself.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from dataclasses import dataclass
from typing import Literal
from typing import get_args

import ollama_client
from settings_store import get_setting
from settings_store import put_settings

import config

_log = logging.getLogger(__name__)

GEMMA = "gemma-standard"
SMALL = "llama"
SETTING_KEY = "standard_model"
AUDIT_ACTION = "standard_model.changed"
# 32 GB nominal, less what the firmware and Linux keep.
MIN_MEMORY_BYTES = 28 << 30
# Less of the loaded model than this on the card: the card is too small.
MIN_ON_CARD_BYTES = 4 << 30

Model = Literal["gemma-standard", "llama"]
Source = Literal["first_run", "existing", "operator", "admin"]
Reason = Literal["ok", "memory", "no_card", "ollama_elsewhere", "operator", "existing", "admin"]
CheckReason = Literal["ok", "memory", "no_card", "ollama_elsewhere"]
Notice = Literal["small", "slow"]


class NotInstalled(Exception):
    """The model asked for is not in Ollama, or ``models.yaml`` has no entry for it."""


class OllamaUnreachable(Exception):
    pass


@dataclass(frozen=True)
class Choice:
    model: Model
    source: Source
    reason: Reason
    passed: bool  # the computer check passed when the choice was made


@dataclass(frozen=True)
class ComputerCheck:
    memory_bytes: int | None
    graphics_card: bool
    bundled_ollama: bool
    passes: bool
    reason: CheckReason


_choice: Choice | None = None
_loaded = False


def _reset_for_tests() -> None:
    global _choice, _loaded
    _choice = None
    _loaded = False


def choice() -> Choice | None:
    return _choice


def current() -> str:
    """The standard model's name. No I/O beyond the cached ``models.yaml``."""
    # An operator's own older models.yaml may not know the bigger model.
    if _choice is not None and _choice.model == GEMMA and GEMMA in config._load_models_yaml():
        return GEMMA
    return SMALL


def is_standard_tag(tag: str) -> bool:
    """Is ``tag`` the Ollama model of this home's standard?"""
    from services.default_model import same_tag

    ensure_loaded()
    standard = config._load_models_yaml().get(current(), {}).get("model")
    # Ollama ignores case in model names.
    return isinstance(standard, str) and same_tag(standard.lower(), tag.lower())


def computer_check() -> ComputerCheck:
    """Can this computer run the bigger model? Makes no network call."""
    from services.graph_status import total_memory_bytes

    memory = total_memory_bytes()
    card = config.get_graphics_card()
    bundled = config.is_bundled_ollama()
    reason: CheckReason = "ok"
    if not bundled:
        reason = "ollama_elsewhere"
    elif not card:
        reason = "no_card"
    elif memory is None or memory < MIN_MEMORY_BYTES:
        reason = "memory"
    return ComputerCheck(memory, card, bundled, reason == "ok", reason)


def _parse(raw: str) -> Choice | None:
    try:
        data = json.loads(raw)
        model = data["model"]
    except (ValueError, TypeError, KeyError):
        return None
    if model not in get_args(Model):
        return None
    source, reason = data.get("source"), data.get("reason")
    return Choice(
        model=model,
        source=source if source in get_args(Source) else "admin",
        reason=reason if reason in get_args(Reason) else "admin",
        passed=data.get("passed") is True,
    )


def _existing_home(store) -> bool:
    """A user, or a database set up over an hour ago (homes without sign-in have no user)."""
    from services import users

    if users.count_users() > 0:
        return True
    row = store.fetch_one("SELECT to_regclass('public.schema_migrations') AS t")
    if not row or row.get("t") is None:
        return False
    row = store.fetch_one(
        "SELECT MIN(applied_at) < NOW() - INTERVAL '1 hour' AS old FROM schema_migrations"
    )
    return bool(row and row.get("old"))


def _decide_new_home() -> Choice:
    check = computer_check()
    entry = config._load_models_yaml().get(GEMMA)
    extra = config.get_ollama_extra_models()
    if extra is not None:
        # The operator's own download list decides.
        named = entry is not None and entry["model"] in extra
        return Choice(GEMMA if named else SMALL, "operator", "operator", check.passes)
    model: Model = GEMMA if check.passes and entry is not None else SMALL
    return Choice(model, "first_run", check.reason, check.passes)


def load_or_decide() -> bool:
    """Load the stored choice, or make and store it. ``False``: try again later.

    Must run before Core creates a bootstrap admin, which would make a new home look
    like an existing one.
    """
    global _choice, _loaded
    try:
        from services import users

        store = config.get_metadata_store()
        raw = get_setting(SETTING_KEY, store)
        stored = _parse(raw) if raw else None
        if raw and stored is None:
            # Not ours to repair: someone may have written it on purpose.
            _log.warning("standard_model: stored value unreadable; using %s", SMALL)
            _choice, _loaded = None, True
            return True
        # Until the first account exists, a graphics card or a changed download list
        # still counts after the first start.
        if stored is not None and not (
            stored.source in ("first_run", "operator") and users.count_users() == 0
        ):
            _choice, _loaded = stored, True
            return True
        if stored is None and _existing_home(store):
            decided = Choice(SMALL, "existing", "existing", computer_check().passes)
        else:
            decided = _decide_new_home()
        put_settings(store, {SETTING_KEY: json.dumps(asdict(decided))})
    except Exception as exc:  # noqa: BLE001 - never fatal; the small model until it works
        _log.warning("standard_model: choice not loaded (%s)", type(exc).__name__)
        return False
    _choice, _loaded = decided, True
    _log.info(
        "event=standard_model model=%s source=%s reason=%s",
        decided.model,
        decided.source,
        decided.reason,
    )
    return True


def ensure_loaded() -> bool:
    """Load the choice if no earlier call managed to. True when the standard changed."""
    if _loaded:
        return False
    before = current()
    load_or_decide()
    return current() != before


def set_by_admin(model: Model, *, actor_user_id: str) -> None:
    """Make an installed model the standard; a household default on the old one moves along."""
    global _choice, _loaded
    from services import default_model

    entry = config._load_models_yaml().get(model)
    if entry is None:
        raise NotInstalled(model)
    try:
        present = ollama_client.model_present(entry["model"])
    except Exception as exc:
        raise OllamaUnreachable(type(exc).__name__) from exc
    if not present:
        raise NotInstalled(model)

    previous = current()
    chosen = Choice(model, "admin", "admin", computer_check().passes)
    put_settings(config.get_metadata_store(), {SETTING_KEY: json.dumps(asdict(chosen))})
    _choice, _loaded = chosen, True
    try:
        if model != previous and default_model.household_default_model(fallback=False) == previous:
            default_model.set_household_default_model(model, actor_user_id=actor_user_id)
    except Exception as exc:  # noqa: BLE001 - the standard is stored; the page shows the default
        _log.warning("standard_model: household default not moved (%s)", type(exc).__name__)
    default_model.audit(
        actor_user_id, {"model_id": model, "previous": previous}, action=AUDIT_ACTION
    )


def small_by_start() -> bool:
    """The home started on the small model and no admin has decided. Process state only."""
    return (
        _choice is not None and _choice.source in ("first_run", "operator") and current() == SMALL
    )


def notice(*, is_admin: bool, all_models: dict | None = None) -> Notice | None:
    """``small``: everyone should know answers are weak. ``slow``: admins only."""
    if small_by_start():
        from services.default_model import household_default_model

        # A household that picked another default is not running on the small model.
        default = household_default_model(all_models, fallback=False)
        return "small" if default in (None, "auto", SMALL) else None
    if (
        is_admin
        and current() == GEMMA
        and _choice is not None
        and _choice.passed
        and not computer_check().passes
    ):
        return "slow"
    return None
