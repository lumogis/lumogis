# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``GET /api/v1/me/shell`` — the navigation shell's state (LUM-993).

Every source is stubbed at the service seam the route reads, keyed by user id
where the real source is per-user, so the isolation tests can fail.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from models.privacy_mode import InstancePrivacyMode

URL = "/api/v1/me/shell"


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


def _hdr(monkeypatch: pytest.MonkeyPatch, user_id: str = "alice") -> dict[str, str]:
    monkeypatch.setenv("AUTH_SECRET", "test-me-shell-access-secret-do-not-use")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    from auth import mint_access_token

    return {"Authorization": f"Bearer {mint_access_token(user_id, 'user')}"}


def _svc(scopes: list[str], healthy: bool = True):
    return SimpleNamespace(
        healthy=healthy, manifest=SimpleNamespace(permissions_required=scopes, id="cap")
    )


class World:
    """Per-user stubbed sources; everything defaults to 'nothing'."""

    def __init__(self) -> None:
        self.imap: dict[str, bool] = {}
        self.other_sources: dict[str, list[str]] = {}
        self.list_sources_calls = 0
        self.mailboxes: dict[str, dict[str, str]] = {}
        self.services: list = []
        self.approvals: dict[str, int] = {}
        self.proposals: dict[str, int] = {}
        self.recoverable: dict[str, int] = {}
        self.remote_allowed: dict[str, bool] = {}
        self.graph = "disabled"
        self.labels: dict[str, str] = {}


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    w = World()
    monkeypatch.setenv("STT_BACKEND", "none")
    monkeypatch.delenv("LUMOGIS_MCP_ENABLED", raising=False)

    from auth import get_user
    from routes import signals
    from routes.api_v1 import approvals

    import config
    from services import action_proposals
    from services import email_credentials
    from services import privacy_mode
    from services import users

    def _list_sources(user):
        w.list_sources_calls += 1
        rows = [{"source_type": "imap"}] if w.imap.get(user.user_id) else []
        rows += [{"source_type": t} for t in w.other_sources.get(user.user_id, [])]
        return {"sources": rows, "total": len(rows)}

    monkeypatch.setattr(signals, "list_sources", _list_sources)
    monkeypatch.setattr(
        email_credentials, "sending_addresses", lambda uid: w.mailboxes.get(uid, {})
    )
    monkeypatch.setattr(
        config, "get_capability_registry", lambda: SimpleNamespace(all_services=lambda: w.services)
    )
    monkeypatch.setattr(
        approvals,
        "pending",
        lambda request, limit, as_user: SimpleNamespace(
            pending=[object()] * w.approvals.get(get_user(request).user_id, 0)
        ),
    )
    monkeypatch.setattr(
        action_proposals, "list_pending", lambda uid: [{}] * w.proposals.get(uid, 0)
    )
    monkeypatch.setattr(
        action_proposals,
        "list_recoverable_sends",
        lambda uid, **kw: [{}] * w.recoverable.get(uid, 0),
    )
    monkeypatch.setattr(
        privacy_mode,
        "effective_privacy_mode",
        lambda uid: SimpleNamespace(
            effective=InstancePrivacyMode.ALLOW_CLOUD
            if w.remote_allowed.get(uid, False)
            else InstancePrivacyMode.LOCAL_ONLY
        ),
    )
    monkeypatch.setattr(config, "get_graph_mode", lambda: w.graph)
    monkeypatch.setattr(users, "display_label_for", lambda uid: w.labels.get(uid))
    return w


def _get(client, monkeypatch, user="alice") -> dict:
    r = client.get(URL, headers=_hdr(monkeypatch, user))
    assert r.status_code == 200, r.text
    return r.json()


