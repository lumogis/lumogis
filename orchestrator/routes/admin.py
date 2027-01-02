# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Admin endpoints: health, dashboard, permissions, review-queue, backup, restore, export."""

import datetime
import json
import logging
import math
import os
import re
import uuid
import zipfile
from pathlib import Path

import httpx
import psycopg2.errors
from auth import UserContext
from auth import auth_enabled
from auth import get_user
from authz import require_admin
from authz import require_user
from compose_ingest_binds import chain_compose_file_in_env
from compose_ingest_binds import env_root_value
from compose_ingest_binds import merge_override_with_ingest_binds
from compose_ingest_binds import override_has_managed_binds
from compose_ingest_binds import override_path
from compose_ingest_binds import project_env_writable
from compose_ingest_binds import render_operator_snippet
from compose_ingest_binds import unchain_compose_file_in_env
from compose_ingest_binds import validate_override_structure
from connectors.registry import PAPERLESS
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import BackgroundTasks
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import Response
from fastapi import status
from fastapi.responses import FileResponse
from fastapi.responses import JSONResponse
from models.privacy_mode import InstancePrivacyMode
from permissions import get_all_permissions
from permissions import set_connector_mode
from pydantic import BaseModel
from services.integrity.checks import conversation_source_exists
from services.ollama_pull_jobs import (
    QDRANT_INIT_WARNING_MSG,  # noqa: F401 — re-exported (tests import from routes.admin)
)
from services.ollama_pull_jobs import JobAlreadyRunning
from services.ollama_pull_jobs import create_job
from services.ollama_pull_jobs import get_active_job
from services.ollama_pull_jobs import get_job
from services.ollama_pull_jobs import job_to_response
from services.ollama_pull_jobs import run_pull_job
from settings_store import get_setting
from settings_store import put_settings

import config
from services import admin_ollama as admin_ollama_svc
from services import connector_credentials
from services import host_env
from services import permission_connectors
from services import stack_control

_DASHBOARD_HTML = Path(__file__).parent.parent / "dashboard" / "index.html"
_PROJECT_ENV_FILE = Path("/project/.env")

router = APIRouter()
_log = logging.getLogger(__name__)


def _reranker_backend_active(backend: str) -> bool:
    """True when RERANKER_BACKEND env indicates an active reranker process."""
    return backend.strip().lower() not in ("none", "", "off", "false", "0")


# Tables restored in dependency order (entities before entity_relations etc.)
# edge_scores is intentionally excluded — recomputable from entity_relations by the weekly job.
_BACKUP_TABLES = [
    "file_index",
    "entities",
    "entity_relations",
    "sessions",
    "review_queue",
    "known_distinct_entity_pairs",
    "review_decisions",
    "connector_permissions",
    "routine_do_tracking",
    "action_log",
    "deduplication_runs",
    "dedup_candidates",
    "kg_settings",
]

_BACKUP_DIR = Path("/workspace/backups")
_BACKUP_RETENTION_DAYS = 7


class PermissionUpdate(BaseModel):
    mode: str


class SettingsUpdate(BaseModel):
    ingest_paths: list[str] | None = None
    api_keys: dict[str, str] | None = None
    default_model: str | None = None
    optional_models: dict[str, bool] | None = None
    reranker_enabled: bool | None = None
    privacy_mode: InstancePrivacyMode | None = None


# ---------------------------------------------------------------------------
# KG settings metadata (used by GET /kg/settings and POST /kg/settings)
# ---------------------------------------------------------------------------

# Maps each configurable key to its type, default value, and description.
# This is the canonical definition of all hot-reload settings.
_SETTING_META: dict[str, dict] = {
    "entity_quality_lower": {
        "type": "float",
        "default": 0.35,
        "description": (
            "Entities scoring below this threshold are discarded immediately. "
            "Lower = keep more entities (more noise). "
            "Higher = discard more (may miss real entities). "
            "Default: 0.35."
        ),
    },
    "entity_quality_upper": {
        "type": "float",
        "default": 0.60,
        "description": (
            "Entities scoring between lower and upper thresholds are staged for review. "
            "Above upper = added to graph immediately. Default: 0.60."
        ),
    },
    "entity_promote_on_mention_count": {
        "type": "int",
        "default": 3,
        "description": (
            "A staged entity is automatically promoted to the graph when it reaches "
            "this many mentions. "
            "Default: 3."
        ),
    },
    "graph_edge_quality_threshold": {
        "type": "float",
        "default": 0.3,
        "description": (
            "Edges with a quality score below this are hidden from graph answers. "
            "Lower = more edges visible (more noise). Default: 0.3."
        ),
    },
    "graph_cooccurrence_threshold": {
        "type": "int",
        "default": 3,
        "description": (
            "Minimum number of co-occurrences required for a RELATES_TO edge to be visible. "
            "Default: 3."
        ),
    },
    "graph_min_mention_count": {
        "type": "int",
        "default": 2,
        "description": (
            "Entities mentioned fewer times than this are hidden from graph "
            "queries and context injection. "
            "Default: 2."
        ),
    },
    "graph_max_cooccurrence_pairs": {
        "type": "int",
        "default": 100,
        "description": (
            "Maximum co-occurrence edge writes per ingestion event. "
            "Prevents slow ingestion on very dense documents. Default: 100."
        ),
    },
    "decay_half_life_relates_to": {
        "type": "int",
        "default": 365,
        "description": (
            "Days until a RELATES_TO edge weight halves. "
            "Longer = relationships stay relevant longer. Default: 365."
        ),
    },
    "decay_half_life_mentions": {
        "type": "int",
        "default": 180,
        "description": "Days until a MENTIONS edge weight halves. Default: 180.",
    },
    "decay_half_life_discussed_in": {
        "type": "int",
        "default": 30,
        "description": "Days until a DISCUSSED_IN edge weight halves. Default: 30.",
    },
    "dedup_cron_hour_utc": {
        "type": "int",
        "default": 2,
        "description": (
            "Hour (UTC) when the weekly deduplication job runs on Sundays. Default: 2."
        ),
    },
}

# Range validation rules per key: (min_inclusive, max_inclusive) or None for no range check.
_SETTING_RANGES: dict[str, tuple] = {
    "entity_quality_lower": (0.0, 1.0),
    "entity_quality_upper": (0.0, 1.0),
    "graph_edge_quality_threshold": (0.0, 1.0),
    "entity_promote_on_mention_count": (1, None),
    "graph_cooccurrence_threshold": (1, None),
    "graph_min_mention_count": (1, None),
    "graph_max_cooccurrence_pairs": (1, None),
    "decay_half_life_relates_to": (1, None),
    "decay_half_life_mentions": (1, None),
    "decay_half_life_discussed_in": (1, None),
    "dedup_cron_hour_utc": (0, 23),
}

_KNOWN_SETTING_KEYS = frozenset(_SETTING_META.keys())


def _cast_setting_value(key: str, raw: str):
    """Parse and validate a raw string value for a setting key.

    Checks each key alone; Web keeps entity_quality_lower below
    entity_quality_upper (LUM-960).

    Returns the typed Python value on success.
    Raises HTTPException(400) on type mismatch or out-of-range value.
    """
    meta = _SETTING_META[key]
    dtype = meta["type"]
    try:
        if dtype == "float":
            value = float(raw)
            if not math.isfinite(value):
                raise ValueError(f"{raw!r} is not a finite number")
        elif dtype == "int":
            value = int(raw)
        elif dtype == "bool":
            if raw.strip().lower() in ("true", "1", "yes", "on"):
                value = True
            elif raw.strip().lower() in ("false", "0", "no", "off"):
                value = False
            else:
                raise ValueError(f"cannot parse bool from {raw!r}")
        else:
            value = raw
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=400,
            detail=f"invalid value for {key!r}: expected {dtype}, got {raw!r} ({exc})",
        ) from exc

    rng = _SETTING_RANGES.get(key)
    if rng is not None:
        lo, hi = rng
        if lo is not None and value < lo:
            raise HTTPException(
                status_code=400,
                detail=f"{key!r} must be >= {lo}, got {value}",
            )
        if hi is not None and value > hi:
            raise HTTPException(
                status_code=400,
                detail=f"{key!r} must be <= {hi}, got {value}",
            )
    return value


def _read_all_kg_settings_from_db() -> dict[str, str]:
    """Return all kg_settings rows as {key: value}.  Returns {} on any error."""
    try:
        meta = config.get_metadata_store()
        rows = meta.fetch_all("SELECT key, value FROM kg_settings")
        return {r["key"]: r["value"] for r in rows}
    except Exception:
        _log.warning("kg/settings GET: failed to read kg_settings table", exc_info=True)
        return {}


# ---------------------------------------------------------------------------
# GET /kg/settings
# ---------------------------------------------------------------------------


@router.get("/kg/settings", dependencies=[Depends(require_admin)])
def kg_settings_get():
    """Return all hot-reload KG settings with current value, type, default, and source.

    source is "database" when the value comes from kg_settings table,
    or "default" when no DB row exists (env var or hardcoded default is used).
    """
    db_rows = _read_all_kg_settings_from_db()

    settings_out = []
    for key, meta in _SETTING_META.items():
        dtype = meta["type"]
        default_raw = meta["default"]
        if key in db_rows:
            raw = db_rows[key]
            source = "database"
            # Cast to native type for the response; fall back to raw string on error
            try:
                if dtype == "float":
                    typed_value = float(raw)
                elif dtype == "int":
                    typed_value = int(raw)
                elif dtype == "bool":
                    typed_value = raw.strip().lower() in ("true", "1", "yes", "on")
                else:
                    typed_value = raw
            except (ValueError, TypeError):
                typed_value = raw
        else:
            typed_value = default_raw
            source = "default"

        settings_out.append(
            {
                "key": key,
                "value": typed_value,
                "type": dtype,
                "default": default_raw,
                "source": source,
                "description": meta["description"],
            }
        )

    return {"settings": settings_out}


# ---------------------------------------------------------------------------
# POST /kg/settings
# ---------------------------------------------------------------------------


class KgSettingsUpsertItem(BaseModel):
    key: str
    value: str


class KgSettingsUpsertRequest(BaseModel):
    settings: list[KgSettingsUpsertItem]


@router.post("/kg/settings", dependencies=[Depends(require_admin)])
def kg_settings_post(body: KgSettingsUpsertRequest):
    """Upsert one or more KG settings.  Values take effect on the next getter call (≤30 s)."""
    if not body.settings:
        raise HTTPException(status_code=400, detail="settings list is empty")

    updated_keys: list[str] = []
    for item in body.settings:
        key = item.key.strip()
        if key not in _KNOWN_SETTING_KEYS:
            raise HTTPException(status_code=400, detail=f"unknown key: {key}")
        _cast_setting_value(key, item.value)  # validate type + range; raises 400 on error
        updated_keys.append(key)

    # All validated — write to DB
    meta = config.get_metadata_store()
    try:
        for item in body.settings:
            meta.execute(
                "INSERT INTO kg_settings (key, value) VALUES (%s, %s) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (item.key.strip(), item.value.strip()),
            )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"DB write failed: {exc}") from exc

    config.invalidate_settings_cache()
    return {"status": "ok", "updated": updated_keys}


# ---------------------------------------------------------------------------
# DELETE /kg/settings/{key}
# ---------------------------------------------------------------------------


@router.delete("/kg/settings/{key}", dependencies=[Depends(require_admin)])
def kg_settings_delete(key: str):
    """Remove a setting from the DB, reverting it to the env var / hardcoded default."""
    if key not in _KNOWN_SETTING_KEYS:
        raise HTTPException(status_code=400, detail=f"unknown key: {key}")

    meta = config.get_metadata_store()
    try:
        meta.execute("DELETE FROM kg_settings WHERE key = %s", (key,))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"DB delete failed: {exc}") from exc

    config.invalidate_settings_cache()
    default_val = _SETTING_META[key]["default"]
    return {"status": "ok", "key": key, "reverted_to": default_val}


# ---------------------------------------------------------------------------
# GET /kg/job-status
# ---------------------------------------------------------------------------


