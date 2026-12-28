# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Graph plugin HTTP routes.

M2 adds:
  POST /graph/backfill  — admin-only; triggers a one-time stale-row reconciliation
                          in the background.  Returns 202 immediately.  Returns 409
                          if a backfill is already running.

Admin-only enforcement
----------------------
POST /graph/backfill is a privileged operation — running it against a large
dataset can be expensive and should not be triggerable by any authenticated
user.  The pattern used here matches the RESTART_SECRET approach already in
the codebase (routes/admin.py):

  GRAPH_ADMIN_TOKEN env var + X-Graph-Admin-Token request header

When GRAPH_ADMIN_TOKEN is set:
  - Missing or wrong header → 403 Forbidden (even if authenticated)
  - Correct header → proceed (admin confirmed)

When GRAPH_ADMIN_TOKEN is not set (dev / default install):
  - Auth check falls through to is_authenticated only
  - Consistent with the open-dev posture of other admin operations

Status code contracts:
  401 — request is not authenticated
  403 — authenticated but GRAPH_ADMIN_TOKEN mismatch (not admin)
  503 — graph store not configured
  409 — backfill already running
  202 — accepted, running in background

In-process running guard
------------------------
A threading.Event is used as a simple "is running" flag.  This is intentional:
it matches the current app architecture (single process, no external job system).
If the process restarts mid-backfill, the flag resets cleanly.
"""

import hmac
import logging
import os
import threading

from auth import auth_enabled
from auth import get_user
from fastapi import APIRouter
from fastapi import BackgroundTasks
from fastapi import HTTPException
from fastapi import Request

_log = logging.getLogger(__name__)

router = APIRouter(prefix="/graph", tags=["graph"])

# Module-level guard: set while a backfill is running, cleared when done.
_backfill_running = threading.Event()


def _check_admin(request: Request) -> None:
    """Enforce admin access on the request.

    Step 1 — Authentication:
      Unauthenticated → 401

    Step 2 — Admin token (when GRAPH_ADMIN_TOKEN is set):
      Missing or wrong X-Graph-Admin-Token header → 403

    The role check (admin only) is the middleware's, see ``auth._requires_admin``.
    """
    user = get_user(request)

    if auth_enabled() and not user.is_authenticated:
        raise HTTPException(status_code=401, detail="Authentication required")

    admin_token = os.environ.get("GRAPH_ADMIN_TOKEN", "")
    if admin_token:
        supplied = request.headers.get("X-Graph-Admin-Token", "")
        # Constant-time, over bytes: see routes/webhook.py::check_webhook_auth.
        if not supplied or not hmac.compare_digest(supplied.encode(), admin_token.encode()):
            raise HTTPException(
                status_code=403,
                detail="Admin token required (X-Graph-Admin-Token header)",
            )


def _run_backfill(limit_per_type: int | None) -> None:
    """Execute reconciliation and clear the running flag when complete."""
    try:
        from graph.reconcile import run_reconciliation

        result = run_reconciliation(limit_per_type=limit_per_type)
        totals = result.get("totals", {})
        _log.info(
            "Graph backfill complete: scanned=%d projected_ok=%d "
            "projected_failed=%d stamped=%d duration_ms=%d",
            totals.get("scanned", 0),
            totals.get("projected_ok", 0),
            totals.get("projected_failed", 0),
            totals.get("stamped", 0),
            totals.get("duration_ms", 0),
        )
    except Exception:
        _log.exception("Graph backfill: unhandled error during reconciliation")
    finally:
        _backfill_running.clear()


@router.post("/backfill", status_code=202)
def trigger_backfill(
    bg: BackgroundTasks,
    request: Request,
    limit_per_type: int | None = None,
):
    """Trigger a one-time graph backfill (admin-only).

    Replays all stale Postgres rows into FalkorDB using the same projection
    logic as the scheduled reconciliation job.  Only processes rows where
    graph_projected_at IS NULL OR updated_at > graph_projected_at.

    Parameters:
        limit_per_type: optional cap on rows processed per table (query param).
                        Default: no limit (all stale rows).  Use a small value
                        for incremental catch-up on large datasets.

    Returns:
        202 Accepted             — backfill started in the background
        401 Unauthorized         — not authenticated
        403 Forbidden            — authenticated but not admin (GRAPH_ADMIN_TOKEN set)
        409 Conflict             — a backfill is already running
        503 Service Unavailable  — graph store not configured
    """
    import config

    _check_admin(request)

    # Verify graph store is configured before accepting the job
    gs = config.get_graph_store()
    if gs is None:
        raise HTTPException(
            status_code=503,
            detail="Graph store not configured (GRAPH_BACKEND is not 'falkordb')",
        )

    # Reject concurrent runs
    if _backfill_running.is_set():
        raise HTTPException(
            status_code=409,
            detail="A backfill is already running. Try again when it completes.",
        )

    _backfill_running.set()
    bg.add_task(_run_backfill, limit_per_type)

    user = get_user(request)
    _log.info(
        "Graph backfill: started by user_id=%s limit_per_type=%s",
        user.user_id,
        limit_per_type if limit_per_type is not None else "unlimited",
    )
    return {
        "status": "backfill_started",
        "limit_per_type": limit_per_type,
        "message": (
            "Stale graph projection units are being replayed in the background. "
            "Check application logs for progress."
        ),
    }


# ---------------------------------------------------------------------------
# LUM-104: temporal-property backfill (same admin contract as its sibling)
# ---------------------------------------------------------------------------

# A Lock (not an Event) so concurrent POSTs cannot both pass a check-then-set
# window: acquire(blocking=False) is atomic test-and-set (verify-plan fix).
# Released from the background-task thread — legal for threading.Lock.
_temporal_backfill_lock = threading.Lock()


def _run_temporal_backfill(batch_size: int) -> None:
    """Execute the temporal backfill and release the running lock when done."""
    try:
        from graph.reconcile import backfill_temporal_properties

        result = backfill_temporal_properties(batch_size=batch_size)
        _log.info(
            "Temporal backfill complete: edges_scanned=%d edges_stamped=%d "
            "edges_failed=%d evidence_stamped=%d duration_ms=%d",
            result.get("edges_scanned", 0),
            result.get("edges_stamped", 0),
            result.get("edges_failed", 0),
            result.get("evidence_stamped", 0),
            result.get("duration_ms", 0),
        )
    except Exception:
        _log.exception("Temporal backfill: unhandled error")
    finally:
        _temporal_backfill_lock.release()


# ADMIN-BYPASS: privileged whole-graph write pass; guarded by _check_admin.
@router.post("/backfill/temporal", status_code=202)
def trigger_temporal_backfill(
    bg: BackgroundTasks,
    request: Request,
    batch_size: int = 500,
):
    """Trigger the LUM-104 temporal-property backfill (admin-only).

    Stamps ``valid_at``/``created_at``/``edge_uid``/``contradiction_count``
    onto pre-existing temporal-type edges (app-side normalised from
    ``last_seen_at``/``timestamp``) and marks historical evidence nodes
    ``temporal_check_status='backfill'`` so the sweep skips them. Idempotent.

    Status contract mirrors the sibling ``POST /graph/backfill``:
    202 accepted / 401 unauthenticated / 403 not admin / 409 already
    running / 503 graph store not configured.
    """
    import config

    _check_admin(request)

    gs = config.get_graph_store()
    if gs is None:
        raise HTTPException(
            status_code=503,
            detail="Graph store not configured (GRAPH_BACKEND is not 'falkordb')",
        )

    if not _temporal_backfill_lock.acquire(blocking=False):
        raise HTTPException(
            status_code=409,
            detail="A temporal backfill is already running. Try again when it completes.",
        )

    bg.add_task(_run_temporal_backfill, batch_size)

    user = get_user(request)
    _log.info(
        "Temporal backfill: started by user_id=%s batch_size=%d",
        user.user_id,
        batch_size,
    )
    return {
        "status": "temporal_backfill_started",
        "batch_size": batch_size,
        "message": (
            "Temporal properties are being backfilled in the background. "
            "Check application logs for progress."
        ),
    }


# ADMIN-BYPASS: privileged whole-graph write; guarded by _check_admin.
@router.post("/temporal/retry-failed")
def retry_failed_temporal_checks(request: Request):
    """Re-queue the episodes whose contradiction check failed (admin-only).

    Use it once the cause is fixed, for example after pulling the judge model.
    The hourly sweep then checks each of them once more, up to 20 an hour.

    Returns 200 with the number of episodes / 401 unauthenticated / 403 not
    admin / 409 temporal validity is off (nothing would sweep them) / 503 graph
    store not configured.
    """
    import config
    from graph.temporal import TEMPORAL_FLAG_ENV
    from graph.temporal import retry_judge_failed
    from graph.temporal import temporal_feature_enabled

    _check_admin(request)

    gs = config.get_graph_store()
    if gs is None:
        raise HTTPException(
            status_code=503,
            detail="Graph store not configured (GRAPH_BACKEND is not 'falkordb')",
        )
    if not temporal_feature_enabled():
        raise HTTPException(
            status_code=409,
            detail=f"Temporal validity is off. Turn on {TEMPORAL_FLAG_ENV} first.",
        )
    count = retry_judge_failed(gs)
    _log.info("Temporal retry: user_id=%s episodes=%d", get_user(request).user_id, count)
    return {"status": "requeued", "episodes": count}
