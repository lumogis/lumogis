# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Notification taxonomy, dispatch DTOs, and preference API models (ADR 077 / LUM-93)."""

from __future__ import annotations

from enum import Enum
from typing import Any
from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

_REQ = ConfigDict(extra="forbid", str_strip_whitespace=True)
_RES = ConfigDict(extra="ignore")


class NotificationType(str, Enum):
    ROUTINE_ELEVATION = "routine_elevation"
    SIGNAL_RECEIVED = "signal_received"
    SIGNAL_DIGEST = "signal_digest"
    ACTION_EXECUTED = "action_executed"
    SECURITY_ALERT = "security_alert"
    CONSOLIDATION_DONE = "consolidation_done"
    # LUM-648: proactive email surfacing. SIGNAL_NEEDS_YOU is the single
    # per-email push (ingest needs-you + snooze re-surface); SIGNAL_MORNING_BRIEF
    # is the daily needs-you summary. Both carry a dynamic body and deep-link /email.
    SIGNAL_NEEDS_YOU = "signal_needs_you"
    SIGNAL_MORNING_BRIEF = "signal_morning_brief"
    # LUM-758: the Layer-2 egress allowlist grew because a member connected a
    # mailbox. Admins are INFORMED, never asked to approve — the actor is an
    # authenticated member adding their own already-validated host, and gating a
    # routine action just trains reflexive approval. Widening only; a removal
    # narrows the surface and needs no notice.
    EGRESS_ALLOWLIST_WIDENED = "egress_allowlist_widened"
    # LUM-1038: the Monday line on which of a member's chat questions went to an online
    # AI model. Counts only in the body; never carried by ntfy (see taxonomy).
    PRIVACY_WEEKLY = "privacy_weekly"
    # LUM-907: a Home Assistant speaker asked an admin to approve a house command.
    # Fixed Core text only (no utterance or device name); never carried by ntfy.
    SPEAKER_REQUEST = "speaker_request"
    # LUM-1111: a speaker answered a member it identified ("Not you?"). Fixed Core text and the
    # speaker's label only; never carried by ntfy.
    SPEAKER_ANSWERED_YOU = "speaker_answered_you"
    # LUM-1111: a live speaker took someone for another person, and personal answers went off
    # (admins). One fixed Core sentence; never carried by ntfy.
    SPEAKER_WRONG_PERSON = "speaker_wrong_person"
    # LUM-1149: a speaker token ended because its maker stopped being an admin (admins). One
    # fixed Core sentence that names nobody and gives no reason, so ntfy may carry it.
    SPEAKER_TOKEN_ENDED = "speaker_token_ended"
    # LUM-1143: a reminder the member set. Rings in quiet hours too; ntfy gets a fixed text.
    REMINDER_DUE = "reminder_due"


class NotificationTier(str, Enum):
    URGENT = "urgent"
    ACTION_REQUIRED = "action_required"
    INFORMATIONAL = "informational"
    BACKGROUND = "background"


class ChannelId(str, Enum):
    NTFY = "ntfy"
    WEB_PUSH = "web_push"
    IN_APP = "in_app"


# Types with no v1 producer — matrix still editable for forward compatibility.
PRODUCERLESS_NOTIFICATION_TYPES: frozenset[NotificationType] = frozenset(
    {
        NotificationType.SECURITY_ALERT,
        NotificationType.CONSOLIDATION_DONE,
    }
)


class TypedNotification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    emit_id: str = ""
    user_id: str
    notification_type: NotificationType
    tier: NotificationTier | None = None
    title: str
    body: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class ChannelDeliveryResult(BaseModel):
    model_config = _RES

    channel: ChannelId
    status: Literal["delivered", "skipped", "failed"]
    reason: str | None = None


class DispatchResult(BaseModel):
    model_config = _RES

    emit_id: str
    user_id: str
    notification_type: NotificationType
    tier: NotificationTier
    channels: list[ChannelDeliveryResult]
    outcome: Literal["delivered", "partial", "all_skipped", "failed"]


class NotificationPreferenceCell(BaseModel):
    model_config = _RES

    channel: ChannelId
    enabled: bool
    effective: bool
    mutable: bool
    tier_default: bool


class NotificationTypePrefsRow(BaseModel):
    model_config = _RES

    notification_type: NotificationType
    tier: NotificationTier
    channels: list[NotificationPreferenceCell]


class NotificationPreferencesResponse(BaseModel):
    model_config = _RES

    types: list[NotificationTypePrefsRow]
    timezone: str | None = None
    quiet_hours_start: str | None = None
    quiet_hours_end: str | None = None


class NotificationPreferencePatchItem(BaseModel):
    model_config = _REQ

    notification_type: NotificationType
    channel: ChannelId
    enabled: bool


class NotificationPreferencesPatch(BaseModel):
    model_config = _REQ

    # LUM-700: settings-only patches (quiet hours / timezone, no channel toggles)
    # are valid, so `preferences` is no longer required to be non-empty; the
    # service layer rejects a wholly-empty patch (neither preferences nor any
    # settings field present) instead.
    preferences: list[NotificationPreferencePatchItem] = Field(default_factory=list, max_length=50)
    # Unset (field omitted) leaves the stored value unchanged; explicit ``null``
    # clears it. Distinguished via ``model_fields_set`` — see patch_preferences.
    timezone: str | None = None
    quiet_hours_start: str | None = None
    quiet_hours_end: str | None = None


class NotificationTierPolicyRow(BaseModel):
    model_config = _RES

    tier: NotificationTier
    bypass_quiet_hours: bool
    default_channels: list[ChannelId]


class NotificationTierPolicyPatch(BaseModel):
    model_config = _REQ

    bypass_quiet_hours: bool | None = None
    default_channels: list[ChannelId] | None = None