def test_all_off(client, monkeypatch, world) -> None:
    assert _get(client, monkeypatch) == {
        "email_connected": False,
        "can_act": False,
        "pending_approvals": 0,
        "voice_available": False,
        "home_voice_available": False,
        "online_ai_allowed": False,
        "knowledge_graph_on": False,
        "speaker_linked": False,
        "web_search_available": False,
        "feeds_on": False,
        "calendar_on": False,
        "paperless_on": False,
        "mailbox_count": 0,
        "connected_apps_on": False,
        "family_with": [],
        "account_label": None,
        "lists_available": False,
        "research_available": False,
    }


def test_email_connected_follows_imap_source(client, monkeypatch, world) -> None:
    world.imap["alice"] = True
    assert _get(client, monkeypatch)["email_connected"] is True
    world.imap["alice"] = False
    assert _get(client, monkeypatch)["email_connected"] is False


def test_online_ai_allowed_is_false_at_the_lookups_level(client, monkeypatch) -> None:
    """LUM-1092: `allows` over a stubbed level (the real chain is in the surfaces test)."""
    from models.privacy_mode import PrivacyUserRestriction

    from services import privacy_mode

    pol = privacy_mode.EffectivePrivacy(
        instance_mode=InstancePrivacyMode.ALLOW_LOOKUPS,
        instance_effective=InstancePrivacyMode.ALLOW_LOOKUPS,
        user_restriction=PrivacyUserRestriction.INHERIT,
        effective=InstancePrivacyMode.ALLOW_LOOKUPS,
    )
    monkeypatch.setattr(privacy_mode, "effective_privacy_mode", lambda uid: pol)
    from routes.api_v1 import me_shell

    assert me_shell._online_ai_allowed("alice") is False


def test_online_ai_allowed(client, monkeypatch, world) -> None:
    world.remote_allowed["alice"] = True
    assert _get(client, monkeypatch)["online_ai_allowed"] is True
    world.remote_allowed["alice"] = False
    assert _get(client, monkeypatch)["online_ai_allowed"] is False


@pytest.mark.parametrize(
    ("mode", "expected"), [("disabled", False), ("service", True), ("inprocess", True)]
)
def test_knowledge_graph_on(client, monkeypatch, world, mode, expected) -> None:
    world.graph = mode
    assert _get(client, monkeypatch)["knowledge_graph_on"] is expected


@pytest.mark.parametrize(
    ("backend", "expected"),
    [("none", False), ("fake_stt", True), ("whisper_sidecar", True)],
)
def test_voice_available_follows_stt_backend(client, monkeypatch, world, backend, expected) -> None:
    monkeypatch.setenv("STT_BACKEND", backend)
    assert _get(client, monkeypatch)["voice_available"] is expected


def test_can_act_false_with_nothing(client, monkeypatch, world) -> None:
    world.services = [_svc(["memory:read"]), _svc(["x:write"], healthy=False)]
    assert _get(client, monkeypatch)["can_act"] is False


def test_can_act_from_sending_mailbox(client, monkeypatch, world) -> None:
    world.mailboxes["alice"] = {"src-1": "a@example.org"}
    assert _get(client, monkeypatch)["can_act"] is True


def test_can_act_from_healthy_write_capability(client, monkeypatch, world) -> None:
    world.services = [_svc(["calendar:write"])]
    assert _get(client, monkeypatch)["can_act"] is True


def test_can_act_ignores_unhealthy_or_read_only_capability(client, monkeypatch, world) -> None:
    world.services = [_svc(["calendar:write"], healthy=False), _svc(["calendar:read", "echo:run"])]
    assert _get(client, monkeypatch)["can_act"] is False


@pytest.mark.parametrize("kind", ["proposals", "recoverable"])
def test_can_act_from_waiting_item(client, monkeypatch, world, kind) -> None:
    getattr(world, kind)["alice"] = 1
    body = _get(client, monkeypatch)
    assert body["can_act"] is True
    assert body["pending_approvals"] == 1


