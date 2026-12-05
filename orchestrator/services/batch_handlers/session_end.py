# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Batch handler: session end processing (summary, entities, store, hooks)."""

from __future__ import annotations

from typing import Callable
from typing import Sequence

from models.sessions import SessionEndPayload
from services.batch_queue import register_batch_handler
from services.entities import extract_entities
from services.entities import store_entities
from services.memory import store_session
from services.memory import summarize_session

from services import ollama_model_install


def summarise_and_store(
    *,
    user_id: str,
    session_id: str,
    summary_messages: list[dict],
    extraction_text: str,
    entity_ids_prefix: Sequence[str] = (),
    strict: bool = False,
    empty_summary_error: Exception | None = None,
    stop_before_entities: Callable[[], bool] | None = None,
) -> list[str] | None:
    """The summarise → extract → store → hook sequence, one copy for both summary jobs.

    ``session_end`` (browser-supplied messages) calls it with its defaults, which is
    exactly the behaviour it always had. ``chat_summary`` (saved transcript, LUM-994)
    adds:

    * ``empty_summary_error``: an empty summary is a failure — raise it before anything
      is stored, so a good stored summary is never overwritten with ``""``;
    * ``stop_before_entities``: called right before entity extraction; ``True`` aborts
      (a chat deleted while the job was summarising) and the result is ``None``;
    * ``entity_ids_prefix``: entity ids already stored for this session, kept ahead of
      the new ones (de-duplicated in order) so ``store_session``'s overwrite keeps them;
    * ``strict``: a Postgres failure in ``store_session`` raises.

    Returns the stored entity ids, or ``None`` when ``stop_before_entities`` aborted.
    """
    import hooks
    from events import Event

    summary = summarize_session(summary_messages, session_id=session_id, user_id=user_id)
    if empty_summary_error is not None and not (summary.summary or "").strip():
        raise empty_summary_error

    if stop_before_entities is not None and stop_before_entities():
        return None

    entities = extract_entities(extraction_text, user_id=user_id)
    new_ids = store_entities(
        entities,
        evidence_id=session_id,
        evidence_type="SESSION",
        user_id=user_id,
    )
    entity_ids = list(dict.fromkeys([*entity_ids_prefix, *new_ids]))

    store_session(summary, user_id=user_id, entity_ids=entity_ids, strict=strict)

    hooks.fire_background(
        Event.SESSION_ENDED,
        session_id=summary.session_id,
        summary=summary.summary,
        topics=summary.topics,
        entities=summary.entities,
        entity_ids=entity_ids,
        user_id=user_id,
    )
    return entity_ids


@register_batch_handler("session_end", SessionEndPayload, ready=ollama_model_install.jobs_may_run)
def handle(*, user_id: str, payload: SessionEndPayload, job_id: int) -> None:
    from services.memory_purge import is_conversation_purged

    if is_conversation_purged(user_id=user_id, session_id=payload.session_id):
        return

    msg_dicts = [{"role": m.role, "content": m.content} for m in payload.messages]
    session_text = "\n".join(f"{m['role']}: {m['content']}" for m in msg_dicts)
    summarise_and_store(
        user_id=user_id,
        session_id=payload.session_id,
        summary_messages=msg_dicts,
        extraction_text=session_text,
    )
