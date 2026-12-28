# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The Lumogis-owned data folders, and the start-up mount check (LUM-970).

One list of the folders Core keeps data in (workspace, uploads, captures, a
relocated inbox, backups), the hidden marker file ``.lumogis-folder`` written into
each, and the rule engine that decides at start-up whether a folder still looks
like the one Core was using. A folder that held data but is no longer mounted
(an unplugged disk, a bind to the wrong path, a half restore) makes Core refuse
to boot, naming every such folder and its fix, instead of starting empty and then
reporting every file as missing.

Shared path helpers (``is_under``, ``file_roots``, ``like_prefix``, ``area_of``)
and :func:`iter_missing_files` also live here; ``services.backup_status`` reads
them from this module (ADR 248, extended).

Two phases (plan LUM-970): phase 1 evaluates every folder and writes nothing;
phase 2 writes marks and markers only when no folder refuses. A refused start
therefore changes nothing on disk or in Postgres, so a crash-looping container is
harmless and a restore run after a refusal starts from what the household left.

Known window (in-code outcome, plan follow-up register): phase 2 inserts the mark
row and then writes the marker. A crash between the two leaves a ``missing``
refusal on the next start, recoverable with ``LUMOGIS_MOUNT_CHECK_RESET``. A write
failure in phase 2 is compensated for that folder; folders written earlier in the
same phase stay marked, each consistent on its own.

``os.access`` is only a pre-check: it is always true for root and unreliable on
NFS/CIFS, root-squash and ACL mounts, so a write can still fail in phase 2.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from dataclasses import dataclass
from dataclasses import replace
from datetime import datetime
from datetime import timezone
from pathlib import Path
from typing import Iterator
from typing import Literal

from models.api_v1 import AdminDiagnosticsWarning
from models.api_v1 import DataFolderStatusItem
from services._atomic_file import atomic_write_text

import config
from services import media_storage
from services import sql_like

_log = logging.getLogger(__name__)

MARKER_NAME = ".lumogis-folder"

# The fixed compose mount target of BACKUP_HOST_DIR (docker-compose.yml). It does
# not follow WORKSPACE_PATH: where the backups are and where the workspace is are
# two different facts (LUM-892). Read at call time, so tests patch this name.
BACKUP_ROOT = Path("/workspace/backups")

FolderId = Literal["workspace", "uploads", "captures", "inbox", "backups"]
# The one order: the DDL CHECK, scripts/doctor/data-folders.json, the Health page,
# the doctor rows and the boot message all use it.
FOLDER_IDS: tuple[str, ...] = ("workspace", "uploads", "captures", "inbox", "backups")

FolderStatus = Literal[
    "ok",
    "marked_now",
    "reset",
    "unmarked",
    "missing",
    "foreign",
    "damaged",
    "looks_lost",
    "unwritable",
]
# Statuses that stop the start. ``unmarked`` (live check, would be marked) does not.
_REFUSING = frozenset({"missing", "foreign", "damaged", "looks_lost", "unwritable"})
# What ``LUMOGIS_MOUNT_CHECK_RESET`` can re-mark; it cannot fix permissions.
_RESETTABLE = frozenset({"missing", "foreign", "damaged", "looks_lost"})

_RESET_ENV = "LUMOGIS_MOUNT_CHECK_RESET"
_SAMPLE_LIMIT = 20
_MARKER_NOTE = "Lumogis checks this file at start-up. Do not delete it."

_WORKSPACE_HINT = "WORKSPACE_HOST_DIR"
_BACKUP_HINT = "BACKUP_HOST_DIR"


# ---------------------------------------------------------------------------
# Shared path helpers (moved from backup_status, LUM-970)
# ---------------------------------------------------------------------------


def is_under(path: Path, root: Path) -> bool:
    return path.resolve(strict=False).is_relative_to(root)


def file_roots() -> list[tuple[str, Path]]:
    """``(area, root)`` for every tree a ``file_index.file_path`` can live under.

    All pure resolvers (no mkdir); deduplicated by path, first area wins.
    """
    candidates = [
        ("uploads", config.resolve_uploads_path()),
        ("inbox", config.get_inbox_path()),
        ("workspace_other", config.get_workspace_path()),
    ]
    seen: set[Path] = set()
    roots: list[tuple[str, Path]] = []
    for area, root in candidates:
        if root in seen:
            continue
        seen.add(root)
        roots.append((area, root))
    return roots


