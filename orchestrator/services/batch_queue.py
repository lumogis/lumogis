# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Per-user durable batch job queue (Postgres + handler registry)."""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable
from datetime import datetime
from datetime import timezone
from typing import Any
from typing import NamedTuple

from pydantic import BaseModel

import config

_log = logging.getLogger(__name__)

_KIND_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class _Handler(NamedTuple):
    fn: Callable[..., str | None]
    payload_model: type[BaseModel]
    # Lock-only readiness check (LUM-1009): while it is False the kind is not claimed.
    ready: Callable[[], bool] | None = None


_handlers: dict[str, _Handler] = {}
_ready_error_logged: set[str] = set()

BATCH_QUEUE_PER_USER_MAX_CONCURRENT = int(
    os.environ.get("BATCH_QUEUE_PER_USER_MAX_CONCURRENT", "2")
)
BATCH_QUEUE_MAX_ATTEMPTS = int(os.environ.get("BATCH_QUEUE_MAX_ATTEMPTS", "3"))
BATCH_QUEUE_TICK_SECONDS = int(os.environ.get("BATCH_QUEUE_TICK_SECONDS", "5"))
BATCH_QUEUE_TICK_DRAIN_LIMIT = int(os.environ.get("BATCH_QUEUE_TICK_DRAIN_LIMIT", "8"))
BATCH_QUEUE_STUCK_AFTER_SECONDS = int(os.environ.get("BATCH_QUEUE_STUCK_AFTER_SECONDS", "1800"))
BATCH_QUEUE_STUCK_SWEEPER_SECONDS = int(os.environ.get("BATCH_QUEUE_STUCK_SWEEPER_SECONDS", "60"))

_CLAIM_PREFIX = (
    "WITH next_eligible AS ( "
    "SELECT id FROM user_batch_jobs WHERE status = 'pending' "
    "AND run_after <= NOW() "
    "AND NOT (kind = ANY(%s::text[])) "  # held kinds (LUM-1009); '{}' excludes nothing
    "AND ( SELECT COUNT(*) FROM user_batch_jobs r "
)
# SCOPE-EXEMPT: user_batch_jobs is operational queue state, no scope column
_CLAIM_SQL = (
    _CLAIM_PREFIX + "WHERE r.user_id = user_batch_jobs.user_id AND r.status = 'running' "
    ") < %s ORDER BY id ASC LIMIT 1 FOR UPDATE SKIP LOCKED ) "
    "UPDATE user_batch_jobs SET status = 'running', started_at = NOW(), worker_id = %s "
    "FROM next_eligible WHERE user_batch_jobs.id = next_eligible.id "
    "RETURNING user_batch_jobs.id, user_batch_jobs.user_id, user_batch_jobs.kind, "
    "user_batch_jobs.payload, user_batch_jobs.attempt, user_batch_jobs.enqueued_at"
)

_ENQUEUE_SQL = (
    "INSERT INTO user_batch_jobs (user_id, kind, payload, run_after) "
    "VALUES (%s, %s, %s::jsonb, %s) RETURNING id"
)

_COMPLETE_SQL = """
UPDATE user_batch_jobs SET
    status = 'done',
    finished_at = NOW()
WHERE id = %s
""".strip()

_FAIL_SQL = """
UPDATE user_batch_jobs SET
    attempt = attempt + 1,
    error = LEFT(%s, 1000),
    status = CASE WHEN attempt + 1 < %s THEN 'pending' ELSE 'dead' END,
    finished_at = CASE WHEN attempt + 1 < %s THEN NULL ELSE NOW() END,
    run_after = CASE
        WHEN attempt + 1 < %s THEN NOW() + (%s * INTERVAL '1 minute')
        ELSE run_after
    END,
    worker_id = NULL,
    started_at = NULL
WHERE id = %s AND status = 'running'
""".strip()

_RESET_STUCK_PENDING_SQL = """
UPDATE user_batch_jobs SET
    status = 'pending',
    worker_id = NULL,
    started_at = NULL,
    attempt = attempt + 1
WHERE status = 'running'
  AND started_at < NOW() - (%s * INTERVAL '1 second')
  AND attempt < %s
RETURNING id
""".strip()

_RESET_STUCK_DEAD_SQL = """
UPDATE user_batch_jobs SET
    status = 'dead',
    finished_at = NOW()
WHERE status = 'running'
  AND started_at < NOW() - (%s * INTERVAL '1 second')
  AND attempt >= %s
RETURNING id
""".strip()


class ClaimedJob(BaseModel):
    id: int
    user_id: str
    kind: str
    payload: dict[str, Any]
    attempt: int
    enqueued_at: datetime


