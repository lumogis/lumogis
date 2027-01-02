# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Batch handler: summarise a saved chat from its stored transcript (LUM-994).

The sibling of ``session_end`` (browser-supplied messages): same summarise → extract
→ store → hook sequence (``session_end.summarise_and_store``), but the messages come
from ``web_messages`` when the job runs, only the settled part of the chat is
summarised, and entity extraction reads only the messages added since the last
summary. A separate job kind so an old image after ``make rollback`` — which has no
handler for it — fails the job instead of summarising an empty list over a real summary.
"""

from __future__ import annotations

import logging

from models.sessions import ChatSummaryPayload
from services.batch_handlers.session_end import purge_deleted_chat
from services.batch_handlers.session_end import summarise_and_store
from services.batch_queue import register_batch_handler
from services.memory import session_summary_model

import config
from services import conversations as conv
from services import facts_notice
from services import ollama_model_install

_log = logging.getLogger(__name__)


class ChatSummaryUnavailable(RuntimeError):
    """A resolved model produced no summary (missing credential, or an empty answer).

    Raised so the queue retries, then marks the job ``dead`` and the sweep backs off
    6 h. A good stored summary is never overwritten with an empty one.
    """


def _stored_entity_ids(user_id: str, session_id: str) -> list[str]:
    row = config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: the caller's own personal summary row, read for its entity ids.
        "SELECT entity_ids FROM sessions WHERE session_id = %s::uuid AND user_id = %s "
        "AND scope = 'personal'",
        (session_id, user_id),
    )
    return [str(e) for e in ((row or {}).get("entity_ids") or [])]


@register_batch_handler("chat_summary", ChatSummaryPayload, ready=ollama_model_install.jobs_may_run)
def handle(*, user_id: str, payload: ChatSummaryPayload, job_id: int) -> None:
    from services.memory_purge import is_conversation_purged

    sid = payload.session_id
    if is_conversation_purged(user_id=user_id, session_id=sid):
        purge_deleted_chat(user_id=user_id, session_id=sid)
        return

    # Not caught: a chat id whose summary row another member wrote before LUM-1139 raises
    # ``ConversationNotFoundError`` before any model call or entity write. The queue retries
    # and marks the job dead, so the sweep's 6 h backoff applies; a quiet return would leave
    # the chat unsummarised and queue it again on every sweep. Looked up on ``conv`` at call
    # time, so tests patch ``services.conversations.assert_writable_conversation_id``.
    conv.assert_writable_conversation_id(user_id, sid)

    transcript = conv.load_transcript_for_summary(user_id, sid)
    if not transcript.messages:
        # A chat of empty or error answers has nothing to remember, and must not loop.
        conv.mark_summarised(
            user_id, sid, transcript.settled_count, through_seq=transcript.settled_through_seq
        )
        return

    if session_summary_model(user_id) is None:
        # The model went away after the job was queued. No retry, nothing marked: the
        # sweep skips this member until a model resolves again. Ids only in the log.
        _log.info("chat_summary: no summary model for user_id=%s session_id=%s", user_id, sid)
        return

    extraction_text = "\n".join(f"{m['role']}: {m['content']}" for m in transcript.new_messages)
    stored = summarise_and_store(
        user_id=user_id,
        session_id=sid,
        summary_messages=transcript.messages,
        extraction_text=extraction_text,
        entity_ids_prefix=_stored_entity_ids(user_id, sid),
        strict=True,
        empty_summary_error=ChatSummaryUnavailable(
            f"no summary produced for session_id={sid} (model unavailable or empty answer)"
        ),
        # A running job is not cancelled by a purge, so it checks between its steps.
        stop_before_entities=lambda: is_conversation_purged(user_id=user_id, session_id=sid),
    )
    if stored is None:
        return
    # LUM-1222: offer facts from what the member typed since the last summary. Queued before
    # the mark moves: a run that dies in between is repeated, and a second job offers nothing
    # twice.
    if any(m["role"] == "user" for m in transcript.new_messages):
        facts_notice.queue(user_id, sid, transcript.through_seq)
    conv.mark_summarised(
        user_id, sid, transcript.settled_count, through_seq=transcript.settled_through_seq
    )
