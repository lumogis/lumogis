# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""One automation for Home Assistant, as the card holds it and the press sends it back.

Core trusts nothing in a request of this shape: every rule is checked again at the press
(``services.house.automations.save``). ADR 454.
"""

from __future__ import annotations

from typing import Annotated
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import StrictFloat
from pydantic import StrictInt
from pydantic import field_validator

Day = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAYS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MAX_ACTIONS = 10
MAX_DEVICES = 20

_ENTITY_ID = r"^[a-z0-9_]+\.[a-z0-9_]+$"
_PART = r"^[a-z0-9_]+$"

EntityId = Annotated[str, Field(pattern=_ENTITY_ID, max_length=255)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TimeStart(_Strict):
    kind: Literal["time"]
    at: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


class SunStart(_Strict):
    kind: Literal["sunset", "sunrise"]
    offset_minutes: int = Field(ge=-180, le=180)


class DeviceStart(_Strict):
    kind: Literal["device"]
    entity_id: EntityId
    to: Literal["on", "off", "open", "closed", "locked", "unlocked"]
    for_minutes: int = Field(ge=0, le=1440)


Start = Annotated[TimeStart | SunStart | DeviceStart, Field(discriminator="kind")]


class LastingCall(_Strict):
    domain: str = Field(pattern=_PART, max_length=64)
    service: str = Field(pattern=_PART, max_length=64)
    entity_ids: list[EntityId] = Field(min_length=1, max_length=MAX_DEVICES)
    data: dict[str, StrictInt | StrictFloat] = Field(default_factory=dict, max_length=2)


class Automation(_Strict):
    start: Start
    weekdays: list[Day] = Field(default_factory=list, max_length=7)  # [] = every day
    actions: list[LastingCall] = Field(min_length=1, max_length=MAX_ACTIONS)

    @field_validator("weekdays")
    @classmethod
    def _once_and_in_order(cls, days: list[str]) -> list[str]:
        if days != sorted(set(days), key=DAYS.index):
            raise ValueError("weekdays are unique and in order")
        return days


class AutomationLines(_Strict):
    when: str = Field(min_length=1, max_length=300)
    does: list[Annotated[str, Field(min_length=1, max_length=2000)]] = Field(
        min_length=1, max_length=MAX_ACTIONS
    )


class SaveAutomationRequest(_Strict):
    id: UUID
    automation: Automation
    lines: AutomationLines


class SaveAutomationResponse(_Strict):
    result: Literal["saved", "already"]
