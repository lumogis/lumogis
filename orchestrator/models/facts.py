# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Pydantic models for the facts a member confirms (LUM-1222)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Final
from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import field_validator

# Pinned to migration 148's CHECK.
MAX_TEXT: Final = 300
MAX_FACTS: Final = 300


def one_line(value: object) -> object:
    """A fact as one trimmed line; a zero character or half a surrogate pair is refused."""
    if not isinstance(value, str):
        return value
    if "\x00" in value:
        raise ValueError("text must not contain NUL characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("text must be valid Unicode") from None
    return " ".join(value.split())


class _TextIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("text", mode="before", check_fields=False)
    @classmethod
    def _one_line(cls, v: object) -> object:
        return one_line(v)


class FactCreate(_TextIn):
    id: uuid.UUID
    text: str = Field(min_length=1, max_length=MAX_TEXT)


class FactPatch(_TextIn):
    text: str | None = Field(default=None, min_length=1, max_length=MAX_TEXT)
    shared: bool | None = None


class FactKeep(_TextIn):
    text: str | None = Field(default=None, min_length=1, max_length=MAX_TEXT)


class FactSource(BaseModel):
    kind: Literal["told", "noticed", "typed"]
    #: The member's own chat; None when typed, when the chat was deleted, and for a fact
    #: another member shared.
    conversation_id: str | None = None
    title: str | None = None


class Fact(BaseModel):
    id: str
    text: str
    mine: bool
    shared: bool
    shared_by: str | None = None
    source: FactSource
    said_at: datetime
    updated_at: datetime


class FactOffer(BaseModel):
    id: str
    text: str
    conversation_id: str | None = None
    title: str | None = None
    said_at: datetime


class FactLimits(BaseModel):
    text: int = MAX_TEXT
    facts: int = MAX_FACTS


class FactsResponse(BaseModel):
    facts: list[Fact]
    offers: list[FactOffer]
    can_notice: bool
    limits: FactLimits


class FactOffersResponse(BaseModel):
    offers: list[FactOffer]


class FactRefDTO(BaseModel):
    """A fact an answer used, as the reader may see it now."""

    id: str
    text: str
    mine: bool
    shared_by: str | None = None


class FactsNoticePayload(BaseModel):
    """Batch job ``facts_notice``: the member's messages above ``after_seq`` in one chat."""

    session_id: str
    after_seq: int = 0
