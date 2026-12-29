# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/me/facts`` — the facts a member confirms (LUM-1222).

Every route acts for the signed-in member: there is no admin or household variant. Another
member's facts appear only once shared, and can't be changed here. Writes need the same
origin. The text is never logged.
"""

from __future__ import annotations

import uuid

from auth import UserContext
from authz import require_user
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Response
from models.facts import Fact
from models.facts import FactCreate
from models.facts import FactKeep
from models.facts import FactLimits
from models.facts import FactOffersResponse
from models.facts import FactPatch
from models.facts import FactsResponse

from services import facts as svc
from services import facts_notice

router = APIRouter(
    prefix="/api/v1/me/facts",
    tags=["v1-facts"],
    dependencies=[Depends(require_user)],
)

_WRITE = [Depends(require_same_origin)]


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail={"error": "fact_not_found"})


def _too_many() -> HTTPException:
    return HTTPException(status_code=409, detail={"error": "too_many_facts"})


@router.get("", response_model=FactsResponse)
def list_my_facts(user: UserContext = Depends(require_user)):
    return FactsResponse(
        facts=svc.list_for(user),
        offers=svc.offers(user.user_id),
        can_notice=facts_notice.can_notice(user.user_id),
        limits=FactLimits(),
    )


@router.get("/offers", response_model=FactOffersResponse)
def list_offers_of_chat(conversation_id: uuid.UUID, user: UserContext = Depends(require_user)):
    return FactOffersResponse(offers=svc.offers(user.user_id, str(conversation_id)))


@router.post(
    "",
    response_model=Fact,
    status_code=201,
    dependencies=_WRITE,
    responses={200: {"model": Fact, "description": "Already there"}},
)
def add_fact(body: FactCreate, response: Response, user: UserContext = Depends(require_user)):
    try:
        saved = svc.add(user.user_id, fact_id=str(body.id), text=body.text, source="typed")
    except svc.TooManyFacts:
        raise _too_many() from None
    except svc.IdTaken:
        raise HTTPException(status_code=409, detail={"error": "id_taken"}) from None
    if not saved.created:
        response.status_code = 200
    return saved.fact


@router.patch("/{fact_id}", response_model=Fact, dependencies=_WRITE)
def change_fact(fact_id: uuid.UUID, body: FactPatch, user: UserContext = Depends(require_user)):
    fact = svc.change(user.user_id, str(fact_id), text=body.text, shared=body.shared)
    if fact is None:
        raise _not_found()
    return fact


@router.delete("/{fact_id}", status_code=204, dependencies=_WRITE)
def delete_fact(fact_id: uuid.UUID, user: UserContext = Depends(require_user)) -> Response:
    if not svc.delete(user.user_id, str(fact_id)):
        raise _not_found()
    return Response(status_code=204)


@router.post("/{fact_id}/keep", response_model=Fact, dependencies=_WRITE)
def keep_offer(
    fact_id: uuid.UUID,
    body: FactKeep | None = None,
    user: UserContext = Depends(require_user),
):
    try:
        fact = svc.keep(user.user_id, str(fact_id), body.text if body else None)
    except svc.TooManyFacts:
        raise _too_many() from None
    if fact is None:
        raise _not_found()
    return fact


@router.post("/{fact_id}/dismiss", status_code=204, dependencies=_WRITE)
def dismiss_offer(fact_id: uuid.UUID, user: UserContext = Depends(require_user)) -> Response:
    if not svc.dismiss(user.user_id, str(fact_id)):
        raise _not_found()
    return Response(status_code=204)
