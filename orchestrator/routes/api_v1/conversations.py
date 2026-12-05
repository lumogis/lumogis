# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Conversation history API — browse, continue, delete (LUM-162)."""

from __future__ import annotations

import logging
import uuid
from typing import Literal

from auth import UserContext
from authz import require_user
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Response
from fastapi import status
from models.api_v1 import ConversationBranchRequest
from models.api_v1 import ConversationContinueRequest
from models.api_v1 import ConversationContinueResponse
from models.api_v1 import ConversationCreateRequest
from models.api_v1 import ConversationDeleteResponse
from models.api_v1 import ConversationDetail
from models.api_v1 import ConversationForkRequest
from models.api_v1 import ConversationListResponse
from models.api_v1 import ConversationMessage
from models.api_v1 import ConversationMessageAppendRequest
from models.api_v1 import ConversationPatchRequest
from models.api_v1 import ConversationSummariseResponse
from models.api_v1 import ConversationSummary
from models.api_v1 import MessageRatingRequest
from models.api_v1 import MessageRatingResponse
from services.conversations import ActionProposalNotFoundError
from services.conversations import ConversationNotFoundError

from services import conversations as conv_svc

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/conversations",
    tags=["v1-conversations"],
    dependencies=[Depends(require_user)],
)


_TITLE_MAX_CHARS = 200


def _parse_conversation_id(conversation_id: str) -> str:
    try:
        return str(uuid.UUID(conversation_id))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_conversation_id"},
        ) from exc


@router.get("", response_model=ConversationListResponse)
def list_conversations(
    user: UserContext = Depends(require_user),
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = None,
    # LUM-1048: ``mine`` (own chats) or ``household`` (other members' shared chats).
    # ``None`` = the old union of both — unused by Lumogis Web since LUM-1048; kept for
    # other clients.
    section: Literal["mine", "household"] | None = Query(default=None),
) -> ConversationListResponse:
    """The caller's chats, newest first (LUM-994). ``next_cursor`` is opaque to clients."""
    scope_filter = {None: None, "mine": "personal", "household": "household"}[section]
    try:
        rows, next_cursor = conv_svc.list_conversations(
            user, limit=limit, cursor=cursor, scope_filter=scope_filter
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_cursor"},
        ) from exc
    # LUM-1014: the pinned chats ride on the first page only; they are not in ``rows``.
    pinned = (
        conv_svc.list_pinned_conversations(user)
        if cursor is None and section != "household"
        else []
    )
    return ConversationListResponse(conversations=rows, next_cursor=next_cursor, pinned=pinned)


# NOTE (LUM-994): kept for compatibility; Lumogis Web no longer creates empty chats —
# a chat exists on the server from its first sent message.
@router.post("", response_model=ConversationSummary, status_code=status.HTTP_201_CREATED)
def create_conversation(
    body: ConversationCreateRequest,
    user: UserContext = Depends(require_user),
) -> ConversationSummary:
    return conv_svc.create_web_conversation(
        user_id=user.user_id,
        title=body.title,
        model=body.model,
    )


@router.get("/{conversation_id}", response_model=ConversationDetail)
def get_conversation(
    conversation_id: str,
    user: UserContext = Depends(require_user),
) -> ConversationDetail:
    cid = _parse_conversation_id(conversation_id)
    try:
        return conv_svc.get_conversation(user, cid)
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "conversation_not_found"},
        ) from exc


@router.put("/{conversation_id}", response_model=ConversationSummary)
def patch_conversation(
    conversation_id: str,
    body: ConversationPatchRequest,
    user: UserContext = Depends(require_user),
) -> ConversationSummary:
    cid = _parse_conversation_id(conversation_id)
    title = body.title
    if title is not None:
        title = title.strip()
        if not title or len(title) > _TITLE_MAX_CHARS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"error": "invalid_title"},
            )
    try:
        return conv_svc.update_web_conversation(
            user_id=user.user_id,
            conversation_id=cid,
            title=title,
            model=body.model,
            pinned=body.pinned,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "conversation_not_found"},
        ) from exc
    except conv_svc.TooManyPinnedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "too_many_pinned"},
        ) from exc
    except Exception as exc:
        if body.pinned is None:
            raise
        raise _store_unavailable("pin", cid, exc) from exc


def _store_unavailable(what: str, conversation_id: str, exc: Exception) -> HTTPException:
    """503 for a database failure in branch/fork/pin; the log carries ids and the class only."""
    _log.warning(
        "api_v1.conversations: %s failed conversation_id=%s (%s)",
        what,
        conversation_id,
        type(exc).__name__,
    )
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={"error": "conversation_store_unavailable"},
    )


def _parse_message_id(message_id: str) -> str:
    try:
        return str(uuid.UUID(message_id))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_message_id"},
        ) from exc


@router.post("/{conversation_id}/branch", response_model=ConversationDetail)
def switch_branch(
    conversation_id: str,
    body: ConversationBranchRequest,
    user: UserContext = Depends(require_user),
) -> ConversationDetail:
    """Show the version that holds ``message_id`` and return the chat (LUM-1014)."""
    cid = _parse_conversation_id(conversation_id)
    mid = _parse_message_id(body.message_id)
    try:
        return conv_svc.switch_branch(user, cid, mid)
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "conversation_not_found"},
        ) from exc
    except conv_svc.ReplaceTargetNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "message_not_found"},
        ) from exc
    except conv_svc.AnswerInProgressError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "answer_in_progress"},
        ) from exc
    except Exception as exc:
        raise _store_unavailable("branch", cid, exc) from exc


