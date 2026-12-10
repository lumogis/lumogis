# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Batch handler: "Learn from this note". The payload carries the note id only."""

from __future__ import annotations

from pydantic import BaseModel
from pydantic import Field
from services.batch_queue import register_batch_handler

from services import ollama_model_install


class NoteLearnPayload(BaseModel):
    capture_id: str = Field(..., min_length=36, max_length=36)


@register_batch_handler("note_learn", NoteLearnPayload, ready=ollama_model_install.jobs_may_run)
def handle(*, user_id: str, payload: NoteLearnPayload, job_id: int) -> None:
    from services import note_learn

    note_learn.run_note_learn(user_id=user_id, capture_id=payload.capture_id, job_id=job_id)
