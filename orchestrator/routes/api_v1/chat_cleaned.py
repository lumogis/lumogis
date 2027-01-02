# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Ask an online model with names and numbers hidden: preview, change, approve (LUM-1126).

The work is in ``services/cleaned_question.py``. A question that stays at home is a normal answer
(``state: "stays_home"``), not an error. No route logs a text, a value or a label list.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from auth import UserContext
from auth import get_user
from authz import require_user
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from models.api_v1 import CleanedChange
from models.api_v1 import CleanedItem
from models.api_v1 import CleanedLeftOut
from models.api_v1 import CleanedPart
from models.api_v1 import CleanedPreview
from models.api_v1 import CleanedQuestionRequest
from models.api_v1 import CleanedQuestionResponse
from models.api_v1 import CleanedSend
from models.api_v1 import CleanedSentItem
from models.api_v1 import CleanedSentResponse
from rate_limit import RequestRateLimiter
from routes.api_v1.chat import _HEARTBEAT_S
from routes.api_v1.chat import TurnIdsIn
from routes.api_v1.chat import _attachment_http_error
from routes.api_v1.chat import _begin_turn_or_http
from routes.api_v1.chat import _citations_to_dto
from routes.api_v1.chat import _finisher
from routes.api_v1.chat import _iterate_abandonable
from routes.api_v1.chat import _link_citations
from routes.api_v1.chat import _SavingStreamingResponse
from routes.api_v1.chat import _source_refs_for_save
from routes.api_v1.chat import _TurnRecorder
from routes.api_v1.chat import _uuid_or_422
from routes.chat import _privacy_mode_blocked_response
from routes.chat import stream_completion
from services.connector_credentials import ConnectorNotConfigured
from services.connector_credentials import CredentialUnavailable
from services.conversations import ConversationNotFoundError
from services.conversations import ReplaceTargetNotFoundError
from services.conversations import sent_text
from services.egress_guard import EgressBlockedError
from services.privacy_mode import PrivacyModeBlocked

from services import chat_attachments
from services import cleaned_question
from services import entity_links
from services import market_chat
from services import routing

_log = logging.getLogger(__name__)


router = APIRouter(
    prefix="/api/v1/chat/cleaned",
    tags=["v1-chat"],
    dependencies=[Depends(require_user)],
)

# Each preview holds a worker thread while the cleaner reads, and the cleaner takes one text at
# a time for the whole household.
_limiter = RequestRateLimiter(max_requests=12, window_seconds=60.0)


def _refuse(status: int, error: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"error": error})


def _changeable(call: Callable[[], Any]) -> Any:
    """Run a call on an open preview with its refusals as HTTP errors."""
    try:
        return call()
    except cleaned_question.DraftNotFound:
        raise _refuse(404, "preview_not_found") from None
    except cleaned_question.DraftBusy:
        raise _refuse(409, "already_sending") from None
    except cleaned_question.TextChanged:
        raise _refuse(409, "cleaned_text_changed") from None
    except cleaned_question.BadChange as exc:
        raise _refuse(422, exc.code) from None


def _preview(p: cleaned_question.Preview) -> CleanedQuestionResponse:
    return CleanedQuestionResponse(
        state="ready",
        left_out=_left_out(p.left_out),
        preview=CleanedPreview(
            id=p.id,
            model=p.model,
            digest=p.digest,
            system=p.system,
            text=p.text,
            hidden_items=p.hidden,
            expires_in_s=p.expires_in_s,
            parts=[
                CleanedPart(id=x.id, kind=x.kind, role=x.role, source=x.source, text=x.text)
                for x in p.parts
            ],
            items=[
                CleanedItem(
                    label=i.label,
                    value=i.value,
                    type=i.type,
                    unsure=i.unsure,
                    can_show=i.can_show,
                    shown=i.shown,
                )
                for i in p.items
            ],
        ),
    )


def _left_out(items: Any) -> list[CleanedLeftOut]:
    return [CleanedLeftOut(kind=x.kind, reason=x.reason, source=x.source) for x in items]


def _stays_home(exc: cleaned_question.StaysHome) -> CleanedQuestionResponse:
    return CleanedQuestionResponse(
        state="stays_home", reason=exc.reason, left_out=_left_out(exc.left_out)
    )


