# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Postgres storage for the Data check: runs, findings and the checksum cursor (LUM-970)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any
from typing import Iterable

from services.integrity import KINDS
from settings_store import get_setting
from settings_store import put_settings

import config

_log = logging.getLogger(__name__)

RESOLVED_RETENTION_DAYS = 90
RUNS_KEPT = 30
CHECKSUM_CURSOR_KEY = "integrity_checksum_cursor"

_FINDING_COLS = (
    "id, kind, area, ref, path, file_index_id, "
    "capture_attachment_id::text AS capture_attachment_id, capture_id::text AS capture_id, "
    "qdrant_collection, qdrant_point_id, user_id, detail, first_seen_at, last_seen_at, "
    "last_run_id, resolved_at"
)
_RUN_COLS = "id, mode, trigger, started_by, started_at, finished_at, status, counts, error"

_UPSERT = (
    "INSERT INTO integrity_findings (kind, area, ref, path, file_index_id, "
    "capture_attachment_id, capture_id, qdrant_collection, qdrant_point_id, user_id, detail, "
    "last_run_id) VALUES (%s, %s, %s, %s, %s, %s::uuid, %s::uuid, %s, %s, %s, %s::jsonb, %s) "
    "ON CONFLICT (kind, ref) DO UPDATE SET area = EXCLUDED.area, path = EXCLUDED.path, "
    "file_index_id = EXCLUDED.file_index_id, "
    "capture_attachment_id = EXCLUDED.capture_attachment_id, capture_id = EXCLUDED.capture_id, "
    "qdrant_collection = EXCLUDED.qdrant_collection, qdrant_point_id = EXCLUDED.qdrant_point_id, "
    "user_id = EXCLUDED.user_id, detail = EXCLUDED.detail, last_seen_at = now(), "
    "last_run_id = EXCLUDED.last_run_id, resolved_at = NULL"
)


def _ms():
    return config.get_metadata_store()


