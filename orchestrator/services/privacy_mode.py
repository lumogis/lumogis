# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Privacy level policy resolution and enforcement (LUM-194, LUM-1092, LUM-1125).

``allows(user_id, use)`` is the one question the rest of Core asks.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import NoReturn

from actions.audit import write_audit
from models.actions import AuditEntry
from models.privacy_mode import InstancePrivacyMode
from models.privacy_mode import OutboundUse
from models.privacy_mode import PrivacyUserRestriction
from settings_store import get_setting

import config

_log = logging.getLogger(__name__)

PRIVACY_FALLBACK_MESSAGE = (
    "Your privacy level keeps this answer on this computer. This reply used your local model "
    "({model}); complex synthesis may be slower or lower quality."
)

_RANK: dict[InstancePrivacyMode, int] = {
    InstancePrivacyMode.LOCAL_ONLY: 0,
    InstancePrivacyMode.ALLOW_LOOKUPS: 1,
    InstancePrivacyMode.ALLOW_CLEANED: 2,
    InstancePrivacyMode.ALLOW_CLOUD: 3,
}

# What a member's own choice caps their level at (``inherit`` = no own limit).
_RESTRICTION_CAP: dict[PrivacyUserRestriction, InstancePrivacyMode] = {
    PrivacyUserRestriction.INHERIT: InstancePrivacyMode.ALLOW_CLOUD,
    PrivacyUserRestriction.ALLOW_CLEANED: InstancePrivacyMode.ALLOW_CLEANED,
    PrivacyUserRestriction.ALLOW_LOOKUPS: InstancePrivacyMode.ALLOW_LOOKUPS,
    PrivacyUserRestriction.LOCAL_ONLY: InstancePrivacyMode.LOCAL_ONLY,
}

# Level -> outbound uses it allows. A new outbound use adds a member and a column here.
_ALLOWED_USES: dict[InstancePrivacyMode, frozenset[OutboundUse]] = {
    InstancePrivacyMode.LOCAL_ONLY: frozenset(),
    InstancePrivacyMode.ALLOW_LOOKUPS: frozenset({OutboundUse.ONLINE_LOOKUP}),
    # ONLINE_AI (raw text) is missing on purpose: a feature that only knows that question
    # stays at home at this level.
    InstancePrivacyMode.ALLOW_CLEANED: frozenset(
        {OutboundUse.ONLINE_LOOKUP, OutboundUse.ONLINE_AI_CLEANED}
    ),
    InstancePrivacyMode.ALLOW_CLOUD: frozenset(
        {OutboundUse.ONLINE_LOOKUP, OutboundUse.ONLINE_AI_CLEANED, OutboundUse.ONLINE_AI}
    ),
}

# app_settings key: an admin has saved a household level since the cleaned level exists, so
# the one-time offer of it is over.
CLEANED_OFFER_ANSWERED_KEY = "privacy_cleaned_offer_answered"


class PrivacyModeBlocked(Exception):
    """Raised when the privacy level keeps AI local and no local fallback exists."""

    def __init__(
        self,
        model_name: str,
        *,
        effective_policy: str = InstancePrivacyMode.LOCAL_ONLY.value,
    ) -> None:
        self.model_name = model_name
        self.effective_policy = effective_policy
        super().__init__(
            f"Your privacy level keeps this answer on this computer. "
            f"Online model '{model_name}' is not permitted."
        )


@dataclass(frozen=True)
class EffectivePrivacy:
    instance_mode: InstancePrivacyMode
    instance_effective: InstancePrivacyMode
    user_restriction: PrivacyUserRestriction
    effective: InstancePrivacyMode


def _load_instance_mode(store) -> InstancePrivacyMode:
    raw = get_setting("privacy_mode", store)
    if raw is None or not str(raw).strip():
        return InstancePrivacyMode.LOCAL_ONLY
    try:
        return InstancePrivacyMode(str(raw).strip())
    except ValueError:
        return InstancePrivacyMode.LOCAL_ONLY


def _load_user_restriction(user_id: str) -> PrivacyUserRestriction:
    ms = config.get_metadata_store()
    # SCOPE-EXEMPT: per-user privacy preference row (not scope-gated household data).
    row = ms.fetch_one(
        "SELECT restriction FROM privacy_user_settings WHERE user_id = %s",
        (user_id,),
    )
    if not row:
        return PrivacyUserRestriction.INHERIT
    raw = row.get("restriction") or PrivacyUserRestriction.INHERIT.value
    try:
        return PrivacyUserRestriction(str(raw))
    except ValueError:
        # Fail closed: an unknown stored choice reads as the strictest level.
        return PrivacyUserRestriction.LOCAL_ONLY


