# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Batch handler: offer facts noticed in a chat (LUM-1222); queued by ``chat_summary``."""

from __future__ import annotations

from models.facts import FactsNoticePayload
from services.batch_queue import register_batch_handler

from services import facts_notice
from services import ollama_model_install


@register_batch_handler("facts_notice", FactsNoticePayload, ready=ollama_model_install.jobs_may_run)
def handle(*, user_id: str, payload: FactsNoticePayload, job_id: int) -> None:
    facts_notice.run(user_id, payload.session_id, payload.after_seq)
