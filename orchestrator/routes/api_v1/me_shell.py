# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``GET /api/v1/me/shell`` — what the navigation shell shows (LUM-993).

One read-only answer to "which destinations does this user get?". Every flag is
computed from an existing local source (no network call, no write, no new
table) and in its **own** ``try``: a source that fails contributes ``false`` /
``0`` and a WARNING naming it, never a 500 — a navigation shell that cannot load
is worse than one that hides an item.

OpenAPI: no docstring on the handler (FastAPI copies it into the document).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TypeVar

from auth import UserContext
from authz import require_user
from fastapi import APIRouter
from fastapi import Depends
from models.api_v1 import MeShellState
from visibility import _effective_allows_shared

import config

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/me/shell",
    tags=["v1-me-shell"],
    dependencies=[Depends(require_user)],
)

# A capability scope is ``area:verb`` (``services.capability_scopes.SCOPE_PATTERN``).
# "Write scope" = the verb says the capability changes something outside Lumogis
# or in the user's data, so "Lumogis can act" is true. ``read`` / ``run`` /
# ``search`` style verbs are observation only and do not count.
_WRITE_VERBS = frozenset({"write", "send", "create", "update", "delete", "edit", "manage"})

_T = TypeVar("_T")


def _safe(source: str, fn: Callable[[], _T], fallback: _T) -> _T:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - one failing source must not 500 the shell
        # Type name only: store errors can carry SQL or parameters in the message.
        _log.warning("me_shell: %s unavailable — %s", source, type(exc).__name__)
        return fallback


def is_write_scope(scope: str) -> bool:
    _, _, verb = str(scope).strip().partition(":")
    return verb in _WRITE_VERBS


def _list_sources(user: UserContext) -> list:
    # NOTE (LUM-1061, critique D7.2): the full ``list_sources`` (scheduler and
    # credential reads) for three booleans; a ``COUNT`` by ``source_type`` would be
    # cheaper. Read once per request and shared by the three flags below.
    from routes.signals import list_sources

    return list(list_sources(user).get("sources") or [])


def _count_type(sources: list, types: frozenset[str]) -> int:
    return sum(1 for s in sources if isinstance(s, dict) and s.get("source_type") in types)


def _has_type(sources: list, types: frozenset[str]) -> bool:
    # Same rule as the web client's `isEmailActivated` over `GET /api/v1/sources`.
    return _count_type(sources, types) > 0


_EMAIL_TYPES = frozenset({"imap"})
_FEED_TYPES = frozenset({"rss", "page"})
_CALENDAR_TYPES = frozenset({"caldav"})
_PAPERLESS_TYPES = frozenset({"paperless"})


def _has_sending_mailbox(user_id: str) -> bool:
    from services import email_credentials

    return bool(email_credentials.sending_addresses(user_id))


def _has_healthy_write_capability() -> bool:
    # Cached health only (`RegisteredService.healthy`, set by the scheduled probe).
    for svc in config.get_capability_registry().all_services():
        if not svc.healthy:
            continue
        if any(is_write_scope(s) for s in (svc.manifest.permissions_required or [])):
            return True
    return False


def _pending_proposals_count(user_id: str) -> int:
    from services import action_proposals

    return len(action_proposals.list_pending(user_id))


def _recoverable_sends_count(user_id: str) -> int:
    from services import action_proposals

    return len(action_proposals.list_recoverable_sends(user_id))


def _home_voice_available() -> bool:
    """A home voice is configured and its model is installed (LUM-1042). May raise."""
    from services import stt_model_readiness

    if config.get_tts_backend() == "none":
        return False
    return stt_model_readiness.TTS.state() in ("ready", "not_applicable")


def _voice_available() -> bool:
    return config.get_stt_backend() != "none"


def _online_ai_allowed(user_id: str) -> bool:
    from models.privacy_mode import OutboundUse

    from services import privacy_mode

    return privacy_mode.allows(user_id, OutboundUse.ONLINE_AI)


def _account_label(user_id: str) -> str | None:
    from services import users

    return users.display_label_for(user_id)


def _family_with(user: UserContext) -> list[str]:
    """Names of the others who see Family; an account without a name or email is left out."""
    from services import users

    if not _effective_allows_shared(user):
        return []
    labels = (
        users.label_of(u)
        for u in users.list_users()
        if not u.disabled and u.id != user.user_id and (u.role == "admin" or u.allows_shared)
    )
    return sorted((label for label in labels if label), key=str.casefold)


def _speaker_linked(user_id: str) -> bool:
    from services.speaker import identity_settings

    return identity_settings.get_member(user_id).linked


def _lists_available() -> bool:
    from services.house import connection

    return connection.house_available()


def _knowledge_graph_on() -> bool:
    return config.get_graph_mode() != "disabled"


def _connected_apps_on() -> bool:
    import mcp_server

    return mcp_server.is_serving()


def _web_search_available(user_id: str) -> bool:
    from services import web_search

    return web_search.availability(user_id) == "on"


def _research_available(user_id: str) -> bool:
    from services import research_runs

    return _web_search_available(user_id) and research_runs.model_ready(user_id)


@router.get("", response_model=MeShellState)
def get_my_shell_state(
    user: UserContext = Depends(require_user),
) -> MeShellState:
    uid = user.user_id
    # Only what waits for the user: proposals to approve and sends to retry.
    # The denied-action list on the Approvals page is history (action_log rows
    # never clear), so counting it would keep "waiting" and Approvals up forever.
    pending = _safe("pending_proposals", lambda: _pending_proposals_count(uid), 0) + _safe(
        "recoverable_sends", lambda: _recoverable_sends_count(uid), 0
    )
    can_act = (
        _safe("sending_addresses", lambda: _has_sending_mailbox(uid), False)
        or _safe("capability_registry", _has_healthy_write_capability, False)
        or pending > 0
    )
    sources = _safe("sources", lambda: _list_sources(user), [])
    return MeShellState(
        email_connected=_has_type(sources, _EMAIL_TYPES),
        can_act=can_act,
        pending_approvals=pending,
        voice_available=_safe("stt_backend", _voice_available, False),
        home_voice_available=_safe("tts_backend", _home_voice_available, False),
        online_ai_allowed=_safe("privacy_mode", lambda: _online_ai_allowed(uid), False),
        knowledge_graph_on=_safe("graph_mode", _knowledge_graph_on, False),
        speaker_linked=_safe("speaker_identity", lambda: _speaker_linked(user.user_id), False),
        web_search_available=_safe("web_search", lambda: _web_search_available(uid), False),
        research_available=_safe("research", lambda: _research_available(uid), False),
        feeds_on=_has_type(sources, _FEED_TYPES),
        calendar_on=_has_type(sources, _CALENDAR_TYPES),
        paperless_on=_has_type(sources, _PAPERLESS_TYPES),
        connected_apps_on=_safe("mcp_server", _connected_apps_on, False),
        mailbox_count=_count_type(sources, _EMAIL_TYPES),
        family_with=_safe("family_with", lambda: _family_with(user), None),
        account_label=_safe("account_label", lambda: _account_label(uid), None),
        lists_available=_safe("house", _lists_available, False),
    )