def register_batch_handler(
    kind: str,
    payload_model: type[BaseModel],
    *,
    ready: Callable[[], bool] | None = None,
):
    """Decorator: register ``kind`` → handler + Pydantic payload model.

    ``ready`` (optional) holds the kind while it returns False: held jobs are not claimed,
    stay ``pending``, spend no attempt and write nothing. It runs on every claim, so it must
    be lock-only (no I/O) and may only hold for a condition that ends on its own. An
    exception counts as "ready" and is logged once, so a broken check cannot stop the queue.

    What the handler returns matters only for ``ingest_upload`` and ``ingest_watch_file``:
    a text is stored on the finished job and shown to the member instead of "Done".
    """

    if not _KIND_RE.fullmatch(kind):
        raise ValueError(f"invalid batch handler kind: {kind!r}")

    def decorator(fn: Callable[..., str | None]) -> Callable[..., str | None]:
        if kind in _handlers:
            raise ValueError(f"duplicate batch handler kind: {kind!r}")
        _handlers[kind] = _Handler(fn, payload_model, ready)
        return fn

    return decorator


def _is_ready(kind: str, entry: _Handler) -> bool:
    if entry.ready is None:
        return True
    try:
        return bool(entry.ready())
    except Exception:
        if kind not in _ready_error_logged:
            _ready_error_logged.add(kind)
            _log.exception(
                "batch_queue: readiness check for kind=%s failed; treating as ready", kind
            )
        return True


def held_kinds() -> list[str]:
    """Kinds whose readiness check says "not now". Calls each check outside any lock."""
    return [kind for kind, entry in list(_handlers.items()) if not _is_ready(kind, entry)]


def kind_is_held(kind: str) -> bool:
    entry = _handlers.get(kind)
    return entry is not None and not _is_ready(kind, entry)


def cancel_pending_session_end_jobs(*, user_id: str, session_id: str) -> int:
    """Mark pending summary jobs dead so a purge cannot be resurrected by the queue.

    Covers both summary kinds for a chat: ``session_end`` (browser-supplied
    messages) and ``chat_summary`` (saved transcript, LUM-994). The name is kept so
    callers are unchanged.
    """
    ms = config.get_metadata_store()
    rows = ms.fetch_all(
        """
        UPDATE user_batch_jobs
        SET status = 'dead',
            finished_at = NOW(),
            error = LEFT(%s, 1000),
            worker_id = NULL,
            started_at = NULL
        WHERE user_id = %s
          AND kind IN ('session_end', 'chat_summary')
          AND status = 'pending'
          AND payload->>'session_id' = %s
        RETURNING id
        """,
        ("cancelled: conversation purged", user_id, session_id),
    )
    return len(rows)


def enqueue(
    *,
    user_id: str,
    kind: str,
    payload: dict | BaseModel,
    run_after: datetime | None = None,
) -> int:
    if kind not in _handlers:
        raise ValueError(f"unknown batch handler kind: {kind!r}")
    payload_model = _handlers[kind].payload_model
    raw: dict[str, Any]
    if isinstance(payload, BaseModel):
        raw = payload.model_dump()
    else:
        raw = dict(payload)
    validated = payload_model.model_validate(raw)

    ms = config.get_metadata_store()
    payload_json = json.dumps(validated.model_dump())
    run_after_dt = run_after if run_after is not None else datetime.now(timezone.utc)

    row = ms.fetch_one(
        _ENQUEUE_SQL,
        (user_id, kind, payload_json, run_after_dt),
    )
    if not row or row.get("id") is None:
        raise RuntimeError("enqueue: INSERT returned no id")
    return int(row["id"])


def enqueue_or_delay(
    *,
    user_id: str,
    kind: str,
    payload: dict | BaseModel,
    match_key: str,
    run_after: datetime,
) -> int:
    """Push back this user's pending job for the same subject, or enqueue one (LUM-1102).

    The subject is ``payload[match_key]``: an autosave that lands before the job ran
    moves its ``run_after`` instead of queueing a second job. Only a pending job on
    its first attempt is moved (``attempt = 0``): one waiting out ``fail()``'s backoff
    is never pulled forward, so an autosave cannot burn its three attempts in a minute;
    a fresh job is enqueued beside it instead. Two concurrent callers may both enqueue;
    the handlers this serves are idempotent, so that costs one extra no-op run.

    ``match_key`` must be a field of the kind's payload model (``ValueError``
    otherwise); it is passed as a query parameter, never interpolated.
    """
    if kind not in _handlers:
        raise ValueError(f"unknown batch handler kind: {kind!r}")
    payload_model = _handlers[kind].payload_model
    if match_key not in payload_model.model_fields:
        raise ValueError(f"match_key {match_key!r} is not a field of the {kind!r} payload")
    raw = payload.model_dump() if isinstance(payload, BaseModel) else dict(payload)
    validated = payload_model.model_validate(raw)
    match_value = str(getattr(validated, match_key))

    ms = config.get_metadata_store()
    # SCOPE-EXEMPT: user_batch_jobs is operational queue state, no scope column
    row = ms.fetch_one(
        """
        UPDATE user_batch_jobs SET run_after = %s
        WHERE id = (
            SELECT id FROM user_batch_jobs
            WHERE user_id = %s AND kind = %s AND status = 'pending' AND attempt = 0
              AND payload->>%s = %s
            ORDER BY id DESC LIMIT 1
        ) AND status = 'pending' AND attempt = 0
        RETURNING id
        """,
        (run_after, user_id, kind, match_key, match_value),
    )
    if row and row.get("id") is not None:
        return int(row["id"])
    return enqueue(user_id=user_id, kind=kind, payload=validated, run_after=run_after)