def like_prefix(root: Path) -> str:
    """``LIKE`` pattern for "everything under root"; backslash, % and _ are escaped."""
    return sql_like.escape_like(str(root)).rstrip("/") + "/%"


def area_of(file_path: str, roots: list[tuple[str, Path]]) -> str | None:
    """The area of the longest root ``file_path`` sits under."""
    best: tuple[int, str] | None = None
    p = Path(file_path)
    for area, root in roots:
        if p.is_relative_to(root):
            depth = len(root.parts)
            if best is None or depth > best[0]:
                best = (depth, area)
    return best[1] if best else None


# ---------------------------------------------------------------------------
# Files that are indexed but not on disk (ADR 248; one copy for count and report)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MissingRow:
    table: Literal["file_index", "capture_attachments"]
    id: str
    user_id: str
    scope: str | None
    capture_id: str | None


@dataclass(frozen=True)
class MissingFile:
    """One distinct missing path, carrying every row that points at it.

    ``capture_attachments.storage_key`` is not unique and a published document has
    a shared projection row with the same ``file_path``, so one id per item would
    drop rows.
    """

    area: str
    path: str
    rows: tuple[MissingRow, ...]


def iter_missing_files() -> Iterator[MissingFile]:
    """Every distinct path an indexed row points at that is not a file on disk.

    Semantics are ADR 248's: stored capture attachments (one item per distinct
    ``storage_key``) and ``file_index`` rows under the uploads, inbox and workspace
    roots (one item per distinct ``file_path``). Raises on a database error.
    """
    ms = config.get_metadata_store()

    # Capture media: each stored attachment must resolve to a file.
    by_key: dict[str, list[MissingRow]] = {}
    rows = ms.fetch_all(
        "SELECT id, capture_id, user_id, storage_key FROM capture_attachments "
        "WHERE processing_status = 'stored'"
    )
    for row in rows:
        key = row.get("storage_key")
        by_key.setdefault(str(key), []).append(
            MissingRow(
                table="capture_attachments",
                id=str(row.get("id")),
                user_id=str(row.get("user_id")),
                scope=None,
                capture_id=None if row.get("capture_id") is None else str(row.get("capture_id")),
            )
        )
    for key, key_rows in by_key.items():
        try:
            resolved = media_storage.resolve_storage_key_file(key)
            present = resolved.is_file()
            shown = str(resolved)
        except (ValueError, OSError):
            present = False
            shown = key
        if not present:
            yield MissingFile(area="captures", path=shown, rows=tuple(key_rows))

    # Uploaded and inbox documents. A published document has a second file_index row
    # (the shared projection) with the same file_path: grouped into one item.
    roots = file_roots()
    clauses = " OR ".join("file_path LIKE %s ESCAPE '\\'" for _ in roots)
    doc_rows = ms.fetch_all(
        "SELECT id, user_id, scope, file_path FROM file_index "  # noqa: S608
        f"WHERE {clauses}",  # placeholders only
        tuple(like_prefix(root) for _, root in roots),
    )
    by_path: dict[str, list[MissingRow]] = {}
    for row in doc_rows:
        file_path = row.get("file_path")
        if not isinstance(file_path, str):
            continue
        by_path.setdefault(file_path, []).append(
            MissingRow(
                table="file_index",
                id=str(row.get("id")),
                user_id=str(row.get("user_id")),
                scope=None if row.get("scope") is None else str(row.get("scope")),
                capture_id=None,
            )
        )
    for file_path, path_rows in by_path.items():
        if Path(file_path).is_file():
            continue
        area = area_of(file_path, roots)
        if area is not None:
            yield MissingFile(area=area, path=file_path, rows=tuple(path_rows))


# ---------------------------------------------------------------------------
# The folder list
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DataFolder:
    id: FolderId
    label: str
    path: Path
    host_hint: str  # the .env variable a person changes to place this folder


def _resolve(path: Path) -> Path:
    return Path(path).resolve(strict=False)


