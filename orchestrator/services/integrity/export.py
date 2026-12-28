# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The Data check findings as an audited CSV file (LUM-1058).

The first CSV writer in Core. Every cell goes through :func:`escape_cell`, so a file
name that starts with ``=`` cannot run as a formula when an admin opens the file in a
spreadsheet (OWASP CSV Injection). A later CSV export reuses ``escape_cell``; move it
to a shared module then rather than copying it.

The audit row is written after the read (it records the row count) and before any
byte leaves Core, the same order of events as ``actions.prepare_download``. It
records the request, not the delivery. The list is a best-effort view of a live
table, not a snapshot: keyset paging can miss or repeat a finding that resolves while
the export runs.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from datetime import date
from datetime import datetime
from datetime import timezone
from typing import Iterator

from actions.audit import write_audit
from models.actions import AuditEntry
from services.integrity import actions
from services.integrity import store

CSV_COLUMNS: tuple[str, ...] = (
    "id",
    "kind",
    "area",
    "path",
    "user_id",
    "first_seen_at",
    "last_seen_at",
    "resolved_at",
    "informational",
    "detail",
)
MAX_EXPORT_ROWS = 10_000
_PAGE = 500
_FORMULA_LEADS = ("=", "+", "-", "@", "\t", "\r")
_BOM = "\ufeff"


@dataclass(frozen=True)
class FindingsExport:
    body: bytes
    rows: int
    truncated_at: int | None  # the cap in force when the list was cut, else None
    filename: str


def escape_cell(value: str) -> str:
    """Prefix ``'`` when a spreadsheet could read the cell as a formula."""
    return "'" + value if value.startswith(_FORMULA_LEADS) else value


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return str(value)


def iter_findings(*, kind, area, status) -> Iterator[dict]:
    """Findings, newest first; at most ``MAX_EXPORT_ROWS + 1`` (one only to see a cut)."""
    limit = MAX_EXPORT_ROWS + 1
    cursor = None
    yielded = 0
    while yielded < limit:
        rows = store.list_findings(kind=kind, area=area, status=status, limit=_PAGE, cursor=cursor)
        for row in rows:
            yield row
            yielded += 1
            if yielded >= limit:
                return
        if len(rows) < _PAGE:
            return
        cursor = rows[-1]["id"]


def build_findings_csv(
    *, kind, area, status, admin_user_id: str, today: date | None = None
) -> FindingsExport:
    rows = list(iter_findings(kind=kind, area=area, status=status))
    cap = MAX_EXPORT_ROWS
    truncated_at = cap if len(rows) > cap else None
    rows = rows[:cap]

    buf = io.StringIO()
    buf.write(_BOM)
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    for r in rows:
        values = {
            "id": r["id"],
            "kind": r["kind"],
            "area": r["area"],
            "path": r.get("path"),
            "user_id": r.get("user_id"),
            "first_seen_at": r.get("first_seen_at"),
            "last_seen_at": r.get("last_seen_at"),
            "resolved_at": r.get("resolved_at"),
            "informational": r["area"] in actions.INFORMATIONAL_AREAS,
            "detail": r.get("detail") or {},
        }
        writer.writerow([escape_cell(_cell(values[c])) for c in CSV_COLUMNS])

    audit_id = write_audit(
        AuditEntry(
            action_name="integrity.export",
            connector="lumogis",
            mode="DO",
            input_summary=(
                f"findings.csv status={status} kind={kind or '-'} area={area or '-'} "
                f"rows={len(rows)}"
            ),
            result_summary="requested",
            user_id=admin_user_id,
        )
    )
    if audit_id is None:
        raise actions.IntegrityActionError(503, "audit_unavailable")

    day = today or datetime.now(timezone.utc).date()
    name = f"lumogis-data-check-{day:%Y-%m-%d}"
    if truncated_at is not None:
        name += f"-newest-{truncated_at}"
    return FindingsExport(
        body=buf.getvalue().encode("utf-8"),
        rows=len(rows),
        truncated_at=truncated_at,
        filename=name + ".csv",
    )
