# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Batch handler: session end processing (summary, entities, store, hooks)."""

from __future__ import annotations

import logging
from typing import Callable
from typing import Sequence

from models.sessions import SessionEndPayload
from services.batch_queue import register_batch_handler
from services.entities import extract_entities
from services.entities import store_entities
from services.memory import session_summary_model
from services.memory import store_session
from services.memory import summarize_session

from services import ollama_model_install
from services import task_models

_log = logging.getLogger(__name__)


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
    * ``stop_before_entities``: "was the chat deleted?", asked before and after entity
      extraction and once more after the save; ``True`` aborts and the result is
      ``None``. After the save, also a failed one, what was saved is removed first
      (LUM-969);
    * ``entity_ids_prefix``: entity ids already stored for this session, kept ahead of
      the new ones (de-duplicated in order) so ``store_session``'s overwrite keeps them;
    * ``strict``: a Postgres failure in ``store_session`` raises.

    Both summary jobs pass ``stop_before_entities``.

    Returns the stored entity ids, or ``None`` when ``stop_before_entities`` aborted.
    """
    import hooks
    from events import Event

    summary = summarize_session(summary_messages, session_id=session_id, user_id=user_id)
    # Considered, not filed (LUM-975): on the legacy ``session_end`` path an empty summary is
    # still stored (it overwrites a stored one). That is as before for a cut-off reply or a
    # failed credential; the narrowed JSON-shaped-reply rule adds nothing the old raw-JSON
    # overwrite did not. Skipping ``store_session`` on an empty summary here would close it.
    if empty_summary_error is not None and not (summary.summary or "").strip():
        raise empty_summary_error

    if stop_before_entities is not None and stop_before_entities():
        return None

    entities = extract_entities(extraction_text, user_id=user_id)
    # The model call above is slow: ask again before anything is written.
    if stop_before_entities is not None and stop_before_entities():
        return None
    new_ids = store_entities(
        entities,
        evidence_id=session_id,
        evidence_type="SESSION",
        user_id=user_id,
    )
    entity_ids = list(dict.fromkeys([*entity_ids_prefix, *new_ids]))

    try:
        store_session(summary, user_id=user_id, entity_ids=entity_ids, strict=strict)
    except Exception:
        # A save that failed half-way for a deleted chat is cleaned up, not retried.
        try:
            deleted = stop_before_entities is not None and stop_before_entities()
        except Exception:
            deleted = False
        if not deleted:
            raise
    else:
        # A delete that came while saving was undone by the write.
        deleted = stop_before_entities is not None and stop_before_entities()
    if deleted:
        purge_deleted_chat(user_id=user_id, session_id=session_id)
        return None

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


def purge_deleted_chat(*, user_id: str, session_id: str) -> None:
    """Remove whatever a summary job saved for a chat the member has deleted.

    Raises while any part is left, so the queue runs the job again and the job's early
    "already deleted" check comes back here. That also covers a job killed between saving
    and cleaning up, and a retry record that could not be reopened for the sweeper.
    """
    from services.memory_purge import purge_session_memory

    if purge_session_memory(user_id=user_id, session_id=session_id).partial:
        raise RuntimeError("could not remove what was saved for a deleted chat")


@register_batch_handler("session_end", SessionEndPayload, ready=ollama_model_install.jobs_may_run)
def handle(*, user_id: str, payload: SessionEndPayload, job_id: int) -> None:
    from services.memory_purge import is_conversation_purged

    if is_conversation_purged(user_id=user_id, session_id=payload.session_id):
        purge_deleted_chat(user_id=user_id, session_id=payload.session_id)
        return

    # Imported here, not at the top: conversations imports memory, and tests patch
    # ``services.conversations.assert_writable_conversation_id``.
    from services.conversations import ConversationNotFoundError
    from services.conversations import assert_writable_conversation_id

    # This check, not the one in ``store_session``, keeps entity rows clean:
    # ``summarise_and_store`` writes entities before it saves.
    try:
        assert_writable_conversation_id(user_id, payload.session_id)
    except ConversationNotFoundError:
        # Another member's chat or summary, or a shared copy (LUM-1139). Ids only.
        _log.info(
            "session_end skipped: chat id not writable user_id=%s session_id=%s",
            user_id,
            payload.session_id,
        )
        return

    if session_summary_model(user_id) is None:
        if task_models.household_model_unseen():
            # The queue retries: the household's model may be back.
            raise RuntimeError("session_end: the household's model is not seen now")
        # Nothing to write it with: store nothing, as chat_summary does. Ids only.
        _log.info(
            "session_end: no summary model for user_id=%s session_id=%s",
            user_id,
            payload.session_id,
        )
        return

    msg_dicts = [{"role": m.role, "content": m.content} for m in payload.messages]
    session_text = "\n".join(f"{m['role']}: {m['content']}" for m in msg_dicts)
    summarise_and_store(
        user_id=user_id,
        session_id=payload.session_id,
        summary_messages=msg_dicts,
        extraction_text=session_text,
        stop_before_entities=lambda: is_conversation_purged(
            user_id=user_id, session_id=payload.session_id
        ),
    )