def data_folders() -> list[DataFolder]:
    """The Lumogis-owned data folders, in ``FOLDER_IDS`` order.

    Deduplicated by resolved path: ``workspace`` wins a tie (its host hint names
    the mount) and the other ids are named in its label; between two other ids the
    earlier one in ``FOLDER_IDS`` wins. The inbox is listed only when it is not
    under the workspace: under it the workspace marker covers it, and people
    delete and recreate the inbox by hand.
    """
    ws = config.get_workspace_path()
    uploads = config.resolve_uploads_path()
    captures = _resolve(media_storage.capture_media_root())
    inbox = config.get_inbox_path()
    backups = _resolve(BACKUP_ROOT)

    def relocated(path: Path, explicit: str) -> str:
        if is_under(path, ws):
            return _WORKSPACE_HINT
        return f"{explicit} and the volume that mounts it"

    candidates: list[DataFolder] = [
        DataFolder("workspace", "Workspace", ws, _WORKSPACE_HINT),
        DataFolder(
            "uploads", "Uploaded documents", uploads, relocated(uploads, "LUMOGIS_UPLOADS_PATH")
        ),
        DataFolder(
            "captures",
            "Capture photos and voice notes",
            captures,
            relocated(captures, "CAPTURE_MEDIA_ROOT / LUMOGIS_DATA_DIR"),
        ),
    ]
    if not is_under(inbox, ws):
        candidates.append(
            DataFolder(
                "inbox",
                "Inbox documents",
                inbox,
                "LUMOGIS_INBOX_PATH and the volume that mounts it",
            )
        )
    candidates.append(DataFolder("backups", "Backups", backups, _BACKUP_HINT))

    # ``candidates`` is already in FOLDER_IDS order, so the first id on a path wins,
    # and ``workspace`` (first) wins any tie it is part of.
    by_path: dict[Path, DataFolder] = {}
    also: dict[Path, list[str]] = {}
    for folder in candidates:
        if folder.path in by_path:
            also.setdefault(folder.path, []).append(folder.id)
        else:
            by_path[folder.path] = folder
    result: list[DataFolder] = []
    for folder in by_path.values():
        names = also.get(folder.path)
        if names:
            folder = replace(
                folder,
                label=f"{folder.label} (also {', '.join(names)})",
            )
        result.append(folder)
    result.sort(key=lambda f: FOLDER_IDS.index(f.id))
    return result


# ---------------------------------------------------------------------------
# Marker file + marks table
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FolderResult:
    folder: DataFolder
    status: FolderStatus
    detail: str = ""


def _read_marker(folder_path: Path) -> tuple[str, dict | None]:
    """``(state, parsed)``; state is absent | valid | damaged | oserror."""
    target = folder_path / MARKER_NAME
    try:
        raw = target.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return "absent", None
    except OSError:
        return "oserror", None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get("folder"), str):
            return "damaged", None
        mark_id = str(uuid.UUID(str(data.get("mark_id"))))
    except (ValueError, TypeError):
        return "damaged", None
    return "valid", {"folder": data["folder"], "mark_id": mark_id}


def _marker_text(folder_id: str, mark_id: str) -> str:
    return json.dumps(
        {
            "folder": folder_id,
            "mark_id": mark_id,
            "marked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "note": _MARKER_NOTE,
        }
    )


def _write_marker(folder: DataFolder, mark_id: str) -> None:
    folder.path.mkdir(parents=True, exist_ok=True)
    atomic_write_text(folder.path / MARKER_NAME, _marker_text(folder.id, mark_id), mode=0o644)


def _can_write(path: Path) -> bool:
    """Pre-check: can a marker be written into ``path`` (or its nearest parent)?"""
    probe = path
    while not probe.exists():
        if probe.parent == probe:
            return False
        probe = probe.parent
    return os.access(probe, os.W_OK | os.X_OK)


