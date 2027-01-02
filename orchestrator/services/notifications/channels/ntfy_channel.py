# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""ntfy channel adapter — wraps existing :func:`config.get_notifier`."""

from __future__ import annotations

import os

from connectors.registry import NTFY
from models.notifications import ChannelDeliveryResult
from models.notifications import ChannelId
from models.notifications import NotificationTier
from models.notifications import NotificationType
from models.notifications import TypedNotification
from services.notifications.taxonomy import NTFY_PRIORITY_BY_TIER
from services.notifications.taxonomy import tier_for_type

import config
from services import triage_surfacing

# A topic is readable by anyone who knows its name, so these never carry the member's words,
# and they go only to the member's own topic. The morning message has a fixed text too (below).
# Every other type ntfy carries goes with its own text, also to a public server: the owner's
# decision (LUM-1228); the credential form warns about it.
_FIXED_TEXT_TYPES: dict[NotificationType, tuple[str, str]] = {
    NotificationType.REMINDER_DUE: ("Lumogis", "You have a reminder"),
}


def _fixed_text(notification: TypedNotification) -> tuple[tuple[str, str] | None, bool]:
    """``(text, own topic only)``. ``text`` is ``None`` when the notification's own goes."""
    ntype = notification.notification_type
    if ntype == NotificationType.SIGNAL_MORNING_BRIEF:
        # LUM-950: never the message itself, which can say that a window is open. The text is
        # built here, so a caller that gets it wrong still sends nothing private.
        count = (notification.metadata or {}).get("count")
        if isinstance(count, int) and count > 0:
            return triage_surfacing.brief_copy(count), False
        # A shared topic would ring every phone once per member.
        return ("Lumogis", "Your morning message is ready"), True
    fixed = _FIXED_TEXT_TYPES.get(ntype)
    return fixed, fixed is not None


def own_topic_ready(user_id: str) -> bool:
    """Whether ntfy can ring this member's **own** topic (LUM-1143).

    A household or system topic would ring every phone that subscribes, and the server's
    ``NTFY_TOPIC`` is nobody's own. A paused or missing credential is False.
    """
    from services.ntfy_runtime import load_ntfy_runtime_config

    from services import connector_credentials as ccs
    from services import credential_tiers

    if os.environ.get("NOTIFIER_BACKEND", "none") != "ntfy":
        return False
    try:
        load_ntfy_runtime_config(user_id)  # refuses a paused or incomplete one
        return credential_tiers.resolve_runtime_credential(user_id, NTFY).tier == "user"
    except (ccs.ConnectorNotConfigured, ccs.CredentialUnavailable):
        return False


class NtfyChannel:
    channel_id = ChannelId.NTFY

    def deliver(self, notification: TypedNotification) -> ChannelDeliveryResult:
        backend = os.environ.get("NOTIFIER_BACKEND", "none")
        if backend != "ntfy":
            return ChannelDeliveryResult(
                channel=ChannelId.NTFY,
                status="skipped",
                reason="deployment_unavailable",
            )

        from services.ntfy_runtime import load_ntfy_runtime_config

        from services import connector_credentials as ccs

        try:
            load_ntfy_runtime_config(notification.user_id)
        except ccs.ConnectorNotConfigured:
            return ChannelDeliveryResult(
                channel=ChannelId.NTFY,
                status="skipped",
                reason="connector_not_configured",
            )
        except ccs.CredentialUnavailable:
            return ChannelDeliveryResult(
                channel=ChannelId.NTFY,
                status="skipped",
                reason="connector_not_configured",
            )

        fixed, own_only = _fixed_text(notification)
        if own_only and not own_topic_ready(notification.user_id):
            return ChannelDeliveryResult(
                channel=ChannelId.NTFY, status="skipped", reason="not_own_topic"
            )
        title, body = fixed or (notification.title, notification.body)

        tier = tier_for_type(notification.notification_type, override=notification.tier)
        if tier == NotificationTier.BACKGROUND:
            return ChannelDeliveryResult(
                channel=ChannelId.NTFY,
                status="skipped",
                reason="tier_not_supported",
            )

        priority = NTFY_PRIORITY_BY_TIER.get(tier, 0.5)
        try:
            ok = config.get_notifier().notify(
                title,
                body,
                priority,
                user_id=notification.user_id,
            )
        except Exception:
            return ChannelDeliveryResult(
                channel=ChannelId.NTFY,
                status="failed",
                reason="delivery_error",
            )

        if ok:
            return ChannelDeliveryResult(channel=ChannelId.NTFY, status="delivered")
        return ChannelDeliveryResult(
            channel=ChannelId.NTFY,
            status="failed",
            reason="delivery_rejected",
        )
