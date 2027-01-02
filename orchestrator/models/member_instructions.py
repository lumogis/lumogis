# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Pydantic models for a member's personal instructions (LUM-1018)."""

from __future__ import annotations

from datetime import datetime
from typing import Final

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import field_validator

# The one Python copy of the limit. Migration 092's CHECK is pinned to it by
# tests/test_migration_092_member_instructions.py.
MAX_CHARS: Final = 1000


class MemberInstructionsLimits(BaseModel):
    about_you: int = MAX_CHARS
    answer_style: int = MAX_CHARS


class MemberInstructionsResponse(BaseModel):
    about_you: str
    answer_style: str
    enabled: bool  # "Use these in my chats": the answer style
    use_facts: bool  # "Use this in my chats": About you and the facts (LUM-1222)
    notice_facts: bool  # offer facts noticed in my chats (LUM-1222)
    active: bool  # something of the member's own or shared is really sent with a chat
    limits: MemberInstructionsLimits
    updated_at: datetime | None  # None until first save


class MemberInstructionsPut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A field left out (or null) keeps the stored value, so the two settings pages can't
    # overwrite each other (LUM-1222).
    about_you: str | None = Field(default=None, max_length=MAX_CHARS)
    answer_style: str | None = Field(default=None, max_length=MAX_CHARS)
    enabled: bool | None = None
    use_facts: bool | None = None
    notice_facts: bool | None = None

    @field_validator("about_you", "answer_style")
    @classmethod
    def _storable_text(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if "\x00" in v:
            raise ValueError("text must not contain NUL characters")
        try:
            v.encode("utf-8")
        except UnicodeEncodeError:
            # A lone surrogate ("\ud800") survives json.loads and Pydantic, then
            # psycopg2 fails to encode it: a client error, so 422, not the PUT's 500.
            raise ValueError("text must be valid Unicode") from None
        return v