def _load_marks(ms) -> dict[str, dict]:
    try:
        rows = ms.fetch_all(
            "SELECT folder_id, mark_id::text AS mark_id, path FROM data_folder_marks"
        )
    except Exception as exc:  # noqa: BLE001 - classify a missing table, re-raise the rest
        # VERIFY-PLAN: classify by SQLSTATE 42P01 (undefined_table) only, so e.g. a
        # permission error on the table is not misreported as "run the migrations".
        if "UndefinedTable" in type(exc).__name__ or getattr(exc, "pgcode", None) == "42P01":
            raise RuntimeError(
                "STARTUP FAILED: the data_folder_marks table is missing. Run the database "
                "migrations (they run when the orchestrator container starts) and start again. "
                "LUM-970."
            ) from exc
        raise
    return {str(r["folder_id"]): r for r in rows}


_UPSERT_MARK = (
    "INSERT INTO data_folder_marks (folder_id, mark_id, path) VALUES (%s, %s::uuid, %s) "
    "ON CONFLICT (folder_id) DO UPDATE SET mark_id = EXCLUDED.mark_id, path = EXCLUDED.path, "
    "marked_at = now(), reset_at = NULL"
)
_UPSERT_MARK_RESET = (
    "INSERT INTO data_folder_marks (folder_id, mark_id, path, reset_at) "
    "VALUES (%s, %s::uuid, %s, now()) "
    "ON CONFLICT (folder_id) DO UPDATE SET mark_id = EXCLUDED.mark_id, path = EXCLUDED.path, "
    "marked_at = now(), reset_at = now()"
)
_UPSERT_MARK_ADOPT = (
    "INSERT INTO data_folder_marks (folder_id, mark_id, path) VALUES (%s, %s::uuid, %s) "
    "ON CONFLICT (folder_id) DO UPDATE SET mark_id = EXCLUDED.mark_id, path = EXCLUDED.path"
)
_UPDATE_PATH = "UPDATE data_folder_marks SET path = %s WHERE folder_id = %s"
_DELETE_MARK = "DELETE FROM data_folder_marks WHERE folder_id = %s"


# ---------------------------------------------------------------------------
# First-mark sample
# ---------------------------------------------------------------------------


def sample_existing(folder: DataFolder, limit: int = _SAMPLE_LIMIT) -> tuple[int, int]:
    """``(rows_considered, files_found)`` over the newest rows whose file sits in ``folder``.

    Lumogis-written rows first (uploads, stored capture attachments): households
    do not move those by hand, so their absence means the folder is lost. Only when
    there are none, the newest ``workspace_other`` rows. Inbox rows are never used:
    originals there are cleared by hand and ``file_index`` keeps their rows.
    """
    ms = config.get_metadata_store()
    paths: list[str] = []

    uploads = config.resolve_uploads_path()
    if is_under(uploads, folder.path):
        rows = ms.fetch_all(
            "SELECT file_path FROM file_index WHERE file_path LIKE %s ESCAPE '\\' "
            "ORDER BY id DESC LIMIT %s",
            (like_prefix(uploads), limit),
        )
        paths.extend(str(r["file_path"]) for r in rows if isinstance(r.get("file_path"), str))

    captures = _resolve(media_storage.capture_media_root())
    if is_under(captures, folder.path):
        rows = ms.fetch_all(
            "SELECT storage_key FROM capture_attachments WHERE processing_status = 'stored' "
            "ORDER BY created_at DESC LIMIT %s",
            (limit,),
        )
        for r in rows:
            try:
                paths.append(str(media_storage.resolve_storage_key_file(str(r["storage_key"]))))
            except (ValueError, OSError):
                paths.append(str(captures / "__invalid__"))

    if not paths:
        inbox = config.get_inbox_path()
        rows = ms.fetch_all(
            "SELECT file_path FROM file_index WHERE file_path LIKE %s ESCAPE '\\' "
            "AND file_path NOT LIKE %s ESCAPE '\\' AND file_path NOT LIKE %s ESCAPE '\\' "
            "ORDER BY id DESC LIMIT %s",
            (like_prefix(folder.path), like_prefix(uploads), like_prefix(inbox), limit),
        )
        paths.extend(str(r["file_path"]) for r in rows if isinstance(r.get("file_path"), str))

    found = sum(1 for p in paths if Path(p).is_file())
    return len(paths), found


