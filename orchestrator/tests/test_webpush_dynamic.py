# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-648 — dynamic-body web push (send_dynamic_to_user) + channel branch.

Proves the real wire contract (``{title, body, url}`` only, via the
``build_safe_push_json_from_dict`` choke point), the ``notify_on_signals`` opt-in
gate, and that the fixed-template path (ROUTINE_ELEVATION) is unaffected.
"""

from __future__ import annotations

import json
import threading

import pytest


@pytest.fixture
def vp_env(monkeypatch):
    monkeypatch.setenv("WEBPUSH_VAPID_PRIVATE_KEY", "test-private-key-pem-ish")
    monkeypatch.setenv("WEBPUSH_VAPID_SUBJECT", "mailto:web-push-test@lumogis.invalid")


@pytest.fixture(autouse=True)
def sync_webpush_executor(monkeypatch):
    """Run the async web-push executor inline so payload-capture assertions are
    deterministic. The genuine non-blocking behaviour is proven separately in
    test_dynamic_branch_dispatches_async_and_does_not_block with a REAL executor."""
    import services.webpush as w

    class _Syn:
        def submit(self, fn, *a, **k):
            fn(*a, **k)

    monkeypatch.setattr(w, "_executor", _Syn())


class _MiniStore:
    def __init__(self, rows):
        self.rows = rows

    def fetch_one(self, *a, **k):
        return None

    def fetch_all(self, query, params):
        ql = query.lower()
        if "webpush_subscriptions" in ql and "where user_id" in ql:
            uid = params[0]
            return [
                {
                    "id": r["id"],
                    "endpoint": r["endpoint"],
                    "p256dh": r["p256dh"],
                    "auth": r["auth"],
                    "notify_on_signals": r["notify_on_signals"],
                    "notify_on_shared_scope": r["notify_on_shared_scope"],
                }
                for r in self.rows
                if r["user_id"] == uid
            ]
        return []

    def execute(self, query, params=None):
        return None

    def close(self):
        pass


def _row(uid, sid, endpoint, *, notify_on_signals):
    return {
        "user_id": uid,
        "id": sid,
        "endpoint": endpoint,
        "p256dh": "p256",
        "auth": "au",
        "notify_on_signals": notify_on_signals,
        "notify_on_shared_scope": True,
    }


@pytest.fixture
def fake_store(monkeypatch):
    import config as cfg

    store = _MiniStore(rows=[])
    monkeypatch.setitem(cfg._instances, "metadata_store", store)
    yield store
    cfg._instances.pop("metadata_store", None)


def test_dynamic_body_wire_contract_is_title_body_url(vp_env, fake_store, monkeypatch):
    import services.webpush as w

    captured: list[str] = []

    def fake_push(*, subscription_info, data: bytes):
        captured.append(data.decode("utf-8"))

    monkeypatch.setattr(w, "_dispatch_web_push", fake_push)
    fake_store.rows = [_row("alice", 1, "https://alice/", notify_on_signals=True)]

    result = w.send_dynamic_to_user("alice", "Landlord needs you", "Rent due", "/email")
    assert result.sent == 1

    payload = json.loads(captured[0])
    assert payload == {"title": "Landlord needs you", "body": "Rent due", "url": "/email"}
    # No tag unless one is given; no targetPath or extras on the wire.
    assert set(payload.keys()) == {"title", "body", "url"}


def test_dynamic_body_skipped_when_opt_out(vp_env, fake_store, monkeypatch):
    import services.webpush as w

    calls: list[str] = []
    monkeypatch.setattr(
        w, "_dispatch_web_push", lambda **kw: calls.append(kw["subscription_info"]["endpoint"])
    )
    fake_store.rows = [
        _row("alice", 1, "https://a1/", notify_on_signals=False),
        _row("alice", 2, "https://a2/", notify_on_signals=True),
    ]

    result = w.send_dynamic_to_user("alice", "t", "b", "/email")
    # Only the opted-in subscription is targeted.
    assert calls == ["https://a2/"]
    assert result.sent == 1


def test_dynamic_body_rejects_extra_keys():
    import services.webpush as w

    base = {"title": "t", "body": "b", "url": "/email"}
    with pytest.raises(ValueError):
        w.build_safe_push_json_from_dict({**base, "targetPath": "x"})
    with pytest.raises(ValueError):
        w.build_safe_push_json_from_dict({**base, "tag": "x" * 65})
    with pytest.raises(ValueError):
        w.build_safe_push_json_from_dict({**base, "tag": 7})
    assert json.loads(w.build_safe_push_json_from_dict({**base, "tag": "x"}))["tag"] == "x"


def test_channel_dynamic_branch_routes_needs_you(vp_env, fake_store, monkeypatch):
    import services.webpush as w
    from models.notifications import NotificationTier
    from models.notifications import NotificationType
    from models.notifications import TypedNotification
    from services.notifications.channels.web_push_channel import WebPushChannel

    captured: list[str] = []
    monkeypatch.setattr(w, "_dispatch_web_push", lambda **kw: captured.append(kw["data"].decode()))
    fake_store.rows = [_row("alice", 1, "https://a/", notify_on_signals=True)]

    res = WebPushChannel().deliver(
        TypedNotification(
            user_id="alice",
            notification_type=NotificationType.SIGNAL_NEEDS_YOU,
            tier=NotificationTier.ACTION_REQUIRED,
            title="Landlord needs you",
            body="Rent due",
            metadata={"target_path": "/email"},
        )
    )
    assert res.status == "delivered"
    assert json.loads(captured[0]) == {
        "title": "Landlord needs you",
        "body": "Rent due",
        "url": "/email",
    }


def test_channel_dynamic_branch_vapid_guard(fake_store, monkeypatch):
    # VAPID unset → the new branch must skip (not call pywebpush) — Sonnet R2 P2.
    import services.webpush as w
    from models.notifications import NotificationType
    from models.notifications import TypedNotification
    from services.notifications.channels.web_push_channel import WebPushChannel

    monkeypatch.delenv("WEBPUSH_VAPID_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("WEBPUSH_VAPID_SUBJECT", raising=False)
    called = []
    monkeypatch.setattr(w, "_dispatch_web_push", lambda **kw: called.append(1))
    fake_store.rows = [_row("alice", 1, "https://a/", notify_on_signals=True)]

    res = WebPushChannel().deliver(
        TypedNotification(
            user_id="alice",
            notification_type=NotificationType.SIGNAL_MORNING_BRIEF,
            title="Morning brief",
            body="2 emails need you today",
            metadata={"target_path": "/email"},
        )
    )
    assert res.status == "skipped"
    assert res.reason == "vapid_not_configured"
    assert called == []


def test_routine_elevation_template_unaffected_by_signals_gate(vp_env, fake_store, monkeypatch):
    import services.webpush as w
    from models.notifications import NotificationType
    from models.notifications import TypedNotification
    from services.notifications.channels.web_push_channel import WebPushChannel

    captured: list[str] = []
    monkeypatch.setattr(w, "_dispatch_web_push", lambda **kw: captured.append(kw["data"].decode()))
    # notify_on_signals FALSE must NOT block the approval template.
    fake_store.rows = [_row("alice", 1, "https://a/", notify_on_signals=False)]

    res = WebPushChannel().deliver(
        TypedNotification(
            user_id="alice",
            notification_type=NotificationType.ROUTINE_ELEVATION,
            title="Lumogis",
            body="Approval required",
        )
    )
    assert res.status == "delivered"
    assert json.loads(captured[0])["url"] == "/approvals"


def test_dynamic_branch_dispatches_async_and_does_not_block(vp_env, fake_store, monkeypatch):
    # LUM-662: the needs-you web-push send must NOT block the caller (ingest path)
    # on slow network I/O. deliver() returns while the pywebpush call is still
    # in-flight on the real executor.
    from concurrent.futures import ThreadPoolExecutor

    import services.webpush as w
    from models.notifications import NotificationType
    from models.notifications import TypedNotification
    from services.notifications.channels.web_push_channel import WebPushChannel

    real_executor = ThreadPoolExecutor(max_workers=2)
    monkeypatch.setattr(w, "_executor", real_executor)  # override the autouse sync stub

    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def slow_send(*, subscription_info, data):
        started.set()
        release.wait(2)
        finished.set()

    monkeypatch.setattr(w, "_dispatch_web_push", slow_send)
    fake_store.rows = [_row("alice", 1, "https://a/", notify_on_signals=True)]

    try:
        res = WebPushChannel().deliver(
            TypedNotification(
                user_id="alice",
                notification_type=NotificationType.SIGNAL_NEEDS_YOU,
                title="Landlord needs you",
                body="Rent due",
                metadata={"target_path": "/email"},
            )
        )
        # deliver() returned "delivered" (dispatched) while the send is still blocked.
        assert res.status == "delivered"
        assert started.wait(2), "the send should have started on a background thread"
        assert not finished.is_set(), "deliver() must NOT wait for the slow network send"
        release.set()
        assert finished.wait(2)
    finally:
        release.set()
        real_executor.shutdown(wait=True)


# --- LUM-1038: privacy_weekly reaches every subscribed browser; email types stay gated ----


def _privacy_note(url="/settings/online?week=1&tz=UTC"):
    from models.notifications import NotificationType
    from models.notifications import TypedNotification

    return TypedNotification(
        user_id="alice",
        notification_type=NotificationType.PRIVACY_WEEKLY,
        title="What went online last week",
        body="2 of your 5 chat questions went to an online AI model.",
        metadata={"target_path": url},
    )


def test_channel_privacy_weekly_uses_dynamic_body_without_the_signals_opt_in(vp_env, monkeypatch):
    import services.webpush as w
    from services.notifications.channels.web_push_channel import WebPushChannel

    calls: list[tuple] = []
    monkeypatch.setattr(
        w,
        "send_dynamic_to_user",
        lambda *a, **k: calls.append((a, k)) or w.WebPushSendResult(sent=1),
    )
    res = WebPushChannel().deliver(_privacy_note())
    assert res.status == "delivered"
    ((args, kwargs),) = calls
    assert args == (
        "alice",
        "What went online last week",
        "2 of your 5 chat questions went to an online AI model.",
        "/settings/online?week=1&tz=UTC",
    )
    assert kwargs["require_notify_on_signals"] is False


def test_privacy_weekly_reaches_browser_without_signals_opt_in(vp_env, fake_store, monkeypatch):
    import services.webpush as w
    from models.notifications import NotificationType
    from models.notifications import TypedNotification
    from services.notifications.channels.web_push_channel import WebPushChannel

    sent: list[str] = []
    monkeypatch.setattr(w, "_dispatch_web_push", lambda **kw: sent.append(kw["data"].decode()))
    fake_store.rows = [_row("alice", 1, "https://a/", notify_on_signals=False)]

    assert WebPushChannel().deliver(_privacy_note()).status == "delivered"
    assert len(sent) == 1

    sent.clear()
    brief = TypedNotification(
        user_id="alice",
        notification_type=NotificationType.SIGNAL_MORNING_BRIEF,
        title="t",
        body="b",
        metadata={"target_path": "/email", "needs_email_consent": True},
    )
    assert WebPushChannel().deliver(brief).status == "skipped"  # the email opt-in still holds
    assert sent == []


def test_dynamic_types_are_gated_unless_named(vp_env, monkeypatch):
    import services.webpush as w
    from models.notifications import NotificationType
    from models.notifications import TypedNotification
    from services.notifications.channels import web_push_channel as ch

    assert ch._UNGATED_DYNAMIC_TYPES == frozenset(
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
    gated = ch._DYNAMIC_BODY_TYPES - ch._UNGATED_DYNAMIC_TYPES
    assert gated >= {NotificationType.SIGNAL_NEEDS_YOU}
    for ntype in gated:
        seen: list[dict] = []
        monkeypatch.setattr(
            w,
            "send_dynamic_to_user",
            lambda *a, _s=seen, **k: _s.append(k) or w.WebPushSendResult(),
        )
        ch.WebPushChannel().deliver(
            TypedNotification(user_id="alice", notification_type=ntype, title="t", body="b")
        )
        assert seen and seen[0]["require_notify_on_signals"] is True, ntype


def test_speaker_token_ended_reaches_the_browser_without_the_signals_opt_in(vp_env, monkeypatch):
    import services.webpush as w
    from models.notifications import NotificationType
    from models.notifications import TypedNotification
    from services.notifications.channels.web_push_channel import WebPushChannel

    calls: list[tuple] = []
    monkeypatch.setattr(
        w,
        "send_dynamic_to_user",
        lambda *a, **k: calls.append((a, k)) or w.WebPushSendResult(sent=1),
    )
    res = WebPushChannel().deliver(
        TypedNotification(
            user_id="alice",
            notification_type=NotificationType.SPEAKER_TOKEN_ENDED,
            title="Lumogis",
            body="A speaker token has stopped working.",
            metadata={"target_path": "/settings/home-assistant"},
        )
    )
    assert res.status == "delivered"
    ((args, kwargs),) = calls
    assert args[3] == "/settings/home-assistant"
    assert kwargs["require_notify_on_signals"] is False


@pytest.mark.parametrize(
    "metadata,asked",
    [
        ({"needs_email_consent": False}, False),
        ({"needs_email_consent": True}, True),
        ({"needs_email_consent": 0}, True),
        ({}, True),
    ],
)
def test_the_morning_message_asks_for_email_consent_unless_told_not_to(
    vp_env, monkeypatch, metadata, asked
):
    import services.webpush as w
    from models.notifications import NotificationType
    from models.notifications import TypedNotification
    from services.notifications.channels.web_push_channel import WebPushChannel

    seen: list[dict] = []
    monkeypatch.setattr(
        w, "send_dynamic_to_user", lambda *a, **k: seen.append(k) or w.WebPushSendResult()
    )
    WebPushChannel().deliver(
        TypedNotification(
            user_id="alice",
            notification_type=NotificationType.SIGNAL_MORNING_BRIEF,
            title="Today",
            body="b",
            metadata=metadata,
        )
    )
    assert seen[0]["require_notify_on_signals"] is asked
