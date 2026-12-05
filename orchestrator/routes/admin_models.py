# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``PUT /api/v1/admin/models/default`` — the household default model (LUM-1061).

OpenAPI: no docstring on the handler (FastAPI copies it into the document).
"""

from __future__ import annotations

import logging

from auth import UserContext
from authz import require_admin
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from models.api_v1 import HouseholdDefaultModelRequest
from models.api_v1 import HouseholdDefaultModelResponse

from services import default_model as default_model_svc

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin/models",
    tags=["admin-models"],
    dependencies=[Depends(require_admin)],
)


@router.put(
    "/default",
    response_model=HouseholdDefaultModelResponse,
    dependencies=[Depends(require_same_origin)],
    responses={422: {"description": "unknown_model, or model_disabled with its reason."}},
)
def put_household_default_model(
    body: HouseholdDefaultModelRequest,
    user: UserContext = Depends(require_admin),
) -> HouseholdDefaultModelResponse:
    try:
        stored = default_model_svc.set_household_default_model(
            body.model_id, actor_user_id=user.user_id
        )
    except default_model_svc.DefaultModelError as exc:
        _log.info("admin_models: household default refused — %s", exc.code)
        detail: dict = {"code": exc.code}
        if exc.reason is not None:
            detail["reason"] = exc.reason
        raise HTTPException(status_code=422, detail=detail) from None
    return HouseholdDefaultModelResponse(default_model_id=stored)