def test_pending_approvals_sums_all_waiting_items(client, monkeypatch, world) -> None:
    world.proposals["alice"] = 1
    world.recoverable["alice"] = 3
    assert _get(client, monkeypatch)["pending_approvals"] == 4


def test_denied_history_is_not_waiting(client, monkeypatch, world) -> None:
    # The Approvals page's denied list is a log that never clears; it must not
    # keep the badge (or Approvals itself) up (LUM-993 Pass 2a review).
    world.approvals["alice"] = 5
    body = _get(client, monkeypatch)
    assert body["pending_approvals"] == 0
    assert body["can_act"] is False


def test_user_isolation(client, monkeypatch, world) -> None:
    world.mailboxes["bob"] = {"src-9": "b@example.org"}
    world.approvals["bob"] = 4
    world.proposals["bob"] = 1
    world.recoverable["bob"] = 2
    world.imap["bob"] = True
    world.remote_allowed["bob"] = True
    a = _get(client, monkeypatch, "alice")
    assert a["can_act"] is False
    assert a["pending_approvals"] == 0
    assert a["email_connected"] is False
    assert a["online_ai_allowed"] is False
    b = _get(client, monkeypatch, "bob")
    assert b["can_act"] is True
    assert b["pending_approvals"] == 3


def test_unauthenticated_is_401(client, monkeypatch, world) -> None:
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-me-shell-401-secret")
    assert client.get(URL).status_code == 401


def test_one_failing_source_leaves_the_others(client, monkeypatch, world, caplog) -> None:
    from services import email_credentials

    world.imap["alice"] = True
    world.graph = "service"
    world.proposals["alice"] = 2

    def boom(uid):
        raise RuntimeError("credential store down")

    monkeypatch.setattr(email_credentials, "sending_addresses", boom)
    with caplog.at_level(logging.WARNING, logger="routes.api_v1.me_shell"):
        body = _get(client, monkeypatch)
    assert body["email_connected"] is True
    assert body["knowledge_graph_on"] is True
    assert body["pending_approvals"] == 2
    # (a) failed; (c) still makes can_act true.
    assert body["can_act"] is True
    assert any(
        "sending_addresses" in rec.getMessage() and rec.levelno == logging.WARNING
        for rec in caplog.records
    )


def test_failing_source_flag_is_false_not_500(client, monkeypatch, world, caplog) -> None:
    import config

    def boom():
        raise RuntimeError("registry gone")

    monkeypatch.setattr(config, "get_capability_registry", boom)
    with caplog.at_level(logging.WARNING, logger="routes.api_v1.me_shell"):
        body = _get(client, monkeypatch)
    assert body["can_act"] is False
    assert any("capability_registry" in rec.getMessage() for rec in caplog.records)


def test_failing_pending_source_counts_zero(client, monkeypatch, world, caplog) -> None:
    from services import action_proposals

    world.recoverable["alice"] = 2

    def boom(uid):
        raise RuntimeError("db down")

    monkeypatch.setattr(action_proposals, "list_pending", boom)
    with caplog.at_level(logging.WARNING, logger="routes.api_v1.me_shell"):
        body = _get(client, monkeypatch)
    assert body["pending_approvals"] == 2
    assert any("pending_proposals" in rec.getMessage() for rec in caplog.records)


# ── LUM-1061: feeds_on / paperless_on ────────────────────────────────


def test_a_calendar_turns_calendar_on_and_not_feeds(client, monkeypatch, world) -> None:
    world.other_sources["alice"] = ["caldav"]
    body = _get(client, monkeypatch)
    assert (body["calendar_on"], body["feeds_on"], body["paperless_on"]) == (True, False, False)


@pytest.mark.parametrize("kind", ["rss", "page"])
def test_feeds_on_from_rss_or_page(client, monkeypatch, world, kind) -> None:
    world.other_sources["alice"] = [kind]
    body = _get(client, monkeypatch)
    assert body["feeds_on"] is True
    assert body["paperless_on"] is False
    assert body["email_connected"] is False


