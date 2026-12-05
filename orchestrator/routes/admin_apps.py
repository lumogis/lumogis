# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``GET /api/v1/admin/apps`` — every optional part and its status (LUM-1061).

OpenAPI: no docstring on the handler (FastAPI copies it into the document).
"""

from __future__ import annotations

from authz import require_admin
from fastapi import APIRouter
from fastapi import Depends
from models.api_v1 import AdminAppsResponse

from services import admin_apps

router = APIRouter(
    prefix="/api/v1/admin/apps",
    tags=["admin-apps"],
    dependencies=[Depends(require_admin)],
)


@router.get("", response_model=AdminAppsResponse)
def get_admin_apps() -> AdminAppsResponse:
    return AdminAppsResponse.model_validate({"parts": admin_apps.app_parts()})