@router.post("", response_model=CleanedQuestionResponse)
def prepare_cleaned_question(body: CleanedQuestionRequest, request: Request) -> Any:
    user = get_user(request)
    # LUM-1211: a price check is Core's own answer, so nothing goes online.
    ours = body.question and market_chat.answer(
        user.user_id,
        body.question,
        saved=body.conversation_id is not None,
        web_search=False,
        has_files=bool(body.attachment_ids),
    )
    if ours:
        return CleanedQuestionResponse(state="core_command")
    if (body.question is None) == (body.question_message_id is None):
        raise _refuse(422, "one_question_needed")
    if body.conversation_id is None and (body.question_message_id or body.attachment_ids):
        raise _refuse(422, "needs_saved_chat")
    if body.conversation_id is not None and (body.history or body.temporary_chat_id):
        # Core reads a saved chat itself; it does not take the browser's word for it.
        raise _refuse(422, "history_not_accepted")
    if body.question_message_id is not None and body.attachment_ids:
        raise _refuse(422, "attachments_not_accepted")
    ids = {
        "conversation_id": body.conversation_id,
        "question_message_id": body.question_message_id,
        "temporary_id": body.temporary_chat_id,
    }
    checked = {
        k: _uuid_or_422(v, f"invalid_{k}") if v is not None else None for k, v in ids.items()
    }
    attachments = tuple(_uuid_or_422(i, "invalid_attachment_id") for i in body.attachment_ids)
    if not cleaned_question.allowed(user.user_id):
        return _privacy_mode_blocked_response(body.model)
    if not _limiter.check(user.user_id):
        raise _refuse(429, "rate_limited")
    ask = cleaned_question.Ask(
        model=body.model,
        question=body.question,
        history=tuple((m.role, m.content) for m in body.history if m.role != "system"),
        attachment_ids=attachments,
        **checked,
    )
    try:
        return _preview(_changeable(lambda: cleaned_question.prepare(user, ask)))
    except cleaned_question.StaysHome as exc:
        return _stays_home(exc)
    except HTTPException:
        raise
    except ConversationNotFoundError:
        raise _refuse(404, "conversation_not_found") from None
    except ReplaceTargetNotFoundError:
        raise _refuse(404, "message_not_found") from None
    except Exception as exc:  # noqa: BLE001 - nothing was sent
        refusal = _attachment_http_error(exc)
        if refusal is not None:
            raise refusal from None
        _log.warning("api_v1.chat_cleaned: no preview (%s)", type(exc).__name__)
        raise _refuse(503, "preview_unavailable") from None


@router.patch("/{preview_id}", response_model=CleanedQuestionResponse)
def change_cleaned_question(preview_id: str, body: CleanedChange, request: Request) -> Any:
    user_id = get_user(request).user_id
    try:
        return _preview(
            _changeable(
                lambda: cleaned_question.change(
                    user_id, preview_id, show=body.show, hide=body.hide, remove=body.remove
                )
            )
        )
    except cleaned_question.StaysHome as exc:
        return _stays_home(exc)


@router.delete("/{preview_id}", status_code=204)
def cancel_cleaned_question(preview_id: str, request: Request) -> Response:
    user_id = get_user(request).user_id
    _changeable(lambda: cleaned_question.cancel(user_id, preview_id))
    return Response(status_code=204)


@router.post("/{preview_id}/send")
def send_cleaned_question(preview_id: str, body: CleanedSend, request: Request) -> Any:
    """Send exactly the approved text. The answer is the ordinary chat stream."""
    user = get_user(request)
    user_id = user.user_id
    after = (
        _uuid_or_422(body.after_message_id, "invalid_message_id")
        if body.after_message_id is not None
        else None
    )
    question_id = (
        _uuid_or_422(body.user_message_id, "invalid_message_id")
        if body.user_message_id is not None
        else None
    )
    if not _changeable(lambda: cleaned_question.check_leaf(user_id, preview_id, after)):
        raise _refuse(409, "stale_history")
    try:
        claimed = _changeable(lambda: cleaned_question.claim(user_id, preview_id, body.digest))
    except cleaned_question.StaysHome as exc:
        raise _refuse(409, f"stays_home_{exc.reason}") from None
    except PrivacyModeBlocked:
        return _privacy_mode_blocked_response("cleaned")
    except HTTPException:
        raise
    except CredentialUnavailable:
        raise _refuse(503, "llm_provider_key_missing") from None
    except EgressBlockedError:
        raise _refuse(503, "egress_blocked") from None
    except (ConnectorNotConfigured, Exception) as exc:  # noqa: BLE001 - nothing was sent
        _log.warning("api_v1.chat_cleaned: provider unavailable (%s)", type(exc).__name__)
        raise _refuse(503, "llm_provider_unavailable") from None
    try:
        return _send(user, claimed, question_id, after)
    except BaseException:
        cleaned_question.finished(user_id, preview_id, complete=False)
        raise


