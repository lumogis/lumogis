# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The shared lists API (LUM-1198): the household's Home Assistant to-do lists."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import StrictBool


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ListItemOut(BaseModel):
    uid: str | None = Field(description="Home Assistant's id; an item without one can't be ticked.")
    text: str
    done: bool


class HouseListOut(BaseModel):
    id: str = Field(description="The Home Assistant entity id, for example todo.shopping_list.")
    name: str
    can_add: bool
    can_tick: bool
    readable: bool = Field(description="False when Home Assistant refused this list's items.")
    items: list[ListItemOut] = Field(description="Open items first, then ticked ones.")
    more: int = Field(ge=0, description="How many items are left out of ``items``.")


class ListsResponse(BaseModel):
    lists: list[HouseListOut]


class ListItemAddRequest(_Request):
    text: str = Field(max_length=2000)


class ListItemAddResponse(BaseModel):
    result: Literal["added", "already_there"]


class ListItemDoneRequest(_Request):
    uid: str = Field(min_length=1, max_length=255)
    done: StrictBool


class ListItemDoneResponse(BaseModel):
    result: Literal["ok"] = "ok"
