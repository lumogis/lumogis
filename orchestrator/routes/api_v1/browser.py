# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/browser`` (LUM-1210): what the browser extension asks Core.

Signed in with a browser key (``auth._DEVICE_KEY_RULES``) or the member's own session.
``status`` and ``read-offer`` store and read no member data (``services/offer_reader.py``).
The ``searches`` routes are the searches a chat asked for (LUM-1211): the browser asks for
one, Core never connects to the browser. ``stop`` takes a session only.
"""

from __future__ import annotations

from uuid import UUID

from auth import UserContext
from authz import require_user
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Response
from models.browser import BrowserStatus
from models.browser import OfferFields
from models.browser import ReadOfferRequest
from models.browser import SearchAliveRequest
from models.browser import SearchAliveResponse
from models.browser import SearchResultRequest
from models.browser import TakeSearchRequest
from models.browser import TakeSearchResponse

from services import market_answer
from services import market_chat
from services import market_searches
from services import offer_reader

router = APIRouter(prefix="/api/v1/browser", tags=["browser"], dependencies=[Depends(require_user)])

_REFUSALS = {
    "no_home_model": (409, "This Lumogis has no model at home that can read offers."),
    "model_unavailable": (503, "The model at home isn't answering."),
    "model_error": (502, "The model couldn't read this offer."),
}


@router.get("/status", response_model=BrowserStatus)
def browser_status(user: UserContext = Depends(require_user)):
    model, tested = offer_reader.model_state(user.user_id)
    return BrowserStatus(model=model, model_tested=tested)


@router.post("/read-offer", response_model=OfferFields)
def read_offer(body: ReadOfferRequest, user: UserContext = Depends(require_user)):
    # A plain ``def``: the model call runs in the thread pool.
    try:
        return offer_reader.read_offer(
            user_id=user.user_id, wish=body.wish, title=body.title, text=body.text
        )
    except offer_reader.OfferReadError as exc:
        status, message = _REFUSALS[exc.code]
        raise HTTPException(status, detail={"code": exc.code, "message": message}) from None


@router.post("/searches/take", response_model=TakeSearchResponse)
def take_search(body: TakeSearchRequest, user: UserContext = Depends(require_user)):
    market_searches.seen(user.user_id, body.sites)
    market_searches.settle(user.user_id)
    found = None if body.busy else market_searches.take(user.user_id, body.sites)
    return TakeSearchResponse(search=found)


@router.post("/searches/{search_id}/alive", response_model=SearchAliveResponse)
def search_alive(
    search_id: UUID, body: SearchAliveRequest, user: UserContext = Depends(require_user)
):
    go_on = market_searches.heartbeat(user.user_id, str(search_id), body.done, body.total)
    return SearchAliveResponse(go_on=go_on)


@router.post("/searches/{search_id}/result", status_code=204)
def search_result(
    search_id: UUID, body: SearchResultRequest, user: UserContext = Depends(require_user)
):
    row = market_searches.running(user.user_id, str(search_id))
    if row is not None:
        price = row["max_price"]
        request = market_chat.Request(
            row["site"], row["words"], None if price is None else float(price)
        )
        text = market_answer.result_text(request, body.ending, body.offers, body.left_out)
        try:
            read = bool(body.offers)  # read by the model at home (``/offers/read``)
            if market_searches.finish(user.user_id, str(search_id), text, home_model=read):
                return Response(status_code=204)
        except market_searches.AnswerStillBeingWritten:
            # The extension sends it again.
            raise HTTPException(503, detail={"error": "answer_not_ready"}) from None
    raise HTTPException(404, detail={"error": "search_not_found"})


@router.post("/searches/{search_id}/stop", status_code=204)
def stop_search(search_id: UUID, user: UserContext = Depends(require_user)):
    if not market_searches.stop(user.user_id, str(search_id)):
        raise HTTPException(404, detail={"error": "search_not_found"})
    return Response(status_code=204)
