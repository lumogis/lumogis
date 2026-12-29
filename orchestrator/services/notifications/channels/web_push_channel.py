# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Web Push channel adapter — maps notification types to templates."""

from __future__ import annotations

from models.notifications import ChannelDeliveryResult
from models.notifications import ChannelId
from models.notifications import NotificationType
from models.notifications import TypedNotification
from services.webpush import WebPushTemplate

from services import webpush as webpush_svc

_TYPE_TO_TEMPLATE: dict[NotificationType, WebPushTemplate] = {
    NotificationType.ROUTINE_ELEVATION: WebPushTemplate.APPROVAL_REQUIRED,
}

# LUM-648: these types carry a dynamic (runtime) title/body and deep-link /email;
# they use webpush.send_dynamic_to_user (gated on notify_on_signals unless listed in
# _UNGATED_DYNAMIC_TYPES) rather than a fixed template. Serialization still funnels
# through build_safe_push_json_from_dict.
_DYNAMIC_BODY_TYPES: frozenset[NotificationType] = frozenset(
    {
        NotificationType.SIGNAL_NEEDS_YOU,
        NotificationType.SIGNAL_MORNING_BRIEF,
        NotificationType.PRIVACY_WEEKLY,
        NotificationType.SPEAKER_REQUEST,
        NotificationType.SPEAKER_ANSWERED_YOU,
        NotificationType.SPEAKER_WRONG_PERSON,
        NotificationType.SPEAKER_TOKEN_ENDED,
        NotificationType.REMINDER_DUE,
    }
)

# LUM-1038: dynamic types sent to every subscription of the member, not only those that
# opted in to the email "needs me" pushes. A type joins ONLY if its body can never carry
# email or chat text (privacy_weekly: two counts). Every other dynamic type is gated on
# notify_on_signals by default, so a future type fails closed.
# LUM-907: speaker_request joins too: its title and body are two fixed Core sentences.
# LUM-1111: so do speaker_answered_you (a fixed sentence with the admin's name for the speaker)
# and speaker_wrong_person (one fixed sentence), and speaker_token_ended (one fixed sentence).
# LUM-1143: reminder_due carries the member's own words, which web push encrypts to their
# device; ``notify_on_signals`` is the consent for email text and does not apply.
# LUM-950: the morning message names appointments, reminders and things in the house, and
# email only as a number. The consent is still asked unless ``needs_email_consent`` is exactly
# False, so nobody who left email pushes off is rung because of email.
_UNGATED_DYNAMIC_TYPES: frozenset[NotificationType] = frozenset(
    {
        NotificationType.PRIVACY_WEEKLY,
        NotificationType.SPEAKER_REQUEST,
        NotificationType.SPEAKER_ANSWERED_YOU,
        NotificationType.SPEAKER_WRONG_PERSON,
        NotificationType.SPEAKER_TOKEN_ENDED,
        NotificationType.REMINDER_DUE,
        NotificationType.SIGNAL_MORNING_BRIEF,
    }
)


def _result_from_send(result) -> ChannelDeliveryResult:
    if result.disabled_reason:
        return ChannelDeliveryResult(
            channel=ChannelId.WEB_PUSH, status="skipped", reason=result.disabled_reason
        )
    if result.sent > 0:
        return ChannelDeliveryResult(channel=ChannelId.WEB_PUSH, status="delivered")
    if result.failed > 0:
        return ChannelDeliveryResult(
            channel=ChannelId.WEB_PUSH, status="failed", reason="send_failed"
        )
    return ChannelDeliveryResult(
        channel=ChannelId.WEB_PUSH, status="skipped", reason="no_subscriptions"
    )


class WebPushChannel:
    channel_id = ChannelId.WEB_PUSH

    def deliver(self, notification: TypedNotification) -> ChannelDeliveryResult:
        if notification.notification_type in _DYNAMIC_BODY_TYPES:
            # VAPID guard must apply to this branch too (Sonnet R2 P2) — the fixed
            # path checks it after the template lookup, which we bypass here.
            if not webpush_svc.vapid_send_configured():
                return ChannelDeliveryResult(
                    channel=ChannelId.WEB_PUSH,
                    status="skipped",
                    reason="vapid_not_configured",
                )
            meta = notification.metadata or {}
            url = meta.get("target_path") or "/email"
            gated = notification.notification_type not in _UNGATED_DYNAMIC_TYPES or (
                notification.notification_type == NotificationType.SIGNAL_MORNING_BRIEF
                and meta.get("needs_email_consent") is not False
            )
            # async_send: the slow pywebpush network I/O runs on webpush._executor,
            # so emit() never blocks its caller on the network — critical on the
            # ingest path (signal_processor._notify) where a needs-you email must not
            # stall signal processing on a slow push endpoint (LUM-662).
            result = webpush_svc.send_dynamic_to_user(
                notification.user_id,
                notification.title,
                notification.body,
                url,
                require_notify_on_signals=gated,
                async_send=True,
                tag=meta.get("notification_tag"),
            )
            return _result_from_send(result)

        template = _TYPE_TO_TEMPLATE.get(notification.notification_type)
        if template is None:
            return ChannelDeliveryResult(
                channel=ChannelId.WEB_PUSH,
                status="skipped",
                reason="template_not_mapped",
            )

        if not webpush_svc.vapid_send_configured():
            return ChannelDeliveryResult(
                channel=ChannelId.WEB_PUSH,
                status="skipped",
                reason="vapid_not_configured",
            )

        result = webpush_svc.send_templates_to_user(notification.user_id, template)
        return _result_from_send(result)