# ---------------------------------------------------------------------------
# Rule engine
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Plan:
    result: FolderResult
    # None | "path" | "insert" | "reset" | "adopt" | "remark_backups"
    action: str | None = None
    mark_id: str | None = None  # the id to write (marker and mark row)
    previous: dict | None = None  # the mark row before, for compensation


def _backups_hold_snapshots(folder: DataFolder) -> bool:
    snaps = folder.path / "snapshots"
    try:
        return any(
            (child / "manifest.json").is_file() for child in snaps.iterdir() if child.is_dir()
        )
    except OSError:
        return False


def _failure_detail(status: str, n: int = 0, m: int = 0) -> str:
    if status == "missing":
        return f"its marker file {MARKER_NAME} is gone"
    if status == "foreign":
        return (
            "belongs to a different Lumogis database; if you are restoring, "
            "finish the restore first"
        )
    if status == "damaged":
        return f"its marker file {MARKER_NAME} is damaged"
    if status == "looks_lost":
        return f"none of the {m} most recent files the database lists here exist"
    return f"Lumogis (user id {os.getuid()}) cannot read or write it; fix the folder's owner"


def _evaluate(folder: DataFolder, mark: dict | None, reset: bool) -> _Plan:  # noqa: C901
    """Phase 1 for one folder: the status and the write it would need. Writes nothing."""
    # Mirrored for the backup container in scripts/backup/lib/marks.sh (LUM-1058).
    # A changed branch here needs a case in tests/unit/fixtures/marker_rule_cases.json;
    # that table runs through this function and through marks.sh.

    def result(status: FolderStatus, detail: str = "") -> FolderResult:
        return FolderResult(folder, status, detail)

    state, marker = _read_marker(folder.path)
    if state == "oserror":
        return _Plan(result("unwritable", _failure_detail("unwritable")), previous=mark)

    def refuse(status: FolderStatus, n: int = 0, m: int = 0) -> _Plan:
        if reset and status in _RESETTABLE:
            if not _can_write(folder.path):
                return _Plan(result("unwritable", _failure_detail("unwritable")), previous=mark)
            return _Plan(
                result("reset", f"re-marked by {_RESET_ENV}"),
                action="reset",
                mark_id=str(uuid.uuid4()),
                previous=mark,
            )
        return _Plan(result(status, _failure_detail(status, n, m)), previous=mark)

    if state == "damaged":
        return refuse("damaged")

    is_backups = folder.id == "backups"

    if mark is not None and state == "valid":
        assert marker is not None
        if marker["folder"] == folder.id and marker["mark_id"] == str(mark["mark_id"]):
            if mark.get("path") != str(folder.path):
                return _Plan(result("ok"), action="path", previous=mark)
            return _Plan(result("ok"), previous=mark)
        if is_backups and marker["folder"] == "backups":
            return _Plan(
                result("ok", "adopted the marker after a restore"),
                action="adopt",
                mark_id=marker["mark_id"],
                previous=mark,
            )
        return refuse("foreign")

    if mark is not None and state == "absent":
        if is_backups and _backups_hold_snapshots(folder):
            if not _can_write(folder.path):
                return _Plan(result("unwritable", _failure_detail("unwritable")), previous=mark)
            return _Plan(
                result("ok", "re-marked; the folder holds backups"),
                action="remark_backups",
                mark_id=str(mark["mark_id"]),
                previous=mark,
            )
        return refuse("missing")

    if mark is None and state == "valid":
        assert marker is not None
        if is_backups and marker["folder"] == "backups":
            return _Plan(
                result("ok", "adopted the marker after a restore"),
                action="adopt",
                mark_id=marker["mark_id"],
                previous=None,
            )
        return refuse("foreign")

    # mark is None and marker absent: a first mark, unless the folder looks lost.
    considered, found = sample_existing(folder)
    if considered > 0 and found == 0:
        return refuse("looks_lost", 0, considered)
    if not _can_write(folder.path):
        return _Plan(result("unwritable", _failure_detail("unwritable")), previous=None)
    return _Plan(
        result("marked_now", "marked at this start-up"),
        action="insert",
        mark_id=str(uuid.uuid4()),
        previous=None,
    )


