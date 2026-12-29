# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Per-user privacy mode preferences (LUM-194)."""

from __future__ import annotations

from auth import UserContext
from authz import require_user
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from models.privacy_mode import MePrivacyModePatch
from models.privacy_mode import MePrivacyModeResponse

from services import privacy_mode as privacy_svc

router = APIRouter(
    prefix="/api/v1/me/privacy-mode",
    tags=["v1-privacy-mode"],
    dependencies=[Depends(require_user)],
)


@router.get("", response_model=MePrivacyModeResponse)
def get_my_privacy_mode(user: UserContext = Depends(require_user)):
    return MePrivacyModeResponse(**privacy_svc.get_me_privacy_mode(user.user_id))


@router.patch("", response_model=MePrivacyModeResponse)
def patch_my_privacy_mode(
    body: MePrivacyModePatch,
    user: UserContext = Depends(require_user),
):
    try:
        # Both can be refused: the level is checked first and the health choice is written
        # first, so a refusal of either saves nothing.
        if body.user_restriction is not None:
            privacy_svc.check_me_privacy_restriction(user.user_id, body.user_restriction)
        if body.health_online is not None:
            privacy_svc.set_health_may_go_online(user.user_id, body.health_online)
        if body.user_restriction is not None:
            privacy_svc.patch_me_privacy_mode(user.user_id, body.user_restriction)
        data = privacy_svc.get_me_privacy_mode(user.user_id)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="privacy_mode_update_failed") from None
    return MePrivacyModeResponse(**data)
