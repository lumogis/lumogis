# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
""" "Learn from this note": everything a note's entries need (LUM-977 step 4).

A Learn is a background job. It reads the note's text when it runs, picks out the
entries with the local model, stores them against the **capture** id
(``evidence_type='NOTE'``), and drops this note's links the new pass did not
find. Deleting the note removes the entries only it mentioned. Nothing here
touches chat recall (``services.capture_recall``), and a save learns nothing.

The capture row lock is never held across the model call: the job's last step
takes it, and either stamps the note or, if the note was deleted meanwhile,
removes what it just wrote. :func:`remove_note_entries` takes the member's entry
lock after the capture row lock; no path takes them the other way round.

Imports run one way: ``routes / capture_recall → note_learn → captures,
entities, entity_deletions``. Note text never reaches a log line, a job payload,
an audit row or an exception message.

All SQL uses parameterised placeholders only.
"""

from __future__ import annotations

import logging
from typing import Literal
from uuid import UUID

import hooks
from events import Event
from fastapi import HTTPException
from fastapi import status
from ports.metadata_store import MetadataStore

import config
from services import captures
from services import entities
from services import entity_deletions
from services import entity_edit
from services import task_models

_log = logging.getLogger(__name__)

LearnQueueStatus = Literal["queued", "pending", "up_to_date", "empty", "unavailable"]


class NoteIsChecklist(Exception):
    """Lumogis does not learn from checklists."""


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail={"error": "capture_not_found"}
    )


def _canonical(capture_id: str) -> str:
    """The id as ``captures.id::text`` writes it: the form every evidence id takes."""
    return str(UUID(capture_id))


def queue_note_learn(ms: MetadataStore, *, user_id: str, capture_id: str) -> LearnQueueStatus:
    """Queue a Learn when one is due; say why when not.

    One transaction under the capture row lock, so two presses enqueue once. Raises
    404 for a bad, missing or another member's id and :class:`NoteIsChecklist`.
    """
    import services.batch_handlers  # noqa: F401 — registers the ``note_learn`` kind
    from services.batch_handlers.note_learn import NoteLearnPayload

    from services import batch_queue

    try:
        capture_id = _canonical(capture_id)
    except ValueError as exc:
        raise _not_found() from exc

    with ms.transaction():
        row = captures.lock_capture_row(ms, user_id=user_id, capture_id=capture_id)
        if row is None:
            raise _not_found()
        detail = captures.get_capture(ms, user_id=user_id, capture_id=capture_id, with_links=False)
        if captures.is_checklist_text(detail.text):
            raise NoteIsChecklist(capture_id)
        if not captures.has_learnable_words(detail):
            return "empty"
        text_hash = captures.learn_text_hash(captures.capture_recall_text(detail))
        if row.get("learn_state") == "learned" and row.get("learned_hash") == text_hash:
            return "up_to_date"
        if ms.fetch_one(
            # SCOPE-EXEMPT: user_batch_jobs is queue state, bound by member and note id.
            "SELECT 1 AS x FROM user_batch_jobs "
            "WHERE user_id = %s AND kind = 'note_learn' AND payload->>'capture_id' = %s "
            "AND status IN ('pending', 'running') LIMIT 1",
            (user_id, capture_id),
        ):
            return "pending"
        if entities.entity_extraction_model(user_id) is None:
            return "unavailable"
        job_id = batch_queue.enqueue(
            user_id=user_id,
            kind="note_learn",
            payload=NoteLearnPayload(capture_id=capture_id),
        )
        ms.execute(
            "UPDATE captures SET learn_state = 'queued', learn_job_id = %s "
            "WHERE id = %s::uuid AND user_id = %s",
            (job_id, capture_id, user_id),
        )
    return "queued"


def _mark_failed(ms: MetadataStore, *, user_id: str, capture_id: str, job_id: int) -> None:
    """Give up on this job, unless a newer press owns the note's state."""
    with ms.transaction():
        row = captures.lock_capture_row(ms, user_id=user_id, capture_id=capture_id)
        if row is not None and row.get("learn_job_id") == job_id:
            ms.execute(
                "UPDATE captures SET learn_state = 'failed' WHERE id = %s::uuid AND user_id = %s",
                (capture_id, user_id),
            )