def _restore_mark(ms, plan: _Plan) -> None:
    """Undo a mark-row write after its marker write failed."""
    folder_id = plan.result.folder.id
    try:
        if plan.previous is None:
            ms.execute(_DELETE_MARK, (folder_id,))
        else:
            ms.execute(
                _UPSERT_MARK_ADOPT,
                (folder_id, str(plan.previous["mark_id"]), str(plan.previous["path"])),
            )
    except Exception:  # noqa: BLE001 - best effort; the start is refused anyway
        _log.exception("data_folders: could not undo the mark for %s", folder_id)


def _apply_one(ms, plan: _Plan) -> FolderResult:
    """Phase 2 for one folder. Returns the result; ``unwritable`` after a failed write."""
    folder = plan.result.folder
    if plan.action is None:
        return plan.result
    if plan.action == "path":
        ms.execute(_UPDATE_PATH, (str(folder.path), folder.id))
        return plan.result
    assert plan.mark_id is not None
    if plan.action == "adopt":
        # Logged here, not in _evaluate: the live (apply=False) check and a start that
        # another folder refuses evaluate the same plan but adopt nothing.
        _log.warning(
            "data_folders: adopting the backups marker %s (stored mark: %s); the backups "
            "folder is not part of a snapshot",
            plan.mark_id,
            None if plan.previous is None else plan.previous.get("mark_id"),
        )
        ms.execute(_UPSERT_MARK_ADOPT, (folder.id, plan.mark_id, str(folder.path)))
        return plan.result
    if plan.action == "remark_backups":
        try:
            _write_marker(folder, plan.mark_id)
        except OSError:
            return FolderResult(folder, "unwritable", _failure_detail("unwritable"))
        return plan.result
    sql = _UPSERT_MARK_RESET if plan.action == "reset" else _UPSERT_MARK
    ms.execute(sql, (folder.id, plan.mark_id, str(folder.path)))
    try:
        _write_marker(folder, plan.mark_id)
    except OSError:
        _log.error("data_folders: could not write the marker into %s", folder.path)
        _restore_mark(ms, plan)
        return FolderResult(folder, "unwritable", _failure_detail("unwritable"))
    return plan.result


def check_data_folders(*, apply: bool, reset: frozenset[str] | None = None) -> list[FolderResult]:
    """Evaluate every data folder; with ``apply`` also write marks and markers.

    ``apply=False`` (the diagnostics read path) never writes and reports
    ``unmarked`` where a start would mark. With ``apply=True`` nothing is written
    when any folder refuses (two phases, module docstring).
    """
    ms = config.get_metadata_store()
    marks = _load_marks(ms)
    plans = [
        _evaluate(folder, marks.get(folder.id), bool(reset) and folder.id in reset)
        for folder in data_folders()
    ]
    if not apply:
        return [
            FolderResult(p.result.folder, "unmarked", "not marked yet; marked at the next start")
            if p.result.status == "marked_now"
            else p.result
            for p in plans
        ]
    if any(p.result.status in _REFUSING for p in plans):
        return [p.result for p in plans]
    results: list[FolderResult] = []
    for i, plan in enumerate(plans):
        res = _apply_one(ms, plan)
        results.append(res)
        if res.status in _REFUSING:
            # Not reached: nothing was written for them, so do not report them as marked.
            results.extend(
                FolderResult(p.result.folder, "unmarked", "not marked; the start was refused")
                if p.result.status in ("marked_now", "reset")
                else p.result
                for p in plans[i + 1 :]
            )
            break
    return results


# ---------------------------------------------------------------------------
# Boot entry
# ---------------------------------------------------------------------------

_BOOT_RESULTS: list[FolderResult] | None = None


def parse_reset_env(raw: str | None) -> frozenset[str] | None:
    """``LUMOGIS_MOUNT_CHECK_RESET`` → folder ids. ``all`` is every id; blank is ``None``."""
    if raw is None or not raw.strip():
        return None
    ids: set[str] = set()
    for part in raw.split(","):
        token = part.strip().lower()
        if not token:
            continue
        if token == "all":
            ids.update(FOLDER_IDS)
        elif token in FOLDER_IDS:
            ids.add(token)
        else:
            _log.warning(
                "data_folders: unknown id %r in %s (valid: %s, all); ignored",
                token,
                _RESET_ENV,
                ", ".join(FOLDER_IDS),
            )
    return frozenset(ids)