@router.get("/kg/job-status", dependencies=[Depends(require_admin)])
def kg_job_status():
    """Return last-run timestamps and status for the three KG background jobs.

    Reads _job_last_reconciliation and _job_last_weekly directly from kg_settings
    via MetadataStore (bypasses the 30s TTL cache).  Derives deduplication status
    from the deduplication_runs table: the counts sum each member's latest finished
    run, ``last_failed`` is true when one of those runs failed, and ``running`` is true
    while any member has a non-stale unfinished run.
    Returns graceful nulls on any missing data.
    Never fails the entire endpoint because one field is unavailable.
    """
    meta = config.get_metadata_store()

    # ── reconciliation ──────────────────────────────────────────────────────
    last_reconciliation: str | None = None
    try:
        row = meta.fetch_one("SELECT value FROM kg_settings WHERE key = '_job_last_reconciliation'")
        if row:
            last_reconciliation = row["value"]
    except Exception:
        _log.warning("kg_job_status: failed to read _job_last_reconciliation", exc_info=True)

    # ── weekly quality job ──────────────────────────────────────────────────
    last_weekly: str | None = None
    try:
        row = meta.fetch_one("SELECT value FROM kg_settings WHERE key = '_job_last_weekly'")
        if row:
            last_weekly = row["value"]
    except Exception:
        _log.warning("kg_job_status: failed to read _job_last_weekly", exc_info=True)

    # ── deduplication ───────────────────────────────────────────────────────
    dedup_last_run: str | None = None
    dedup_running: bool = False
    dedup_last_auto_merged: int | None = None
    dedup_last_queued: int | None = None
    dedup_last_candidate_count: int | None = None
    dedup_last_failed: bool = False
    try:
        from services.deduplication import dedup_run_in_progress
        from services.deduplication import latest_dedup_summary

        # Sum of each member's latest finished run (latest batch only).
        summary = latest_dedup_summary(meta)
        dedup_last_run = summary["last_run"]
        dedup_last_auto_merged = summary["last_auto_merged"]
        dedup_last_queued = summary["last_queued_for_review"]
        dedup_last_candidate_count = summary["last_candidate_count"]
        dedup_last_failed = summary["last_failed"]

        # Any member's unfinished, non-stale run.
        dedup_running = dedup_run_in_progress(meta)
    except Exception:
        _log.warning("kg_job_status: failed to read deduplication_runs", exc_info=True)

    return {
        "reconciliation": {
            "last_run": last_reconciliation,
        },
        "weekly_quality": {
            "last_run": last_weekly,
        },
        "deduplication": {
            "last_run": dedup_last_run,
            "running": dedup_running,
            "last_auto_merged": dedup_last_auto_merged,
            "last_queued_for_review": dedup_last_queued,
            "last_candidate_count": dedup_last_candidate_count,
            "last_failed": dedup_last_failed,
        },
    }


# ---------------------------------------------------------------------------
# POST /kg/trigger-weekly
# ---------------------------------------------------------------------------


_KG_TRIGGER_TIMEOUT_S = 10.0
_WEEKLY_STARTED = {"status": "started", "message": "Weekly KG quality job started in background."}
_WEEKLY_BUSY = (
    "A deduplication job is already running. The weekly quality job includes "
    "deduplication and cannot run concurrently. Try again when it completes."
)


def _trigger_weekly_on_graph_service(request: Request) -> None:
    """Start the check where it runs in ``service`` mode. Raises 409 or 503.

    The graph service checks the caller's own token itself; Core only passes it on,
    to the operator-set ``KG_SERVICE_URL``.
    """
    headers = {}
    if authorization := request.headers.get("Authorization"):
        headers["Authorization"] = authorization
    if admin_token := os.environ.get("GRAPH_ADMIN_TOKEN", ""):
        headers["X-Graph-Admin-Token"] = admin_token
    try:
        outcome = httpx.post(
            f"{config.get_kg_service_url()}/kg/trigger-weekly",
            headers=headers,
            timeout=_KG_TRIGGER_TIMEOUT_S,
            follow_redirects=False,
        ).status_code
    except Exception as exc:  # noqa: BLE001 - its text can hold a header value
        outcome = type(exc).__name__
    if outcome == 202:
        return
    if outcome == 409:
        raise HTTPException(status_code=409, detail=_WEEKLY_BUSY)
    _log.warning("kg/trigger-weekly: the graph service did not start the check (%s)", outcome)
    raise HTTPException(
        status_code=503,
        detail={
            "code": "graph_unavailable",
            "message": "The knowledge graph isn't answering. Check that it is running "
            "and try again.",
        },
    )


@router.post("/kg/trigger-weekly", status_code=202, dependencies=[Depends(require_admin)])
def kg_trigger_weekly(background_tasks: BackgroundTasks, request: Request):
    """Trigger the weekly KG quality maintenance job.

    With ``GRAPH_MODE=service`` the graph service runs it and Core forwards the request;
    otherwise it runs in Core as a background task.

    Returns 202 immediately.
    Returns 409 if a deduplication job is already running for any member (the
    weekly job includes deduplication and cannot safely run concurrently).
    Returns 503 if the graph service should run it and does not answer.
    """
    if config.get_graph_mode() == "service":
        _trigger_weekly_on_graph_service(request)
        return _WEEKLY_STARTED

    from services.deduplication import dedup_run_in_progress

    meta = config.get_metadata_store()

    try:
        in_progress = dedup_run_in_progress(meta)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"DB error: {exc}") from exc

    if in_progress:
        raise HTTPException(status_code=409, detail=_WEEKLY_BUSY)

    def _run():
        try:
            from services.edge_quality import run_weekly_quality_job

            run_weekly_quality_job()
        except Exception:
            _log.exception("kg/trigger-weekly: background job failed")

    background_tasks.add_task(_run)
    _log.info("kg/trigger-weekly: weekly quality job triggered via API")
    return _WEEKLY_STARTED


# ---------------------------------------------------------------------------
# Stop entity list  (GET /kg/stop-entities, POST /kg/stop-entities)
# ---------------------------------------------------------------------------

_STOP_ENTITY_MAX_PHRASE_LEN = 200


class StopEntityRequest(BaseModel):
    action: str  # "add" or "remove"
    phrase: str


def _read_stop_entity_file(path: str) -> list[str]:
    """Return the ordered list of non-blank, non-comment lines from the file.

    Lines are returned with their original case and whitespace stripped.
    Raises OSError if the file exists but cannot be read.
    """
    lines: list[str] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            stripped = line.rstrip("\n").strip()
            if stripped and not stripped.startswith("#"):
                lines.append(stripped)
    return lines


def _write_stop_entity_file_atomic(path: str, phrases: list[str]) -> None:
    """Write phrases to path atomically via a temp file + os.replace().

    The header comment block is preserved.
    """
    import tempfile

    header = (
        "# Lumogis KG Quality — stop entity list\n"
        "# Format: UTF-8, one phrase per line, leading/trailing whitespace stripped.\n"
        "# Lines starting with # are comments and are ignored.\n"
        "# Matching is case-insensitive against the normalised entity name.\n"
        "# Add project-specific noise phrases below to prevent them entering the graph.\n"
        "# Phrases added here are discarded regardless of their extraction_quality score.\n"
    )
    parent = Path(path).parent
    parent.mkdir(parents=True, exist_ok=True)
    # Same pattern as services/_atomic_file.atomic_write_text (LUM-331); this
    # older copy predates it. New atomic writes call that helper, not a copy.
    fd, tmp_path = tempfile.mkstemp(dir=str(parent), prefix=".stop_entities_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(header)
            for phrase in phrases:
                fh.write(phrase + "\n")
        # mkstemp creates 0600; the list is not secret, and the DR snapshot keeps
        # the mode, so 0644 like the shipped list (LUM-922).
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


@router.get("/kg/stop-entities", dependencies=[Depends(require_admin)])
def kg_stop_entities_get():
    """Return the current stop entity list.

    Returns 200 with an empty list when the file does not exist.
    Returns 500 when the file exists but cannot be read.
    ``source_path`` is the file the list was read from: the persisted list, or
    the shipped one until the first edit creates it (LUM-922).
    """
    path = config.get_stop_entities_read_path()
    phrases: list[str] = []
    try:
        phrases = _read_stop_entity_file(path)
    except FileNotFoundError:
        pass  # file not yet created — return empty list
    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Stop entity file exists but could not be read: {exc}",
        ) from exc
    return {
        "phrases": sorted(phrases, key=str.lower),
        "count": len(phrases),
        "source_path": path,
    }


@router.post("/kg/stop-entities", dependencies=[Depends(require_admin)])
def kg_stop_entities_post(body: StopEntityRequest):
    """Add or remove a phrase from the stop entity list.

    Writes atomically via temp file + os.replace().

    Read-modify-write without a lock: two admins adding at the same moment can
    lose one phrase (last write wins).
    """
    action = (body.action or "").strip().lower()
    if action not in ("add", "remove"):
        raise HTTPException(status_code=400, detail="action must be 'add' or 'remove'")

    phrase = body.phrase.strip() if body.phrase else ""
    if not phrase:
        raise HTTPException(status_code=400, detail="phrase must not be empty")
    if len(phrase) > _STOP_ENTITY_MAX_PHRASE_LEN:
        raise HTTPException(
            status_code=400,
            detail=f"phrase must not exceed {_STOP_ENTITY_MAX_PHRASE_LEN} characters",
        )
    if "\n" in phrase or "\r" in phrase:
        raise HTTPException(status_code=400, detail="phrase must not contain newlines")
    if any(ord(c) < 32 for c in phrase):
        raise HTTPException(status_code=400, detail="phrase must not contain control characters")

    # Read the effective list (the shipped one until the persisted file exists),
    # write the persisted one (LUM-922).
    path = config.get_stop_entities_path()

    # Load current phrases (empty if file missing)
    current: list[str] = []
    try:
        current = _read_stop_entity_file(config.get_stop_entities_read_path())
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not read stop entity file: {exc}"
        ) from exc

    lower_current = [p.lower() for p in current]

    if action == "add":
        if phrase.lower() in lower_current:
            raise HTTPException(status_code=400, detail="phrase already in list")
        current.append(phrase)
    else:  # remove
        if phrase.lower() not in lower_current:
            raise HTTPException(status_code=400, detail="phrase not found")
        current = [p for p in current if p.lower() != phrase.lower()]

    try:
        _write_stop_entity_file_atomic(path, current)
    except OSError as exc:
        raise HTTPException(
            status_code=500, detail=f"Could not write stop entity file: {exc}"
        ) from exc

    config.invalidate_settings_cache()
    return {"status": "ok", "count": len(current)}


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------


_LEGACY_PERMISSIONS_DEPRECATION_HEADERS = {
    "Deprecation": "true",
    # The legacy alias has *no* per-connector path equivalent on the
    # successor — the new admin enumeration is /api/v1/admin/permissions
    # (cross-user) and the per-connector reads/writes live under
    # /api/v1/me/permissions/{connector} (caller's own) and
    # /api/v1/admin/users/{user_id}/permissions/{connector} (admin
    # on-behalf-of). The Link header points at the cross-user
    # successor that this GET is closest in shape to.
    "Link": '</api/v1/admin/permissions>; rel="successor-version"',
}


@router.get("/permissions", dependencies=[Depends(require_admin)])
def list_permissions(response: Response):
    """Legacy alias — kept for one release.

    Reframed (since plan ``per_user_connector_permissions``) as a
    cross-user enumeration. Replaced by
    ``GET /api/v1/admin/permissions``; slated for ``410 Gone`` in
    release N+1. Adds the ``Deprecation`` and ``Link`` advisory
    headers so the SPA + curl callers get visible migration breadcrumbs.
    """
    for k, v in _LEGACY_PERMISSIONS_DEPRECATION_HEADERS.items():
        response.headers[k] = v
    _log.warning("legacy_get_permissions_used")
    return get_all_permissions()


