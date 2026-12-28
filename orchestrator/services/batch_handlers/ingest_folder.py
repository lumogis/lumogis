# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Batch handler: durable folder ingest."""

from __future__ import annotations

import logging
from pathlib import Path
from pathlib import PurePosixPath

from pydantic import BaseModel
from pydantic import Field
from pydantic import field_validator
from services.batch_queue import register_batch_handler
from services.ingest import ingest_folder
from services.path_containment import _resolved_path_under_any_root

import config
from services import ollama_model_install

_log = logging.getLogger(__name__)


class IngestFolderPayload(BaseModel):
    path: str = Field(..., min_length=1, max_length=4096)
    # LUM-972: jobs queued before the update validate (both default off).
    reread_older: bool = False
    # Relative path of the last file the previous slice of a re-reading scan
    # processed. Only compared with walk paths, never opened.
    resume_after: str | None = Field(default=None, max_length=4096)

    @field_validator("resume_after")
    @classmethod
    def _resume_after_is_relative(cls, v: str | None) -> str | None:
        if v is None:
            return v
        pp = PurePosixPath(v)
        if pp.is_absolute() or ".." in pp.parts or not v.strip():
            raise ValueError("resume_after must be a relative path without '..'")
        return v


class IngestFolderRejected(ValueError):
    """The job's path or user is not allowed to start a library scan."""


@register_batch_handler(
    "ingest_folder", IngestFolderPayload, ready=ollama_model_install.jobs_may_run
)
def handle(*, user_id: str, payload: IngestFolderPayload, job_id: int) -> None:
    """Scan a library folder, after re-validating the job (LUM-884).

    Second line of defence behind the admin-only Rescan route, so the queue
    cannot be fed another way. The path must sit under an explicitly configured
    library folder (the implicit ``$HOME`` fallback never qualifies) and, when a
    library owner is configured, the job must belong to that owner. This also
    applies to jobs queued before the upgrade. A rejected job raises before any
    file is read; the queue then retries it (failing fast each time) until it is
    ``dead``. The batch queue has no permanent-failure type for jobs.
    """
    from services import family_folder

    if family_folder.load_layout() is not None:
        # LUM-891: queued before an admin decided. This scan does not know "only me"
        # folders, so it must not index for the library owner any more.
        _log.info("ingest_folder job dropped job_id=%s: the mirror took over", job_id)
        return
    resolved = Path(payload.path).expanduser().resolve(strict=False)
    roots = config.get_configured_ingest_paths()
    owner = config.get_ingest_paths_owner_user_id()
    if not _resolved_path_under_any_root(resolved, roots) or (owner and user_id != owner):
        _log.error(
            "ingest_folder job rejected job_id=%s user_id=%s path=%s",
            job_id,
            user_id,
            payload.path,
        )
        raise IngestFolderRejected(
            "ingest_folder job rejected: path is outside the configured library "
            "folders or the user is not the library owner"
        )
    ingest_folder(
        payload.path,
        user_id=user_id,
        reread_older=payload.reread_older,
        resume_after=payload.resume_after,
    )