def boot_results() -> list[FolderResult] | None:
    return _BOOT_RESULTS


def _refusal_message(failing: list[FolderResult]) -> str:
    lines = [
        "STARTUP FAILED: Lumogis will not start because these data folders do not look "
        "like the ones it was using:"
    ]
    for r in failing:
        lines.append(
            f"- {r.folder.label} ({r.folder.path}): {r.detail}. Set by {r.folder.host_hint}."
        )
    resettable = [r for r in failing if r.status != "unwritable"]
    if resettable:
        lines.append(
            "This usually means a disk or folder is not mounted, or a restore brought back "
            "only part of Lumogis. Mount or restore the folder and start again. If you are "
            f"starting these folders fresh on purpose, add {_RESET_ENV}=<ids> to .env, start "
            "once, then remove it."
        )
    if len(resettable) < len(failing):
        lines.append(
            f"{_RESET_ENV} does not help with a folder Lumogis cannot read or write: fix "
            "its owner or permissions."
        )
    lines.append("See docs/guides/troubleshooting.md.")
    return "\n".join(lines)


def enforce_data_folders() -> None:
    """Start-up gate: mark the folders, or raise naming every folder that refuses."""
    global _BOOT_RESULTS
    reset = parse_reset_env(os.environ.get(_RESET_ENV))
    if reset:
        _log.warning(
            "data_folders: %s is set (%s). Remove it from .env after this start.",
            _RESET_ENV,
            ", ".join(sorted(reset)),
        )
    results = check_data_folders(apply=True, reset=reset)
    _BOOT_RESULTS = results
    for r in results:
        if r.status == "reset":
            _log.warning(
                "data_folders: %s (%s) was re-marked by %s", r.folder.id, r.folder.path, _RESET_ENV
            )
        elif r.status == "marked_now":
            _log.info("data_folders: marked %s (%s)", r.folder.id, r.folder.path)
    failing = [r for r in results if r.status in _REFUSING]
    if failing:
        raise RuntimeError(_refusal_message(failing))


# ---------------------------------------------------------------------------
# Read paths for diagnostics
# ---------------------------------------------------------------------------

_OK_LIKE = frozenset({"ok", "marked_now", "reset"})


def _items(results: list[FolderResult]) -> list[DataFolderStatusItem]:
    boot = {r.folder.id: r for r in (_BOOT_RESULTS or [])}
    items: list[DataFolderStatusItem] = []
    for r in results:
        status: str = "ok" if r.status in _OK_LIKE else r.status
        detail = r.detail or None
        if status == "ok":
            b = boot.get(r.folder.id)
            if b is not None and b.detail and b.status in _OK_LIKE:
                detail = b.detail
        items.append(
            DataFolderStatusItem(
                id=r.folder.id,
                label=r.folder.label,
                path=str(r.folder.path),
                status=status,  # type: ignore[arg-type]
                detail=detail,
                host_hint=r.folder.host_hint,
            )
        )
    return items


def _warnings(results: list[FolderResult]) -> list[AdminDiagnosticsWarning]:
    """At most one warning per code (the Health page keys alerts by code)."""
    warnings: list[AdminDiagnosticsWarning] = []
    override = os.environ.get(_RESET_ENV, "").strip()
    if override:
        warnings.append(
            AdminDiagnosticsWarning(
                code="mount_check_override_set",
                message=(
                    f"{_RESET_ENV} is set in .env. It re-marks a data folder that would "
                    "otherwise stop Lumogis from starting. Remove it now that the folders "
                    "are in place."
                ),
            )
        )
    failing = [r for r in results if r.status in _REFUSING]
    if failing:
        names = "; ".join(f"{r.folder.label} ({r.folder.path}): {r.detail}" for r in failing)
        warnings.append(
            AdminDiagnosticsWarning(
                code="data_folder_problem",
                message=(
                    f"A data folder no longer looks like the one Lumogis was using: {names}. "
                    "Lumogis would refuse to start now. Check that the folder is mounted."
                ),
            )
        )
    library = library_folder_warnings()
    warnings.extend(library)
    return warnings