@router.put("/permissions/{connector}", dependencies=[Depends(require_admin)])
def update_permission(
    connector: str,
    body: PermissionUpdate,
    request: Request,
    response: Response,
):
    """Legacy alias — kept for one release.

    Per plan ``per_user_connector_permissions``, this writes the
    *calling admin's own* per-user row (the surface predates the
    per-user lift; collapsing it onto the caller is the least-surprising
    behaviour for existing scripts that still target this path). Slated
    for ``410 Gone`` in release N+1. Successor: ``PUT
    /api/v1/me/permissions/{connector}``. Lenient-case ``mode``
    (``do``/``ASK``/``Ask``) is preserved on this surface; the v1
    surface locks canonical uppercase only.
    """
    caller = get_user(request)
    response.headers["Deprecation"] = "true"
    response.headers["Link"] = f'</api/v1/me/permissions/{connector}>; rel="successor-version"'
    if body.mode.upper() == "DO" and permission_connectors.do_mode_refused(connector):
        raise HTTPException(status_code=403, detail={"error": "hard_limited_connector"})
    try:
        set_connector_mode(
            user_id=caller.user_id,
            connector=connector,
            mode=body.mode.upper(),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    _log.warning(
        "legacy_put_permissions_used user_id=%s connector=%s",
        caller.user_id,
        connector,
    )
    return {"connector": connector, "mode": body.mode.upper()}


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


@router.get("/dashboard", dependencies=[Depends(require_admin)])
def dashboard():
    """Serve the read-only admin dashboard SPA."""
    if not _DASHBOARD_HTML.exists():
        raise HTTPException(
            status_code=404,
            detail="Dashboard not found. Check that orchestrator/dashboard/index.html exists.",
        )
    return FileResponse(_DASHBOARD_HTML, media_type="text/html")


# ---------------------------------------------------------------------------
# Settings (dashboard control center)
# ---------------------------------------------------------------------------


def _safe_get_setting(key: str, store) -> str | None:
    """get_setting with fallback to None on any DB error (e.g. missing table)."""
    try:
        return get_setting(key, store)
    except Exception:
        return None


def _safe_is_enabled(name: str) -> bool:
    """is_model_enabled with fallback to False on any unexpected error.

    Plan llm_provider_keys_per_user_migration Pass 3.11: under sign-in on it
    passes ``user_id=None`` so cloud models read off — the household
    ``models[].enabled`` field becomes "household toggle on" only, since "is
    this model enabled for the household as a whole" has no per-user-free
    answer when keys are user-scoped. LUM-928: under sign-in off it passes the
    single user ``"default"``, whose keys chat uses (``household_view_user_id``).
    """
    from services.llm_connector_map import household_view_user_id

    try:
        return config.is_model_enabled(name, user_id=household_view_user_id())
    except Exception:
        return False


def _compose_fields_for_paths(
    paths: list[str] | None,
    *,
    last_validation_ok: bool | None = None,
    last_override_written: bool | None = None,
) -> dict:
    """Build ingest_compose_* response fields for settings GET/PUT."""
    if not paths or len(paths) < 2:
        return {
            "ingest_compose_snippet": None,
            "ingest_compose_override_written": False,
            "ingest_compose_validation_ok": None,
        }
    snippet = render_operator_snippet(paths)
    o_path = override_path()
    written = last_override_written
    if written is None:
        written = o_path.is_file() and override_has_managed_binds(o_path.read_text())
    validation_ok = last_validation_ok
    return {
        "ingest_compose_snippet": snippet,
        "ingest_compose_override_written": bool(written),
        "ingest_compose_validation_ok": validation_ok,
    }


def _apply_compose_ingest_auto_tier(stored_paths: list[str]) -> tuple[bool, bool | None]:
    """Write override + chain COMPOSE_FILE when possible. Returns (written, validation_ok)."""
    if len(stored_paths) < 2:
        return False, None
    if not project_env_writable(_PROJECT_ENV_FILE):
        return False, None

    o_path = override_path()
    existing = o_path.read_text() if o_path.is_file() else None
    try:
        merged = merge_override_with_ingest_binds(existing, stored_paths)
    except Exception as exc:
        _log.warning("Could not merge compose override: %s", exc)
        return False, False

    expected_binds = len(stored_paths) - 1
    ok, err = validate_override_structure(merged, expected_bind_count=expected_binds)
    if not ok:
        _log.warning("Compose override structural validation failed: %s", err)
        return False, False

    try:
        o_path.write_text(merged)
    except OSError as exc:
        _log.warning("Could not write %s: %s", o_path, exc)
        return False, False

    if not _PROJECT_ENV_FILE.is_file():
        return True, True

    try:
        host_env.update(lambda text: chain_compose_file_in_env(text)[0], _PROJECT_ENV_FILE)
    except OSError as exc:
        _log.warning("Override written but COMPOSE_FILE chain failed: %s", exc)
        return True, True

    return True, True


def _shrink_compose_override() -> None:
    """D9/D15 — remove managed binds; delete empty override and unchain."""
    o_path = override_path()
    if not o_path.is_file():
        return
    existing = o_path.read_text()
    stripped = merge_override_with_ingest_binds(existing, [])
    if not stripped.strip():
        try:
            o_path.unlink(missing_ok=True)
        except OSError as exc:
            _log.warning("Could not remove empty override %s: %s", o_path, exc)
        if _PROJECT_ENV_FILE.is_file():
            try:
                host_env.update(
                    lambda text: unchain_compose_file_in_env(text)[0], _PROJECT_ENV_FILE
                )
            except OSError as exc:
                _log.warning("Could not unchain COMPOSE_FILE: %s", exc)
        return
    try:
        o_path.write_text(stripped)
    except OSError as exc:
        _log.warning("Could not update override after shrink: %s", exc)


def _get_settings_response(
    user: UserContext,
    *,
    compose_validation_ok: bool | None = None,
    compose_override_written: bool | None = None,
):
    store = config.get_metadata_store()
    all_models = config.get_all_models_config()
    effective_ingest_paths = config.get_effective_ingest_paths_host()
    pending_ingest_paths = config.get_pending_ingest_paths(store)
    restart_required = sorted(pending_ingest_paths or []) != sorted(effective_ingest_paths)

    # The household default (LUM-1061: one rule in services/default_model.py). A
    # stored model that is configured is returned even when it is not enabled for
    # "no user" (under sign-in AI keys are per person).
    from services.default_model import household_default_model

    default_model = household_default_model(all_models)

    # Plan llm_provider_keys_per_user_migration Pass 3.11: under
    # ``AUTH_ENABLED=true`` the household-wide "is this key set" view is
    # intentionally dropped (per the user instruction "drop that field
    # entirely in auth-on mode rather than repurpose it into cross-user
    # aggregate state"). Each user manages their own LLM keys via
    # ``/api/v1/me/connector-credentials/llm_<vendor>``; the dashboard
    # surfaces those in a per-user "My LLM keys" panel and an admin-side
    # "Connector credentials" panel under Users. Auth-off keeps the legacy
    # global status field so single-user installs are unchanged.
    api_key_status: dict[str, str] | None
    if auth_enabled():
        api_key_status = None
    else:
        from services.credential_tiers import SERVING_TIERS
        from services.llm_connector_map import household_view_user_id
        from services.llm_connector_map import key_tier

        api_key_envs = set()
        for cfg in all_models.values():
            env_key = cfg.get("api_key_env")
            if env_key:
                api_key_envs.add(env_key)

        # LUM-928: the key walk chat uses (the single sign-in-off user's tiers,
        # then env), the same one ``models[].enabled`` reads. Not app_settings.
        view_user = household_view_user_id()
        api_key_status = {}
        for env_key in sorted(api_key_envs):
            served = key_tier(view_user, env_key) in SERVING_TIERS
            api_key_status[env_key] = "set" if served else "not_set"

    # Build per-model info including optional toggle state
    models = []
    optional_models: dict[str, bool] = {}
    for name, cfg in all_models.items():
        is_optional = bool(cfg.get("optional", False))
        enabled = _safe_is_enabled(name)
        entry: dict = {
            "name": name,
            "label": name.replace("-", " ").title(),
            "is_local": config.is_local_config(cfg),
            "api_key_env": cfg.get("api_key_env"),
            "optional": is_optional,
            "enabled": enabled,
        }
        models.append(entry)
        if is_optional:
            optional_models[name] = _safe_get_setting(f"optional_{name}", store) == "true"

    reranker_backend = os.environ.get("RERANKER_BACKEND", "none")
    reranker_backend_live = reranker_backend.strip().lower()
    pending_reranker = _safe_get_setting("reranker_enabled", store)
    if pending_reranker is not None:
        reranker_enabled = pending_reranker.strip().lower() in ("true", "1", "yes")
    else:
        reranker_enabled = _reranker_backend_active(reranker_backend_live)
    reranker_pending_restart = _reranker_backend_active(reranker_backend_live) != reranker_enabled

    response: dict = {
        "ingest_paths": effective_ingest_paths,
        "pending_ingest_paths": pending_ingest_paths,
        "restart_required": restart_required,
        # LUM-834 chunk B — this now reports FALSE for a stored-but-DISABLED
        # paperless credential, because `get_payload` carries `AND enabled`.
        #
        # That is the intended reading here and not an oversight: this flag
        # feeds an operator screen asking "can paperless ingest run?", and for
        # a switched-off connector the answer is no. It deliberately differs
        # from the connectors card, which distinguishes the two states
        # ("Configured (untested) · Off") because a user needs to know their
        # credential is still stored. Named so the next reader does not
        # "fix" one of the two surfaces into agreeing with the other.
        "paperless_configured": bool(connector_credentials.get_payload(user.user_id, PAPERLESS)),
        "models": models,
        "default_model": default_model,
        "optional_models": optional_models,
        "pending_prune": _safe_get_setting("pending_prune", store) == "true",
        "reranker_enabled": reranker_enabled,
        "reranker_backend_live": reranker_backend_live,
        "reranker_pending_restart": reranker_pending_restart,
    }
    if api_key_status is not None:
        response["api_key_status"] = api_key_status

    from services.privacy_mode import get_instance_privacy_settings

    response.update(get_instance_privacy_settings())

    display_paths = (
        pending_ingest_paths if pending_ingest_paths is not None else effective_ingest_paths
    )
    response.update(
        _compose_fields_for_paths(
            display_paths,
            last_validation_ok=compose_validation_ok,
            last_override_written=compose_override_written,
        )
    )
    return response


def _check_legacy_api_keys(
    api_keys: dict[str, str] | None, known_api_keys: set[str]
) -> list[tuple[str, str]]:
    """Validate the legacy dashboard's ``api_keys``; return the keys to write.

    Plan llm_provider_keys_per_user_migration Pass 3.11: refused with sign-in
    on — each user writes their own key via
    ``/api/v1/me/connector-credentials/llm_<vendor>`` (admins may write on
    behalf at the matching admin route). LUM-928: with sign-in off the keys go
    to the encrypted system tier, never to ``app_settings``; a blank value
    deletes the system key (the old "empty clears the key" meaning). An empty
    ``api_keys: {}`` body is a no-op in both modes. Names not in ``models.yaml``
    are ignored, as before. Everything that can refuse the request is checked
    here, before any side effect: a name with no ``llm_*`` connector (422) and a
    missing credential key (503).
    """
    if not api_keys:
        return []
    if auth_enabled():
        raise HTTPException(
            status_code=422,
            detail={
                "code": "legacy_global_api_keys_disabled",
                "message": (
                    "Global LLM API keys are disabled when AUTH_ENABLED=true. "
                    "Each user manages their own keys at "
                    "/api/v1/me/connector-credentials/llm_<vendor>; admins may "
                    "write on behalf at "
                    "/api/v1/admin/users/{user_id}/connector-credentials/llm_<vendor>. "
                    "See docs/connect-and-verify.md."
                ),
            },
        )
    from services._credential_internals import _get_multifernet
    from services.connector_credentials import CredentialUnavailable
    from services.llm_connector_map import connector_for_api_key_env

    pending = [(k, v) for k, v in api_keys.items() if k in known_api_keys]
    for k, _v in pending:
        if connector_for_api_key_env(k) is None:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "api_key_env_unmapped",
                    "api_key_env": k,
                    "message": (
                        f"{k} cannot be saved here: Lumogis has no encrypted store for "
                        f"this vendor's key. Set {k} in .env instead."
                    ),
                },
            )
    if any(v.strip() for _k, v in pending):
        try:
            _get_multifernet()
        except CredentialUnavailable as exc:
            raise HTTPException(status_code=503, detail={"code": "credential_unavailable"}) from exc
    return pending


def _write_legacy_api_keys(pending: list[tuple[str, str]], user: UserContext) -> bool:
    """Write keys checked by :func:`_check_legacy_api_keys`; True if any were.

    One at a time: there is no transaction across the tier service, so an
    unexpected error on a later key leaves the earlier ones saved.
    """
    from services.connector_credentials import CredentialUnavailable

    from services import llm_key_migration

    for k, v in pending:
        try:
            llm_key_migration.save_legacy_llm_key(k, v, actor=f"admin:{user.user_id}")
        except CredentialUnavailable as exc:
            raise HTTPException(status_code=503, detail={"code": "credential_unavailable"}) from exc
    return bool(pending)


@router.get("/settings", dependencies=[Depends(require_admin)])
def get_settings(user: UserContext = Depends(get_user)):
    """Return current settings for the dashboard (ingest paths, API key status, models)."""
    return _get_settings_response(user)


@router.put("/settings", dependencies=[Depends(require_admin)])
def update_settings(body: SettingsUpdate, user: UserContext = Depends(get_user)):
    """Update settings; API key changes take effect immediately; root path requires restart."""
    store = config.get_metadata_store()
    all_models = config.get_all_models_config()
    model_names = list(all_models.keys())
    known_api_keys = set()
    for cfg in all_models.values():
        if cfg.get("api_key_env"):
            known_api_keys.add(cfg["api_key_env"])

    # LUM-928: LLM keys are checked before any side effect (a 422 or a 503 here
    # applies nothing) and written after the rest of the body has been
    # validated, just before the other settings are stored.
    pending_keys = _check_legacy_api_keys(body.api_keys, known_api_keys)

    updates = {}
    compose_validation_ok: bool | None = None
    compose_override_written: bool | None = None
    if body.ingest_paths is not None:
        if not body.ingest_paths:
            pass  # empty list: ignore — do not clear store or .env by mistake
        else:
            stored_paths: list[str] = []
            for idx, raw_path in enumerate(body.ingest_paths):
                try:
                    config.validate_ingest_path_entry(raw_path, index=idx)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                stored_paths.append(raw_path.strip())

            updates["ingest_paths"] = json.dumps(stored_paths)
            host_paths, container_paths = config.build_ingest_paths_env_lists(stored_paths)
            _write_ingest_paths_env(host_paths, container_paths)

            if len(stored_paths) >= 2:
                compose_override_written, compose_validation_ok = _apply_compose_ingest_auto_tier(
                    stored_paths
                )
            else:
                _shrink_compose_override()
                compose_override_written = False
                compose_validation_ok = None
    if body.default_model is not None:
        # LUM-878: chat "Auto" is accepted by name (it is not a configured model).
        if body.default_model not in model_names and body.default_model != "auto":
            raise HTTPException(
                status_code=400,
                detail=f"Unknown model '{body.default_model}'. Available: {model_names}",
            )
        updates["default_model"] = body.default_model
    if body.optional_models is not None:
        optional_names = {n for n, cfg in all_models.items() if cfg.get("optional")}
        for name, enabled in body.optional_models.items():
            if name not in optional_names:
                continue
            updates[f"optional_{name}"] = "true" if enabled else "false"

    if body.reranker_enabled is not None:
        new_val = "bge" if body.reranker_enabled else "none"
        updates["reranker_enabled"] = "true" if body.reranker_enabled else "false"
        if _PROJECT_ENV_FILE.is_file():
            try:
                host_env.update(
                    lambda text: host_env.rewrite_key(text, "RERANKER_BACKEND", new_val),
                    _PROJECT_ENV_FILE,
                )
                _log.info("Updated RERANKER_BACKEND in /project/.env to %s", new_val)
            except Exception as exc:
                _log.warning("Could not write RERANKER_BACKEND to /project/.env: %s", exc)

    if body.privacy_mode is not None:
        from services.privacy_mode import household_level_updates

        updates.update(household_level_updates(body.privacy_mode))

    keys_changed = _write_legacy_api_keys(pending_keys, user)
    if updates:
        put_settings(store, updates)
    if updates or keys_changed:
        config.invalidate_llm_cache()
        _sync_librechat_config()

    return _get_settings_response(
        user,
        compose_validation_ok=compose_validation_ok,
        compose_override_written=compose_override_written,
    )


