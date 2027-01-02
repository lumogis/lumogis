# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Stable notification type → tier mapping (ADR 077)."""

from __future__ import annotations

from models.notifications import ChannelId
from models.notifications import NotificationTier
from models.notifications import NotificationType

TYPE_TO_TIER: dict[NotificationType, NotificationTier] = {
    NotificationType.ROUTINE_ELEVATION: NotificationTier.ACTION_REQUIRED,
    NotificationType.SIGNAL_RECEIVED: NotificationTier.INFORMATIONAL,
    NotificationType.SIGNAL_DIGEST: NotificationTier.INFORMATIONAL,
    NotificationType.ACTION_EXECUTED: NotificationTier.ACTION_REQUIRED,
    NotificationType.SECURITY_ALERT: NotificationTier.URGENT,
    NotificationType.CONSOLIDATION_DONE: NotificationTier.BACKGROUND,
    # LUM-648: a needs-you email is ACTION_REQUIRED (push-worthy); the daily
    # brief is INFORMATIONAL. preferences.get_effective_preferences reads
    # TYPE_TO_TIER[ntype] directly for every NotificationType, so both entries
    # are mandatory the moment the enum members exist (else KeyError on
    # GET /api/v1/me/notification-preferences).
    NotificationType.SIGNAL_NEEDS_YOU: NotificationTier.ACTION_REQUIRED,
    NotificationType.SIGNAL_MORNING_BRIEF: NotificationTier.INFORMATIONAL,
    # LUM-758: INFORMATIONAL, not ACTION_REQUIRED — the decision is already made
    # and applied by the time this fires. Marking it action-required would imply an
    # approval that does not exist, and is how a notice earns being muted.
    NotificationType.EGRESS_ALLOWLIST_WIDENED: NotificationTier.INFORMATIONAL,
    # LUM-1038: the weekly "what went online" line. INFORMATIONAL: push (and the in-app
    # event, which Web does not show until the notification inbox, LUM-174).
    NotificationType.PRIVACY_WEEKLY: NotificationTier.INFORMATIONAL,
    # LUM-907: a speaker asked an admin to approve a house command. ACTION_REQUIRED fixes the
    # preference matrix's row; it is not a delivery guarantee (a member who switched the type off,
    # or quiet hours, skip it).
    NotificationType.SPEAKER_REQUEST: NotificationTier.ACTION_REQUIRED,
    # LUM-1111: the answer was already spoken; the member may say it wasn't them.
    NotificationType.SPEAKER_ANSWERED_YOU: NotificationTier.INFORMATIONAL,
    # LUM-1111: an admin has to turn personal answers on again.
    NotificationType.SPEAKER_WRONG_PERSON: NotificationTier.ACTION_REQUIRED,
    # LUM-1149: an admin has to make a new speaker token.
    NotificationType.SPEAKER_TOKEN_ENDED: NotificationTier.ACTION_REQUIRED,
    # LUM-1143: the member asked to be rung.
    NotificationType.REMINDER_DUE: NotificationTier.ACTION_REQUIRED,
}

# Types that also ring in quiet hours, because the person picked the time. By type, not by
# raising them to ``urgent``, whose tier has other side effects.
QUIET_HOURS_EXEMPT_TYPES: frozenset[NotificationType] = frozenset({NotificationType.REMINDER_DUE})

# Channels a type can never use, whatever the tier default or a stored preference says.
# The public ntfy.sh topic is readable by anyone who knows its name and Android delivery
# runs through FCM, so a type that tells a member something about their own chats stays off
# it. Enforced in ``preferences.is_channel_enabled_for_emit`` and mirrored in the
# preference matrix and the PATCH validator, so all three agree.
TYPE_EXCLUDED_CHANNELS: dict[NotificationType, frozenset[ChannelId]] = {
    NotificationType.PRIVACY_WEEKLY: frozenset({ChannelId.NTFY}),
    # LUM-907: the topic of an ntfy channel is public to anyone who knows its name.
    NotificationType.SPEAKER_REQUEST: frozenset({ChannelId.NTFY}),
    # LUM-1111: it says that a member was at home and asked something.
    NotificationType.SPEAKER_ANSWERED_YOU: frozenset({ChannelId.NTFY}),
    NotificationType.SPEAKER_WRONG_PERSON: frozenset({ChannelId.NTFY}),
}

NTFY_PRIORITY_BY_TIER: dict[NotificationTier, float] = {
    NotificationTier.URGENT: 1.0,
    NotificationTier.ACTION_REQUIRED: 0.75,
    NotificationTier.INFORMATIONAL: 0.5,
}


def channel_allowed_for_type(notification_type: NotificationType, channel: ChannelId) -> bool:
    return channel not in TYPE_EXCLUDED_CHANNELS.get(notification_type, frozenset())


def tier_for_type(
    notification_type: NotificationType,
    *,
    override: NotificationTier | None = None,
) -> NotificationTier:
    if override is not None:
        return override
    return TYPE_TO_TIER[notification_type]
