# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Batch handler: entity extraction from arbitrary text."""

from __future__ import annotations

import contextlib
import uuid
from typing import Literal

from pydantic import BaseModel
from pydantic import Field
from pydantic import model_validator
from services.batch_queue import register_batch_handler
from services.entities import extract_entities
from services.entities import store_entities

from services import ollama_model_install


class EntitiesExtractPayload(BaseModel):
    text: str
    evidence_id: str = Field(..., min_length=1, max_length=128)
    evidence_type: Literal["SESSION", "DOCUMENT"] = "SESSION"

    @model_validator(mode="after")
    def _one_spelling_of_a_chat_id(self) -> EntitiesExtractPayload:
        """Write a chat's UUID the way deleting the chat looks for it; other text stays."""
        if self.evidence_type == "SESSION":
            with contextlib.suppress(ValueError):
                self.evidence_id = str(uuid.UUID(self.evidence_id))
        return self


@register_batch_handler(
    "entities_extract", EntitiesExtractPayload, ready=ollama_model_install.jobs_may_run
)
def handle(*, user_id: str, payload: EntitiesExtractPayload, job_id: int) -> None:
    entities = extract_entities(payload.text, user_id=user_id)
    store_entities(
        entities,
        evidence_id=payload.evidence_id,
        evidence_type=payload.evidence_type,
        user_id=user_id,
    )