def _json(value: Any) -> Any:
    """A JSONB column comes back as a dict from psycopg2, but tolerate text."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return {}
    return value if value is not None else {}


def _clean(row: dict) -> dict:
    out = dict(row)
    if "detail" in out:
        out["detail"] = _json(out["detail"])
    if "counts" in out:
        out["counts"] = _json(out["counts"])
    return out


# -- runs -------------------------------------------------------------------


def create_run(mode: str, trigger: str, started_by: str | None) -> int:
    row = _ms().fetch_one(
        "INSERT INTO integrity_runs (mode, trigger, started_by) VALUES (%s, %s, %s) RETURNING id",
        (mode, trigger, started_by),
    )
    if not row:
        raise RuntimeError("integrity_runs insert returned no id")
    return int(row["id"])


def finish_run(run_id: int, status: str, counts: dict, error: str | None = None) -> None:
    _ms().execute(
        "UPDATE integrity_runs SET status = %s, counts = %s::jsonb, error = %s, "
        "finished_at = now() WHERE id = %s",
        (status, json.dumps(counts), error, run_id),
    )


def recover_interrupted_runs() -> int:
    """A Core restart during a run leaves it ``running``; mark it ``interrupted``."""
    ms = _ms()
    rows = ms.fetch_all("SELECT id FROM integrity_runs WHERE status = 'running'")
    if rows:
        ms.execute(
            "UPDATE integrity_runs SET status = 'interrupted', finished_at = now() "
            "WHERE status = 'running'"
        )
    return len(rows)


def last_run() -> dict | None:
    row = _ms().fetch_one(
        f"SELECT {_RUN_COLS} FROM integrity_runs ORDER BY started_at DESC, id DESC LIMIT 1"
    )
    return _clean(row) if row else None


def is_running() -> bool:
    return (
        _ms().fetch_one("SELECT 1 AS one FROM integrity_runs WHERE status = 'running' LIMIT 1")
        is not None
    )


# -- findings -----------------------------------------------------------------


def upsert_findings(run_id: int, drafts: Iterable[Any]) -> int:
    """Insert or refresh findings; a resolved finding that reappears is reopened."""
    ms = _ms()
    n = 0
    for d in drafts:
        ms.execute(
            _UPSERT,
            (
                d.kind,
                d.area,
                d.ref,
                d.path,
                d.file_index_id,
                d.capture_attachment_id,
                d.capture_id,
                d.qdrant_collection,
                d.qdrant_point_id,
                d.user_id,
                json.dumps(d.detail),
                run_id,
            ),
        )
        n += 1
    return n


def resolve_unseen(
    run_id: int, kinds: Iterable[str], *, keep_missing_like: Iterable[str] = ()
) -> None:
    """Resolve open findings of ``kinds`` this run did not see. Reports only, never acts.

    ``keep_missing_like``: LIKE prefixes (backslash-escaped, Postgres' default escape)
    of library roots the run skipped as not mounted; their ``file_missing`` findings
    were not looked at, so they stay open.
    """
    kinds = list(kinds)
    if not kinds:
        return
    keep = list(keep_missing_like)
    sql = (
        "UPDATE integrity_findings SET resolved_at = now() WHERE kind = ANY(%s) "
        "AND resolved_at IS NULL AND last_run_id IS DISTINCT FROM %s"
    )
    params: tuple = (kinds, run_id)
    if keep:
        sql += " AND NOT (kind = 'file_missing' AND path IS NOT NULL AND path LIKE ANY(%s))"
        params = (kinds, run_id, keep)
    _ms().execute(sql, params)


def resolve_refs(kind: str, refs: list[str], run_id: int) -> None:
    """Resolve the open findings of ``kind`` whose ref was checked this run and is fine."""
    if not refs:
        return
    _ms().execute(
        "UPDATE integrity_findings SET resolved_at = now() WHERE kind = %s AND ref = ANY(%s) "
        "AND resolved_at IS NULL AND last_run_id IS DISTINCT FROM %s",
        (kind, refs, run_id),
    )


def list_findings(
    *,
    kind: str | None = None,
    area: str | None = None,
    status: str = "open",
    limit: int = 50,
    cursor: int | None = None,
) -> list[dict]:
    clauses = ["resolved_at IS NULL" if status == "open" else "resolved_at IS NOT NULL"]
    params: list[Any] = []
    if kind:
        clauses.append("kind = %s")
        params.append(kind)
    if area:
        clauses.append("area = %s")
        params.append(area)
    if cursor is not None:
        clauses.append("id < %s")
        params.append(cursor)
    params.append(limit)
    rows = _ms().fetch_all(
        f"SELECT {_FINDING_COLS} FROM integrity_findings "  # noqa: S608 - fixed clauses only
        f"WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT %s",
        tuple(params),
    )
    return [_clean(r) for r in rows]


def get_finding(finding_id: int) -> dict | None:
    row = _ms().fetch_one(
        f"SELECT {_FINDING_COLS} FROM integrity_findings WHERE id = %s", (finding_id,)
    )
    return _clean(row) if row else None


def get_findings(ids: list[int]) -> list[dict]:
    if not ids:
        return []
    rows = _ms().fetch_all(
        f"SELECT {_FINDING_COLS} FROM integrity_findings WHERE id = ANY(%s) ORDER BY id",
        (list(ids),),
    )
    return [_clean(r) for r in rows]


def mark_resolved(finding_id: int, detail_patch: dict | None = None) -> None:
    _ms().execute(
        "UPDATE integrity_findings SET resolved_at = now(), detail = detail || %s::jsonb "
        "WHERE id = %s",
        (json.dumps(detail_patch or {}), finding_id),
    )


def patch_detail(finding_id: int, detail_patch: dict) -> None:
    _ms().execute(
        "UPDATE integrity_findings SET detail = detail || %s::jsonb WHERE id = %s",
        (json.dumps(detail_patch), finding_id),
    )


def touch_seen(finding_ids: list[int], run_id: int) -> None:
    """A re-check that still sees the problem."""
    if finding_ids:
        _ms().execute(
            "UPDATE integrity_findings SET last_seen_at = now(), last_run_id = %s "
            "WHERE id = ANY(%s)",
            (run_id, list(finding_ids)),
        )


def resolve_ids(finding_ids: list[int], run_id: int) -> None:
    if finding_ids:
        _ms().execute(
            "UPDATE integrity_findings SET resolved_at = now(), last_run_id = %s "
            "WHERE id = ANY(%s) AND resolved_at IS NULL",
            (run_id, list(finding_ids)),
        )


def open_counts() -> dict[str, int]:
    counts = {k: 0 for k in KINDS}
    rows = _ms().fetch_all(
        "SELECT kind, count(*) AS n FROM integrity_findings WHERE resolved_at IS NULL GROUP BY kind"
    )
    for row in rows:
        if row["kind"] in counts:
            counts[row["kind"]] = int(row["n"])
    return counts


def prune_old() -> None:
    """Nightly retention: resolved findings, and runs beyond the 30 newest, after 90 days."""
    ms = _ms()
    ms.execute(
        "DELETE FROM integrity_findings WHERE resolved_at IS NOT NULL "
        "AND resolved_at < now() - make_interval(days => %s)",
        (RESOLVED_RETENTION_DAYS,),
    )
    ms.execute(
        "DELETE FROM integrity_runs WHERE started_at < now() - make_interval(days => %s) "
        "AND id NOT IN (SELECT id FROM integrity_runs ORDER BY started_at DESC, id DESC LIMIT %s)",
        (RESOLVED_RETENTION_DAYS, RUNS_KEPT),
    )


# -- checksum cursor ------------------------------------------------------------


@dataclass
class ChecksumCursor:
    phase: str = "file_index"  # file_index | captures
    file_index_id: int = 0
    capture_created_at: str | None = None
    capture_id: str | None = None
    pass_started_at: str | None = None
    last_full_pass_at: str | None = None

    def to_json(self) -> str:
        return json.dumps(self.__dict__)

    @classmethod
    def from_json(cls, raw: str | None) -> "ChecksumCursor":
        if not raw:
            return cls()
        try:
            data = json.loads(raw)
            return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})
        except (ValueError, TypeError):
            return cls()


def get_checksum_cursor() -> ChecksumCursor:
    return ChecksumCursor.from_json(get_setting(CHECKSUM_CURSOR_KEY, _ms()))


def set_checksum_cursor(cursor: ChecksumCursor) -> None:
    put_settings(_ms(), {CHECKSUM_CURSOR_KEY: cursor.to_json()})