@router.post(
    "/{conversation_id}/fork",
    response_model=ConversationSummary,
    status_code=status.HTTP_201_CREATED,
)
def fork_conversation(
    conversation_id: str,
    body: ConversationForkRequest,
    user: UserContext = Depends(require_user),
) -> ConversationSummary:
    """Copy the path up to the answer ``message_id`` into a new chat (LUM-1014)."""
    cid = _parse_conversation_id(conversation_id)
    mid = _parse_message_id(body.message_id)
    try:
        return conv_svc.fork_conversation(user, cid, mid)
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "conversation_not_found"},
        ) from exc
    except conv_svc.ReplaceTargetNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "message_not_found"},
        ) from exc
    except conv_svc.ForkNeedsAnswerError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "fork_needs_answer"},
        ) from exc
    except conv_svc.AnswerInProgressError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "answer_in_progress"},
        ) from exc
    except Exception as exc:
        raise _store_unavailable("fork", cid, exc) from exc


def _rating_errors(exc: Exception, cid: str, action: str) -> HTTPException:
    """Map the rating service's refusals; anything else is a store failure (LUM-1047)."""
    if isinstance(exc, ConversationNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "conversation_not_found"}
        )
    if isinstance(exc, conv_svc.ReplaceTargetNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "message_not_found"}
        )
    if isinstance(exc, conv_svc.NotAnAnswerError):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"error": "not_an_answer"}
        )
    if isinstance(exc, conv_svc.AnswerInProgressError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail={"error": "answer_in_progress"}
        )
    return _store_unavailable(action, cid, exc)


@router.put("/{conversation_id}/messages/{message_id}/rating", response_model=MessageRatingResponse)
def rate_message(
    conversation_id: str,
    message_id: str,
    body: MessageRatingRequest,
    user: UserContext = Depends(require_user),
) -> MessageRatingResponse:
    """Rate one of the caller's answers up or down; changes an earlier rating (LUM-1047)."""
    cid = _parse_conversation_id(conversation_id)
    mid = _parse_message_id(message_id)
    try:
        conv_svc.set_message_rating(user.user_id, cid, mid, 1 if body.rating == "up" else -1)
    except Exception as exc:
        raise _rating_errors(exc, cid, "rating") from exc
    return MessageRatingResponse(message_id=mid, rating=body.rating)


@router.delete(
    "/{conversation_id}/messages/{message_id}/rating",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    response_class=Response,
)
def unrate_message(
    conversation_id: str,
    message_id: str,
    user: UserContext = Depends(require_user),
) -> Response:
    """Remove the caller's rating of an answer; 204 even when there was none (LUM-1047)."""
    cid = _parse_conversation_id(conversation_id)
    mid = _parse_message_id(message_id)
    try:
        conv_svc.clear_message_rating(user.user_id, cid, mid)
    except Exception as exc:
        raise _rating_errors(exc, cid, "rating") from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{conversation_id}", response_model=ConversationDeleteResponse)
def delete_conversation(
    conversation_id: str,
    user: UserContext = Depends(require_user),
) -> ConversationDeleteResponse:
    cid = _parse_conversation_id(conversation_id)
    try:
        result = conv_svc.delete_conversation(user.user_id, cid)
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "conversation_not_found"},
        ) from exc
    return ConversationDeleteResponse(
        deleted=True,
        conversation_id=cid,
        partial=result.partial,
    )


@router.post(
    "/{conversation_id}/summarise",
    response_model=ConversationSummariseResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def summarise_conversation(
    conversation_id: str,
    user: UserContext = Depends(require_user),
) -> ConversationSummariseResponse:
    """Ask for this chat's summary now (New chat, switching away, Share) — LUM-994.

    Queues a ``chat_summary`` job when one is due; ``status`` says why when not
    (``unavailable`` = no local summary model, not an error). A missing, foreign or
    purged chat is the same 404.
    """
    cid = _parse_conversation_id(conversation_id)
    try:
        result = conv_svc.queue_chat_summary(user.user_id, cid, respect_retry_backoff=False)
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "conversation_not_found"},
        ) from exc
    return ConversationSummariseResponse(status=result)


# NOTE (LUM-994): ``/continue`` and ``POST /messages`` below are no longer Lumogis Web's
# turn path. They are kept for the legacy-thread upload, other clients and the continue
# seed; retire them when nothing calls them.
@router.post("/{conversation_id}/continue", response_model=ConversationContinueResponse)
def continue_conversation(
    conversation_id: str,
    body: ConversationContinueRequest | None = None,
    user: UserContext = Depends(require_user),
) -> ConversationContinueResponse:
    cid = _parse_conversation_id(conversation_id)
    try:
        detail = conv_svc.get_conversation(user, cid)
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "conversation_not_found"},
        ) from exc
    try:
        seed = conv_svc.build_continue_seed(detail, summary_only=bool(body and body.summary_only))
    except conv_svc.SummaryNotReadyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "summary_not_ready"},
        ) from exc
    return ConversationContinueResponse(seed_messages=seed)


@router.post(
    "/{conversation_id}/messages",
    response_model=ConversationMessage,
    status_code=status.HTTP_201_CREATED,
)
def append_message(
    conversation_id: str,
    body: ConversationMessageAppendRequest,
    user: UserContext = Depends(require_user),
) -> ConversationMessage:
    cid = _parse_conversation_id(conversation_id)
    mid = _parse_conversation_id(body.message_id)
    try:
        return conv_svc.append_web_message(
            user_id=user.user_id,
            conversation_id=cid,
            message_id=mid,
            role=body.role,
            content=body.content,
            model=body.model,
            source_refs=body.source_refs,
            action_proposal_id=body.action_proposal_id,
        )
    except ActionProposalNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_action_proposal"},
        ) from exc
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "conversation_not_found"},
        ) from exc
