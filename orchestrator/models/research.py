# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What deep research asks the model at home, and what a chat shows while it runs (LUM-48).

The lengths bound what the model may write in the grammar only, and a refused grammar is
retried without it: ``services.research`` cuts every length and count itself.
"""

from __future__ import annotations

from typing import Literal

from models.structured_tasks import capped_list
from models.structured_tasks import capped_str
from models.structured_tasks import register_task_schema
from pydantic import BaseModel
from pydantic import field_validator

Language = Literal["en", "de", "fr", "es", "it", "nl", "pt", "pl", "other"]
ResearchStep = Literal["waiting", "planning", "searching", "reading", "writing"]

# What a model may write for a language: its code, its English name or its own name.
_LANGUAGE_NAMES = {
    name: code
    for code, names in {
        "en": ("english",),
        "de": ("german", "deutsch"),
        "fr": ("french", "français"),
        "es": ("spanish", "español"),
        "it": ("italian", "italiano"),
        "nl": ("dutch", "nederlands"),
        "pt": ("portuguese", "português"),
        "pl": ("polish", "polski"),
    }.items()
    for name in (code, *names)
}


class ResearchPart(BaseModel):
    question: capped_str(120)
    search_words: capped_str(80)


class ResearchPlanReply(BaseModel):
    language: Language
    parts: capped_list(ResearchPart, 4)

    @field_validator("language", mode="before")
    @classmethod
    def _known(cls, value: object) -> object:
        if not isinstance(value, str):
            return "other"
        return _LANGUAGE_NAMES.get(value.strip().casefold(), "other")


class ResearchPickReply(BaseModel):
    pages: capped_list(int, 8)


class ResearchFact(BaseModel):
    part: int
    quote: capped_str(220)
    fact: capped_str(220)


class ResearchReadReply(BaseModel):
    facts: capped_list(ResearchFact, 4)


class ResearchGapReply(BaseModel):
    searches: capped_list(capped_str(80), 3)


class ResearchSentence(BaseModel):
    text: capped_str(320)
    facts: capped_list(int, 4)


class ResearchWriteReply(BaseModel):
    sentences: capped_list(ResearchSentence, 6)


class ActiveResearch(BaseModel):
    """A research run that is not finished, on the chat message it will answer."""

    id: str
    step: ResearchStep
    done: int  # pages read
    total: int  # pages to read


register_task_schema("research_plan", ResearchPlanReply)
register_task_schema("research_pick", ResearchPickReply)
register_task_schema("research_read", ResearchReadReply)
register_task_schema("research_gap", ResearchGapReply)
register_task_schema("research_write", ResearchWriteReply)
