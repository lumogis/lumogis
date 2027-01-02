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
from models.api_v1 import ConversationSearchResponse
from models.api_v1 import ConversationSummariseResponse
from models.api_v1 import ConversationSummary
from models.api_v1 import MessageProposalRequest
from models.api_v1 import MessageProposalResponse
from models.api_v1 import MessageRatingRequest
from models.api_v1 import MessageRatingResponse
from services.conversations import ActionProposalNotFoundError
from services.conversations import ConversationNotFoundError

from services import chat_search
from services import conversations as conv_svc
from services import projects as projects_svc

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/conversations",
    tags=["v1-conversations"],
    dependencies=[Depends(require_user)],
)


_TITLE_MAX_CHARS = 200


def _visible_project_id(user: UserContext, project_id: str) -> str:
    """The canonical id of a project the caller can see (LUM-1040), else 422 / 404 / 503."""
    pid = projects_svc.canonical_id(project_id)
    if pid is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_project_id"},
        )
    try:
        return projects_svc.get_visible(user, pid).project_id
    except projects_svc.ProjectNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "project_not_found"}
        ) from exc
    except Exception as exc:  # noqa: BLE001 - a store failure is one outcome
        _log.warning("api_v1.conversations: project lookup failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "store_unavailable"},
        ) from exc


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
    # LUM-1040: only the caller's own chats in this project (pinned ones included in the
    # rows; the separate ``pinned`` list is empty). Never an implicit default.
    project_id: str | None = Query(default=None, max_length=36),
    # Only the caller's own archived chats; every other list leaves them out.
    archived: bool = Query(default=False),
) -> ConversationListResponse:
    """The caller's chats, newest first (LUM-994). ``next_cursor`` is opaque to clients."""
    scope_filter = {None: None, "mine": "personal", "household": "household"}[section]
    if archived:
        if section == "household":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"error": "invalid_archived_filter"},
            )
        scope_filter = "personal"
    project = None
    if project_id is not None:
        if section == "household":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"error": "invalid_project_filter"},
            )
        project = _visible_project_id(user, project_id)
        scope_filter = "personal"
    try:
        rows, next_cursor = conv_svc.list_conversations(
            user,
            limit=limit,
            cursor=cursor,
            scope_filter=scope_filter,
            **({"project_id": project} if project is not None else {}),
            **({"archived": True} if archived else {}),
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_cursor"},
        ) from exc
    # LUM-1014: the pinned chats ride on the first page only; they are not in ``rows``.
    # ``has_archived`` rides along for the same pages.
    own_first_page = cursor is None and section != "household" and project is None and not archived
    return ConversationListResponse(
        conversations=rows,
        next_cursor=next_cursor,
        pinned=conv_svc.list_pinned_conversations(user) if own_first_page else [],
        has_archived=own_first_page and conv_svc.has_archived_conversations(user),
    )


# Declared before ``GET /{conversation_id}``, or "search" would be read as a chat id.
@router.get("/search", response_model=ConversationSearchResponse)
def search_conversations(
    response: Response,
    user: UserContext = Depends(require_user),
    q: str = Query(..., max_length=200),
    limit: int = Query(default=chat_search.DEFAULT_LIMIT, ge=1, le=chat_search.MAX_LIMIT),
    cursor: str | None = None,
    project_id: str | None = Query(default=None, max_length=36),
) -> ConversationSearchResponse:
    """The caller's chats containing every word (title, a question or an answer), and
    household chats by their shared summary. Newest activity first; not ranked. Words are
    matched as parts of words, any case, literally (LUM-1049)."""

    def _fail(code: int, error: str, headers: dict[str, str] | None = None) -> HTTPException:
        return HTTPException(status_code=code, detail={"error": error}, headers=headers)

    project = _visible_project_id(user, project_id) if project_id is not None else None
    try:
        results, next_cursor = chat_search.search_chats(
            user,
            q,
            limit=limit,
            cursor=cursor,
            **({"project_id": project} if project is not None else {}),
        )
    except chat_search.QueryTooShortError as exc:
        raise _fail(status.HTTP_422_UNPROCESSABLE_ENTITY, "query_too_short") from exc
    except chat_search.TooManyWordsError as exc:
        raise _fail(status.HTTP_422_UNPROCESSABLE_ENTITY, "too_many_words") from exc
    except chat_search.InvalidCursorError as exc:
        raise _fail(status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid_cursor") from exc
    except chat_search.ChatSearchBusyError as exc:
        raise _fail(
            status.HTTP_503_SERVICE_UNAVAILABLE, "search_busy", {"Retry-After": "1"}
        ) from exc
    except chat_search.ChatSearchUnavailableError as exc:
        raise _fail(status.HTTP_503_SERVICE_UNAVAILABLE, "search_unavailable") from exc
    # Snippets are chat text: never cached.
    response.headers["Cache-Control"] = "no-store"
    return ConversationSearchResponse(results=results, next_cursor=next_cursor)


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
        project_id=body.project_id,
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
    move: dict = {}
    if "project_id" in body.model_fields_set:
        if body.project_id is not None:
            move["project_id"] = _visible_project_id(user, body.project_id)
        else:
            move["project_id"] = None
    try:
        return conv_svc.update_web_conversation(
            user_id=user.user_id,
            conversation_id=cid,
            title=title,
            model=body.model,
            pinned=body.pinned,
            **({"archived": body.archived} if body.archived is not None else {}),
            **move,
        )
    except projects_svc.ProjectNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "project_not_found"}
        ) from exc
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
        if body.pinned is None and body.archived is None:
            raise
        what = "archive" if body.archived is not None else "pin"
        raise _store_unavailable(what, cid, exc) from exc


def _store_unavailable(what: str, conversation_id: str, exc: Exception) -> HTTPException:
    """503 for a database failure in branch/fork/pin/archive; logs ids and the class only."""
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


@router.put(
    "/{conversation_id}/messages/{message_id}/proposal", response_model=MessageProposalResponse
)
def set_proposal_state(
    conversation_id: str,
    message_id: str,
    body: MessageProposalRequest,
    user: UserContext = Depends(require_user),
) -> MessageProposalResponse:
    """Remember that the member carried out or declined an answer's card (LUM-1212)."""
    cid = _parse_conversation_id(conversation_id)
    mid = _parse_message_id(message_id)
    try:
        conv_svc.set_proposal_state(user.user_id, cid, mid, body.state)
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "conversation_not_found"}
        ) from exc
    except conv_svc.NoProposalError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "message_not_found"}
        ) from exc
    except conv_svc.ProposalDoneError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail={"error": "already_done"}
        ) from exc
    except Exception as exc:
        raise _store_unavailable("proposal", cid, exc) from exc
    return MessageProposalResponse(state=body.state)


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
    if not result.postgres_deleted:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "conversation_delete_unavailable"},
        )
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
        seed = conv_svc.build_continue_seed(
            detail, summary_only=bool(body and body.summary_only), user_id=user.user_id
        )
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
