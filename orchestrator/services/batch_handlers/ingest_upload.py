# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Batch handler: push-ingest file uploaded via ``POST /api/v1/ingest/upload``.

The stored file is **not** deleted after ingest (dedup, re-open on server).
A failed job is retried by the queue like every kind (up to ``BATCH_QUEUE_MAX_ATTEMPTS``,
default 3, with backoff); after the last attempt its progress row is marked failed with the
error as status text.
While Core downloads its AI models at first start the queue does not claim this kind
(LUM-1009): the job waits, it does not fail.
"""

from __future__ import annotations

from pydantic import BaseModel
from pydantic import Field
from services.batch_queue import register_batch_handler
from services.ingest import ingest_file

from services import ollama_model_install


class IngestUploadPayload(BaseModel):
    stored_path: str = Field(..., min_length=1, max_length=4096)
    file_id: str = Field(..., min_length=1, max_length=64)
    original_filename: str | None = Field(default=None, max_length=512)
    force: bool = False
    batch_id: str | None = Field(default=None, max_length=64)
    share_with_family: bool = False  # LUM-891: the member chose Family as the destination
    document_id: int | None = None  # "Read again": the document, which may be deleted by now


@register_batch_handler(
    "ingest_upload", IngestUploadPayload, ready=ollama_model_install.jobs_may_run
)
def handle(*, user_id: str, payload: IngestUploadPayload, job_id: int) -> str | None:
    """Ingest one upload. A returned text is shown to the member instead of "Done"."""
    from services import ingest_progress as ip

    def on_progress(stage: str, pct: int | None, msg: str | None) -> None:
        ip.update_ingest_job_progress(
            job_id=job_id,
            user_id=user_id,
            stage=stage,  # type: ignore[arg-type]
            progress_pct=pct,
            status_message=msg,
        )

    result = ingest_file(
        payload.stored_path,
        user_id=user_id,
        force=payload.force,
        known_id=payload.document_id,
        on_progress=on_progress,
    )

    # LUM-157: if this source has an active shared projection, re-mirror its
    # chunks so household members see the new content (never stale). Runs AFTER
    # ingest (which wiped the old chunks). Skip unchanged (skipped) re-ingests.
    if result is not None and not getattr(result, "skipped", False):
        from services.projection import reproject_shared_on_reingest

        reproject_shared_on_reingest(
            user_id,
            result.file_path,
            removed_entity_ids=result.removed_document_entity_ids,
        )

    if payload.share_with_family:
        _share_with_family(user_id, payload.stored_path)

    if result is not None and result.blocked:
        return ip.HELD_BACK_MESSAGE
    return ip.NO_TEXT_MESSAGE if result is not None and result.no_text else None


def _share_with_family(user_id: str, stored_path: str) -> None:
    """Queue the share the member asked for. A retry of this job joins a waiting one."""
    import config
    from services import documents

    row = config.get_metadata_store().fetch_one(
        # SCOPE-EXEMPT: the uploader's own personal row.
        "SELECT id FROM file_index WHERE user_id = %s AND file_path = %s AND scope = 'personal'",
        (user_id, stored_path),
    )
    if row:  # a file without any text becomes no document
        documents.share_document(user_id, int(row["id"]))
