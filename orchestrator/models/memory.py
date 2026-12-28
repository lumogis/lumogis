# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
from datetime import datetime
from typing import Literal
from typing import Optional

from pydantic import BaseModel


class SessionSummary(BaseModel):
    session_id: str
    summary: str
    topics: list[str] = []
    entities: list[str] = []
    entity_ids: list[str] = []
    scope: str = "personal"
    updated_at: datetime | None = None


class ContextHit(BaseModel):
    session_id: str
    summary: str
    score: float
    scope: str = "personal"
    # LUM-1102: "note_link" for a page read from a link saved in a note; ``host`` is
    # the page's site (never a URL).
    kind: Optional[str] = None
    host: Optional[str] = None


class DocumentContextHit(BaseModel):
    """One document chunk candidate for chat auto-RAG (LUM-308)."""

    point_id: str
    file_path: str
    chunk_text: str
    score: float
    score_kind: Literal["rerank", "bi_encoder", "rrf_gated"]
    rerank_score: float | None = None
    scope: str = "personal"
    ingested: str | None = None
    metadata: dict = {}
    chunk_index: int | None = None
    # LUM-972: the page(s) the chunk came from (1-based; None when unknown, e.g. a
    # chunk indexed before pages existed, or a Word file saved by another editor).
    page_start: int | None = None
    page_end: int | None = None
    # LUM-1015: the owner of the chunk (the payload's ``user_id``). A citation resolves a
    # document on (file_path, scope, owner), because two members can each share a
    # ``report.pdf``.
    owner_user_id: str | None = None
