# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Request and response models for the Data check (LUM-970 Pass 2).

``/api/v1/admin/integrity``: a stored report of where files on disk, rows in
Postgres and points in Qdrant disagree. Admin-only; nothing here repairs data by
itself.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from typing import Optional

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import StrictBool

_RES = ConfigDict(extra="ignore")

FindingKind = Literal[
    "file_untracked",
    "file_missing",
    "document_no_vectors",
    "vectors_orphaned",
    "checksum_mismatch",
]
# The {action} path segment; anything else is a 422. ``download`` is the GET route.
FindingAction = Literal["reingest", "remove"]
# What the UI renders; "download" means the GET route.
OfferedAction = Literal["reingest", "remove", "download"]


class IntegrityRunStats(BaseModel):
    model_config = _RES
    skipped_legacy: int = 0
    checksum_checked: int = 0
    deleted_document_files: int = 0
    vectors_skipped: int = 0
    duration_ms: int = 0


class IntegrityRunCounts(BaseModel):
    model_config = _RES
    kinds: dict[FindingKind, int] = Field(default_factory=dict)  # open findings per kind
    stats: IntegrityRunStats = Field(default_factory=IntegrityRunStats)


class IntegrityRunOut(BaseModel):
    model_config = _RES
    id: int
    mode: Literal["full", "recheck"]
    trigger: Literal["schedule", "admin"]
    started_at: datetime
    finished_at: Optional[datetime] = None
    status: Literal["running", "done", "failed", "interrupted"]
    counts: IntegrityRunCounts
    error: Optional[str] = None


class IntegritySummaryResponse(BaseModel):
    model_config = _RES
    enabled: bool
    schedule: str  # "30 4 * * *"
    running: bool
    last_run: Optional[IntegrityRunOut] = None
    open_counts: dict[FindingKind, int]  # every kind present, 0 when none
    checksum_last_full_pass_at: Optional[datetime] = None


class IntegrityFindingOut(BaseModel):
    model_config = _RES
    id: int
    kind: FindingKind
    area: str
    path: Optional[str] = None
    user_id: Optional[str] = None
    detail: dict
    first_seen_at: datetime
    last_seen_at: datetime
    resolved_at: Optional[datetime] = None
    informational: bool  # area in {"inbox", "library"}
    actions: list[OfferedAction]
    # Why an expected action is absent, e.g. "This capture is already saved to memory…"
    actions_note: Optional[str] = None


class IntegrityFindingListResponse(BaseModel):
    model_config = _RES
    findings: list[IntegrityFindingOut]
    next_cursor: Optional[int] = None


class IntegrityRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["full", "recheck"]
    finding_ids: Optional[list[int]] = Field(default=None, max_length=200)


class IntegrityRunAccepted(BaseModel):
    model_config = _RES
    run_id: int


class IntegrityActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool  # "yes" / 1 are not a confirmation


class IntegrityActionResponse(BaseModel):
    model_config = _RES
    finding: IntegrityFindingOut
    # Plain words: "moved to integrity-removed/2026-11-24/…", "re-index queued (job 42)", …
    result: str