def test_paperless_on(client, monkeypatch, world) -> None:
    world.other_sources["alice"] = ["paperless"]
    body = _get(client, monkeypatch)
    assert body["paperless_on"] is True
    assert body["feeds_on"] is False


def test_flags_false_with_no_sources(client, monkeypatch, world) -> None:
    body = _get(client, monkeypatch)
    assert (body["email_connected"], body["feeds_on"], body["paperless_on"]) == (
        False,
        False,
        False,
    )


def test_source_flags_are_the_callers_own(client, monkeypatch, world) -> None:
    world.other_sources["bob"] = ["rss", "paperless"]
    world.imap["bob"] = True
    body = _get(client, monkeypatch, "alice")
    assert (body["email_connected"], body["feeds_on"], body["paperless_on"]) == (
        False,
        False,
        False,
    )


def test_list_sources_called_once(client, monkeypatch, world) -> None:
    world.imap["alice"] = True
    world.other_sources["alice"] = ["rss", "paperless"]
    body = _get(client, monkeypatch)
    assert world.list_sources_calls == 1
    assert (body["email_connected"], body["feeds_on"], body["paperless_on"]) == (True, True, True)


def test_sources_failure_sets_all_three_false_with_one_warning(
    client, monkeypatch, world, caplog
) -> None:
    # The real list_sources returns [] on a database error (and logs it itself); what
    # reaches _safe is a failure inside it outside the query (scheduler, credentials).
    from routes import signals

    def boom(user):
        raise RuntimeError("db down")

    monkeypatch.setattr(signals, "list_sources", boom)
    with caplog.at_level(logging.WARNING, logger="routes.api_v1.me_shell"):
        body = _get(client, monkeypatch)
    assert (body["email_connected"], body["feeds_on"], body["paperless_on"]) == (
        False,
        False,
        False,
    )
    assert sum("sources unavailable" in r.getMessage() for r in caplog.records) == 1


# --- LUM-1048: mailbox_count and account_label ------------------------------


def test_me_shell_mailbox_count_and_account_label(client, monkeypatch, world) -> None:
    world.other_sources["alice"] = ["imap", "imap", "rss"]
    world.labels["alice"] = "Alice"
    body = _get(client, monkeypatch)
    assert body["mailbox_count"] == 2
    assert body["email_connected"] is True
    assert body["account_label"] == "Alice"


def test_me_shell_no_mailbox_counts_zero(client, monkeypatch, world) -> None:
    body = _get(client, monkeypatch)
    assert body["mailbox_count"] == 0
    assert body["email_connected"] is False


def test_me_shell_account_label_is_the_callers_own(client, monkeypatch, world) -> None:
    world.labels.update({"alice": "Alice", "bob": "Bob"})
    assert _get(client, monkeypatch, "bob")["account_label"] == "Bob"


def test_me_shell_account_label_failure_is_null_not_500(client, monkeypatch, world, caplog) -> None:
    from services import users

    def boom(uid):
        raise RuntimeError("users table down")

    monkeypatch.setattr(users, "display_label_for", boom)
    world.imap["alice"] = True
    with caplog.at_level(logging.WARNING, logger="routes.api_v1.me_shell"):
        body = _get(client, monkeypatch)
    assert body["account_label"] is None
    assert body["mailbox_count"] == 1
    assert any("account_label" in rec.getMessage() for rec in caplog.records)


@pytest.mark.parametrize(
    "availability,expected", [("on", True), ("off", False), ("privacy_level", False)]
)
def test_web_search_available_follows_availability(
    client, monkeypatch, world, availability, expected
) -> None:
    from services import web_search

    monkeypatch.setattr(web_search, "availability", lambda user_id: availability)
    assert _get(client, monkeypatch)["web_search_available"] is expected


