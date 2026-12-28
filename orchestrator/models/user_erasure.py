# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Wire models for deleting a member and their data (LUM-188)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from pydantic import Field


class ErasureSection(BaseModel):
    """One table, collection, graph or folder, named as in the export manifest."""

    name: str
    kind: Literal["postgres", "qdrant", "falkordb", "files"]
    removed_count: int


class ErasureReceipt(BaseModel):
    """What was removed. Counts only: it never repeats the erased content."""

    erased_user_id: str
    erased_at: datetime
    self_requested: bool
    status: Literal["complete", "partial"] = Field(
        description=(
            "``partial`` when a store could not be reached. The account is gone either way, "
            "and Lumogis keeps retrying the rest in the background."
        )
    )
    sections: list[ErasureSection] = Field(default_factory=list)
    kept_shared: dict[str, int] = Field(
        default_factory=dict,
        description=(
            "Items the member had shared with the household, by table. They stay, without "
            "the member's name; an admin can delete them under Shared items."
        ),
    )
    warnings: list[str] = Field(default_factory=list)


class AccountDeleteRequest(BaseModel):
    """Body for ``POST /api/v1/me/delete-account``."""

    current_password: str = Field(min_length=1, max_length=256)


class MemberDeleteResponse(BaseModel):
    """Answer of the two routes that delete an account."""

    ok: bool = True
    receipt: ErasureReceipt
