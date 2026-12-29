# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The card of a prepared reminder, list or note (LUM-1212).

One shape for the stream (``lumogis.proposal``), the ``web_messages.proposal`` column and the
chat read. A card is only what the browser shows: nothing is written until a press.
"""

from __future__ import annotations

from typing import Annotated
from typing import Literal

from models.house_automations import Automation
from models.house_automations import AutomationLines
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import TypeAdapter
from pydantic import model_validator

ProposalState = Literal["open", "done"]


class ProposalSource(BaseModel):
    kind: Literal["document", "note", "chat", "message"]
    title: str  # "" for chat and message
    document_id: int | None = None
    capture_id: str | None = None
    quote: str = Field(default="", max_length=200)  # reminders only


class ProposalList(BaseModel):
    id: str
    name: str


class ReminderProposal(BaseModel):
    kind: Literal["reminder"]
    source: ProposalSource
    state: ProposalState = "open"
    draft: dict  # exactly the card of services.reminder_chat ("kind": "draft", ...)


class ListProposal(BaseModel):
    kind: Literal["list"]
    source: ProposalSource
    state: ProposalState = "open"
    list_id: str | None  # None: the member picks
    lists: list[ProposalList]  # those Lumogis can add to
    items: list[str] = Field(max_length=30)  # ticked
    maybe: list[str] = Field(default_factory=list, max_length=30)  # unticked: may be there
    left_out: list[str]  # already there or at home

    @model_validator(mode="after")
    def _something_to_tick(self) -> ListProposal:
        if not self.items and not self.maybe:
            raise ValueError("a list card needs an item")
        return self


class NoteProposal(BaseModel):
    kind: Literal["note"]
    source: ProposalSource
    state: ProposalState = "open"
    id: str  # the note's client_id
    title: str = Field(max_length=80)
    text: str
    lines_dropped: int


class AutomationProposal(BaseModel):
    """An automation for Home Assistant (ADR 454); ``lines`` are made by Core from the fields."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["automation"]
    source: ProposalSource
    state: ProposalState = "open"
    id: str  # a UUID: the same press twice saves once
    automation: Automation
    lines: AutomationLines


Proposal = Annotated[
    ReminderProposal | ListProposal | NoteProposal | AutomationProposal,
    Field(discriminator="kind"),
]
PROPOSAL = TypeAdapter(Proposal)