def live_status() -> tuple[list[DataFolderStatusItem], list[AdminDiagnosticsWarning]]:
    """One live folder check, as status items and warnings. Fail-soft: ``([], [])``."""
    try:
        results = check_data_folders(apply=False)
        return _items(results), _warnings(results)
    except Exception as exc:  # noqa: BLE001 - diagnostics must never 500
        _log.warning("data_folders: live check failed (%s)", exc.__class__.__name__)
        return [], []


def folders_ok() -> bool:
    """True when every data folder is mounted as Core expects (a positive answer only).

    Used to refuse bulk "the file is gone" conclusions while a folder may simply be
    unmounted (the Data check's remove actions and its missing-file producer). An
    unmarked folder counts as fine; a failed check does not.
    """
    items, _warnings_unused = live_status()
    return bool(items) and all(i.status in ("ok", "unmarked") for i in items)


def folder_status_items() -> list[DataFolderStatusItem]:
    return live_status()[0]


def diagnostic_warnings() -> list[AdminDiagnosticsWarning]:
    return live_status()[1]


def library_roots() -> list[Path]:
    """The household's library roots: ``FILESYSTEM_ROOT`` (``/data``) plus ``INGEST_PATHS``.

    ``config.get_configured_ingest_paths()`` drops ``FILESYSTEM_ROOT`` when
    ``INGEST_PATHS`` is set, but files indexed from ``/data`` earlier still have rows,
    so the mount stays a root here. Shared by the warning below and the Data check.
    """
    raws = list(config.get_configured_ingest_paths())
    fs = os.environ.get("FILESYSTEM_ROOT", "").strip()
    if fs:
        raws.insert(0, fs)
    roots: list[Path] = []
    for raw in raws:
        root = Path(raw).expanduser().resolve(strict=False)
        if root not in roots:
            roots.append(root)
    return roots


def library_root_populated(root: Path) -> bool:
    """True when the root is a directory with at least one entry (a mounted library)."""
    try:
        return root.is_dir() and any(root.iterdir())
    except OSError:
        return False


def _has_indexed_files(ms, folder: Path) -> bool:
    row = ms.fetch_one(
        "SELECT 1 AS one FROM file_index WHERE file_path LIKE %s ESCAPE '\\' LIMIT 1",
        (like_prefix(folder),),
    )
    return row is not None


def _away_family_folder(ms, empty: list[str]) -> str | None:
    """The family folder, if it is away, has indexed files and ``empty`` does not cover it."""
    try:
        from services import family_folder
        from services import family_sync

        layout = family_folder.load_layout()
        if not family_sync.family_folder_away(layout):
            return None
        path = layout.settings.path
        if any(family_folder.is_within(path, e) for e in empty):
            return None
        return path if _has_indexed_files(ms, Path(path)) else None
    except Exception as exc:  # noqa: BLE001 - must not hide a library folder's warning
        _log.warning("data_folders: family folder check failed (%s)", exc.__class__.__name__)
        return None


def library_folder_warnings() -> list[AdminDiagnosticsWarning]:
    """Warn-only: a library or family folder with indexed files that is not there.

    The library (``FILESYSTEM_ROOT`` → ``/data``, ``INGEST_PATHS``) is read-only and
    the household's own, so it gets no marker and never refuses a start.
    """
    try:
        ms = config.get_metadata_store()
        empty: list[str] = []
        for root in library_roots():
            if _has_indexed_files(ms, root) and not library_root_populated(root):
                empty.append(str(root))
        family = _away_family_folder(ms, empty)
        if family:
            empty.append(family)
        if not empty:
            return []
        message = (
            f"Your library folder {', '.join(empty)} is empty or not mounted, but Lumogis "
            "has indexed files from it. Check that its disk is connected, and "
            "FILESYSTEM_ROOT / INGEST_PATHS in .env."
        )
        if family:
            message += (
                " If the family folder was renamed, choose it under its new name. If you "
                "made a new one in its place, put a file in it."
            )
        return [AdminDiagnosticsWarning(code="library_folder_missing", message=message)]
    except Exception as exc:  # noqa: BLE001 - advisory
        _log.warning("data_folders: library check failed (%s)", exc.__class__.__name__)
        return []