def _send(
    user: UserContext, claimed: cleaned_question.Claim, question_id: str | None, after: str | None
) -> Any:
    user_id = user.user_id
    decision = claimed.route()
    citations = _citations_to_dto(_link_citations(user, list(claimed.citations)), user_id)
    turn, finish, ids = None, None, None
    if claimed.conversation_id is not None:
        if question_id is None:
            raise _refuse(422, "user_message_id_required")
        ids = TurnIdsIn(claimed.conversation_id, question_id, after, claimed.replaces)
        # A question asked again keeps its files. Read now: a failed send has moved them on.
        files = (
            chat_attachments.ids_of_question(user_id, claimed.conversation_id, claimed.replaces)
            if claimed.replaces is not None
            else list(claimed.attachment_ids)
        )
        source_refs = _source_refs_for_save(citations)
        turn = _begin_turn_or_http(
            user_id=user_id,
            ids=ids,
            question=claimed.question_raw,
            seed=[],
            model=claimed.model,
            attachment_ids=files,
            route=decision,
            # The chat keeps the model it had, so the next message does not go online as it is.
            conversation_model=claimed.chat_model,
            cleaned=claimed.record,
        )
        finish = _finisher(
            user_id=user_id,
            conversation_id=claimed.conversation_id,
            assistant_message_id=turn.assistant_message_id,
            source_refs=source_refs,
            route_guard=routing.ToolRouteGuard(withhold=False),
            path=decision.path,
        )
    # Nothing that can raise may stand between here and the response: the answer row is open.
    done: list[bool] = []
    try:
        routing.record_route(decision, user_id=user_id, surface="web")
        events: Any = cleaned_question.answer_events(claimed, on_complete=lambda: done.append(True))
        extra: dict[str, Any] = {"route": routing.route_dto_fields(decision)}
        recorder = None
        if turn is not None and finish is not None and ids is not None:
            extra["conversation"] = {
                "conversation_id": ids.conversation_id,
                "user_message_id": turn.user_message_id,
                "assistant_message_id": turn.assistant_message_id,
            }
            recorder = _TurnRecorder(
                events, finish, lambda text: entity_links.find_entry_refs(user, text)
            )

        def on_close() -> None:
            if recorder is not None:
                recorder.finalize()
            cleaned_question.finished(
                user_id,
                claimed.draft_id,
                complete=bool(done),
                saved_as=(
                    (turn.user_message_id, turn.assistant_message_id) if turn is not None else None
                ),
            )

        return _SavingStreamingResponse(
            _iterate_abandonable(
                stream_completion(
                    recorder if recorder is not None else events,
                    claimed.model,
                    context_citations=_stream_citations(citations),
                    extra_lumogis=extra,
                ),
                heartbeat_s=_HEARTBEAT_S,
            ),
            on_close=on_close,
            media_type="text/event-stream",
        )
    except Exception:
        if finish is not None:
            finish(content="", status="error")
        raise


def _stream_citations(citations: Any) -> list | None:
    from models.context_injection import DocumentCitation

    return [
        DocumentCitation(
            chunk_index=c.chunk_index,
            file_path=c.file_path,
            score=c.score,
            score_kind=c.score_kind,
            snippet=c.snippet,
            document_id=c.document_id,
            page_start=c.page_start,
            page_end=c.page_end,
            whose=c.whose,
        )
        for c in citations
    ] or None


@router.get("/sent/{conversation_id}/{message_id}", response_model=CleanedSentResponse)
def get_sent_text(conversation_id: str, message_id: str, request: Request) -> Any:
    """ "See what was sent": the exact text behind one of the member's own answers."""
    row = sent_text(
        get_user(request).user_id,
        _uuid_or_422(conversation_id, "invalid_conversation_id"),
        _uuid_or_422(message_id, "invalid_message_id"),
    )
    saved = row["cleaned"] if row else None
    if row is None or not isinstance(saved, dict):
        raise _refuse(404, "message_not_found")
    items = saved.get("items")
    return CleanedSentResponse(
        model=row.get("model") or "",
        sent_at=row["created_at"],
        system=str(saved.get("system") or ""),
        text=str(saved.get("text") or ""),
        items=[
            CleanedSentItem(
                label=str(i.get("label") or ""),
                value=str(i.get("value") or ""),
                type=str(i.get("type") or ""),
            )
            for i in (items if isinstance(items, list) else [])
            if isinstance(i, dict)
        ],
    )