def _write_ingest_paths_env(host_paths: list[str], container_paths: list[str]) -> None:
    """Persist FILESYSTEM_ROOT, INGEST_PATHS_HOST, and INGEST_PATHS to /project/.env.

    Gated on ``project_env_writable`` — the same gate ``_apply_compose_ingest_auto_tier``
    honours. Without it the two halves of one response disagree: the caller is told
    ``ingest_compose_override_written: False`` and handed a snippet to apply by hand,
    having already had three keys rewritten underneath it. A deployment that declares
    its project tree read-only means it for the whole tree, not just the override.
    """
    if not host_paths or not _PROJECT_ENV_FILE.is_file():
        return
    if not project_env_writable(_PROJECT_ENV_FILE):
        _log.info("Project .env not writable; returning ingest snippet instead of writing")
        return
    if any(config.ingest_path_env_problem(p, index=i) for i, p in enumerate(host_paths)):
        # Do not log the path: it is admin-chosen and may embed a ${SECRET} reference.
        _log.warning(
            "Not writing ingest paths to /project/.env: a stored path has a refused "
            "character or shape (LUM-1019)"
        )
        return
    try:

        def apply(content: str) -> str:
            content = host_env.rewrite_key(
                content, "FILESYSTEM_ROOT", env_root_value(host_paths[0])
            )
            content = host_env.rewrite_key(content, "INGEST_PATHS_HOST", json.dumps(host_paths))
            return host_env.rewrite_key(content, "INGEST_PATHS", json.dumps(container_paths))

        host_env.update(apply, _PROJECT_ENV_FILE)
        _log.info(
            "Updated ingest path env keys in /project/.env (host=%s container=%s)",
            host_paths,
            container_paths,
        )
    except Exception as exc:
        # A writer refusal lands here as a warning and PUT still answers 200; the
        # user-facing gate is config.validate_ingest_path_entry, which runs before
        # anything is stored and applies the writer's own predicate
        # (host_env.value_problem) to the translated value (LUM-1019).
        _log.warning("Could not write ingest paths to /project/.env: %s", exc)


# ---------------------------------------------------------------------------
# LibreChat config sync
# ---------------------------------------------------------------------------


def _sync_librechat_config() -> None:
    """Regenerate librechat.yaml and restart LibreChat, when it runs (LUM-1002)."""
    from librechat_config import sync_librechat

    sync_librechat("model list changed")


# ---------------------------------------------------------------------------
# Restart (delegates to stack-control sidecar)
# ---------------------------------------------------------------------------


@router.post("/settings/restart", dependencies=[Depends(require_admin)])
def restart_stack():
    """Trigger a stack restart via the stack-control sidecar.

    Always uses `compose up --force-recreate` (not `restart`) so the
    orchestrator container reloads `.env` — required after any host.env
    write (e.g. toggling the BGE reranker or changing filesystem root).

    Only the orchestrator is recreated. LibreChat is excluded because it does
    not read the vars written by this endpoint. The response may never arrive
    because this process is killed mid-request as its container is recreated.
    """
    import httpx as _httpx

    store = config.get_metadata_store()
    pending_paths = config.get_pending_ingest_paths(store)
    effective_host_paths = config.get_effective_ingest_paths_host()
    root_changing = bool(
        pending_paths is not None and sorted(pending_paths) != sorted(effective_host_paths)
    )

    if root_changing and pending_paths:
        # This guards a row that was stored but never written (.env not writable at
        # PUT time, or a legacy filesystem_root row). It does not remediate a pre-fix
        # install: that PUT already wrote its value into .env, and this restart
        # applies it (LUM-1019).
        if any(config.ingest_path_env_problem(p, index=i) for i, p in enumerate(pending_paths)):
            _log.warning(
                "Restart: stored ingest paths have a refused character or shape; "
                ".env not updated (LUM-1019)"
            )
        else:
            host_paths, container_paths = config.build_ingest_paths_env_lists(pending_paths)
            _write_ingest_paths_env(host_paths, container_paths)
            put_settings(store, {"pending_prune": "true"})

    # Always recreate (not `compose restart`) so env_file — e.g. RERANKER_BACKEND — is re-read.
    # Only orchestrator: LibreChat doesn't read RERANKER_BACKEND or other settings-written vars.
    sc_payload: dict = {"recreate": True, "services": ["orchestrator"]}

    try:
        r = stack_control.post("/restart", json=sc_payload, timeout=120.0)
        r.raise_for_status()
    except _httpx.HTTPStatusError as exc:
        detail = f"stack-control HTTP {exc.response.status_code}"
        try:
            body = exc.response.json()
            if isinstance(body, dict):
                d = body.get("detail")
                if isinstance(d, str):
                    detail = d
                elif isinstance(d, list) and d:
                    detail = str(d[0]) if len(d) == 1 else str(d)
        except Exception:
            pass
        raise HTTPException(status_code=502, detail=detail)
    except Exception:
        # Orchestrator is always being recreated — the container will be killed mid-request,
        # dropping the connection to stack-control. Swallow the resulting network error;
        # the restart succeeded if stack-control accepted the command.
        pass
    return {"status": "restarting", "root_changed": root_changing}


@router.get("/settings/root-preview", dependencies=[Depends(require_admin)])
def root_preview(new_root: str):
    """Return the number of indexed files that would become stale if the root changes."""
    store = config.get_metadata_store()
    current_host_root = os.environ.get("FILESYSTEM_ROOT_HOST", "")
    row = store.fetch_one("SELECT COUNT(*) AS n FROM file_index")
    total = int(row["n"]) if row else 0
    changing = bool(current_host_root and new_root.strip() != current_host_root.strip())
    return {
        "new_root": new_root,
        "current_root": current_host_root,
        "root_changing": changing,
        "stale_files": total if changing else 0,
    }


@router.post("/settings/prune", dependencies=[Depends(require_admin)])
def prune_index():
    """Remove stale index entries whose files no longer exist on disk.

    Called after the orchestrator container is recreated with a new /data
    mount. Deletes Qdrant vectors and Postgres rows for files that are
    no longer accessible, then clears the pending_prune flag.

    LUM-970: refuses (409) while a data folder is not mounted or a library root is
    empty. With a lost mount every row's file is "gone", so this would remove the
    household's whole index in one call. It proceeds only on a positive all-ok
    answer; a failed folder check counts as a refusal. ``pending_prune`` stays set,
    so the dashboard retries after the folder is back.
    """
    from services import data_folders
    from services import external_document_index

    folder_items, folder_warnings = data_folders.live_status()
    problem_codes = {"data_folder_problem", "library_folder_missing"}
    if (
        not folder_items
        or any(i.status != "ok" for i in folder_items)
        or any(w.code in problem_codes for w in folder_warnings)
    ):
        _log.warning("settings/prune refused: a data folder is not ok or not checkable")
        return JSONResponse(
            status_code=409,
            content={
                "error": "data_folder_problem",
                "message": (
                    "A data folder is missing or not mounted. Mount it and try again; "
                    "nothing was removed."
                ),
            },
        )
    store = config.get_metadata_store()
    vs = config.get_vector_store()
    rows = store.fetch_all("SELECT file_path, chunk_count FROM file_index")
    # Paperless, mail and imported documents never had a file here.
    stale = [
        r
        for r in rows
        if not external_document_index.is_external_path(r["file_path"])
        and not r["file_path"].startswith(external_document_index.IMPORTED_SCHEME)
        and not Path(r["file_path"]).exists()
    ]
    pruned_chunks = 0
    for row in stale:
        vs.delete_where(
            "documents",
            {"must": [{"key": "file_path", "match": {"value": row["file_path"]}}]},
        )
        store.execute(
            "DELETE FROM file_index WHERE file_path = %s",
            (row["file_path"],),
        )
        pruned_chunks += row["chunk_count"] or 0
    put_settings(store, {"pending_prune": "", "ingest_paths": ""})
    return {"pruned_files": len(stale), "pruned_chunks": pruned_chunks}


# ---------------------------------------------------------------------------
# Ollama catalog + pull
# ---------------------------------------------------------------------------


class OllamaPullRequest(BaseModel):
    name: str


@router.get("/settings/ollama-discovery", dependencies=[Depends(require_admin)])
def ollama_discovery(user: UserContext = Depends(require_admin)):
    """Return local Ollama models and the public catalog for the dashboard."""
    return admin_ollama_svc.build_ollama_discovery(user.user_id)


@router.post("/settings/ollama-pull", dependencies=[Depends(require_admin)])
def ollama_pull(request: Request, body: OllamaPullRequest):
    """Trigger a pull for a specific Ollama model name."""
    return admin_ollama_svc.sync_pull_model(body.name, request.app.state)


def _validate_ollama_model_name(name: str) -> str:
    return admin_ollama_svc.validate_model_name(name)


@router.post(
    "/settings/ollama-pull/async",
    status_code=202,
    dependencies=[Depends(require_admin)],
)
def ollama_pull_async(
    request: Request,
    body: OllamaPullRequest,
    background_tasks: BackgroundTasks,
):
    """Start an async Ollama pull; poll job status for progress (LUM-449)."""
    name = _validate_ollama_model_name(body.name)
    try:
        job_id = create_job(name)
    except JobAlreadyRunning:
        raise HTTPException(status_code=409, detail="ollama pull already in progress") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not create pull job: {exc}") from exc

    background_tasks.add_task(run_pull_job, job_id, request.app.state)
    return JSONResponse(status_code=202, content={"status": "started", "job_id": job_id})


@router.get(
    "/settings/ollama-pull/jobs/active",
    dependencies=[Depends(require_admin)],
)
def ollama_pull_job_active():
    """Return the latest pending or running pull job, if any."""
    row = get_active_job()
    if row is None:
        return {"job": None}
    return {"job": job_to_response(row)}