def _effective_level(
    instance_mode: InstancePrivacyMode, restriction: PrivacyUserRestriction
) -> InstancePrivacyMode:
    """The stricter of the household level and the member's own cap."""
    return min(instance_mode, _RESTRICTION_CAP[restriction], key=_RANK.__getitem__)


def effective_privacy_mode(user_id: str | None) -> EffectivePrivacy:
    """Resolve instance + per-user effective privacy level."""
    from auth import auth_enabled

    store = config.get_metadata_store()
    instance_mode = _load_instance_mode(store)

    if auth_enabled() and user_id is not None:
        user_restriction = _load_user_restriction(user_id)
        effective = _effective_level(instance_mode, user_restriction)
    else:
        user_restriction = PrivacyUserRestriction.INHERIT
        effective = instance_mode

    return EffectivePrivacy(
        instance_mode=instance_mode,
        instance_effective=instance_mode,
        user_restriction=user_restriction,
        effective=effective,
    )


class PrivacyLevelUnreadable(Exception):
    """The privacy level could not be read (store error), as distinct from "no"."""


def allows_or_raise(user_id: str | None, use: OutboundUse) -> bool:
    """Like :func:`allows`, but an unreadable level raises :class:`PrivacyLevelUnreadable`.

    One level read, so "the level says no" and "the level could not be read"
    can never disagree between two calls (LUM-1102: a background job must retry
    on an unreadable level, never show it as "your privacy level").
    """
    if not isinstance(use, OutboundUse):
        return False
    try:
        level = effective_privacy_mode(user_id).effective
    except Exception as exc:  # noqa: BLE001 - any read error is "unreadable"
        raise PrivacyLevelUnreadable(type(exc).__name__) from None
    return use in _ALLOWED_USES.get(level, frozenset())


def allows(user_id: str | None, use: OutboundUse) -> bool:
    """May this member (``None`` = the household) make this kind of outbound use?

    Fails closed and never raises: a ``use`` that is not an ``OutboundUse``, an
    unknown level, or an unreadable level all answer ``False``.
    """
    try:
        return allows_or_raise(user_id, use)
    except PrivacyLevelUnreadable as exc:
        _log.warning(
            "privacy_mode: level unreadable (%s); refusing %s",
            exc,
            use.value,
        )
        return False


def is_remote_model(model_name: str) -> bool:
    """Fail-closed: remote = not positively local."""
    return not config.is_local_model(model_name)


def blocks_remote_models(user_id: str | None) -> bool:
    """Online-AI shorthand: ``not allows(user_id, OutboundUse.ONLINE_AI)``."""
    return not allows(user_id, OutboundUse.ONLINE_AI)


def record_privacy_block(
    *,
    requested_model: str,
    user_id: str | None,
    policy: EffectivePrivacy | None = None,
) -> None:
    pol = policy or effective_privacy_mode(user_id)
    summary = {
        "decline_type": "external_call_denied",
        "reason": "privacy_mode_block",
        "requested_model": requested_model,
        "effective_policy": pol.effective.value,
        "instance_mode": pol.instance_mode.value,
        "user_restriction": pol.user_restriction.value,
    }
    write_audit(
        AuditEntry(
            action_name="privacy_mode_block",
            connector="llm",
            mode="privacy_gate",
            user_id=user_id or "default",
            input_summary=json.dumps(summary),
            result_summary="",
            reverse_action=None,
        )
    )


def record_unapproved_call(*, requested_model: str, user_id: str | None) -> None:
    """Audit an online call whose text is not what the member approved. Never raises.

    The caller refuses the call whatever happens here; the row holds no text.
    """
    _log.warning("privacy_mode: online call refused, not the approved text")
    summary = {
        "decline_type": "external_call_denied",
        "reason": "not_approved",
        "requested_model": requested_model,
    }
    try:
        write_audit(
            AuditEntry(
                action_name="privacy_mode_block",
                connector="llm",
                mode="privacy_gate",
                user_id=user_id or "default",
                input_summary=json.dumps(summary),
                result_summary="",
                reverse_action=None,
            )
        )
    except Exception as exc:  # noqa: BLE001 - the refusal must not depend on the audit row
        _log.warning("privacy_mode: audit row not written (%s)", type(exc).__name__)


