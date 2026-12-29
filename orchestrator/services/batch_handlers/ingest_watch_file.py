# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Batch handler: single-file ingest from ingest-path filesystem watcher."""

from __future__ import annotations

import os

from pydantic import BaseModel
from pydantic import Field
from services.batch_queue import register_batch_handler
from services.ingest import ingest_file

import config
from services import ollama_model_install
from services import unread_files


class IngestWatchFilePayload(BaseModel):
    path: str = Field(..., min_length=1, max_length=4096)
    force: bool = False
    document_id: int | None = None  # "Read again": the document, which may be deleted by now


@register_batch_handler(
    "ingest_watch_file", IngestWatchFilePayload, ready=ollama_model_install.jobs_may_run
)
def handle(*, user_id: str, payload: IngestWatchFilePayload, job_id: int) -> str | None:
    from services import ingest_progress as ip

    def on_progress(stage: str, pct: int | None, msg: str | None) -> None:
        ip.update_ingest_job_progress(
            job_id=job_id,
            user_id=user_id,
            stage=stage,  # type: ignore[arg-type]
            progress_pct=pct,
            status_message=msg,
        )

    if _too_large(payload.path):
        if os.path.splitext(payload.path)[1].lower() in config.get_extractors():
            unread_files.note(user_id, payload.path, "too_large")
        return ip.TOO_LARGE_MESSAGE

    if not _may_read(user_id, payload.path):
        ip.update_ingest_job_progress(job_id=job_id, user_id=user_id, stage="done")
        return

    result = ingest_file(
        payload.path,
        user_id=user_id,
        force=payload.force,
        known_id=payload.document_id,
        on_progress=on_progress,
    )

    # LUM-157: re-mirror shared chunks after a re-ingest of a shared source.
    if result is not None and not getattr(result, "skipped", False):
        from services.projection import reproject_shared_on_reingest

        reproject_shared_on_reingest(
            user_id,
            result.file_path,
            removed_entity_ids=result.removed_document_entity_ids,
        )


def _too_large(path: str) -> bool:
    try:
        return os.path.getsize(path) > config.get_inbox_max_file_bytes()
    except OSError:
        return False


def _may_read(user_id: str, path: str) -> bool:
    """LUM-891: once decided, only "Read again" of the owner's own library document.

    A job the older watcher left behind has no document yet and is dropped: the mirror
    reads new files, and it knows which folders are "only me".
    """
    from services import family_folder

    layout = family_folder.load_layout()
    place = layout.placement_for(path) if layout else None
    if place is None:
        return True
    if place.owner_user_id != user_id or layout.must_wait(path):
        return False
    if os.path.realpath(path) != path:
        return False  # a link took the file's place since; the mirror doesn't follow links
    # Forget the file's time and size, so the mirror checks the household's copy even if
    # this job stops halfway.
    return bool(
        config.get_metadata_store().fetch_one(
            # SCOPE-EXEMPT: the job user's own personal row.
            "UPDATE file_index SET source_mtime_ns = NULL, source_size = NULL "
            "WHERE user_id = %s AND file_path = %s AND scope = 'personal' RETURNING id",
            (user_id, path),
        )
    )