@router.get(
    "/settings/ollama-pull/jobs/{job_id}",
    dependencies=[Depends(require_admin)],
)
def ollama_pull_job_get(job_id: str):
    """Poll async Ollama pull job status."""
    row = get_job(job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Unknown pull job.")
    return job_to_response(row)


def _browse_root_info() -> tuple[Path, str, str | None]:
    """Return (container_root, virtual_root_path, platform_note).

    Inspects the /host mount and HOST_OS env var (injected by the
    docker-compose.override.yml platform override) to build the
    correct virtual filesystem view per platform:

      Linux  → /host maps to real host root  → virtual root "/"
      macOS  → /host/Users, /host/Volumes    → virtual root "/"
               (docker-compose mounts macOS /Users → /host/Users)
      Windows→ /host/c, /host/d, …          → virtual root "/"
    """
    host_dir = Path("/host")
    host_os = os.environ.get("HOST_OS", "").lower()

    if not host_dir.is_dir():
        # No /host mount at all — fallback to the indexed data folder
        data = Path(config.get_effective_ingest_paths()[0]).resolve()
        note = (
            "Folder browser is limited to your indexed root. "
            "Copy docker-compose.override.yml.<os> to docker-compose.override.yml "
            "and restart to enable full filesystem browsing."
        )
        return data, "/", note

    # Linux: /host IS the host root; expose it directly as "/"
    if host_os == "linux" or (host_os == "" and (host_dir / "etc").is_dir()):
        return host_dir, "/", None

    # macOS: /host/Users and /host/Volumes are individually mounted.
    # We expose /host itself as "/" but only its real mounted children.
    if host_os == "macos" or (host_dir / "Users").is_dir():
        return host_dir, "/", None

    # Windows: drives appear as /host/c, /host/d, …
    if host_os == "windows" or any((host_dir / d).is_dir() for d in ("c", "d", "e")):
        return host_dir, "/", None

    # /host exists but nothing useful is under it
    data = Path(config.get_effective_ingest_paths()[0]).resolve()
    note = (
        "Host filesystem mount is empty. "
        "Copy docker-compose.override.yml.<os> to docker-compose.override.yml "
        "for your platform and restart."
    )
    return data, "/", note


@router.get("/browse", dependencies=[Depends(require_admin)])
def browse_directories(path: str = "/"):
    """List immediate subdirectories at an absolute path.

    Automatically adapts to Linux / macOS / Windows depending on what
    docker-compose.override.yml (generated by 'make setup') has mounted.
    """
    container_root, _vroot, platform_note = _browse_root_info()

    safe_path = path.lstrip("/") if path not in ("", "/") else ""
    try:
        target = (container_root / safe_path).resolve()
        target.relative_to(container_root)
    except (ValueError, Exception):
        target = container_root

    if not target.is_dir():
        target = container_root

    try:
        children = sorted(
            [d.name for d in target.iterdir() if d.is_dir() and not d.name.startswith(".")],
            key=str.lower,
        )
    except PermissionError:
        children = []

    try:
        rel = str(target.relative_to(container_root))
        host_path = "/" + rel if rel != "." else "/"
    except ValueError:
        host_path = "/"

    parent = str(Path(host_path).parent) if host_path != "/" else None

    return {
        "path": host_path,
        "children": children,
        "is_root": host_path == "/",
        "parent": parent,
        "host_available": platform_note is None,
        "platform_note": platform_note,
    }


class MkdirRequest(BaseModel):
    path: str  # absolute host path to create


@router.post("/browse/mkdir", dependencies=[Depends(require_admin)])
def browse_mkdir(body: MkdirRequest):
    """Create a new directory at an absolute virtual path.

    Maps the virtual path back through the same root as the browse endpoint,
    then validates against an OS-appropriate allowlist before touching disk.
    """
    host_os = os.environ.get("HOST_OS", "linux").lower()

    # Allowed virtual prefixes per OS (these are paths as seen by the browser,
    # i.e. relative to the container_root returned by _browse_root_info).
    if host_os == "macos":
        _ALLOWED_PREFIXES = ("/Users", "/Volumes")
    elif host_os == "windows":
        _ALLOWED_PREFIXES = (
            "/c/Users",
            "/d/Users",
            "/c/tmp",
            "/d/tmp",
            "/c/Projects",
            "/c/Work",
            "/c/Dev",
        )
    else:
        # Linux — same list as before
        _ALLOWED_PREFIXES = (
            "/home",
            "/mnt",
            "/media",
            "/tmp",
            "/root",
            "/run/user",
            "/srv",
            "/opt",
            "/data",
        )

    container_root, _vroot, _note = _browse_root_info()

    raw = body.path.strip()
    if not raw or not raw.startswith("/"):
        raise HTTPException(status_code=400, detail="Path must be absolute.")

    normalised = str(Path(raw))  # collapse double slashes etc.
    if not any(normalised == p or normalised.startswith(p + "/") for p in _ALLOWED_PREFIXES):
        raise HTTPException(
            status_code=403,
            detail=f"Folder creation is only allowed under: {', '.join(_ALLOWED_PREFIXES)}",
        )

    target = (container_root / normalised.lstrip("/")).resolve()
    try:
        target.relative_to(container_root)
    except ValueError:
        raise HTTPException(status_code=400, detail="Path escapes the host root.")

    if target.exists():
        raise HTTPException(status_code=409, detail="Folder already exists.")

    try:
        target.mkdir(parents=True, exist_ok=False)
    except PermissionError:
        raise HTTPException(status_code=403, detail="Permission denied by the OS.")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    return {"created": normalised}


@router.post("/settings/ollama-delete", dependencies=[Depends(require_admin)])
def ollama_delete(body: OllamaPullRequest, user: UserContext = Depends(require_admin)):
    """Remove a locally pulled Ollama model."""
    return admin_ollama_svc.delete_model(body.name, actor_user_id=user.user_id)


# ---------------------------------------------------------------------------
# Status + Health
# ---------------------------------------------------------------------------


def _check_service(name: str, check_fn) -> str:
    try:
        return "ok" if check_fn() else "unreachable"
    except Exception:
        return "unreachable"


@router.get("/")
def status_page(request: Request):
    """System status: confirms the orchestrator is running and backends are healthy.

    The `capability_services` section reports out-of-process capability
    services discovered via CAPABILITY_SERVICE_URLS (Area 2). Per the
    ecosystem-plumbing contract, capability service health is informational
    only — it never flips Core's `status` field to "degraded".
    """
    vs = config.get_vector_store()
    meta = config.get_metadata_store()
    embedder = config.get_embedder()

    services = {
        "qdrant": _check_service("qdrant", vs.ping),
        "postgres": _check_service("postgres", meta.ping),
        "embedder": _check_service("embedder", embedder.ping),
    }

    capability_services: dict[str, dict] = {}
    try:
        registry = config.get_capability_registry()
        for svc in registry.all_services():
            capability_services[svc.manifest.id] = {
                "healthy": svc.healthy,
                "version": svc.manifest.version,
                "tools_available": len(svc.manifest.tools),
                "last_seen_healthy": (
                    svc.last_seen_healthy.isoformat() if svc.last_seen_healthy else None
                ),
            }
    except Exception:
        _log.warning("status_page: capability registry read failed", exc_info=True)

    docs_indexed = 0
    sessions_stored = 0
    entities_known = 0
    try:
        docs_indexed = vs.count("documents")
    except Exception:
        pass
    try:
        sessions_stored = vs.count("conversations")
    except Exception:
        pass
    try:
        row = meta.fetch_one("SELECT count(*) as cnt FROM entities")
        entities_known = row["cnt"] if row else 0
    except Exception:
        pass

    all_ok = all(s == "ok" for s in services.values())

    # Use app.state as the single source of truth — set at startup and by post-pull init.
    # Do not re-call embedder.ping() here to avoid latency and divergence.
    embedding_ready = getattr(request.app.state, "embedding_ready", False)

    links: dict = {"api_docs": "http://localhost:8000/docs"}
    extra_links_raw = os.environ.get("STATUS_LINKS", "")
    for pair in extra_links_raw.split(","):
        pair = pair.strip()
        if "=" in pair:
            k, _, v = pair.partition("=")
            links[k.strip()] = v.strip()

    # First-run detection: no data ingested AND no API keys configured.
    # The dashboard uses this to auto-open the Settings tab on first visit.
    no_data = docs_indexed == 0 and sessions_stored == 0 and entities_known == 0
    try:
        api_key_status = _get_settings_response(UserContext()).get("api_key_status", {})
        api_keys_set = any(v == "set" for v in api_key_status.values())
    except Exception:
        api_keys_set = False
    setup_needed = no_data and not api_keys_set

    # MCP server status (Area 4) — surfaced here so the dashboard can show
    # endpoint URL + auth state without needing a dedicated endpoint.
    # `mcp_enabled` reflects whether AI apps can connect (the mcp package is
    # installed and LUMOGIS_MCP_ENABLED is on); `mcp_auth_required` reflects
    # whether MCP_AUTH_TOKEN is set (i.e. whether external clients must
    # present a Bearer token on /mcp/* requests).
    try:
        import mcp_server as _mcp_server

        mcp_enabled = _mcp_server.is_serving()
    except Exception:
        mcp_enabled = False
    mcp_auth_required = bool(os.environ.get("MCP_AUTH_TOKEN", "").strip())

    return {
        "status": "healthy" if all_ok else "degraded",
        "embedding_model_ready": embedding_ready,
        "documents_indexed": docs_indexed,
        "sessions_stored": sessions_stored,
        "entities_known": entities_known,
        "services": services,
        "capability_services": capability_services,
        "mcp_enabled": mcp_enabled,
        "mcp_auth_required": mcp_auth_required,
        "links": links,
        "setup_needed": setup_needed,
    }


@router.get("/health")
def health():
    """Detailed health check for all services and data stores.

    Returns 503 if Postgres is unreachable so the dashboard restart-poll and
    Docker healthcheck both correctly treat a degraded DB as unhealthy.
    Returns accurate doc/entity/file counts so the caller can detect drift
    (e.g. Qdrant doc count vs file_index row count mismatch > 5 %).
    """
    from fastapi.responses import JSONResponse

    vs = config.get_vector_store()
    meta = config.get_metadata_store()

    postgres_ok = meta.ping()

    qdrant_doc_count = 0
    try:
        qdrant_doc_count = vs.count("documents")
    except Exception:
        pass

    file_index_count = 0
    total_chunks = 0
    last_ingest: str | None = None
    try:
        row = meta.fetch_one(
            "SELECT COUNT(*) AS cnt, SUM(chunk_count) AS chunks, "
            "MAX(updated_at) AS last_ingest FROM file_index"
        )
        if row:
            file_index_count = row["cnt"] or 0
            total_chunks = row["chunks"] or 0
            last_ingest = row["last_ingest"].isoformat() if row["last_ingest"] else None
    except Exception:
        pass

    entity_count = 0
    try:
        row = meta.fetch_one("SELECT COUNT(*) AS cnt FROM entities")
        entity_count = row["cnt"] if row else 0
    except Exception:
        pass

    # Count failed actions as a proxy for recent errors.
    error_count = 0
    try:
        row = meta.fetch_one("SELECT COUNT(*) AS cnt FROM action_log WHERE allowed = FALSE")
        error_count = row["cnt"] if row else 0
    except Exception:
        pass

    # Drift: Qdrant points vs indexed file chunks (warn if > 5 %).
    chunk_drift_pct: float | None = None
    if total_chunks > 0:
        chunk_drift_pct = round(abs(qdrant_doc_count - total_chunks) / total_chunks * 100, 1)

    capability_summary = {"registered": 0, "healthy": 0}
    try:
        registered = config.get_capability_registry().all_services()
        capability_summary = {
            "registered": len(registered),
            "healthy": sum(1 for s in registered if s.healthy),
        }
    except Exception:
        _log.warning("/health: capability registry read failed", exc_info=True)

    body = {
        "qdrant_doc_count": qdrant_doc_count,
        "file_index_count": file_index_count,
        "total_chunks_indexed": total_chunks,
        "entity_count": entity_count,
        "last_ingest": last_ingest,
        "error_count": error_count,
        "chunk_drift_pct": chunk_drift_pct,
        "postgres_ok": postgres_ok,
        "capability_services": capability_summary,
    }
    status_code = 200 if postgres_ok else 503
    return JSONResponse(content=body, status_code=status_code)


# ---------------------------------------------------------------------------
# Graph Health
# ---------------------------------------------------------------------------


@router.get("/graph/health")
def graph_health():
    """Six KG quality metrics sourced exclusively from Postgres.

    Never queries FalkorDB — metrics are always available even when the graph
    store is down.  Returns 503 if Postgres itself is unreachable (consistent
    with the /health endpoint behaviour).

    Individual metric failures return 0/null for that field only; they do not
    fail the entire response.
    """
    from fastapi.responses import JSONResponse

    meta = config.get_metadata_store()
    if not meta.ping():
        return JSONResponse(
            content={"error": "Postgres unreachable"},
            status_code=503,
        )

    # LUM-985: still "default" only; household-wide counts are not in scope (see LUM-985 closure)
    user_id = "default"

    # ── duplicate_candidate_count ────────────────────────────────────────────
    duplicate_candidate_count = 0
    try:
        # ADMIN-BYPASS: /admin/graph/health is an admin god-mode KG quality
        # dashboard (plan §2.8); reads global review_queue counts, not a
        # user-facing memory surface.
        row = meta.fetch_one(
            "SELECT COUNT(*) AS cnt FROM review_queue WHERE user_id = %s",
            (user_id,),
        )
        duplicate_candidate_count = int(row["cnt"]) if row else 0
    except Exception:
        _log.warning("graph_health: duplicate_candidate_count query failed", exc_info=True)

    # ── orphan_entity_pct ────────────────────────────────────────────────────
    orphan_entity_pct = 0.0
    try:
        # ADMIN-BYPASS: /admin/graph/health KG quality metric (plan §2.8).
        row = meta.fetch_one(
            "SELECT "
            "  COUNT(*) FILTER (WHERE entity_id NOT IN ("
            "    SELECT DISTINCT source_id FROM entity_relations"
            "  )) * 100.0 / NULLIF(COUNT(*), 0) AS pct "
            "FROM entities "
            # ADMIN-BYPASS: see function-level tag — admin KG quality metric.
            "WHERE user_id = %s AND is_staged = FALSE",
            (user_id,),
        )
        if row and row.get("pct") is not None:
            orphan_entity_pct = round(float(row["pct"]), 2)
    except Exception:
        _log.warning("graph_health: orphan_entity_pct query failed", exc_info=True)

    # ── mean_entity_completeness ─────────────────────────────────────────────
    mean_entity_completeness = 0.0
    try:
        # ADMIN-BYPASS: /admin/graph/health KG quality metric (plan §2.8).
        row = meta.fetch_one(
            "SELECT AVG(extraction_quality) AS mean_quality "
            "FROM entities "
            "WHERE user_id = %s AND is_staged = FALSE AND extraction_quality IS NOT NULL",
            (user_id,),
        )
        if row and row.get("mean_quality") is not None:
            mean_entity_completeness = round(float(row["mean_quality"]), 4)
    except Exception:
        _log.warning("graph_health: mean_entity_completeness query failed", exc_info=True)

    # ── constraint_violation_counts ──────────────────────────────────────────
    constraint_violation_counts: dict[str, int] = {"CRITICAL": 0, "WARNING": 0, "INFO": 0}
    try:
        # ADMIN-BYPASS: /admin/graph/health KG quality metric (plan §2.8);
        # `constraint_violations` is in plan §2.10's excluded-from-scope list.
        rows = meta.fetch_all(
            "SELECT severity, COUNT(*) AS cnt "
            "FROM constraint_violations "
            "WHERE user_id = %s AND resolved_at IS NULL "
            "GROUP BY severity",
            (user_id,),
        )
        for row in rows:
            sev = row.get("severity", "")
            if sev in constraint_violation_counts:
                constraint_violation_counts[sev] = int(row["cnt"])
    except Exception:
        _log.warning("graph_health: constraint_violation_counts query failed", exc_info=True)

    # ── ingestion_quality_trend_7d ───────────────────────────────────────────
    ingestion_quality_trend_7d: float | None = None
    try:
        # ADMIN-BYPASS: /admin/graph/health KG quality metric (plan §2.8).
        row = meta.fetch_one(
            "SELECT AVG(extraction_quality) AS trend "
            "FROM entities "
            "WHERE user_id = %s "
            "  AND created_at >= NOW() - INTERVAL '7 days' "
            "  AND extraction_quality IS NOT NULL",
            (user_id,),
        )
        if row and row.get("trend") is not None:
            ingestion_quality_trend_7d = round(float(row["trend"]), 4)
    except Exception:
        _log.warning("graph_health: ingestion_quality_trend_7d query failed", exc_info=True)

    # ── temporal_freshness ───────────────────────────────────────────────────
    temporal_freshness: dict[str, int] = {"last_7d": 0, "8_30d": 0, "31_90d": 0, "90d_plus": 0}
    try:
        # ADMIN-BYPASS: /admin/graph/health KG quality metric (plan §2.8).
        row = meta.fetch_one(
            "SELECT "
            "  COUNT(*) FILTER (WHERE updated_at >= NOW() - INTERVAL '7 days') AS last_7d, "
            "  COUNT(*) FILTER (WHERE updated_at < NOW() - INTERVAL '7 days' "
            "                     AND updated_at >= NOW() - INTERVAL '30 days') AS d8_30, "
            "  COUNT(*) FILTER (WHERE updated_at < NOW() - INTERVAL '30 days' "
            "                     AND updated_at >= NOW() - INTERVAL '90 days') AS d31_90, "
            "  COUNT(*) FILTER (WHERE updated_at < NOW() - INTERVAL '90 days') AS d90_plus "
            "FROM entities "
            # ADMIN-BYPASS: see function-level tag — admin KG quality metric.
            "WHERE user_id = %s AND is_staged = FALSE",
            (user_id,),
        )
        if row:
            temporal_freshness = {
                "last_7d": int(row.get("last_7d") or 0),
                "8_30d": int(row.get("d8_30") or 0),
                "31_90d": int(row.get("d31_90") or 0),
                "90d_plus": int(row.get("d90_plus") or 0),
            }
    except Exception:
        _log.warning("graph_health: temporal_freshness query failed", exc_info=True)

    return {
        "duplicate_candidate_count": duplicate_candidate_count,
        "orphan_entity_pct": orphan_entity_pct,
        "mean_entity_completeness": mean_entity_completeness,
        "constraint_violation_counts": constraint_violation_counts,
        "ingestion_quality_trend_7d": ingestion_quality_trend_7d,
        "temporal_freshness": temporal_freshness,
    }


# ---------------------------------------------------------------------------
# Review queue
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Unified review queue  (GET /review-queue and GET /review-queue?source=all)
# ---------------------------------------------------------------------------

_REVIEW_QUEUE_ITEM_TYPES = {
    "ambiguous_entity",
    "staged_entity",
    "constraint_violation",
    "orphan_entity",
}
_REVIEW_QUEUE_ACTIONS = {"merge", "distinct", "promote", "discard", "suppress", "dismiss"}
_REVIEW_QUEUE_MAX_LIMIT = 100
_REVIEW_QUEUE_DEFAULT_LIMIT = 20

_ACTION_TABLE: dict[str, set] = {
    "ambiguous_entity": {"merge", "distinct"},
    "staged_entity": {"promote", "discard"},
    "constraint_violation": {"suppress"},
    "orphan_entity": {"dismiss"},
}


def _fetch_unified_queue(meta, admin_user_id: str, limit: int) -> list[dict]:
    """Fetch items from all four queue sources and return sorted by priority DESC.

    At most ``limit`` items. Places are shared (``_share_places``), so that one kind
    with many waiting items never hides the others.

    **Admin god-mode surface (plan §2.8 + §2.16).** Reads across every
    user — the unified review queue is one of the four enumerated
    cross-user admin/audit/review surfaces. ``admin_user_id`` is captured
    for log attribution but **not** used as a SQL filter. Every query
    below is tagged ``# ADMIN-BYPASS:`` so the bypass surface is grep-able
    per acceptance criterion #4.

    Each returned item carries a ``scope`` field (sourced from the
    underlying row) so the admin UI can badge personal vs shared/system
    rows in the unified queue without a second round-trip.
    """
    items: list[dict] = []
    sub_limit = min(limit, _REVIEW_QUEUE_MAX_LIMIT)

    _log.info(
        "component=unified_queue admin_user_id=%s limit=%d",
        admin_user_id,
        sub_limit,
    )

    # 1. ambiguous_entity — from review_queue (priority 1.0)
    try:
        # ADMIN-BYPASS: cross-user review queue (plan §2.8); admin_user_id captured for audit only.
        rows = meta.fetch_all(
            "SELECT rq.id, rq.reason, rq.created_at, rq.user_id AS rq_user_id, rq.scope, "
            "  a.entity_id AS eid_a, a.name AS name_a, a.entity_type AS type_a, "
            "  a.scope AS scope_a, "
            "  b.entity_id AS eid_b, b.name AS name_b, b.entity_type AS type_b, "
            "  b.scope AS scope_b "
            "FROM review_queue rq "
            "JOIN entities a ON rq.candidate_a_id = a.entity_id "
            "JOIN entities b ON rq.candidate_b_id = b.entity_id "
            "ORDER BY rq.created_at ASC "
            "LIMIT %s",
            (sub_limit,),
        )
        for r in rows:
            items.append(
                {
                    "item_type": "ambiguous_entity",
                    "item_id": str(r["id"]),
                    "priority": 1.0,
                    "_sort_ts": r["created_at"],
                    "user_id": r.get("rq_user_id") or "",
                    "scope": r.get("scope") or "personal",
                    "candidate_a": {
                        "entity_id": str(r["eid_a"]),
                        "name": r["name_a"],
                        "entity_type": r["type_a"],
                        "scope": r.get("scope_a") or "personal",
                    },
                    "candidate_b": {
                        "entity_id": str(r["eid_b"]),
                        "name": r["name_b"],
                        "entity_type": r["type_b"],
                        "scope": r.get("scope_b") or "personal",
                    },
                    "reason": r["reason"],
                }
            )
    except Exception as exc:
        _log.warning("unified_queue: ambiguous_entity fetch failed — %s", exc)

    # 2. constraint_violation — CRITICAL only (priority 0.9)
    try:
        # ADMIN-BYPASS: cross-user constraint violations (plan §2.8).
        rows = meta.fetch_all(
            "SELECT cv.violation_id, cv.rule_name, cv.severity, cv.detail, "
            "  cv.entity_id, cv.detected_at, cv.user_id AS cv_user_id "
            "FROM constraint_violations cv "
            "WHERE cv.resolved_at IS NULL AND cv.severity = 'CRITICAL' "
            "  AND cv.rule_name != 'orphan_entity' "
            "ORDER BY cv.detected_at ASC "
            "LIMIT %s",
            (sub_limit,),
        )
        for r in rows:
            items.append(
                {
                    "item_type": "constraint_violation",
                    "item_id": str(r["violation_id"]),
                    "priority": 0.9,
                    "_sort_ts": r["detected_at"],
                    "user_id": r.get("cv_user_id") or "",
                    "violation": {
                        "rule_name": r["rule_name"],
                        "severity": r["severity"],
                        "detail": r.get("detail") or "",
                        "entity_id": str(r["entity_id"]) if r.get("entity_id") else "",
                    },
                }
            )
    except Exception as exc:
        _log.warning("unified_queue: constraint_violation fetch failed — %s", exc)

    # 3. staged_entity (priority 0.7)
    try:
        # ADMIN-BYPASS: cross-user staged entities (plan §2.8).
        rows = meta.fetch_all(
            "SELECT entity_id, name, entity_type, extraction_quality, mention_count, "
            "  created_at, user_id, scope "
            "FROM entities "
            "WHERE is_staged = TRUE "
            "ORDER BY created_at ASC "
            "LIMIT %s",
            (sub_limit,),
        )
        for r in rows:
            items.append(
                {
                    "item_type": "staged_entity",
                    "item_id": str(r["entity_id"]),
                    "priority": 0.7,
                    "_sort_ts": r.get("created_at"),
                    "user_id": r.get("user_id") or "",
                    "scope": r.get("scope") or "personal",
                    "entity": {
                        "entity_id": str(r["entity_id"]),
                        "name": r["name"],
                        "entity_type": r["entity_type"],
                        "extraction_quality": float(r["extraction_quality"])
                        if r.get("extraction_quality") is not None
                        else 0.0,
                        "mention_count": r.get("mention_count") or 0,
                        "scope": r.get("scope") or "personal",
                    },
                }
            )
    except Exception as exc:
        _log.warning("unified_queue: staged_entity fetch failed — %s", exc)

    # 4. orphan_entity — from constraint_violations (priority 0.5)
    try:
        # ADMIN-BYPASS: cross-user orphan-entity violations (plan §2.8).
        rows = meta.fetch_all(
            "SELECT cv.violation_id, cv.entity_id, cv.detected_at, cv.user_id AS cv_user_id, "
            "  e.name, e.entity_type, e.mention_count, e.created_at AS entity_created_at, e.scope "
            "FROM constraint_violations cv "
            "JOIN entities e ON cv.entity_id = e.entity_id "
            "WHERE cv.rule_name = 'orphan_entity' "
            "  AND cv.resolved_at IS NULL "
            "ORDER BY cv.detected_at ASC "
            "LIMIT %s",
            (sub_limit,),
        )
        for r in rows:
            items.append(
                {
                    "item_type": "orphan_entity",
                    "item_id": str(r["violation_id"]),
                    "priority": 0.5,
                    "_sort_ts": r["detected_at"],
                    "user_id": r.get("cv_user_id") or "",
                    "scope": r.get("scope") or "personal",
                    "entity": {
                        "entity_id": str(r["entity_id"]),
                        "name": r["name"],
                        "entity_type": r["entity_type"],
                        "mention_count": r.get("mention_count") or 0,
                        "created_at": r["entity_created_at"].isoformat()
                        if r.get("entity_created_at")
                        else "",
                        "scope": r.get("scope") or "personal",
                    },
                }
            )
    except Exception as exc:
        _log.warning("unified_queue: orphan_entity fetch failed — %s", exc)

    # Sort: priority DESC, then timestamp ASC
    _EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
    items.sort(key=lambda x: (-x["priority"], x["_sort_ts"] or _EPOCH))
    for item in items:
        item.pop("_sort_ts", None)

    return _share_places(items, limit)


def _share_places(items: list[dict], limit: int) -> list[dict]:
    """Pick ``limit`` of the sorted items: a quarter for each kind first, then by priority."""
    taken: dict[str, int] = {}
    first: list[int] = []
    rest: list[int] = []
    for index, item in enumerate(items):
        kind = item["item_type"]
        taken[kind] = taken.get(kind, 0) + 1
        (first if taken[kind] <= limit // 4 else rest).append(index)
    return [items[i] for i in sorted((first + rest)[:limit])]


@router.get("/review-queue", dependencies=[Depends(require_admin)])
def review_queue_endpoint(
    request: Request,
    source: str | None = Query(default=None),
):
    """Return pending review items (admin-only).

    The unified review queue is one of the four cross-user admin/audit/
    review surfaces enumerated in plan §2.8. Both branches read across
    every household user (admin god-mode bypass); the resolved admin
    user is captured for log attribution only — not used as a SQL
    filter. Per §2.16, the legacy hard-coded ``user_id="default"`` has
    been removed.

    Default (no ``?source`` param): returns ambiguous entity merge
    candidates only, preserving backward compatibility with existing
    callers — but now scoped admin-only and unrestricted by user_id.

    ``?source=all``: returns the unified, prioritised list across all
    queue sources:

      - ``ambiguous_entity`` (priority 1.0) — merge candidates
      - ``constraint_violation`` (priority 0.9) — CRITICAL violations
      - ``staged_entity`` (priority 0.7) — entities awaiting promotion
      - ``orphan_entity`` (priority 0.5) — entities with no edges

    Each item carries the originating ``user_id`` and ``scope`` so the
    admin UI can render badges and filter without a second round-trip.
    """
    meta = config.get_metadata_store()
    admin_user_id = get_user(request).user_id

    if source != "all":
        # Backward-compatible default branch — admin-only cross-user view.
        try:
            # ADMIN-BYPASS: cross-user review queue legacy default branch (plan §2.16).
            rows = meta.fetch_all(
                "SELECT rq.id, rq.reason, rq.created_at, rq.user_id AS rq_user_id, "
                "  rq.scope, "
                "  a.name AS candidate_a, a.entity_type AS type_a, a.scope AS scope_a, "
                "  b.name AS candidate_b, b.entity_type AS type_b, b.scope AS scope_b "
                "FROM review_queue rq "
                "JOIN entities a ON rq.candidate_a_id = a.entity_id "
                "JOIN entities b ON rq.candidate_b_id = b.entity_id "
                "ORDER BY rq.created_at DESC "
                "LIMIT 200"
            )
        except Exception as exc:
            _log.warning("review_queue: DB query failed — %s", exc)
            return []

        _log.info(
            "component=review_queue mode=default admin_user_id=%s rows=%d",
            admin_user_id,
            len(rows),
        )
        return [
            {
                "id": r["id"],
                "reason": r["reason"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                "user_id": r.get("rq_user_id") or "",
                "scope": r.get("scope") or "personal",
                "candidate_a": {
                    "name": r["candidate_a"],
                    "type": r["type_a"],
                    "scope": r.get("scope_a") or "personal",
                },
                "candidate_b": {
                    "name": r["candidate_b"],
                    "type": r["type_b"],
                    "scope": r.get("scope_b") or "personal",
                },
            }
            for r in rows
        ]

    limit = _REVIEW_QUEUE_DEFAULT_LIMIT
    items = _fetch_unified_queue(meta, admin_user_id, limit)
    return {"items": items, "next_cursor": None}


# ---------------------------------------------------------------------------
# POST /review-queue/decide
# ---------------------------------------------------------------------------


class DecideRequest(BaseModel):
    item_type: str
    item_id: str
    action: str
    user_id: str = "default"


def _insert_review_decision(
    meta,
    *,
    item_type: str,
    item_id: str,
    action: str,
    user_id: str,
    payload: dict | None = None,
    acted_by_user_id: str | None = None,
) -> None:
    """Insert a row into review_decisions for audit trail.

    ``user_id`` is the originating-data owner (the row's per-user scope).
    ``acted_by_user_id`` (when different) records the admin who decided
    on behalf of the originating user, so admin-on-behalf actions are
    traceable from the JSONB payload alone — no schema change needed.
    """
    enriched: dict = dict(payload or {})
    if acted_by_user_id and acted_by_user_id != user_id:
        enriched.setdefault("acted_by_user_id", acted_by_user_id)
    try:
        meta.execute(
            "INSERT INTO review_decisions "
            "(user_id, item_type, item_id, action, payload) "
            "VALUES (%s, %s, %s, %s, %s::jsonb)",
            (user_id, item_type, item_id, action, json.dumps(enriched)),
        )
    except Exception:
        _log.exception(
            "review_queue/decide: failed to insert review_decision "
            "item_type=%s item_id=%s action=%s",
            item_type,
            item_id,
            action,
        )


def _resolve_originating_user_id(meta, item_type: str, item_id: str) -> str | None:
    """Return the ``user_id`` that authored the review-queue item, or
    ``None`` if the item is not found.

    Centralises the per-item ownership lookup used by the B9 (audit
    review_queue_per_user_approval_scope) authorization check. Each
    item_type has its own source-of-truth table; this helper hides the
    per-type SQL so the route handler can ask one question only:
    "who owns this item?".
    """
    try:
        if item_type == "ambiguous_entity":
            row = meta.fetch_one(
                "SELECT user_id FROM review_queue WHERE id = %s",
                (item_id,),
            )
        elif item_type == "staged_entity":
            row = meta.fetch_one(
                "SELECT user_id FROM entities WHERE entity_id = %s",
                (item_id,),
            )
        elif item_type in ("constraint_violation", "orphan_entity"):
            row = meta.fetch_one(
                "SELECT user_id FROM constraint_violations WHERE violation_id = %s",
                (item_id,),
            )
        else:
            return None
    except Exception:
        _log.exception(
            "review_queue/decide: ownership lookup failed item_type=%s item_id=%s",
            item_type,
            item_id,
        )
        return None
    if row is None:
        return None
    return str(row.get("user_id") or "default")


@router.post("/review-queue/decide", dependencies=[Depends(require_user)])
def review_queue_decide(body: DecideRequest, ctx: UserContext = Depends(require_user)):
    """Process an operator decision on a review queue item.

    Supported item_type / action combinations:
      ambiguous_entity  + merge    → merge_entities(winner, loser)
      ambiguous_entity  + distinct → insert known_distinct_entity_pairs; resolve queue row
      staged_entity     + promote  → SET is_staged=FALSE, graph_projected_at=NULL
      staged_entity     + discard  → DELETE entity
      constraint_violation + suppress → SET resolved_at=NOW()
      orphan_entity     + dismiss  → SET resolved_at=NOW()

    Authorization (audit B9 — review_queue_per_user_approval_scope):
      Only the *originating user* OR an admin may approve a review-queue
      item. Non-admin callers can never act on another user's items;
      attempts return 403 (probe attempt is logged WARNING). Admins may
      additionally pass ``body.user_id`` to act on behalf of a target
      user (consistent with the ``target_user_id`` body-field convention
      used by ``POST /api/v1/me/export``); the originating ``user_id``
      from the item itself is always the source of truth and is what the
      DB writes scope against. The admin-on-behalf identity is recorded
      in the ``review_decisions.payload`` JSONB as ``acted_by_user_id``.

    Every successful action inserts a ``review_decisions`` row scoped to
    the originating user; ``acted_by_user_id`` is added to the payload
    when an admin acted on someone else's item.
    """
    item_type = body.item_type
    item_id = body.item_id
    action = body.action

    if item_type not in _REVIEW_QUEUE_ITEM_TYPES:
        raise HTTPException(status_code=400, detail=f"unknown item_type {item_type!r}")
    allowed = _ACTION_TABLE.get(item_type, set())
    if action not in allowed:
        raise HTTPException(
            status_code=400,
            detail=(
                f"action {action!r} not valid for item_type {item_type!r}; "
                f"allowed: {sorted(allowed)}"
            ),
        )

    meta = config.get_metadata_store()

    is_admin = ctx.role == "admin"

    requested_target = (body.user_id or "").strip()
    if not is_admin and requested_target and requested_target not in ("default", ctx.user_id):
        _log.warning(
            "review_queue/decide: 403 non-admin user_id=%s tried to act on behalf of %s",
            ctx.user_id,
            requested_target,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="cannot act on behalf of another user",
        )

    originating_user_id = _resolve_originating_user_id(meta, item_type, item_id)
    if originating_user_id is None:
        raise HTTPException(
            status_code=404,
            detail=f"{item_type} item {item_id!r} not found",
        )

    if not is_admin and originating_user_id != ctx.user_id:
        _log.warning(
            "review_queue/decide: 403 user_id=%s tried to approve item owned by %s "
            "(item_type=%s item_id=%s)",
            ctx.user_id,
            originating_user_id,
            item_type,
            item_id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="review item belongs to a different user",
        )

    user_id = originating_user_id
    acted_by = ctx.user_id

    # ── ambiguous_entity ────────────────────────────────────────────
    if item_type == "ambiguous_entity":
        # Fetch the review_queue row to get candidate IDs
        try:
            rq_row = meta.fetch_one(
                "SELECT id, candidate_a_id, candidate_b_id FROM review_queue WHERE id = %s",
                (item_id,),
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"DB error: {exc}") from exc

        if rq_row is None:
            raise HTTPException(status_code=404, detail=f"review_queue item {item_id!r} not found")

        cand_a = str(rq_row["candidate_a_id"])
        cand_b = str(rq_row["candidate_b_id"])

        if action == "merge":
            # winner = candidate_a (the entry with more mentions), loser = candidate_b
            from services.entity_merge import MergeChangesSharing
            from services.entity_merge import MergeNotPersonal
            from services.entity_merge import merge_entities

            try:
                result = merge_entities(
                    winner_id=cand_a,
                    loser_id=cand_b,
                    user_id=user_id,
                    origin="review_queue",
                    acted_by=acted_by,
                )
            except MergeChangesSharing as exc:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "sharing_differs",
                        "message": (
                            "One of these entries is shared with your household. Merge them "
                            "from the entry page, where Lumogis shows what becomes visible."
                        ),
                    },
                ) from exc
            except MergeNotPersonal as exc:
                raise HTTPException(
                    status_code=422,
                    detail={"code": "not_personal", "message": str(exc)},
                ) from exc
            except psycopg2.errors.LockNotAvailable as exc:
                # The engine waits 5 s for the member's entity lock (LUM-965).
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "entry_busy",
                        "message": (
                            "The member is editing one of these entries. Try again in a moment."
                        ),
                    },
                ) from exc
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except RuntimeError as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc

            _insert_review_decision(
                meta,
                item_type=item_type,
                item_id=item_id,
                action=action,
                user_id=user_id,
                payload={"winner_id": cand_a, "loser_id": cand_b},
                acted_by_user_id=acted_by,
            )
            return {
                "status": "ok",
                "action": action,
                "result": result.model_dump(),
            }

        else:  # distinct
            # Canonical ordering for known_distinct_entity_pairs
            eid_a, eid_b = sorted([cand_a, cand_b])
            try:
                meta.execute(
                    "INSERT INTO known_distinct_entity_pairs "
                    "(user_id, entity_id_a, entity_id_b) "
                    "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                    (user_id, eid_a, eid_b),
                )
                # review_queue has no resolved_at — remove the row
                meta.execute(
                    "DELETE FROM review_queue WHERE id = %s",
                    (item_id,),
                )
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"DB error: {exc}") from exc

            _insert_review_decision(
                meta,
                item_type=item_type,
                item_id=item_id,
                action=action,
                user_id=user_id,
                payload={"entity_id_a": eid_a, "entity_id_b": eid_b},
                acted_by_user_id=acted_by,
            )
            return {"status": "ok", "action": action, "result": None}

    # ── staged_entity ───────────────────────────────────────────────
    if item_type == "staged_entity":
        entity_row = meta.fetch_one(
            "SELECT entity_id FROM entities WHERE entity_id = %s AND user_id = %s",
            (item_id, user_id),
        )
        if entity_row is None:
            raise HTTPException(status_code=404, detail=f"entity {item_id!r} not found")

        if action == "promote":
            try:
                meta.execute(
                    "UPDATE entities SET is_staged = FALSE, graph_projected_at = NULL, "
                    "updated_at = NOW() WHERE entity_id = %s AND user_id = %s",
                    (item_id, user_id),
                )
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"DB error: {exc}") from exc
            # LUM-599: edges to the staged entity may have used up their reconcile
            # retries while it had no node; promotion gives them a fresh budget.
            from services.entity_edges import reset_edge_reconcile_attempts_for_entity

            reset_edge_reconcile_attempts_for_entity(item_id, user_id=user_id, ms=meta)

        else:  # discard
            try:
                meta.execute(
                    "DELETE FROM entities WHERE entity_id = %s AND user_id = %s",
                    (item_id, user_id),
                )
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"DB error: {exc}") from exc

        _insert_review_decision(
            meta,
            item_type=item_type,
            item_id=item_id,
            action=action,
            user_id=user_id,
            payload={"entity_id": item_id},
            acted_by_user_id=acted_by,
        )
        return {"status": "ok", "action": action, "result": None}

    # ── constraint_violation / orphan_entity — both set resolved_at ─
    if item_type in ("constraint_violation", "orphan_entity"):
        vrow = meta.fetch_one(
            "SELECT violation_id FROM constraint_violations "
            "WHERE violation_id = %s AND user_id = %s",
            (item_id, user_id),
        )
        if vrow is None:
            raise HTTPException(status_code=404, detail=f"violation {item_id!r} not found")
        try:
            meta.execute(
                "UPDATE constraint_violations SET resolved_at = NOW() "
                "WHERE violation_id = %s AND user_id = %s",
                (item_id, user_id),
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"DB error: {exc}") from exc

        _insert_review_decision(
            meta,
            item_type=item_type,
            item_id=item_id,
            action=action,
            user_id=user_id,
            payload={"violation_id": item_id},
            acted_by_user_id=acted_by,
        )
        return {"status": "ok", "action": action, "result": None}

    # Should not be reachable given the checks above
    raise HTTPException(status_code=400, detail="unhandled item_type/action combination")


