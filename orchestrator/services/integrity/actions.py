# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Per-item actions an admin confirms on a Data check finding (LUM-970 Pass 2).

Every action and every download:

1. re-checks the finding first (a stale finding never acts);
2. writes an audit row **before** acting and fails closed when it cannot
   (``audit_unavailable``): the action is then not performed;
3. acts as the **row owner**, read from the row at action time, never trusted from
   the finding, so the existing services keep their own ownership checks;
4. writes a second, best-effort audit row with the outcome.

Nothing here deletes a file. ``remove`` on an untracked file moves it to
``<workspace>/integrity-removed/<date>/``; the other removals go through
``purge_document``, ``delete_capture_attachment`` and ``VectorStore.delete``.
"""

from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
from pathlib import Path

from actions.audit import write_audit
from fastapi import HTTPException
from models.actions import AuditEntry
from services.integrity import checks
from services.integrity import store

import config
from services import captures
from services import data_folders
from services import document_purge
from services import documents

_log = logging.getLogger(__name__)

INFORMATIONAL_AREAS = checks.INFORMATIONAL_AREAS
_OCTET = "application/octet-stream"


class IntegrityActionError(Exception):
    """An action refused or failed; the route maps ``status`` and ``error`` to JSON."""

    def __init__(self, status: int, error: str, message: str = "", result: str = "") -> None:
        super().__init__(error)
        self.status = status
        self.error = error
        self.message = message
        self.result = result


@dataclass(frozen=True)
class ActionOutcome:
    finding_id: int
    action: str
    result: str  # plain words, returned as IntegrityActionResponse.result
    resolved: bool
    audit_id: int


@dataclass(frozen=True)
class DownloadTarget:
    path: Path
    media_type: str
    filename: str


# ---------------------------------------------------------------------------
# what is offered
# ---------------------------------------------------------------------------

_NOTE_SHARED_ONLY = "Only the shared copy is left; unpublish it from Documents."
_NOTE_INDEXED = (
    "This capture is already saved to memory, so its attachments can no longer be changed here."
)


def indexed_capture_ids(findings: list[dict]) -> set[str]:
    """Capture ids among ``findings`` whose capture is already saved to memory (one query)."""
    ids = sorted(
        {
            str(r["capture_id"])
            for f in findings
            if f["kind"] == "file_missing"
            for r in (f.get("detail") or {}).get("rows", [])
            if r.get("table") == "capture_attachments" and r.get("capture_id")
        }
    )
    if not ids:
        return set()
    rows = config.get_metadata_store().fetch_all(
        "SELECT id::text AS id FROM captures WHERE id::text = ANY(%s) AND status = 'indexed'",
        (ids,),
    )
    return {str(r["id"]) for r in rows}


def available_actions(
    finding: dict, indexed: set[str] | None = None
) -> tuple[list[str], str | None]:
    """The one predicate for the list DTO and the action route."""
    kind = finding["kind"]
    if kind == "file_untracked":
        return ["remove", "download"], None
    if kind == "document_no_vectors":
        return ["reingest", "remove"], None
    if kind == "vectors_orphaned":
        return ["remove"], None
    if kind == "checksum_mismatch":
        return ["download"], None
    if kind == "file_missing":
        rows = (finding.get("detail") or {}).get("rows", [])
        if rows and rows[0].get("table") == "capture_attachments":
            if indexed is None:
                indexed = indexed_capture_ids([finding])
            if any(str(r.get("capture_id")) in indexed for r in rows):
                return [], _NOTE_INDEXED
            return ["remove"], None
        if any(r.get("scope") == "personal" for r in rows):
            return ["remove"], None
        return [], _NOTE_SHARED_ONLY
    return [], None


# ---------------------------------------------------------------------------
# shared steps
# ---------------------------------------------------------------------------


def _area_root(finding: dict) -> Path:
    if finding.get("area") == "captures":
        return checks.captures_root()
    if finding.get("area") == "uploads":
        return Path(config.resolve_uploads_path()).resolve(strict=False)
    raise IntegrityActionError(409, "action_not_applicable")


def _guarded_path(finding: dict) -> Path:
    """The finding's file, resolved and required to sit under its own area's root."""
    raw = finding.get("path")
    if not raw:
        raise IntegrityActionError(404, "file_not_found")
    root = _area_root(finding)
    try:
        resolved = Path(raw).resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError):
        raise IntegrityActionError(404, "file_not_found") from None
    except OSError:
        raise IntegrityActionError(404, "file_not_found") from None
    if not resolved.is_relative_to(root):
        raise IntegrityActionError(409, "path_outside_data_folders")
    return resolved


def _begin(finding: dict, action: str, admin_user_id: str) -> int:
    """Checks 1 and 2: applicable, still true, audited. Returns the audit row id."""
    if finding.get("resolved_at") is not None:
        raise IntegrityActionError(409, "finding_resolved")
    offered, _note = available_actions(finding)
    if action not in offered:
        raise IntegrityActionError(409, "action_not_applicable")
    if finding["kind"] in ("file_missing", "document_no_vectors") and action == "remove":
        # A lost mount makes every file look gone; removing index entries then would
        # wipe the household's index (the same hazard as POST /settings/prune).
        if not data_folders.folders_ok():
            raise IntegrityActionError(
                409,
                "data_folder_problem",
                "A data folder is missing or not mounted. Mount it and check again.",
            )
    holds = checks.recheck_many([finding]).get(finding["id"], True)
    if not holds:
        store.mark_resolved(finding["id"], {"resolved_by": "recheck"})
        raise IntegrityActionError(409, "finding_resolved")
    audit_id = write_audit(
        AuditEntry(
            action_name=f"integrity.{action}",
            connector="lumogis",
            mode="DO",
            input_summary=(
                f"{finding['kind']} #{finding['id']} finding_owner={finding.get('user_id')}"
            ),
            result_summary="requested",
            user_id=admin_user_id,
        )
    )
    if audit_id is None:
        raise IntegrityActionError(503, "audit_unavailable")
    return int(audit_id)


def _finish(
    finding: dict,
    action: str,
    admin_user_id: str,
    audit_id: int,
    result: str,
    *,
    resolve: bool,
) -> ActionOutcome:
    write_audit(
        AuditEntry(
            action_name=f"integrity.{action}",
            connector="lumogis",
            mode="DO",
            input_summary=f"{finding['kind']} #{finding['id']} audit={audit_id}",
            result_summary=result[:500],
            user_id=admin_user_id,
        )
    )
    note = {
        "action": {
            "name": action,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "by": admin_user_id,
            "result": result,
        }
    }
    if resolve:
        store.mark_resolved(finding["id"], note)
    else:
        store.patch_detail(finding["id"], note)
    return ActionOutcome(finding["id"], action, result, resolve, audit_id)


def _failed(finding: dict, action: str, admin_user_id: str, exc: BaseException) -> None:
    write_audit(
        AuditEntry(
            action_name=f"integrity.{action}",
            connector="lumogis",
            mode="DO",
            input_summary=f"{finding['kind']} #{finding['id']}",
            result_summary=f"failed: {exc.__class__.__name__}",
            user_id=admin_user_id,
        )
    )


# ---------------------------------------------------------------------------
# actions
# ---------------------------------------------------------------------------


def apply_action(finding: dict, action: str, admin_user_id: str) -> ActionOutcome:
    """Apply ``reingest`` or ``remove``. Raises :class:`IntegrityActionError`."""
    audit_id = _begin(finding, action, admin_user_id)
    kind = finding["kind"]
    try:
        if action == "reingest":
            result = _reingest(finding)
            return _finish(finding, action, admin_user_id, audit_id, result, resolve=False)
        if kind == "file_untracked":
            result = _move_aside(finding)
        elif kind == "file_missing":
            result = _remove_missing(finding)
        elif kind == "document_no_vectors":
            result = _remove_no_vectors(finding)
        elif kind == "vectors_orphaned":
            result = _remove_orphan(finding)
        else:  # pragma: no cover - available_actions gates this
            raise IntegrityActionError(409, "action_not_applicable")
        return _finish(finding, action, admin_user_id, audit_id, result, resolve=True)
    except IntegrityActionError as exc:
        _failed(finding, action, admin_user_id, exc)
        raise
    except Exception as exc:
        _log.exception("integrity: action %s on finding %s failed", action, finding["id"])
        _failed(finding, action, admin_user_id, exc)
        raise IntegrityActionError(500, "action_failed") from exc


def _personal_row(file_index_id: int) -> dict:
    row = config.get_metadata_store().fetch_one(
        "SELECT id, user_id FROM file_index WHERE id = %s AND scope = 'personal'",
        (file_index_id,),
    )
    if row is None:
        raise IntegrityActionError(409, "finding_resolved")
    return row


def _reingest(finding: dict) -> str:
    row = _personal_row(int(finding["file_index_id"]))
    try:
        queued = documents.reingest_document(str(row["user_id"]), int(row["id"]), force=True)
    except documents.DocumentNotFoundError:
        raise IntegrityActionError(409, "finding_resolved") from None
    except documents.SourceUnavailableError:
        raise IntegrityActionError(
            409, "source_unavailable", "The file is gone from disk, so it cannot be indexed again."
        ) from None
    return f"re-index queued (job {queued.job_id})"


def _purge(row: dict) -> None:
    """``purge_document`` with its two quiet outcomes made loud."""
    try:
        result = document_purge.purge_document(
            user_id=str(row["user_id"]), document_id=int(row["id"])
        )
    except document_purge.DocumentNotFoundError:
        raise IntegrityActionError(409, "finding_resolved") from None
    if getattr(result, "partial", False):
        # Postgres is done but a search or graph step failed: keep the finding open.
        errors = "; ".join(getattr(result, "errors", []) or []) or "a search or graph step failed"
        raise IntegrityActionError(
            502,
            "purge_partial",
            result=f"Removed from the document index, but not everywhere: {errors[:300]}",
        )


def _remove_no_vectors(finding: dict) -> str:
    row = _personal_row(int(finding["file_index_id"]))
    _purge(row)
    return (
        "The document was removed. Its file stays on disk until deleted documents' "
        "files are cleaned up."
    )


def _remove_orphan(finding: dict) -> str:
    vs = config.get_vector_store()
    vs.delete(str(finding["qdrant_collection"]), str(finding["qdrant_point_id"]))
    return "The orphaned search entry was removed."


def _remove_missing(finding: dict) -> str:
    ms = config.get_metadata_store()
    rows = (finding.get("detail") or {}).get("rows", [])
    if rows and rows[0].get("table") == "capture_attachments":
        return _remove_missing_capture(finding, rows)
    ids = [int(r["id"]) for r in rows if r.get("table") == "file_index"]
    personal = ms.fetch_all(
        "SELECT id, user_id FROM file_index WHERE id = ANY(%s) AND scope = 'personal'", (ids,)
    )
    if not personal:
        raise IntegrityActionError(409, "action_not_applicable")
    for row in personal:
        _purge(row)
    return "The document's entry was removed from your library index."


def _remove_missing_capture(finding: dict, rows: list[dict]) -> str:
    ms = config.get_metadata_store()
    removed: list[str] = []
    remaining = list(rows)
    for r in rows:
        live = ms.fetch_one(
            "SELECT id::text AS id, capture_id::text AS capture_id, user_id "
            "FROM capture_attachments WHERE id::text = %s",
            (str(r["id"]),),
        )
        if live is None:  # already gone
            remaining.remove(r)
            continue
        try:
            captures.delete_capture_attachment(
                ms,
                user_id=str(live["user_id"]),
                capture_id=str(live["capture_id"]),
                attachment_id=str(live["id"]),
            )
        except HTTPException as exc:
            store.patch_detail(finding["id"], {"rows": remaining})
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            raise IntegrityActionError(
                exc.status_code,
                str(detail.get("error", "action_failed")),
                result=(
                    f"removed {len(removed)} of {len(rows)} before the error"
                    if removed
                    else "nothing was removed"
                ),
            ) from exc
        removed.append(str(r["id"]))
        remaining.remove(r)
    return f"Removed {len(removed)} attachment entr{'y' if len(removed) == 1 else 'ies'}."


def _move_aside(finding: dict) -> str:
    """Move an untracked file under ``<workspace>/integrity-removed/<date>/``; never deletes."""
    root = _area_root(finding)
    _guarded_path(finding)  # resolves strictly and checks the area root
    src = Path(str(finding["path"]))
    rel = Path(os.path.relpath(src, root.parent))
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    base = config.get_workspace_path() / "integrity-removed" / day
    dest = base / rel
    n = 0
    candidate = dest
    while candidate.exists() or candidate.is_symlink():
        n += 1
        candidate = dest.with_name(f"{dest.name}.{n}")
    try:
        candidate.parent.mkdir(parents=True, exist_ok=True)
        if os.stat(src.parent).st_dev == os.stat(candidate.parent).st_dev:
            os.replace(src, candidate)
        else:
            shutil.move(str(src), str(candidate))
    except OSError as exc:
        _log.warning("integrity: move aside failed (%s)", exc.__class__.__name__)
        raise IntegrityActionError(409, "move_failed") from exc
    return f"moved to {candidate.relative_to(config.get_workspace_path())}"


# ---------------------------------------------------------------------------
# download
# ---------------------------------------------------------------------------


def prepare_download(finding: dict, admin_user_id: str) -> DownloadTarget:
    """Re-check, audit first (fail closed), then return the file to stream."""
    if finding.get("resolved_at") is not None:
        raise IntegrityActionError(409, "finding_resolved")
    offered, _ = available_actions(finding)
    if "download" not in offered:
        raise IntegrityActionError(409, "action_not_applicable")
    path = _guarded_path(finding)
    holds = checks.recheck_many([finding]).get(finding["id"], True)
    if not holds:
        store.mark_resolved(finding["id"], {"resolved_by": "recheck"})
        raise IntegrityActionError(409, "finding_resolved")
    audit_id = write_audit(
        AuditEntry(
            action_name="integrity.download",
            connector="lumogis",
            mode="DO",
            input_summary=(
                f"{finding['kind']} #{finding['id']} finding_owner={finding.get('user_id')}"
            ),
            result_summary="requested",
            user_id=admin_user_id,
        )
    )
    if audit_id is None:
        raise IntegrityActionError(503, "audit_unavailable")
    media_type = _OCTET
    if finding.get("capture_attachment_id"):
        row = config.get_metadata_store().fetch_one(
            "SELECT mime_type FROM capture_attachments WHERE id::text = %s",
            (str(finding["capture_attachment_id"]),),
        )
        if row and row.get("mime_type"):
            media_type = str(row["mime_type"])
    return DownloadTarget(path=path, media_type=media_type, filename=path.name)


__all__ = [
    "ActionOutcome",
    "DownloadTarget",
    "IntegrityActionError",
    "apply_action",
    "available_actions",
    "indexed_capture_ids",
    "prepare_download",
]
