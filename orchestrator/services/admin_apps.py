# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The admin Apps page's answer: every optional part and its status (LUM-1061).

Counts only, never who: the response carries no user id, name or source URL.
Each part is computed in its own ``try``; a failing read reports the part as not
set up (or not installed) with a WARNING, never a 500.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TypeVar

import config

_log = logging.getLogger(__name__)

_T = TypeVar("_T")

# Constant SQL: no user input reaches it. A member with both a feed and a web page
# counts once for "feeds".
_MEMBER_COUNTS_SQL = (
    "SELECT CASE WHEN source_type IN ('rss','page') THEN 'feeds' "
    "WHEN source_type = 'imap' THEN 'email' ELSE source_type END AS part, "
    "COUNT(DISTINCT user_id) AS n FROM sources "
    "WHERE source_type IN ('imap','rss','page','paperless') GROUP BY 1"
)

# The Knowledge graph page's own state (``graph_status.derive_state``) mapped to an
# Apps status, so the two pages never disagree.
_GRAPH_STATUS: dict[str, str] = {
    "on": "on",
    "starting": "changing",
    "stopping": "changing",
    "start_failed": "needs_attention",
    "stop_failed": "needs_attention",
    "service_unreachable": "needs_attention",
    "service_wiring_failed": "needs_attention",
    "unsupported_mode": "needs_attention",
    "off": "not_set_up",
    "off_low_memory": "not_set_up",
}

# Web search's and the text cleaner's own state (``<part>_toggle.status``) mapped the same way.
_TOGGLE_STATUS: dict[str, str] = {
    "on": "on",
    "starting": "changing",
    "stopping": "changing",
    "start_failed": "needs_attention",
    "stop_failed": "needs_attention",
    "unreachable": "needs_attention",
    "off": "not_set_up",
}

_MEMBER_PARTS = ("email", "feeds", "paperless")


def _safe(part: str, fn: Callable[[], _T], fallback: _T) -> _T:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - one failing part must not 500 the page
        # Type name only: store errors can carry SQL or parameters in the message.
        _log.warning("admin_apps: %s unavailable — %s", part, type(exc).__name__)
        return fallback


def _member_counts() -> dict[str, int]:
    rows = config.get_metadata_store().fetch_all(_MEMBER_COUNTS_SQL) or []
    counts: dict[str, int] = {}
    for row in rows:
        part = row.get("part")
        if part in _MEMBER_PARTS:
            counts[part] = int(row.get("n") or 0)
    return counts


def _graph_status() -> str:
    from services import graph_status

    state = graph_status.build_graph_status().state
    return _GRAPH_STATUS.get(state, "needs_attention")


def _web_search_status() -> str:
    from services import web_search_toggle

    return _TOGGLE_STATUS.get(web_search_toggle.status()["state"], "needs_attention")


def _text_cleaner_status() -> str:
    from services import text_cleaner_toggle

    return _TOGGLE_STATUS.get(text_cleaner_toggle.status()["state"], "needs_attention")


def _home_assistant_status() -> str:
    """``needs_attention`` when the saved details cannot be read or a pinned certificate
    changed; ``on`` when Home Assistant is connected and switched on; else ``not_set_up``
    (switched off reads ``not_set_up``, the precedent of the graph and web search)."""
    from services.house import connection

    from services import credential_tiers

    # NOTE: the record read never decrypts, so unreadable saved details show as `on` here;
    # the admin page and the tools report credential_unavailable.
    try:
        credential_tiers.household_get_record(connection.HOMEASSISTANT)
    except Exception:  # noqa: BLE001 — the row exists but its record read raised
        return "needs_attention"
    if connection.frigate_needs_attention():
        return "needs_attention"
    return "on" if connection.house_available() else "not_set_up"


def _voice_status() -> str:
    return "on" if config.get_stt_backend() != "none" else "not_installed"


def app_parts() -> list[dict]:
    """All parts, in ``AppPartId`` order."""
    counts = _safe("sources", _member_counts, {})
    parts: list[dict] = []
    for part in _MEMBER_PARTS:
        n = counts.get(part, 0)
        parts.append(
            {"id": part, "status": "set_up" if n >= 1 else "not_set_up", "members_set_up": n}
        )
    parts.append(
        {
            "id": "knowledge_graph",
            "status": _safe("knowledge_graph", _graph_status, "needs_attention"),
            "members_set_up": None,
        }
    )
    parts.append(
        {
            "id": "voice",
            "status": _safe("voice", _voice_status, "not_installed"),
            "members_set_up": None,
        }
    )
    parts.append(
        {
            "id": "web_search",
            "status": _safe("web_search", _web_search_status, "needs_attention"),
            "members_set_up": None,
        }
    )
    parts.append(
        {
            "id": "home_assistant",
            "status": _safe("home_assistant", _home_assistant_status, "needs_attention"),
            "members_set_up": None,
        }
    )
    parts.append(
        {
            "id": "text_cleaner",
            "status": _safe("text_cleaner", _text_cleaner_status, "needs_attention"),
            "members_set_up": None,
        }
    )
    return parts
