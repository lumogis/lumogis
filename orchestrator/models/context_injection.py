# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Context injection result types for chat (LUM-175 document chat)."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field

from services.context_budget import HistoryFit


@dataclass(frozen=True)
class DocumentCitation:
    chunk_index: int | None
    file_path: str
    score: float
    score_kind: str
    # LUM-1015: the opening text of the cited chunk (<= 200 chars), the file_index id of
    # the document this caller may open, and the owner of the chunk. The id and snippet
    # are set by the api_v1 chat route; ``owner_user_id`` is internal and never reaches
    # a DTO, the SSE or a saved ref (nor does ``scope``).
    snippet: str | None = None
    document_id: int | None = None
    owner_user_id: str | None = None
    # LUM-1015: the chunk's scope, the second part of the (file_path, scope, owner) key.
    scope: str = "personal"
    # LUM-972: the page(s) of the cited chunk (None when unknown).
    page_start: int | None = None
    page_end: int | None = None


@dataclass
class ContextInjectionResult:
    messages: list[dict]
    citations: list[DocumentCitation] = field(default_factory=list)
    auto_rag_point_ids: set[str] = field(default_factory=set)
    # Instructions for the model about the looked-up block; appended to the system
    # prompt by loop.ask / ask_stream. None when nothing was injected.
    system_note: str | None = None
    # LUM-1017: how much of each attached file's text went into the block, by attachment id:
    # "whole", "partial" or "none". Empty when nothing was attached.
    attachment_text: dict[str, str] = field(default_factory=dict)
    # LUM-1013: how this chat's history sits against the model's budget; None when a test
    # or a failed injection produced none.
    history_fit: HistoryFit | None = None