# ---------------------------------------------------------------------------
# POST /entities/merge
# ---------------------------------------------------------------------------


class MergeRequest(BaseModel):
    winner_id: str
    loser_id: str
    user_id: str


@router.post("/entities/merge", dependencies=[Depends(require_admin)])
def entities_merge(body: MergeRequest, request: Request):
    """Manually merge two of a member's entities (admin only).

    Auth: ``require_admin``. ``user_id`` (the member whose entries are merged)
    is required: a missing field is a 422, never a silent merge in ``default``.

    Every merge writes an undo record (``entity_merges``, origin ``admin``) and
    the member can undo it from the entry's History. A cross-kind merge also
    writes the member's ``entity_name_rules`` retype rule (the survivor's kind
    wins). A merge that would change what the household sees (exactly one side
    is shared) is refused with ``409 sharing_differs``; the member merges those
    from the entry page, where Lumogis shows what becomes visible.

    Validates UUIDs before any DB call.  Calls merge_entities() which executes
    a single Postgres transaction (Phase A) followed by best-effort Qdrant
    cleanup (Phase B).  Inserts a review_decisions audit row on success.

    Response codes:
      200  on success
      400  same winner/loser, invalid UUID, or business rule violation (ValueError)
      404  entity not found
      409  sharing_differs (one side shared)
      422  not_personal (a row is a shared copy) or a missing ``user_id``
      500  SQL error during Phase A (transaction rolled back)
    """
    # UUID validation before any DB call
    try:
        winner_uuid = str(uuid.UUID(body.winner_id))
        loser_uuid = str(uuid.UUID(body.loser_id))
    except (ValueError, AttributeError):
        raise HTTPException(status_code=400, detail="invalid uuid")

    user_id = body.user_id

    if winner_uuid == loser_uuid:
        raise HTTPException(status_code=400, detail="winner_id and loser_id must differ")

    from services.entity_merge import MergeChangesSharing
    from services.entity_merge import MergeNotPersonal
    from services.entity_merge import merge_entities

    try:
        result = merge_entities(
            winner_id=winner_uuid,
            loser_id=loser_uuid,
            user_id=user_id,
            origin="admin",
            acted_by=get_user(request).user_id,
        )
    except MergeChangesSharing as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "sharing_differs",
                "message": (
                    "One of these entries is shared with your household. Merge them from "
                    "the entry page, where Lumogis shows what becomes visible."
                ),
            },
        ) from exc
    except MergeNotPersonal as exc:
        raise HTTPException(
            status_code=422, detail={"code": "not_personal", "message": str(exc)}
        ) from exc
    except ValueError as exc:
        msg = str(exc)
        status = 404 if "not found" in msg else 400
        raise HTTPException(status_code=status, detail=msg) from exc
    except psycopg2.errors.LockNotAvailable as exc:
        # The engine waits 5 s for the member's entity lock (LUM-965).
        raise HTTPException(
            status_code=503,
            detail={
                "code": "entry_busy",
                "message": "The member is editing one of these entries. Try again in a moment.",
            },
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    # Audit trail
    meta = config.get_metadata_store()
    try:
        meta.execute(
            "INSERT INTO review_decisions "
            "(user_id, item_type, item_id, action, payload) "
            "VALUES (%s, %s, %s, %s, %s::jsonb)",
            (
                user_id,
                "ambiguous_entity",
                f"{winner_uuid}:{loser_uuid}",
                "merge",
                json.dumps({"winner_id": winner_uuid, "loser_id": loser_uuid}),
            ),
        )
    except Exception:
        _log.exception("entities/merge: failed to insert review_decisions audit row")

    return {
        "status": "ok",
        "winner_id": winner_uuid,
        "loser_id": loser_uuid,
        **result.model_dump(),
    }


# ---------------------------------------------------------------------------
# POST /entities/deduplicate
# ---------------------------------------------------------------------------


@router.post("/entities/deduplicate", dependencies=[Depends(require_admin)])
def entities_deduplicate(background_tasks: BackgroundTasks):
    """Launch the duplicate search (Pass 4b) for every member. It only asks, never merges.

    Admin-only (``require_admin``). Runs ``run_deduplication_job`` once per current
    member who owns personal entries, one after the other, in a background task.

    Concurrency: returns 409 while any member has an unfinished run younger than the
    stale window (6 hours; a killed process leaves its row open). For scheduler overlap,
    APScheduler max_instances=1 already prevents a second scheduler instance from
    starting.  This endpoint is the operator escape hatch for ad-hoc runs outside the
    weekly schedule.

    Response:
      202  {"status": "started", "run_id": "<uuid>", "run_ids": ["<uuid>", ...]}
           ``run_ids`` holds one run per member; ``run_id`` is the first member's run
           only, kept for existing callers. Poll ``run_ids``.
      409  {"detail": "deduplication already running"} — run already in progress
      500  {"detail": "DB error: ..."} — members could not be listed or runs inserted
    """
    from services.deduplication import dedup_run_in_progress
    from services.deduplication import entity_members
    from services.deduplication import start_dedup_runs

    meta = config.get_metadata_store()

    try:
        in_progress = dedup_run_in_progress(meta)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"DB error: {exc}") from exc

    if in_progress:
        raise HTTPException(status_code=409, detail="deduplication already running")

    members = entity_members(meta)
    if members is None:
        raise HTTPException(status_code=500, detail="DB error: could not list members")

    # Insert every member's run row now so the 202 response can include the run ids,
    # and so a concurrent request immediately sees an unfinished run.
    try:
        run_ids = start_dedup_runs(meta, members)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"DB error inserting runs: {exc}") from exc

    def _run_in_background(batch_members: list[str], batch_run_ids: list[str]) -> None:
        # Imported when the task runs, so a test patching the module attribute takes effect.
        from services.deduplication import close_unfinished_runs
        from services.deduplication import run_deduplication_job

        try:
            for member_id, run_id in zip(batch_members, batch_run_ids):
                try:
                    run_deduplication_job(user_id=member_id, run_id=run_id)
                except Exception as exc:
                    # run_deduplication_job never raises; keep the guard so one member
                    # cannot stop the rest, and finish that member's row.
                    _log.error(
                        "entities/deduplicate: background job failed run_id=%s: %s",
                        run_id,
                        exc,
                        exc_info=True,
                    )
                    try:
                        meta.execute(
                            "UPDATE deduplication_runs SET finished_at = NOW(), "
                            "error_message = %s WHERE run_id = %s",
                            (str(exc)[:1000], run_id),
                        )
                    except Exception:
                        pass
        finally:
            close_unfinished_runs(
                meta, batch_run_ids, "deduplication batch stopped before this member's run"
            )

    background_tasks.add_task(_run_in_background, members, run_ids)
    return JSONResponse(
        status_code=202,
        content={"status": "started", "run_id": run_ids[0], "run_ids": run_ids},
    )