def run_note_learn(*, user_id: str, capture_id: str, job_id: int) -> None:
    """The job body. Raising means "retry": nothing is pruned on a failed pass."""
    ms = config.get_metadata_store()
    capture_id = _canonical(capture_id)
    try:
        detail = captures.get_capture(ms, user_id=user_id, capture_id=capture_id, with_links=False)
    except HTTPException:
        # An earlier attempt may have stored links after the note's delete committed
        # and then failed: nothing else would ever remove them.
        _log.debug("note_learn: note gone before the job ran capture_id=%s", capture_id)
        with ms.transaction():
            leftovers = remove_note_entries(
                ms,
                user_id=user_id,
                capture_id=capture_id,
                graph_enabled=config.get_graph_mode() != "disabled",
            )
        after_note_entries_removed(leftovers, capture_id=capture_id)
        return
    if captures.is_checklist_text(detail.text) or not captures.has_learnable_words(detail):
        _mark_failed(ms, user_id=user_id, capture_id=capture_id, job_id=job_id)
        return

    # The hash is of the text read here: an edit made while learning reads "changed".
    text = captures.capture_recall_text(detail)
    try:
        found = entities.extract_entities(text, user_id=user_id, strict=True)
    except entities.EntityExtractionUnavailable:
        if task_models.household_model_unseen():
            raise  # retry: the household's model may be back
        _log.info("note_learn: no model for this member capture_id=%s", capture_id)
        _mark_failed(ms, user_id=user_id, capture_id=capture_id, job_id=job_id)
        return
    stored = [
        str(entity_id)
        for entity_id in entities.store_entities(
            found,
            evidence_id=capture_id,
            evidence_type="NOTE",
            user_id=user_id,
            raise_on_error=True,
        )
    ]

    tombstones: list = []
    with ms.transaction():
        row = captures.lock_capture_row(ms, user_id=user_id, capture_id=capture_id)
        if row is None:
            _log.info("note_learn: note deleted while learning capture_id=%s", capture_id)
            tombstones = remove_note_entries(
                ms,
                user_id=user_id,
                capture_id=capture_id,
                graph_enabled=config.get_graph_mode() != "disabled",
            )
        else:
            # NOTE (LUM-977): the graph keeps the MENTIONS edge of a pruned link until
            # the entry is deleted or merged, as after a document re-read. The pruned
            # entry itself stays.
            entities.prune_stale_entity_relations(
                ms,
                evidence_type="NOTE",
                evidence_id=capture_id,
                user_id=user_id,
                keep_entity_ids=stored,
            )
            if row.get("learn_job_id") == job_id:
                ms.execute(
                    "UPDATE captures SET learn_state = 'learned', learned_hash = %s, "
                    "learned_at = now() WHERE id = %s::uuid AND user_id = %s",
                    (captures.learn_text_hash(text), capture_id, user_id),
                )

    # Committed. Nothing below may fail the job, or a finished pass would run again.
    after_note_entries_removed(tombstones, capture_id=capture_id)
    if row is not None and stored:
        try:
            # ``note_id`` carries the capture id: Learn's evidence id (events.py).
            hooks.fire_background(Event.NOTE_CAPTURED, note_id=capture_id, user_id=user_id)
        except Exception:  # noqa: BLE001
            _log.warning(
                "note_learn: NOTE_CAPTURED not started capture_id=%s", capture_id, exc_info=True
            )


def remove_note_entries(
    ms: MetadataStore, *, user_id: str, capture_id: str, graph_enabled: bool
) -> list[entity_deletions.Tombstone]:
    """Remove a note's links and the entries only it mentioned. In the caller's transaction.

    Keeps an entry with another mention, a household copy the member shared, or a
    typed link. Writes no won't-learn block: deleting a note is not "never learn this
    name". The caller passes the tombstones to
    :func:`after_note_entries_removed` once it has committed.

    NOTE (LUM-977): races the member lock does not cover, all rare: (a) a late
    ``ENTITY_CREATED`` can re-stub a graph node for a note deleted mid-Learn (the
    hourly graph cleanup removes it, LUM-969); (b) a Learn of another note can link an entry
    in the instant this removes it, and that link is lost (extraction takes no member
    lock, LUM-966 residual 5); (c) a merge of a stored entry before the job's last
    step moves this note's link to the winner, which the prune then removes until the
    next Learn.
    """
    capture_id = _canonical(capture_id)
    # The member's entry lock, as every entry edit takes it: a merge or delete of an
    # entry runs wholly before or after the orphan query.
    ms.execute("SET LOCAL lock_timeout = '5s'")
    ms.fetch_one(entity_edit._LOCK_SQL, (entity_edit.ENTITY_NAMES_ADVISORY_KEY1, user_id))
    orphans = entities.orphan_entry_ids(
        ms, user_id=user_id, evidence_type="NOTE", evidence_id=capture_id, keep_linked=True
    )
    ms.execute(
        "DELETE FROM entity_relations "
        # SCOPE-EXEMPT: the member's own mentions, bound by user_id.
        "WHERE evidence_type = 'NOTE' AND evidence_id = %s AND user_id = %s",
        (capture_id, user_id),
    )
    return entity_deletions.delete_entries_in_transaction(
        ms, user_id=user_id, entity_ids=orphans, graph_enabled=graph_enabled
    )


def after_note_entries_removed(
    tombstones: list[entity_deletions.Tombstone], *, capture_id: str
) -> None:
    """Clear Qdrant and the graph after the commit. Never raises: the sweep retries."""
    for tombstone in tombstones:
        try:
            entity_deletions.after_delete_commit(tombstone)
        except Exception:  # noqa: BLE001
            _log.warning(
                "note_learn: after-delete work not started capture_id=%s entity_id=%s",
                capture_id,
                tombstone.entity_id,
                exc_info=True,
            )