def claim_next(worker_id: str) -> ClaimedJob | None:
    ms = config.get_metadata_store()
    held = held_kinds()
    if held:
        _log.debug("batch_queue: kinds held this tick: %s", ",".join(held))
    row = ms.fetch_one(
        _CLAIM_SQL,
        (held, BATCH_QUEUE_PER_USER_MAX_CONCURRENT, worker_id),
    )
    if not row:
        return None
    payload = row["payload"]
    if isinstance(payload, str):
        payload = json.loads(payload)
    return ClaimedJob(
        id=int(row["id"]),
        user_id=str(row["user_id"]),
        kind=str(row["kind"]),
        payload=dict(payload) if payload is not None else {},
        attempt=int(row["attempt"]),
        enqueued_at=row["enqueued_at"],
    )


def complete(job_id: int) -> None:
    ms = config.get_metadata_store()
    ms.execute(_COMPLETE_SQL, (job_id,))


def fail(job_id: int, error: str, *, max_attempts: int) -> None:
    ms = config.get_metadata_store()
    row = ms.fetch_one(
        "SELECT attempt, user_id, kind FROM user_batch_jobs WHERE id = %s AND status = 'running'",
        (job_id,),
    )
    if not row:
        return
    new_attempt = int(row["attempt"]) + 1
    backoff_minutes = 2**new_attempt
    ms.execute(
        _FAIL_SQL,
        (error, max_attempts, max_attempts, max_attempts, backoff_minutes, job_id),
    )
    from services import ingest_progress as ingest_progress

    ingest_progress.maybe_handle_ingest_job_failure(
        job_id=job_id,
        user_id=str(row["user_id"]),
        kind=str(row["kind"]),
        new_attempt=new_attempt,
        max_attempts=max_attempts,
        error=error,
    )


def reset_stuck(*, stuck_after_seconds: int, max_attempts: int) -> int:
    ms = config.get_metadata_store()
    n1 = len(
        ms.fetch_all(
            _RESET_STUCK_PENDING_SQL,
            (stuck_after_seconds, max_attempts),
        )
    )
    n2 = len(
        ms.fetch_all(
            _RESET_STUCK_DEAD_SQL,
            (stuck_after_seconds, max_attempts),
        )
    )
    return n1 + n2


def _run_one_tick(worker_id: str) -> bool:
    job = claim_next(worker_id)
    if not job:
        return False
    entry = _handlers.get(job.kind)
    if not entry:
        _log.error(
            "batch_queue: no handler for kind=%s job_id=%s",
            job.kind,
            job.id,
            extra={
                "user_id": job.user_id,
                "kind": job.kind,
                "job_id": job.id,
                "attempt": job.attempt,
            },
        )
        fail(
            job.id,
            f"no handler registered for kind {job.kind!r}",
            max_attempts=BATCH_QUEUE_MAX_ATTEMPTS,
        )
        return True

    handler, payload_model = entry.fn, entry.payload_model
    try:
        model = payload_model.model_validate(job.payload)
        _log.info(
            "batch_queue: dispatch kind=%s job_id=%s",
            job.kind,
            job.id,
            extra={
                "user_id": job.user_id,
                "kind": job.kind,
                "job_id": job.id,
                "attempt": job.attempt,
            },
        )
        said = handler(user_id=job.user_id, payload=model, job_id=job.id)
        if job.kind in ("ingest_upload", "ingest_watch_file"):
            from services import ingest_progress as ingest_progress

            ingest_progress.mark_ingest_job_done(
                job_id=job.id, user_id=job.user_id, status_message=said
            )
        complete(job.id)
        _log.info(
            "batch_queue: complete kind=%s job_id=%s",
            job.kind,
            job.id,
            extra={
                "user_id": job.user_id,
                "kind": job.kind,
                "job_id": job.id,
                "attempt": job.attempt,
            },
        )
    except Exception as exc:
        _log.exception(
            "batch_queue: handler failed kind=%s job_id=%s",
            job.kind,
            job.id,
            extra={
                "user_id": job.user_id,
                "kind": job.kind,
                "job_id": job.id,
                "attempt": job.attempt,
            },
        )
        fail(job.id, repr(exc), max_attempts=BATCH_QUEUE_MAX_ATTEMPTS)
    return True
