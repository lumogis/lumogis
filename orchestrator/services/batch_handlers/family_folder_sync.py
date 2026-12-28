# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Batch handler: bring the index in line with the library folders (LUM-891)."""

from __future__ import annotations

from pydantic import BaseModel
from pydantic import Field
from services.batch_queue import register_batch_handler


class FamilyFolderSyncPayload(BaseModel):
    # Set by the admin's Rescan: read again what an older pipeline indexed.
    reread_older: bool = False
    # Set by the admin's Rescan: remove the documents a mass removal was held for.
    confirm_removals: bool = False
    # The last path the previous slice handled. Only compared, never opened.
    resume_after: str | None = Field(default=None, max_length=4096)


@register_batch_handler("family_folder_sync", FamilyFolderSyncPayload)
def handle(*, user_id: str, payload: FamilyFolderSyncPayload, job_id: int) -> None:
    """No ``ready`` condition: copies are taken back even while AI models download."""
    from services import family_sync

    family_sync.run(
        reread_older=payload.reread_older,
        confirm_removals=payload.confirm_removals,
        resume_after=payload.resume_after,
    )