# ---------------------------------------------------------------------------
# Backup / Restore
# ---------------------------------------------------------------------------


def _prune_old_backups(backup_dir: Path, retention_days: int) -> None:
    cutoff = datetime.datetime.utcnow() - datetime.timedelta(days=retention_days)
    for old_zip in backup_dir.glob("backup_*.zip"):
        try:
            mtime = datetime.datetime.utcfromtimestamp(old_zip.stat().st_mtime)
            if mtime < cutoff:
                old_zip.unlink()
                _log.info("Pruned old backup: %s", old_zip.name)
        except Exception:
            _log.exception("Failed to prune backup %s", old_zip)


@router.post(
    "/backup",
    dependencies=[Depends(require_admin), Depends(require_same_origin)],
)
def backup():
    """Create a timestamped logical export zip in ai-workspace/backups/.

    **Not disaster recovery** — lossy JSON export (no FalkorDB, Qdrant vectors omitted).
    For instance-scoped DR snapshots use ``make backup``; see ``docs/guides/backup-restore.md``.

    Contains postgres JSON tables, Qdrant payloads (no vectors), and manifest.json.
    7-day zip retention is applied automatically.
    """
    _BACKUP_DIR.mkdir(parents=True, exist_ok=True)

    meta = config.get_metadata_store()
    vs = config.get_vector_store()
    ts = datetime.datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    zip_path = _BACKUP_DIR / f"backup_{ts}.zip"

    manifest: dict = {
        "created_at": datetime.datetime.utcnow().isoformat(),
        "tables": [],
        "collections": [],
    }

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        # ---- Postgres ----
        for table in _BACKUP_TABLES:
            try:
                rows = meta.fetch_all(f"SELECT * FROM {table}")  # noqa: S608
                zf.writestr(f"postgres/{table}.json", json.dumps(rows, default=str))
                manifest["tables"].append({"name": table, "rows": len(rows)})
                _log.info("Backup: %s — %d rows", table, len(rows))
            except Exception:
                _log.exception("Backup: failed to dump table '%s'", table)

        # ---- Qdrant ----
        _qdrant_collections = ["documents", "conversations", "entities"]
        scroll = getattr(vs, "scroll_collection", None)
        for coll in _qdrant_collections:
            if scroll is None:
                _log.warning("Backup: VectorStore has no scroll_collection(); skipping Qdrant dump")
                break
            try:
                points = scroll(coll, with_vectors=False)
                zf.writestr(f"qdrant/{coll}.json", json.dumps(points, default=str))
                manifest["collections"].append({"name": coll, "points": len(points)})
                _log.info("Backup: collection '%s' — %d points", coll, len(points))
            except Exception:
                _log.exception("Backup: failed to dump Qdrant collection '%s'", coll)

        zf.writestr("manifest.json", json.dumps(manifest, default=str))

    _prune_old_backups(_BACKUP_DIR, _BACKUP_RETENTION_DAYS)

    return {
        "status": "ok",
        "path": str(zip_path),
        "size_bytes": zip_path.stat().st_size,
        "manifest": manifest,
    }


