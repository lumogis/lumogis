# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Result models of the MCP read tools.

They fix what an AI tool sees: a field added to a service model is not published
by accident. Lenient where the database is, so an odd row does not turn a working
read into an error.
"""

from __future__ import annotations

from models.recall import RecalledMemory
from pydantic import BaseModel
from pydantic import Field


def _scope() -> str:
    return Field(
        description=(
            "'personal' (owner-only), 'shared' (household-visible) or 'system' (org-wide)."
        )
    )


class SessionHit(BaseModel):
    session_id: str
    summary: str
    score: float
    scope: str = _scope()


class SessionHits(BaseModel):
    results: list[SessionHit] = Field(default_factory=list)


class McpRecentSession(BaseModel):
    session_id: str
    summary: str
    topics: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    scope: str = _scope()


class McpRecentSessions(BaseModel):
    sessions: list[McpRecentSession] = Field(default_factory=list)


class EntitySummary(BaseModel):
    name: str
    entity_type: str
    mention_count: int
    aliases: list[str] = Field(default_factory=list)
    context_tags: list[str] = Field(default_factory=list)
    scope: str = _scope()


class EntityLookupResult(BaseModel):
    entity: EntitySummary | None = None


class EntitySearchResult(BaseModel):
    entities: list[EntitySummary] = Field(default_factory=list)


class ContextResult(BaseModel):
    context: str
    sources: list[str] = Field(default_factory=list)


class RecallResult(BaseModel):
    memories: list[RecalledMemory] = Field(default_factory=list)