def _refuse(
    model_name: str, user_id: str | None, use: OutboundUse = OutboundUse.ONLINE_AI
) -> NoReturn:
    """Write the audit row and raise ``PrivacyModeBlocked``; fail closed if unreadable."""
    try:
        pol = effective_privacy_mode(user_id)
    except Exception as exc:  # noqa: BLE001 - fail closed on any read error
        _log.warning("privacy_mode: level unreadable on refusal (%s)", type(exc).__name__)
        raise PrivacyModeBlocked(
            model_name, effective_policy=InstancePrivacyMode.LOCAL_ONLY.value
        ) from None
    if use in _ALLOWED_USES.get(pol.effective, frozenset()):
        # `allows` refused because its read failed; this read says otherwise.
        _log.warning("privacy_mode: level changed between reads; refusing")
        raise PrivacyModeBlocked(model_name, effective_policy=InstancePrivacyMode.LOCAL_ONLY.value)
    record_privacy_block(requested_model=model_name, user_id=user_id, policy=pol)
    raise PrivacyModeBlocked(model_name, effective_policy=pol.effective.value)


def assert_remote_allowed(
    model_name: str, user_id: str | None, *, use: OutboundUse = OutboundUse.ONLINE_AI
) -> None:
    """Raise PrivacyModeBlocked when the level refuses this use of a remote model."""
    if is_remote_model(model_name):
        assert_use_allowed(model_name, user_id, use=use)


def assert_use_allowed(model_name: str, user_id: str | None, *, use: OutboundUse) -> None:
    """The same for a model the caller already knows to be online.

    It does not ask again whether the name is local: Ollama's list can change in between.
    """
    if not allows(user_id, use):
        _refuse(model_name, user_id, use)


def resolve_local_fallback_model(user_id: str | None) -> str | None:
    """Pick a local model for chat/job fallback when the privacy level keeps AI local."""
    from services import standard_model

    store = config.get_metadata_store()
    blocks = blocks_remote_models(user_id)

    default_raw = get_setting("default_model", store)
    if default_raw:
        default_raw = config.canonical_model_name(default_raw)
    if (
        default_raw
        and not standard_model.is_unchosen(default_raw)
        and config.is_local_model(default_raw)
    ):
        if config.is_model_enabled(
            default_raw,
            user_id=user_id,
            _privacy_blocks_remote=blocks,
        ):
            return default_raw

    for name, cfg in config.get_all_models_config().items():
        if standard_model.is_retired(cfg) or not config.is_local_model(name):
            continue
        if config.is_model_enabled(
            name,
            user_id=user_id,
            _privacy_blocks_remote=blocks,
        ):
            return name
    return None


def build_privacy_metadata(*, requested_model: str, effective_model: str) -> dict:
    return {
        "fallback_applied": True,
        "requested_model": requested_model,
        "message": PRIVACY_FALLBACK_MESSAGE.format(model=effective_model),
    }


def resolve_model_for_request(
    requested_model: str,
    user_id: str | None,
) -> tuple[str, dict | None]:
    """Return (effective_model, optional lumogis.privacy metadata for chat fallback)."""
    if not is_remote_model(requested_model):
        return requested_model, None

    if allows(user_id, OutboundUse.ONLINE_AI):
        return requested_model, None

    fallback = resolve_local_fallback_model(user_id)
    if fallback is None:
        _refuse(requested_model, user_id)

    _log.info(
        "privacy_mode: fallback %s -> %s (user=%s)",
        requested_model,
        fallback,
        user_id,
    )
    return fallback, build_privacy_metadata(
        requested_model=requested_model,
        effective_model=fallback,
    )


def resolve_job_model(requested_model: str | None, user_id: str | None) -> str | None:
    """Background jobs: swap to local fallback or skip when unavailable."""
    # A task without a model is skipped; it must never turn into another one.
    if requested_model is None:
        return None
    try:
        effective, meta = resolve_model_for_request(requested_model, user_id)
        if meta:
            _log.info(
                "privacy_mode: background fallback %s -> %s (user=%s)",
                requested_model,
                effective,
                user_id,
            )
        return effective
    except PrivacyModeBlocked:
        _log.warning(
            "privacy_mode: no local fallback for background model=%s user=%s; skipping LLM",
            requested_model,
            user_id,
        )
        return None


def household_level_updates(level: InstancePrivacyMode) -> dict[str, str]:
    """The settings rows an admin's choice of a household level writes."""
    return {"privacy_mode": level.value, CLEANED_OFFER_ANSWERED_KEY: "true"}


def _offers_cleaned_level(mode: InstancePrivacyMode) -> bool:
    """A household that already allowed online AI is offered the cleaned level once."""
    return (
        mode is InstancePrivacyMode.ALLOW_CLOUD
        and get_setting(CLEANED_OFFER_ANSWERED_KEY, config.get_metadata_store()) != "true"
        and _text_cleaner() != "low_memory"
    )


