# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/me/email`` — labels and rules in your own words, and suggestions for missing
labels. Everything is the signed-in user's own; the work is in
``services/email_own_words.py``, ``email_label_ideas.py`` and ``email_moves.py``.
"""

from __future__ import annotations

from auth import UserContext
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import Response
from models.email_own_words import CountRequest
from models.email_own_words import CountResponse
from models.email_own_words import OlderRequest
from models.email_own_words import OlderResponse
from models.email_own_words import ReadRequest
from models.email_own_words import ReadResponse
from models.email_own_words import SaveRequest
from models.email_own_words import SaveResponse
from models.email_own_words import SuggestionsResponse
from models.email_own_words import TurnDownRequest
from models.email_taxonomy import TaxonomyPatch
from routes.api_v1.email_moves import limited

from services import email_label_ideas
from services import email_moves
from services import email_own_words

router = APIRouter(prefix="/api/v1/me/email", tags=["email-own-words"])
_WRITE = [Depends(require_same_origin)]


@router.post("/own-words/read", response_model=ReadResponse, dependencies=_WRITE)
def read_sentence(body: ReadRequest, user: UserContext = Depends(limited)):
    return email_own_words.read(user.user_id, body.text)


@router.post("/own-words/count", response_model=CountResponse, dependencies=_WRITE)
def count_older_mail(body: CountRequest, user: UserContext = Depends(limited)):
    return {"total": email_moves.count_older(user.user_id, body.match.model_dump())}


@router.post("/own-words/older", response_model=OlderResponse, dependencies=_WRITE)
def older_mail(body: OlderRequest, user: UserContext = Depends(limited)):
    match = body.match.model_dump() if body.match else None
    return email_moves.older(user.user_id, body.slug, match=match, key=body.key)


@router.post("/own-words/save", response_model=SaveResponse, dependencies=_WRITE)
def save_labels_and_rules(body: SaveRequest, user: UserContext = Depends(limited)):
    patch = TaxonomyPatch(categories=body.categories)
    return email_own_words.save(user.user_id, patch, body.rules)


@router.get("/label-suggestions", response_model=SuggestionsResponse)
def label_suggestions(user: UserContext = Depends(limited)):
    return {"suggestions": email_label_ideas.suggestions(user.user_id)}


@router.post("/label-suggestions/turn-down", status_code=204, dependencies=_WRITE)
def turn_down_suggestion(body: TurnDownRequest, user: UserContext = Depends(limited)):
    email_label_ideas.turn_down(user.user_id, body.key)
    return Response(status_code=204)
