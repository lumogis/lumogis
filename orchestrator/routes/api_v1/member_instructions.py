# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/me/instructions`` — a member's own personal instructions (LUM-1018).

The row is addressed only by the session's ``user_id``; there is no admin, household or
by-id variant. The text is never logged.
"""

from __future__ import annotations

import logging

from auth import UserContext
from authz import require_user
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from models.member_instructions import MemberInstructionsLimits
from models.member_instructions import MemberInstructionsPut
from models.member_instructions import MemberInstructionsResponse
from ports.metadata_store import PoolExhaustedError

from services import facts
from services import member_instructions as svc

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/me/instructions",
    tags=["v1-member-instructions"],
    dependencies=[Depends(require_user)],
)


def _response(mi: svc.MemberInstructions, user: UserContext) -> MemberInstructionsResponse:
    return MemberInstructionsResponse(
        about_you=mi.about_you,
        answer_style=mi.answer_style,
        enabled=mi.enabled,
        use_facts=mi.use_facts,
        notice_facts=mi.notice_facts,
        active=svc.is_active(mi) or (mi.use_facts and facts.any_for(user)),
        limits=MemberInstructionsLimits(),
        updated_at=mi.updated_at,
    )


@router.get("", response_model=MemberInstructionsResponse)
def get_my_instructions(user: UserContext = Depends(require_user)):
    return _response(svc.get(user.user_id), user)


@router.put(
    "",
    response_model=MemberInstructionsResponse,
    dependencies=[Depends(require_same_origin)],
)
def put_my_instructions(
    body: MemberInstructionsPut,
    user: UserContext = Depends(require_user),
):
    try:
        given = body.model_dump()
        if body.use_facts is None and body.about_you is not None and body.enabled is not None:
            # A page from before LUM-1222 is still open: its one switch meant About you too.
            given["use_facts"] = body.enabled
        mi = svc.put(user.user_id, **given)
    except PoolExhaustedError:
        raise  # the app answers 503 + Retry-After (LUM-816): busy, not broken
    except Exception as exc:
        _log.warning("member_instructions update failed exc=%s", type(exc).__name__)
        raise HTTPException(status_code=500, detail="member_instructions_update_failed") from None
    return _response(mi, user)