class RestoreRequest(BaseModel):
    zip_path: str


@router.post(
    "/restore",
    dependencies=[Depends(require_admin), Depends(require_same_origin)],
)
def restore(body: RestoreRequest):
    """Restore from a backup zip created by POST /backup.

    Re-inserts Postgres rows (INSERT … ON CONFLICT DO NOTHING) and
    re-embeds Qdrant document payloads.  Run this *after* restarting the
    stack with fresh volumes so the schema and collections are clean.

    WARNING: this is additive.  Existing rows are kept; duplicate keys are
    silently skipped via ON CONFLICT DO NOTHING.

    A chat or note search entry is restored only if the item it belongs to is in
    the database; the others are counted in ``skipped_conversations``.
    """
    zip_path = Path(body.zip_path).resolve()
    allowed_dir = _BACKUP_DIR.resolve()
    if not str(zip_path).startswith(str(allowed_dir) + "/") and zip_path != allowed_dir:
        raise HTTPException(
            status_code=403,
            detail=f"Access denied: restore only reads from {allowed_dir}",
        )
    if not zip_path.exists():
        raise HTTPException(status_code=404, detail=f"Backup file not found: {zip_path}")

    meta = config.get_metadata_store()
    vs = config.get_vector_store()
    embedder = config.get_embedder()

    restored: dict[str, int] = {}
    skipped_conversations = 0

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())

        # ---- Postgres ----
        for table in _BACKUP_TABLES:
            fname = f"postgres/{table}.json"
            if fname not in names:
                continue
            try:
                rows: list[dict] = json.loads(zf.read(fname))
                count = 0
                _COL_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
                for row in rows:
                    columns = list(row.keys())
                    if not all(_COL_RE.match(c) for c in columns):
                        _log.warning("Restore: skipping row with invalid column names in %s", table)
                        continue
                    placeholders = ", ".join(["%s"] * len(columns))
                    col_list = ", ".join(columns)
                    values = tuple(row[c] for c in columns)
                    try:
                        meta.execute(
                            f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) "  # noqa: S608
                            f"ON CONFLICT DO NOTHING",
                            values,
                        )
                        count += 1
                    except Exception:
                        _log.debug("Restore: skipped row in %s (conflict or error)", table)
                restored[table] = count
                _log.info("Restore: %s — %d rows inserted", table, count)
                if rows and "id" in rows[0]:
                    # Restored ids bypass the sequence: move it past them, never back.
                    # In every table of _BACKUP_TABLES that has an id, it is a serial number.
                    meta.execute(
                        "SELECT setval(s, GREATEST(nextval(s), "
                        f"(SELECT MAX(id) FROM {table}))) "  # noqa: S608
                        "FROM (SELECT pg_get_serial_sequence(%s, 'id') AS s) AS q",
                        (table,),
                    )
            except Exception:
                _log.exception("Restore: failed to restore table '%s'", table)

        # ---- Qdrant: re-embed from saved payloads ----
        if "qdrant/documents.json" in names:
            try:
                points: list[dict] = json.loads(zf.read("qdrant/documents.json"))
                count = 0
                for pt in points:
                    text = (pt.get("payload") or {}).get("text", "")
                    if not text:
                        continue
                    try:
                        vec = embedder.embed(text)
                        vs.upsert(
                            collection="documents",
                            id=pt["id"],
                            vector=vec,
                            # Embedded without headings: the renewal does it again.
                            payload={**pt["payload"], "embed_space": ""},
                        )
                        count += 1
                    except Exception:
                        _log.exception("Restore: failed to re-embed point %s", pt.get("id"))
                restored["qdrant/documents"] = count
                _log.info("Restore: documents — %d points re-embedded", count)
            except Exception:
                _log.exception("Restore: failed to restore Qdrant documents collection")

        # conversations: no vectors needed — re-upsert payloads with zero vector
        for coll in ("conversations", "entities"):
            fname = f"qdrant/{coll}.json"
            if fname not in names:
                continue
            try:
                points = json.loads(zf.read(fname))
                dim = embedder.vector_size
                count = 0
                for pt in points:
                    try:
                        # The renewal of the search index makes these findable, so none
                        # for what was deleted since the backup, or can't be deleted.
                        if coll == "conversations" and not conversation_source_exists(
                            pt.get("payload") or {}
                        ):
                            skipped_conversations += 1
                            continue
                        vs.upsert(
                            collection=coll,
                            id=pt["id"],
                            vector=[0.0] * dim,
                            payload={**(pt.get("payload") or {}), "embed_space": ""},
                        )
                        count += 1
                    except Exception:
                        _log.debug("Restore: skipped point %s in %s", pt.get("id"), coll)
                restored[f"qdrant/{coll}"] = count
                _log.info("Restore: %s — %d points restored", coll, count)
            except Exception:
                _log.exception("Restore: failed to restore Qdrant collection '%s'", coll)

    if skipped_conversations:
        _log.info("Restore: conversations — %d points without their item", skipped_conversations)
    return {"status": "ok", "restored": restored, "skipped_conversations": skipped_conversations}


# ---------------------------------------------------------------------------
# Data export
# ---------------------------------------------------------------------------


@router.get("/export", deprecated=True)
def export_data(request: Request):
    """DEPRECATED — use ``POST /api/v1/me/export`` instead.

    Per the per-user backup export plan (D5 + §"API routes"): the
    legacy NDJSON dump emitted credential-shaped columns and lacked a
    portable manifest. The replacement is a per-user ZIP archive with
    a ``manifest.json`` and explicit credential redaction; admins can
    target another user via the body field on
    :func:`routes.me.export_self`.

    This handler now returns ``410 Gone`` with a pointer to the
    successor endpoint. Slated for removal in a follow-up release once
    the dashboard fully migrates.
    """
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail={
            "error": "deprecated",
            "successor": "POST /api/v1/me/export",
            "see": "docs/guides/per-user-export-format.md",
        },
    )
