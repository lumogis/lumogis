# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Wire models for moving mail to another category and the list of recently sorted."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from models.email_taxonomy import RuleItem
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field


class MoveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signal_ids: list[UUID] = Field(min_length=1, max_length=200)
    to: str = Field(max_length=32)
    after_step: int | None = None  # the step whose offer of older mail was approved


class MoveResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[int]  # one per mailbox
    moved: int
    skipped: list[str]  # ids that can't be moved


class CleanupWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: str | None
    end: str | None


class RecentEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["moved", "older", "auto", "app", "cleanup"]
    source_id: str
    state: Literal["open", "done", "undoing", "undone"]
    created_at: str
    mails: int
    # A step; not set for a clean-up.
    id: int | None = None
    to: str | None = None
    sender: str = ""
    ask: bool = False
    left: int = 0
    waiting: int = 0
    rule: RuleItem | None = None
    titles: list[str] = Field(default_factory=list)
    # A clean-up; undone through its own route.
    job_id: str | None = None
    window: CleanupWindow | None = None


class RecentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[RecentEntry]


class LikeMail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signal_id: str
    from_addr: str
    title: str
    date: str
    files: bool  # it leaves the inbox when moved


class LikeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sender: str  # "" = no offer
    domain: str | None  # None for a shared mail provider
    future: bool  # "always do this" can be offered
    folder: str | None
    mails: list[LikeMail]
    more: bool
    checked: bool  # False: the mailbox could not be asked what is still in the inbox


class MoveRuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    like: Literal["sender", "domain"]


class MoveRuleResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_id: str


class UndoStepResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    undone: int
    kept: int  # moved on since, left as they are
    rules: list[RuleItem]
