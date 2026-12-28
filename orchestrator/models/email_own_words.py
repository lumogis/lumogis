# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Wire models for labels and rules in your own words, and for label suggestions."""

from __future__ import annotations

from typing import Literal

from models.email_moves import LikeMail
from models.email_taxonomy import CategoryPatchItem
from models.email_taxonomy import RuleMatch
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator


class ReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=300)


class Pick(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["sender", "domain"]
    value: str
    name: str  # "" for what the user typed
    mails: int


class SaidSender(BaseModel):
    model_config = ConfigDict(extra="forbid")

    said: str
    picks: list[Pick]  # empty: nobody known by that name


class Place(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str | None  # None = a new label
    on: bool
    label: str
    parent: str  # "" when the place is a category
    senders: list[SaidSender]
    values: list[Pick]
    words: list[str]
    about: str


class ReadResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    places: list[Place]
    note: Literal["exception"] | None


class CountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    match: RuleMatch


class CountResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: int | None


class OlderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(max_length=32)
    match: RuleMatch | None = None
    key: str | None = Field(default=None, max_length=160)

    @model_validator(mode="after")
    def _one_of(self):
        if (self.match is None) == (self.key is None):
            raise ValueError("either match or key")
        return self


class OlderResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    folder: str | None
    mails: list[LikeMail]
    more: bool
    checked: bool


class NewRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    match: RuleMatch
    slug: str = Field(max_length=32)


class SaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    categories: list[CategoryPatchItem] = Field(default_factory=list, max_length=40)
    rules: list[NewRule] = Field(default_factory=list, max_length=40)


class SavedRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_id: str
    match: RuleMatch
    category: str


class SaveResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rules: list[SavedRule]


class Suggestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    label: str
    parent: str
    about: str
    match: RuleMatch | None
    mails: int
    senders: list[str]
    from_label: str | None  # the slug of the full label


class SuggestionsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suggestions: list[Suggestion]


class TurnDownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(max_length=160)
