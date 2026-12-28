# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/me/email/moves`` — move mail to another category, offer the same for others,
list and undo what was sorted. Everything is the signed-in user's own; the work is in
``services/email_moves.py``.
"""

from __future__ import annotations

from typing import Literal

from auth import UserContext
from authz import require_user
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Response
from models.email_moves import LikeResponse
from models.email_moves import MoveRequest
from models.email_moves import MoveResponse
from models.email_moves import MoveRuleRequest
from models.email_moves import MoveRuleResponse
from models.email_moves import RecentResponse
from models.email_moves import UndoStepResponse
from rate_limit import RequestRateLimiter

from services import email_moves

limiter = RequestRateLimiter(max_requests=60, window_seconds=60.0)


def limited(user: UserContext = Depends(require_user)) -> UserContext:
    if not limiter.check(user.user_id):
        raise HTTPException(status_code=429, detail={"code": "rate_limited"})
    return user


router = APIRouter(prefix="/api/v1/me/email", tags=["email-moves"])
_WRITE = [Depends(require_same_origin)]


@router.post("/moves", response_model=MoveResponse, dependencies=_WRITE)
def move_mail(body: MoveRequest, user: UserContext = Depends(limited)):
    ids = [str(i) for i in body.signal_ids]
    return email_moves.move(user.user_id, ids, body.to, body.after_step)


@router.get("/moves/recent", response_model=RecentResponse)
def recently_sorted(user: UserContext = Depends(limited)):
    return {"steps": email_moves.recent(user.user_id)}


@router.get("/moves/{step_id}/like", response_model=LikeResponse)
def mail_like(
    step_id: int,
    by: Literal["sender", "domain"] = "sender",
    user: UserContext = Depends(limited),
):
    return email_moves.like(user.user_id, step_id, by)


@router.post("/moves/{step_id}/rule", response_model=MoveRuleResponse, dependencies=_WRITE)
def always_do_this(step_id: int, body: MoveRuleRequest, user: UserContext = Depends(limited)):
    return {"rule_id": email_moves.make_rule(user.user_id, step_id, body.like)}


@router.post(
    "/moves/{step_id}/undo",
    status_code=202,
    response_model=UndoStepResponse,
    dependencies=_WRITE,
)
def undo_step(step_id: int, user: UserContext = Depends(limited)):
    return email_moves.undo(user.user_id, step_id)


@router.post("/moves/{step_id}/dismiss", status_code=204, dependencies=_WRITE)
def dismiss_question(step_id: int, user: UserContext = Depends(limited)):
    email_moves.dismiss(user.user_id, step_id)
    return Response(status_code=204)
