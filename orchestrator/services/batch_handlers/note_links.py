# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Batch handler: read the page behind a link saved in a note (LUM-1102).

The payload carries the note id only. No ``ready`` hook: fetching needs no model.
"""

from __future__ import annotations

from pydantic import BaseModel
from pydantic import Field
from services.batch_queue import register_batch_handler


class NoteLinksPayload(BaseModel):
    capture_id: str = Field(..., min_length=36, max_length=36)


@register_batch_handler("note_links", NoteLinksPayload)
def handle(*, user_id: str, payload: NoteLinksPayload, job_id: int) -> None:
    import config
    from services import capture_recall
    from services import note_links

    due = note_links.run_note_links(user_id=user_id, capture_id=payload.capture_id, job_id=job_id)
    if due:
        # The one module that may import both: the page point is written by the note's
        # own sync, under its lock, honouring (and opening) the embedder pause. A failed
        # or skipped sync leaves the note ``catching_up`` and the 60 s sweep finishes it.
        capture_recall.sync_note_recall(
            config.get_metadata_store(), user_id=user_id, capture_id=payload.capture_id
        )
