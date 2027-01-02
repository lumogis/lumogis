# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Request and response models of ``/api/v1/admin/family-folder`` (LUM-891)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field


class FamilyFolderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["family", "private"] = Field(
        description="'family' shares the folder with every member who has Family access; "
        "'private' keeps every library document with its owner."
    )
    path: str | None = Field(
        default=None,
        max_length=4096,
        description="Full path of the family folder. Left out: the stored folder is kept.",
    )
    only_me: list[str] | None = Field(
        default=None,
        max_length=500,
        description="Your complete list of 'only me' subfolders, relative to the family "
        "folder. Left out: your list is kept. Other admins' subfolders never change here.",
    )
    drop_orphaned: bool = Field(
        default=False,
        description="Also forget 'only me' subfolders whose admin has no account any more.",
    )
    accept_replaced: bool = Field(
        default=False,
        description="Take your listed 'only me' subfolders as they are now, although one was "
        "replaced by a new folder of the same name. List the renamed folder too, or its files "
        "are shared.",
    )


class FamilyFolderOwner(BaseModel):
    user_id: str
    label: str | None = None
    exists: bool = True


class OnlyMeFolder(BaseModel):
    path: str = Field(
        description="Relative to the family folder, or a full path when it lies outside it."
    )
    mine: bool
    owner_label: str | None = None
    owner_exists: bool = True
    exists: bool = Field(description="False when the folder was renamed, moved or deleted.")
    replaced: bool = Field(
        default=False,
        description="There is a folder of this name, but not the one that was marked.",
    )


class FamilyFolderStatus(BaseModel):
    watching: Literal["event", "poll", "off"]
    state: Literal[
        "undecided",
        "owner_missing",
        "folder_missing",
        "only_me_missing",
        "removals_held",
        "folder_empty",
        "scanning",
        "off",
        "ok",
    ]
    last_checked_at: datetime | None = None
    held_removals: int = 0
    documents: int = 0
    shared_documents: int = 0


class FamilyFolderSettings(BaseModel):
    mode: Literal["undecided", "family", "private"]
    choice_pending: bool
    path: str | None = None
    owner: FamilyFolderOwner | None = None
    only_me: list[OnlyMeFolder] = Field(default_factory=list)
    candidates: list[str] = Field(
        default_factory=list, description="Library folders an admin can pick."
    )
    status: FamilyFolderStatus


class PreviewSubfolder(BaseModel):
    name: str
    files: int


class FamilyFolderPreview(BaseModel):
    """Counts only; file names are never returned."""

    path: str
    files: int = Field(description="Files Lumogis can read in the folder.")
    indexed: int = Field(description="Files that are documents in Lumogis already.")
    becomes_visible: int = Field(description="Files members with Family access would gain.")
    duplicates: int = Field(
        description="Documents another account holds for the same files; one copy is kept."
    )
    subfolders: list[PreviewSubfolder] = Field(default_factory=list)
    current_owner: FamilyFolderOwner | None = None
    truncated: bool = Field(default=False, description="The folder is larger than was counted.")
