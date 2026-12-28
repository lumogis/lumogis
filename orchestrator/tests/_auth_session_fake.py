# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The ``sid`` check's query (LUM-955), answered for in-memory metadata stores."""

from __future__ import annotations


def is_family_state_query(q: str) -> bool:
    """``q``: the statement in lower case with single spaces."""
    return "as family_live from auth_sessions s where s.id =" in q


def family_state_row(auth_sessions: dict[str, dict], params: tuple) -> dict | None:
    """What ``services.auth_sessions.session_family_state`` reads for ``(sid, user_id)``."""
    row = auth_sessions.get(str(params[0]))
    if row is None or str(row["user_id"]) != str(params[1]):
        return None
    family = row["family_id"]
    return {
        "family_id": family,
        "family_live": any(
            r["family_id"] == family and r.get("revoked_at") is None for r in auth_sessions.values()
        ),
    }
