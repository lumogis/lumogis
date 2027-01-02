# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""API models for a member's calendars (``/api/v1/me/calendars``).

A private link and a password are secrets: the models leave them out of ``repr``, and no
response model has a field for them.
"""

from typing import Annotated
from typing import Literal
from typing import Optional
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import StringConstraints

_REQ = ConfigDict(extra="forbid", hide_input_in_errors=True)


def _stripped(max_length: int):
    return StringConstraints(strip_whitespace=True, min_length=1, max_length=max_length)


class CalendarLink(BaseModel):
    model_config = _REQ
    kind: Literal["link"]
    link: Annotated[str, _stripped(2000)] = Field(repr=False)


class CalendarLogin(BaseModel):
    model_config = _REQ
    kind: Literal["login"]
    base_url: Annotated[str, _stripped(500)]
    username: str = Field(min_length=1, max_length=320)
    # Not stripped: a password is taken as typed.
    password: str = Field(min_length=1, max_length=500, repr=False)


CalendarAccess = Annotated[CalendarLink | CalendarLogin, Field(discriminator="kind")]

CalendarProblem = Literal[
    "credential",
    "link_gone",
    "not_a_calendar",
    "address_refused",
    "network",
    "too_large",
    "poll_failed",
]


class CalendarCheckRequest(BaseModel):
    model_config = _REQ
    access: CalendarAccess


class CalendarCreateRequest(BaseModel):
    model_config = _REQ
    access: CalendarAccess
    name: Annotated[str, _stripped(100)]
    replaces: Optional[UUID] = Field(
        default=None,
        description="One of the member's calendars that gets this link or login. It keeps "
        "its name and events.",
    )


class CalendarEventPreview(BaseModel):
    title: str
    when: str


class CalendarCheckResponse(BaseModel):
    ok: bool
    error: Optional[CalendarProblem] = Field(description="Set when ok is false.")
    names: list[str] = Field(description="What the calendars call themselves; may be empty.")
    events: list[CalendarEventPreview] = Field(
        description="At most five appointments of the next 14 days, soonest first."
    )
    unreadable: int
    unencrypted: bool = Field(
        default=False,
        description="A server on the internet, asked over plain http: others on the way can "
        "read the calendar and what opens it.",
    )


class CalendarCreated(BaseModel):
    source_id: UUID
    name: str
    replaced: bool = Field(
        description="A calendar the member already had got the new link or login."
    )
