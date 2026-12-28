# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/hidden-names``: the household's names to hide before a question goes online.

Any signed-in member reads and replaces the whole list. The names are never logged and no
audit entry is written.
"""

from __future__ import annotations

from authz import require_user
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from models.api_v1 import HiddenNames

from services import hidden_names

MAX_LINES = 200
MAX_LINE_CHARS = 200
TOO_MUCH = f"Use at most {MAX_LINES} lines, each with at most {MAX_LINE_CHARS} characters."

router = APIRouter(
    prefix="/api/v1/hidden-names",
    tags=["v1-hidden-names"],
    dependencies=[Depends(require_user)],
)


@router.get("", response_model=HiddenNames)
def get_hidden_names() -> HiddenNames:
    return HiddenNames(names=hidden_names.saved_lines())


@router.put("", response_model=HiddenNames, dependencies=[Depends(require_same_origin)])
def put_hidden_names(body: HiddenNames) -> HiddenNames:
    lines = hidden_names.tidied(body.names)
    if len(lines) > MAX_LINES or any(len(line) > MAX_LINE_CHARS for line in lines):
        raise HTTPException(status_code=422, detail={"message": TOO_MUCH})
    hidden_names.save(lines)
    return HiddenNames(names=lines)
