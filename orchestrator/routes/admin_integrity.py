# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/admin/integrity``: the Data check report (LUM-970 Pass 2). Admin only.

The report describes where files on disk, rows in Postgres and points in Qdrant
disagree. Nothing here changes data except the per-item actions, which need
``confirm: true`` in the body, are audited before they run, and never delete a file.
"""

from __future__ import annotations

import logging
from typing import Literal
from typing import Optional

from authz import require_admin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import Query
from fastapi.responses import FileResponse
from fastapi.responses import JSONResponse
from fastapi.responses import Response
from models.integrity import FindingAction
from models.integrity import FindingKind
from models.integrity import IntegrityActionRequest
from models.integrity import IntegrityActionResponse
from models.integrity import IntegrityFindingListResponse
from models.integrity import IntegrityFindingOut
from models.integrity import IntegrityRunAccepted
from models.integrity import IntegrityRunCounts
from models.integrity import IntegrityRunOut
from models.integrity import IntegrityRunRequest
from models.integrity import IntegritySummaryResponse
from services.integrity import KINDS
from services.integrity import actions
from services.integrity import export
from services.integrity import runner
from services.integrity import store

import config

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin/integrity",
    tags=["admin-integrity"],
    dependencies=[Depends(require_admin)],
)


def _err(status: int, error: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": error, **extra})


def _unavailable() -> JSONResponse:
    return _err(503, "integrity_unavailable")


def _run_out(row: dict) -> IntegrityRunOut:
    counts = row.get("counts") or {}
    kinds = {k: int(v) for k, v in (counts.get("kinds") or {}).items() if k in KINDS}
    return IntegrityRunOut(
        id=int(row["id"]),
        mode=row["mode"],
        trigger=row["trigger"],
        started_at=row["started_at"],
        finished_at=row.get("finished_at"),
        status=row["status"],
        counts=IntegrityRunCounts(kinds=kinds, stats=counts.get("stats") or {}),
        error=row.get("error"),
    )


def _finding_out(row: dict) -> IntegrityFindingOut:
    offered, note = actions.available_actions(row)
    return IntegrityFindingOut(
        id=int(row["id"]),
        kind=row["kind"],
        area=row["area"],
        path=row.get("path"),
        user_id=row.get("user_id"),
        detail=row.get("detail") or {},
        first_seen_at=row["first_seen_at"],
        last_seen_at=row["last_seen_at"],
        resolved_at=row.get("resolved_at"),
        informational=row["area"] in actions.INFORMATIONAL_AREAS,
        actions=offered if row.get("resolved_at") is None else [],  # type: ignore[arg-type]
        actions_note=note,
    )


@router.get("", response_model=IntegritySummaryResponse)
def summary():
    try:
        last = store.last_run()
        cursor = store.get_checksum_cursor()
        last_pass = cursor.last_full_pass_at
        return IntegritySummaryResponse(
            enabled=config.get_integrity_check_enabled(),
            schedule=" ".join(config.get_integrity_check_cron()),
            running=store.is_running(),
            last_run=_run_out(last) if last else None,
            open_counts=store.open_counts(),  # type: ignore[arg-type]
            checksum_last_full_pass_at=last_pass,  # type: ignore[arg-type]
        )
    except Exception:  # noqa: BLE001 - the page must say "unavailable", not 500
        _log.exception("integrity: summary failed")
        return _unavailable()


@router.get("/findings", response_model=IntegrityFindingListResponse)
def list_findings(
    kind: Optional[FindingKind] = None,
    area: Optional[str] = None,
    status: Literal["open", "resolved"] = "open",
    limit: int = Query(50, ge=1, le=200),
    cursor: Optional[int] = None,
):
    try:
        rows = store.list_findings(kind=kind, area=area, status=status, limit=limit, cursor=cursor)
        out = [_finding_out(r) for r in rows]
    except Exception:  # noqa: BLE001
        _log.exception("integrity: listing findings failed")
        return _unavailable()
    next_cursor = out[-1].id if len(out) == limit else None
    return IntegrityFindingListResponse(findings=out, next_cursor=next_cursor)


@router.get(
    "/findings.csv",
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}, "description": "The findings as CSV"}},
)
def export_findings(
    kind: Optional[FindingKind] = None,
    # ``area`` is copied into the audit row, so it is held to the shape every area
    # name has (lower-case and "_"); that keeps control characters out of audit_log.
    area: Optional[str] = Query(None, pattern=r"^[a-z_]{1,32}$"),
    status: Literal["open", "resolved"] = "open",
    user=Depends(require_admin),
):
    try:
        e = export.build_findings_csv(
            kind=kind, area=area, status=status, admin_user_id=user.user_id
        )
    except actions.IntegrityActionError as exc:
        return _err(exc.status, exc.error)
    except Exception:  # noqa: BLE001
        _log.exception("integrity: export failed")
        return _unavailable()
    headers = {
        "Content-Disposition": f'attachment; filename="{e.filename}"',
        "Cache-Control": "no-store",
        "X-Lumogis-Export-Rows": str(e.rows),
    }
    if e.truncated_at is not None:
        headers["X-Lumogis-Export-Truncated"] = str(e.truncated_at)
    return Response(content=e.body, media_type="text/csv; charset=utf-8", headers=headers)


@router.post("/runs", status_code=202, response_model=IntegrityRunAccepted)
def start(body: IntegrityRunRequest, user=Depends(require_admin)):
    if body.mode == "recheck" and not body.finding_ids:
        return _err(422, "finding_ids_required")
    if body.mode == "full" and body.finding_ids is not None:
        return _err(422, "finding_ids_not_allowed")
    try:
        run_id = runner.start_run(
            body.mode,
            "admin",
            body.finding_ids,
            with_checksum=False,
            started_by=user.user_id,
        )
    except runner.IntegrityCheckRunning:
        return _err(409, "integrity_check_running")
    except Exception:  # noqa: BLE001 - a database error taking the lock or writing the run
        _log.exception("integrity: could not start a run")
        return _unavailable()
    return IntegrityRunAccepted(run_id=run_id)


@router.post(
    "/findings/{finding_id}/actions/{action}",
    response_model=IntegrityActionResponse,
)
def act(
    finding_id: int,
    action: FindingAction,
    body: IntegrityActionRequest,
    user=Depends(require_admin),
):
    if body.confirm is not True:
        return _err(400, "confirm_required")
    try:
        finding = store.get_finding(finding_id)
    except Exception:  # noqa: BLE001
        _log.exception("integrity: finding lookup failed")
        return _unavailable()
    if finding is None:
        return _err(404, "finding_not_found")
    if finding.get("resolved_at") is not None:
        return _err(409, "finding_resolved")
    try:
        with runner.action_lock():
            try:
                outcome = actions.apply_action(finding, action, user.user_id)
            except actions.IntegrityActionError as exc:
                extra = {"result": exc.result} if exc.result else {}
                return _err(exc.status, exc.error, **extra)
    except runner.IntegrityCheckRunning:
        return _err(409, "integrity_check_running")
    except Exception:  # noqa: BLE001 - the lock itself could not be taken
        _log.exception("integrity: action could not run")
        return _unavailable()
    try:
        refreshed = store.get_finding(finding_id) or finding
    except Exception:  # noqa: BLE001 - the action is done; report it with the row we had
        _log.warning("integrity: could not re-read finding %s after the action", finding_id)
        refreshed = finding
    return IntegrityActionResponse(finding=_finding_out(refreshed), result=outcome.result)


@router.get("/findings/{finding_id}/download")
def download(finding_id: int, user=Depends(require_admin)):
    try:
        finding = store.get_finding(finding_id)
    except Exception:  # noqa: BLE001
        _log.exception("integrity: finding lookup failed")
        return _unavailable()
    if finding is None:
        return _err(404, "finding_not_found")
    try:
        target = actions.prepare_download(finding, user.user_id)
    except actions.IntegrityActionError as exc:
        return _err(exc.status, exc.error)
    except Exception:  # noqa: BLE001 - a database error during the re-check or audit
        _log.exception("integrity: download could not be prepared")
        return _unavailable()
    return FileResponse(
        str(target.path),
        media_type=target.media_type,
        filename=target.filename,
        content_disposition_type="attachment",
    )
