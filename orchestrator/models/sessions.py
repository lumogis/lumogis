# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Session-related Pydantic models shared by routes and batch handlers."""

from __future__ import annotations

from pydantic import BaseModel


class SessionMessage(BaseModel):
    role: str
    content: str


class SessionEndPayload(BaseModel):
    """Queue payload — keep aligned with ``routes/data.py::SessionEndRequest``."""

    session_id: str
    messages: list[SessionMessage]


class ChatSummaryPayload(BaseModel):
    """Queue payload for kind ``chat_summary`` (LUM-994): summarise a saved chat.

    The key name ``session_id`` is load-bearing: ``cancel_pending_session_end_jobs``,
    the pending/dead checks in ``queue_chat_summary`` and the quiet-chat sweep all
    match ``payload->>'session_id'``. The transcript is read from ``web_messages``
    when the job runs, so nothing else travels in the payload.
    """

    session_id: str