def test_web_search_available_false_when_the_check_raises(client, monkeypatch, world) -> None:
    from services import web_search

    def boom(user_id):
        raise RuntimeError("x")

    monkeypatch.setattr(web_search, "availability", boom)
    assert _get(client, monkeypatch)["web_search_available"] is False


@pytest.mark.parametrize("connected", [True, False])
def test_lists_available_follows_home_assistant(client, monkeypatch, world, connected) -> None:
    from services.house import connection

    monkeypatch.setattr(connection, "house_available", lambda: connected)
    assert _get(client, monkeypatch)["lists_available"] is connected


# ── home voice (LUM-1042) ─────────────────────────────────────────────────


def _tts_world(monkeypatch, backend: str) -> None:
    from services import stt_model_readiness as rd

    rd._reset_for_tests()
    monkeypatch.setenv("TTS_BACKEND", backend)
    monkeypatch.setenv("TTS_SIDECAR_URL", "http://127.0.0.1:9")


def test_home_voice_available_false_by_default(client, monkeypatch, world) -> None:
    assert _get(client, monkeypatch)["home_voice_available"] is False


def test_home_voice_available_true_with_fake_tts(client, monkeypatch, world) -> None:
    _tts_world(monkeypatch, "fake_tts")
    assert _get(client, monkeypatch)["home_voice_available"] is True


@pytest.mark.parametrize(("state", "expected"), [("installing", False), ("ready", True)])
def test_home_voice_follows_model_state(client, monkeypatch, world, state, expected) -> None:
    from services import stt_model_readiness as rd

    _tts_world(monkeypatch, "speaches")
    monkeypatch.setattr(rd.TTS, "state", lambda: state)
    assert _get(client, monkeypatch)["home_voice_available"] is expected


def test_home_voice_available_safe_on_error(client, monkeypatch, world) -> None:
    import config

    def _boom():
        raise RuntimeError("TTS_BACKEND: invalid")

    monkeypatch.setattr(config, "get_tts_backend", _boom)
    assert _get(client, monkeypatch)["home_voice_available"] is False


# ── family_with (LUM-893) ────────────────────────────────────────────


def _account(uid, *, name=None, email="", role="user", allows=True, disabled=False):
    return SimpleNamespace(
        id=uid,
        display_name=name,
        email=email,
        role=role,
        allows_shared=allows,
        disabled=disabled,
    )


def _household(monkeypatch, *, caller_allows: bool = True) -> None:
    from services import users

    rows = [
        _account("alice", name="Alice", role="admin" if caller_allows else "user"),
        _account("zoe", name="zoe"),
        _account("ben", email="ben@example.org"),
        _account("root", name="Cleo", role="admin", allows=False),
        _account("off", name="Gone", disabled=True),
        _account("closed", name="Outside", allows=False),
        _account("nameless"),
    ]
    monkeypatch.setattr(users, "list_users", lambda: rows)
    monkeypatch.setattr(users, "get_allows_shared", lambda uid: caller_allows)


def test_family_with_names_the_others_who_see_family_sorted(client, monkeypatch, world) -> None:
    _household(monkeypatch)
    assert _get(client, monkeypatch)["family_with"] == ["ben", "Cleo", "zoe"]


def test_family_with_empty_for_a_member_without_family_access(client, monkeypatch, world) -> None:
    _household(monkeypatch, caller_allows=False)
    assert _get(client, monkeypatch)["family_with"] == []


def test_family_with_null_and_200_when_the_users_table_fails(
    client, monkeypatch, world, caplog
) -> None:
    from services import users

    def boom():
        raise RuntimeError("users table down")

    _household(monkeypatch)
    monkeypatch.setattr(users, "list_users", boom)
    with caplog.at_level(logging.WARNING, logger="routes.api_v1.me_shell"):
        assert _get(client, monkeypatch)["family_with"] is None
    assert any("family_with" in r.getMessage() for r in caplog.records)