def _text_cleaner() -> str:
    """What the cleaned level needs: ``on``, ``off`` or ``low_memory``."""
    from services import text_cleaner_toggle

    return text_cleaner_toggle.readiness()


def get_instance_privacy_settings() -> dict:
    pol = effective_privacy_mode(None)
    return {
        "privacy_mode": pol.instance_mode.value,
        "privacy_effective": pol.instance_effective.value,
        "privacy_choices": [level.value for level in _RANK],
        "privacy_cleaned_offer": _offers_cleaned_level(pol.instance_mode),
        "privacy_text_cleaner": _text_cleaner(),
    }


def get_me_privacy_mode(user_id: str) -> dict:
    pol = effective_privacy_mode(user_id)
    h = _RANK[pol.instance_mode]
    return {
        "instance": {
            "privacy_mode": pol.instance_mode.value,
            "privacy_effective": pol.instance_effective.value,
        },
        "user_restriction": pol.user_restriction.value,
        "privacy_effective": pol.effective.value,
        "choices": [lvl.value for lvl in _RANK if _RANK[lvl] <= h],
        "health_online": health_may_go_online(user_id),
    }


def health_may_go_online(user_id: str) -> bool:
    """The member's own choice to let health text go online as cleaned text (LUM-1126).

    Off unless they turned it on, and off when it cannot be read.
    """
    try:
        # SCOPE-EXEMPT: per-user privacy preference row (not scope-gated household data).
        row = config.get_metadata_store().fetch_one(
            "SELECT health_online FROM privacy_user_settings WHERE user_id = %s", (user_id,)
        )
    except Exception as exc:  # noqa: BLE001 - fail closed: health stays home
        _log.warning("privacy_mode: health choice unreadable (%s)", type(exc).__name__)
        return False
    return bool(row) and row.get("health_online") is True


def set_health_may_go_online(user_id: str, allowed: bool) -> None:
    """Save the choice. Turning it on needs a level at which cleaned text may go online."""
    from fastapi import HTTPException

    if allowed and not allows(user_id, OutboundUse.ONLINE_AI_CLEANED):
        raise HTTPException(status_code=403, detail="health_online_denied")
    # SCOPE-EXEMPT: caller-owned privacy preference row only.
    config.get_metadata_store().execute(
        """
        INSERT INTO privacy_user_settings (user_id, health_online, updated_at)
        VALUES (%s, %s, NOW())
        ON CONFLICT (user_id) DO UPDATE
          SET health_online = EXCLUDED.health_online,
              updated_at = NOW()
        """,
        (user_id, allowed),
    )


def check_me_privacy_restriction(user_id: str, restriction: PrivacyUserRestriction) -> None:
    """403 when the member may not choose ``restriction``. Saves nothing."""
    from fastapi import HTTPException

    pol = effective_privacy_mode(user_id)
    h = _RANK[pol.instance_mode]
    lookups = _RANK[InstancePrivacyMode.ALLOW_LOOKUPS]

    if restriction == PrivacyUserRestriction.INHERIT:
        # Under Local only, clearing a stored choice changes nothing visible but
        # would loosen the member the day the household level rises (ADR).
        if h < lookups and pol.user_restriction is not PrivacyUserRestriction.INHERIT:
            raise HTTPException(status_code=403, detail="privacy_restriction_denied")
    elif _RANK[_RESTRICTION_CAP[restriction]] > h:
        raise HTTPException(status_code=403, detail="privacy_restriction_denied")


def patch_me_privacy_mode(user_id: str, restriction: PrivacyUserRestriction) -> dict:
    check_me_privacy_restriction(user_id, restriction)
    if restriction == PrivacyUserRestriction.INHERIT:
        ms = config.get_metadata_store()
        # SCOPE-EXEMPT: caller-owned privacy preference row only. The row stays when it also
        # holds the member's health choice (LUM-1126).
        ms.execute(
            "DELETE FROM privacy_user_settings WHERE user_id = %s AND NOT health_online",
            (user_id,),
        )
        # SCOPE-EXEMPT: the caller's own row.
        ms.execute(
            "UPDATE privacy_user_settings SET restriction = 'inherit', updated_at = NOW() "
            "WHERE user_id = %s",
            (user_id,),
        )
        return get_me_privacy_mode(user_id)

    # local_only, or another level that the household's own level permits.
    ms = config.get_metadata_store()
    ms.execute(
        """
        INSERT INTO privacy_user_settings (user_id, restriction, updated_at)
        VALUES (%s, %s, NOW())
        ON CONFLICT (user_id) DO UPDATE
          SET restriction = EXCLUDED.restriction,
              updated_at = NOW()
        """,
        (user_id, restriction.value),
    )
    return get_me_privacy_mode(user_id)
