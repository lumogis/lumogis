# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Chat completions + model listing for the v1 web façade.

Wraps :func:`loop.ask_stream` with a client-shaped DTO contract. SSE
chunk shape is identical to the existing OpenAI-shaped
``/v1/chat/completions`` route — the web client reuses the same parser
on both surfaces, so this module deliberately delegates to
:func:`routes.chat.stream_completion` to avoid drift.

Shipped behaviour pinned by the plan:

* ``messages[-1].content`` becomes ``question``; the rest becomes ``history``.
* ``user_id`` (keyword-only on :func:`loop.ask_stream`) is sourced from
  :func:`auth.get_user` so per-user LLM provider keys + per-user audit
  attribution work end-to-end.
* Last-message-is-user / system-message-position rules are enforced
  here so the SPA gets a deterministic 400 instead of a confusing 500
  later in the LLM stack.
"""

from __future__ import annotations

import asyncio
import contextvars
import dataclasses
import logging
import threading
import uuid as _uuid
from typing import Any
from typing import Callable
from typing import NamedTuple
from typing import Sequence
from uuid import uuid4

import anyio
from auth import UserContext
from auth import get_user
from authz import require_user
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import status
from fastapi.responses import StreamingResponse
from loop import ask
from loop import ask_stream
from models.api_v1 import STEPS_MAX
from models.api_v1 import THINKING_MAX_CHARS
from models.api_v1 import ChatAttachmentTurnInfo
from models.api_v1 import ChatCompletionRequest
from models.api_v1 import ChatCompletionResponse
from models.api_v1 import ChatMessageDTO
from models.api_v1 import ChatRouteDTO
from models.api_v1 import ConversationMessageAppendRequest
from models.api_v1 import DocumentCitationDTO
from models.api_v1 import EntryRefDTO
from models.api_v1 import LumogisChatExtensions
from models.api_v1 import ModelDescriptor
from models.api_v1 import ModelsResponse
from models.api_v1 import WebSourceDTO
from models.stream import StreamEvent
from pydantic import ValidationError
from routes.chat import _privacy_mode_blocked_response
from routes.chat import build_injected_context
from routes.chat import should_prepend_local_loading_note
from routes.chat import stream_completion
from services.connector_credentials import ConnectorNotConfigured
from services.connector_credentials import CredentialUnavailable
from services.conversations import EMPTY_ANSWER_TEXT
from services.conversations import AnswerInProgressError
from services.conversations import ConversationNotFoundError
from services.conversations import DuplicateMessageError
from services.conversations import ReplaceTargetNotFoundError
from services.conversations import StaleHistoryError
from services.conversations import begin_turn
from services.conversations import finish_turn
from services.conversations import path_ids_for_turn
from services.document_scope import resolve_citation_documents
from services.document_scope import whose_label
from services.text_safety import storable
from services.turn_taint import TurnProvenance
from starlette.concurrency import run_in_threadpool

import config
from services import chat_attachments as attachments_svc
from services import cleaned_question
from services import context_budget
from services import entity_links
from services import member_instructions as member_instructions_svc
from services import note_links as note_links_svc
from services import projects as projects_svc
from services import routing
from services import standard_model
from services import web_search as web_search_svc

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1",
    tags=["v1-chat"],
    dependencies=[Depends(require_user)],
)


# ── LUM-994: saving a turn ──────────────────────────────────────────────

# What a reopened chat shows when the model ended an answer with no text; the same
# words the browser used to show for it. Never sent back to the model.
_EMPTY_ANSWER_TEXT = EMPTY_ANSWER_TEXT
# The legacy ``POST /messages`` item cap (``source_refs`` max_length), read from its model.
_MAX_SAVED_SOURCE_REFS: int = next(
    m.max_length
    for m in ConversationMessageAppendRequest.model_fields["source_refs"].metadata
    if getattr(m, "max_length", None) is not None
)


def _final_status(text: str, error_seen: bool, ended: bool) -> tuple[str, str]:
    """``(status, content)`` an answer is saved with.

    ``error``: an error event was streamed (the saved text is what the user saw, the
    error line included) or the source raised. ``ended`` with no non-whitespace text is
    also an ``error`` with ``_EMPTY_ANSWER_TEXT``: a saved empty ``complete`` row would
    be replayed to the model on every later turn. ``complete`` when the source ran to
    its end; otherwise ``stopped`` (Stop, closed tab, dropped connection).
    """
    if error_seen:
        return "error", text
    if ended:
        if not text.strip():
            return "error", _EMPTY_ANSWER_TEXT
        return "complete", text
    return "stopped", text


def _short_step(data: dict) -> dict:
    """A copy of a step with its texts cut to what is saved: a long one would drop the step."""
    step = dict(data)
    if isinstance(step.get("label"), str):
        step["label"] = step["label"][:80]
    if isinstance(step.get("tool"), str):
        step["tool"] = step["tool"][:128]
    return step


class _TurnRecorder:
    """Passes the model's events through and remembers what the browser was sent.

    Thread-safe: ``finalize`` runs in a worker thread (from the response's ``finally``)
    while another worker may still be inside ``next()`` on the source. It accumulates
    the contents of ``text`` **and** ``error`` events in order, exactly as
    ``stream_completion`` forwards them (the error content is user-facing); ignores
    ``tool_status``; notes the first error; and after ``finalize`` drops late chunks.
    ``finalize`` never touches the source; the iterating path closes it when it is closed
    itself (LUM-1055), in the thread that iterates.

    LUM-1013: it also keeps the model's ``thinking`` (capped at ``THINKING_MAX_CHARS``),
    the ``step`` dicts (at most ``STEPS_MAX``) and the ``model`` event, and saves them
    beside the answer. Thinking never joins the answer text.
    """

    def __init__(
        self,
        source: Any,
        finish: Callable[..., None],
        link_entries: Callable[[str], list[dict]] | None = None,
    ) -> None:
        self._source = source
        self._finish = finish
        self._link_entries = link_entries
        self._entry_refs: list[dict] = []
        self._lock = threading.Lock()
        self._parts: list[str] = []
        self._error = False
        self._cut_off = False
        self._ended = False
        self._finalized = False
        self._thinking: list[str] = []
        self._thinking_len = 0
        self._thinking_cut = False
        self._steps: list[dict] = []
        self._model: str | None = None

    def _note_display(self, event: Any) -> None:
        """Remember thinking, a step or the running model (LUM-1013). Caller holds the lock."""
        if event.type == "thinking" and event.content:
            room = THINKING_MAX_CHARS - self._thinking_len
            if room <= 0:
                self._thinking_cut = True
            else:
                piece = event.content[:room]
                self._thinking.append(piece)
                self._thinking_len += len(piece)
                if len(piece) < len(event.content):
                    self._thinking_cut = True
        elif event.type == "step" and isinstance(event.data, dict):
            if len(self._steps) < STEPS_MAX:
                self._steps.append(_short_step(event.data))
        elif event.type == "model":
            self._model = event.content or None

    def __iter__(self):
        try:
            for event in self._source:
                with self._lock:
                    if not self._finalized and event.type in ("text", "error"):
                        self._parts.append(event.content)
                        if event.type == "error":
                            self._error = True
                    elif not self._finalized and event.type == "cut_off":
                        self._cut_off = True  # LUM-1015
                    elif not self._finalized:
                        self._note_display(event)
                yield event
        except Exception:
            with self._lock:
                self._error = True
            raise
        finally:
            _close_quietly(self._source)  # LUM-1055: never raise from teardown
        # LUM-1037: ``_ended`` is set before the match, not after it. The match is a database
        # query plus a scan, and a client that leaves during it (phone locks, tab closes)
        # makes the response call ``finalize()``, which must then save ``complete`` (without
        # links), not ``stopped``.
        with self._lock:
            self._ended = True  # the source ran to its end: the answer is complete from here on
            text, error, finalized = "".join(self._parts), self._error, self._finalized
        refs: list[dict] = []
        if self._link_entries is not None and not error and not finalized and text.strip():
            try:
                refs = self._link_entries(text)  # find_entry_refs: never raises; outside the lock
            except Exception as exc:  # noqa: BLE001 — a display feature must never cost the answer
                _log.warning("api_v1.chat: entry match failed (%s)", type(exc).__name__)
                refs = []
        with self._lock:
            if self._finalized:
                refs = []  # finalize already saved the answer (client left during the match)
            else:
                self._entry_refs = refs
        if refs:
            # Recorded above before this yield, so a client that closes on this last chunk
            # still gets its answer saved with its links.
            yield StreamEvent(type="entries", content="", data={"entities": refs})

    def finalize(self) -> None:
        """Save the answer once. Idempotent; never raises (``finish_turn`` swallows)."""
        with self._lock:
            if self._finalized:
                return
            self._finalized = True
            # Cleaned here so that an answer of only zero characters counts as no content.
            text, error, ended = storable("".join(self._parts)), self._error, self._ended
            cut_off = self._cut_off
            thinking = "".join(self._thinking)
            if self._thinking_cut:
                thinking += "…"
            steps = list(self._steps)
            model = self._model
            entry_refs = list(self._entry_refs)
        status_, content = _final_status(text, error, ended)
        if status_ == "error" and content == _EMPTY_ANSWER_TEXT:
            _log.info("api_v1.chat: the model returned no content (answer saved as error)")
        # An error wins over a cut-off; Stop before the end is "stopped" (LUM-1015).
        # Only what exists is passed, so a plain turn calls ``finish`` exactly as before.
        extra: dict[str, Any] = {}
        if thinking.strip():
            extra["thinking"] = thinking
        if steps:
            extra["steps"] = steps
        if model:
            extra["model"] = model
        if entry_refs and status_ == "complete":
            extra["entity_refs"] = entry_refs  # LUM-1037: a stopped or failed answer has none
        self._finish(
            content=content,
            status=status_,
            cut_off=cut_off and status_ == "complete",
            **extra,
        )


# LUM-1015: an SSE comment line every this many seconds while the model has produced
# nothing, so the browser can tell a slow model from a dead connection.
_HEARTBEAT_S = 15.0
_PING = ": ping\n\n"

# LUM-1042: the system-text layer of a voice-mode turn (``voice: true``). Lumogis's own
# text; kept short because it costs history budget on every spoken turn.
_VOICE_NOTE = (
    "The member is talking with you out loud and your answer will be read aloud. "
    "Answer in a few short, plain spoken sentences unless they ask for more. "
    "Do not use tables, lists, headings, links, code, emoji or Markdown. "
    "Say numbers and dates the way a person would say them."
)


def _consume_task_result(task: "asyncio.Future[Any]") -> None:
    """Retrieve a late exception of an abandoned ``next()``, so it is never logged unretrieved."""
    if not task.cancelled():
        task.exception()


def _close_quietly(iterator: Any) -> None:
    """Close ``iterator`` if it can be closed; log a failure by class name, never raise."""
    close = getattr(iterator, "close", None)
    if close is None:
        return
    try:
        close()
    except Exception as exc:  # noqa: BLE001 — teardown of a stopped answer must not raise
        _log.warning(
            "api_v1.chat: closing a stopped answer's stream failed (%s)", type(exc).__name__
        )


class _AbandonableSteps:
    """Steps a sync iterator one ``next()`` at a time from worker threads, and closes it once
    nobody is running it (LUM-1055).

    A generator cannot be closed from another thread while its ``next()`` runs ("generator
    already executing"), so ``abandon()`` never closes directly while a step is in flight:
    the worker that is inside ``next()`` closes it when the call returns. With no step in
    flight, a short daemon thread closes it, so the event loop never runs the chain's
    teardown. Limit: a Stop during prefill or a long tool call frees the model only when
    that ``next()`` returns (for a local model usually at the first token); removing that
    needs a cancel path on the LLM port (LUM-1056).

    All flags are guarded by one lock that is held only around flag reads and writes,
    never around ``next()`` or ``close()``.
    """

    def __init__(self, iterable: Any) -> None:
        self._iterator = iter(iterable)
        self._lock = threading.Lock()
        self._in_flight = False
        self._abandoned = False
        self._finished = False  # a step returned ``done`` or raised
        self._closed = False  # a close has been claimed

    def step(self, done: object) -> Any:
        """One ``next()``; runs in a worker thread. Returns ``done`` at the end."""
        with self._lock:
            if self._abandoned:
                return done  # a worker that starts after Stop never advances the model
            self._in_flight = True
        try:
            try:
                item = next(self._iterator, done)
            except BaseException:
                with self._lock:
                    self._finished = True
                raise
            if item is done:
                with self._lock:
                    self._finished = True
            return item
        finally:
            with self._lock:
                self._in_flight = False
                close_now = self._abandoned and not self._finished and not self._closed
                if close_now:
                    self._closed = True
            if close_now:
                self._close()

    def abandon(self) -> None:
        """Nobody will read more. Any thread, never blocks, idempotent."""
        with self._lock:
            if self._abandoned:
                return
            self._abandoned = True
            if self._in_flight or self._finished or self._closed:
                return  # the in-flight step closes, or there is nothing to close
            self._closed = True
        try:
            self._spawn_close()
        except Exception as exc:  # noqa: BLE001 — e.g. RuntimeError("can't start new thread")
            _log.warning(
                "api_v1.chat: could not start the close thread (%s); closing inline",
                type(exc).__name__,
            )
            self._close()  # idle path: no step is in flight, and ``step`` never advances now

    def _spawn_close(self) -> None:
        # A copy of the request's context, like every anyio worker step of the chain.
        ctx = contextvars.copy_context()
        threading.Thread(
            target=ctx.run, args=(self._close,), name="lumogis-chat-close", daemon=True
        ).start()

    def _close(self) -> None:
        """The only place that starts the chain's teardown. Never raises."""
        _close_quietly(self._iterator)
        _log.debug("api_v1.chat: closed a stopped answer's stream")


async def _iterate_abandonable(iterable: Any, *, heartbeat_s: float | None = None):
    """Async view of a sync iterator whose worker thread can be abandoned on cancel.

    With ``heartbeat_s`` it yields ``": ping\\n\\n"`` each time that many seconds pass
    while the next item is still being waited for (LUM-1015). The pings are written
    after ``stream_completion``, so ``_TurnRecorder`` never sees them. A ping write that
    fails (client gone) makes Starlette cancel or close the response; the generator then
    leaves through the ``finally``, which abandons the worker thread exactly as a cancel
    does. A silent model no longer hides a dead client until its next token.

    When the generator is closed or cancelled it abandons the worker **and** hands the
    close of the sync iterator to ``_AbandonableSteps`` (LUM-1055).
    """
    steps = _AbandonableSteps(iterable)
    done = object()
    try:
        if heartbeat_s is None:
            while True:
                item = await anyio.to_thread.run_sync(steps.step, done, abandon_on_cancel=True)
                if item is done:
                    return
                yield item
        while True:
            task = asyncio.ensure_future(
                anyio.to_thread.run_sync(steps.step, done, abandon_on_cancel=True)
            )
            try:
                while True:
                    finished, _ = await asyncio.wait({task}, timeout=heartbeat_s)
                    if finished:
                        break
                    yield _PING
                item = task.result()
            finally:
                if not task.done():
                    task.cancel()
                task.add_done_callback(_consume_task_result)
            if item is done:
                return
            yield item
    finally:
        steps.abandon()


class _ClosingStreamingResponse(StreamingResponse):
    """A ``StreamingResponse`` that closes its body however the request ends.

    The teardown lives on the **response**, not in a body generator: when a disconnect is
    noticed while the body iterator is suspended at ``yield``, Starlette never closes
    it, so a generator ``finally`` would run only at garbage collection. Every way out of
    ``__call__`` — normal end, cancellation from the disconnect task group,
    ``ClientDisconnect``, any exception — passes through this ``finally``, which closes
    the body iterator, so the model's stream is closed after a Stop (LUM-1055), and then
    runs ``on_close`` (the save, for a saved turn).
    """

    def __init__(
        self, content: Any, *, on_close: Callable[[], None] | None = None, **kwargs: Any
    ) -> None:
        # Starlette iterates a sync body in a worker thread that a cancellation cannot
        # interrupt: ``to_thread.run_sync`` defers the cancel until ``next()`` returns, so
        # a disconnect while the model is between tokens would keep this ``__call__`` — and
        # the ``finally`` below — waiting. An abandonable iteration lets the cancel through
        # at once; the orphaned ``next()`` finishes on its own and the recorder drops it.
        if not hasattr(content, "__aiter__"):
            content = _iterate_abandonable(content)
        super().__init__(content, **kwargs)
        self._on_close = on_close

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    await self._close_body()
                finally:
                    if self._on_close is not None:
                        await run_in_threadpool(self._on_close)

    async def _close_body(self) -> None:
        """Close the body iterator; it runs ``_iterate_abandonable``'s ``finally``."""
        aclose = getattr(self.body_iterator, "aclose", None)
        if aclose is None:
            return
        try:
            await aclose()
        except Exception as exc:  # noqa: BLE001 — the save must still run
            _log.warning("api_v1.chat: closing the response body failed (%s)", type(exc).__name__)


class _SavingStreamingResponse(_ClosingStreamingResponse):
    """A ``_ClosingStreamingResponse`` that saves the answer (``on_close``) however it ends."""

    def __init__(self, content: Any, *, on_close: Callable[[], None], **kwargs: Any) -> None:
        super().__init__(content, on_close=on_close, **kwargs)


def _uuid_or_422(value: str, error: str) -> str:
    try:
        return str(_uuid.UUID(value))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": error},
        ) from exc


class TurnIdsIn(NamedTuple):
    """The validated ids of a saved turn (LUM-994, ``replaces_message_id`` LUM-1015)."""

    conversation_id: str
    user_message_id: str
    after_message_id: str | None
    replaces_message_id: str | None = None


def _validate_turn_ids(body: ChatCompletionRequest) -> TurnIdsIn | None:
    """Validate the LUM-994 ids and ``replaces_message_id``; ``None`` when nothing is saved."""
    if body.conversation_id is None:
        if (
            body.user_message_id is not None
            or body.after_message_id is not None
            or body.replaces_message_id is not None
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"error": "invalid_conversation_id"},
            )
        return None
    conversation_id = _uuid_or_422(body.conversation_id, "invalid_conversation_id")
    if body.user_message_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "user_message_id_required"},
        )
    user_message_id = _uuid_or_422(body.user_message_id, "invalid_message_id")
    after = (
        _uuid_or_422(body.after_message_id, "invalid_message_id")
        if body.after_message_id is not None
        else None
    )
    replaces: str | None = None
    if body.replaces_message_id is not None:
        if after is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"error": "after_message_id_required"},
            )
        if not body.stream:
            # ``begin_turn`` commits before ``ask()``, so a provider failure would leave
            # the deletion behind an HTTP error. No client needs it.
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"error": "replace_needs_stream"},
            )
        replaces = _uuid_or_422(body.replaces_message_id, "invalid_message_id")
    return TurnIdsIn(conversation_id, user_message_id, after, replaces)


def _validate_attachment_ids(body: ChatCompletionRequest, turn_ids: TurnIdsIn | None) -> list[str]:
    """The request's ``attachment_ids`` as normalised, unique UUID strings (LUM-1017).

    Attachments live in a chat, so they need a ``conversation_id``. More than 10 items is
    refused by the request model (422).
    """
    if not body.attachment_ids:
        return []
    if turn_ids is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "attachments_need_conversation"},
        )
    ids = [_uuid_or_422(i, "invalid_attachment_id") for i in body.attachment_ids]
    if len(set(ids)) != len(ids):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "duplicate_attachment_id"},
        )
    return ids


def _attachment_http_error(exc: Exception) -> HTTPException | None:
    """The contract's HTTP error for an attachment refusal, or ``None`` for any other error."""
    if isinstance(exc, attachments_svc.AttachmentNotFound):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "attachment_not_found"}
        )
    codes = (
        (attachments_svc.AttachmentNotReady, "attachment_not_ready"),
        (attachments_svc.AttachmentFailed, "attachment_failed"),
        (attachments_svc.AttachmentInOtherChat, "attachment_in_other_chat"),
        (attachments_svc.AttachmentAlreadySent, "attachment_already_sent"),
    )
    if isinstance(exc, attachments_svc.DuplicateDocument):
        # LUM-1030: one Library document once per message (the Web never sends it twice).
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "duplicate_document", "attachment_ids": list(exc.ids)},
        )
    for cls, code in codes:
        if isinstance(exc, cls):
            return HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"error": code, "attachment_ids": list(exc.ids)},
            )
    return None


def _source_refs_for_save(
    citations: list[DocumentCitationDTO], web_sources: Sequence[dict] | None = None
) -> list[dict] | None:
    """The first SSE chunk's citation dicts, under the same rules as ``POST /messages``.

    One copy of the limits: the item cap is read from, and the size rules run through,
    ``ConversationMessageAppendRequest`` (the legacy route's model). Each ref also keeps
    its ``document_id`` (re-checked per reader on every read, never a grant) and
    ``snippet`` (LUM-1015). When the snippets push the list over the limits (non-ASCII
    text is 6 bytes a character once JSON-escaped) it is validated again without them;
    if that fails too the refs are not saved, the answer is.

    LUM-56: ``web_sources`` (the pages whose text reached the model) follow the document
    refs as ``{"kind": "web", "url", "title"}`` and fill what is left of the item cap, so
    a full document list drops the web refs first. Order of tries: with snippets and web,
    without snippets and web, without snippets and without web, nothing.
    """
    # VERIFY-PLAN: reuse the append model's limits instead of copying them (Step 4g).
    # ``whose`` is per reader and never saved (LUM-1037): refs are built from an explicit key list.
    chosen = citations[:_MAX_SAVED_SOURCE_REFS]
    web_refs = [
        {"kind": "web", "url": w["url"], "title": w["title"]}
        for w in (web_sources or [])[: max(0, _MAX_SAVED_SOURCE_REFS - len(chosen))]
    ]
    if not chosen and not web_refs:
        return None

    def build(with_snippets: bool) -> list[dict]:
        out = []
        for c in chosen:
            ref: dict = {
                "chunk_index": c.chunk_index,
                "file_path": c.file_path,
                "score": c.score,
                "score_kind": c.score_kind,
            }
            if c.document_id is not None:
                ref["document_id"] = c.document_id
            if c.whose == "household":
                # LUM-891: so a later read can say that the document has left Family.
                ref["household"] = True
            # LUM-972: two small ints; kept in the no-snippet retry too.
            if c.page_start is not None:
                ref["page_start"] = c.page_start
            if c.page_end is not None:
                ref["page_end"] = c.page_end
            if with_snippets and c.snippet is not None:
                ref["snippet"] = c.snippet
            out.append(ref)
        return out

    tries = [(True, True), (False, True)] if web_refs else [(True, False)]
    if chosen:
        tries.append((False, False))
    for with_snippets, with_web in tries:
        refs = build(with_snippets) + (web_refs if with_web else [])
        try:
            ConversationMessageAppendRequest(
                message_id=str(_uuid.uuid4()), role="assistant", content="", source_refs=refs
            )
        except ValidationError:
            continue
        return refs
    return None


def _begin_turn_or_http(
    *,
    user_id: str,
    ids: TurnIdsIn,
    question: str,
    seed: list[ChatMessageDTO],
    model: str,
    attachment_ids: list[str] | None = None,
    route: Any = None,
    conversation_model: str | None = None,
    project_id: str | None = None,
    cleaned: dict | None = None,
):
    """``begin_turn`` with its failures mapped to the contract's HTTP errors."""
    conversation_id, user_message_id, after_message_id, replaces_message_id = ids
    try:
        return begin_turn(
            user_id=user_id,
            conversation_id=conversation_id,
            user_message_id=user_message_id,
            after_message_id=after_message_id,
            question=question,
            seed=seed,
            model=model,
            replaces_message_id=replaces_message_id,
            attachment_ids=attachment_ids or (),
            route=route,
            conversation_model=conversation_model,
            # A new chat is filed in the project (an existing chat keeps its own).
            **({"project_id": project_id} if project_id else {}),
            **({"cleaned": cleaned} if cleaned is not None else {}),
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "conversation_not_found"},
        ) from exc
    except DuplicateMessageError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "duplicate_message_id"},
        ) from exc
    except StaleHistoryError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "stale_history"},
        ) from exc
    except ReplaceTargetNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "message_not_found"},
        ) from exc
    except AnswerInProgressError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "answer_in_progress"},
        ) from exc
    except Exception as exc:  # noqa: BLE001 — the model must not run without a saved question
        refusal = _attachment_http_error(exc)
        if refusal is not None:
            # Raised by ``bind_for_turn`` under the lock: the whole turn rolled back, so
            # the question was not saved either.
            _log.info("api_v1.chat: attachments refused at save (%s)", type(exc).__name__)
            raise refusal from exc
        _log.warning("api_v1.chat: could not save the turn (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "conversation_store_unavailable"},
        ) from exc


def _finisher(
    *,
    user_id: str,
    conversation_id: str,
    assistant_message_id: str,
    source_refs: list[dict] | None,
    route_guard: routing.ToolRouteGuard,
    path: str,
) -> Callable[..., None]:
    """``finish_turn`` for this answer. LUM-878: it also saves whether a tool returned a
    piece Auto keeps on this computer, read when the answer ends (never clears the flag),
    and, for an online answer whose guard did not withhold it (the member's own choice),
    that the piece went online raw (the answer's warning icon).

    NOTE: the ``chat_route`` audit row is written before the answer, so its
    ``kept_local_sent`` covers the gathered context only, not tool results."""

    def finish(**kwargs: Any) -> None:
        seen = route_guard.seen_kept_local
        finish_turn(
            user_id=user_id,
            conversation_id=conversation_id,
            assistant_message_id=assistant_message_id,
            source_refs=source_refs,
            kept_local_seen=seen,
            kept_local_sent=seen and path == "cloud" and not route_guard.withhold,
            **kwargs,
        )

    return finish


def _validate_messages(messages: list[ChatMessageDTO]) -> None:
    """Raise 400 with stable error codes when the message order is wrong.

    The SPA's chat reducer guarantees these invariants, but the server
    enforces them so MCP clients / integration tests get the same
    contract.
    """
    if messages[-1].role != "user":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="last_message_must_be_user",
        )
    for idx, msg in enumerate(messages):
        if msg.role == "system" and idx != 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="system_message_position",
            )


def _split_messages(messages: list[ChatMessageDTO]) -> tuple[str, list[dict]]:
    """Return ``(question, history)`` in the shape :func:`loop.ask_stream` wants."""
    question = messages[-1].content
    history = [{"role": m.role, "content": m.content} for m in messages[:-1]]
    return question, history


def _whose(scope: str, owner: str | None, reader_id: str, document_id: int | None) -> str | None:
    """``"yours"`` / ``"household"`` for the reader, or ``None`` (LUM-1037).

    Only a document the reader may open counts. A personal row of someone else cannot
    resolve under ``visible_filter``, but is never counted if it did. The label is never
    stored and no owner id leaves Core.
    """
    if document_id is None:
        return None
    return whose_label(scope, owner, reader_id)


def _citations_to_dto(citations, reader_id: str | None = None) -> list[DocumentCitationDTO]:
    return [
        DocumentCitationDTO(
            chunk_index=c.chunk_index,
            file_path=c.file_path,
            score=c.score,
            score_kind=c.score_kind,
            document_id=c.document_id,
            snippet=c.snippet if c.document_id is not None else None,
            page_start=getattr(c, "page_start", None),
            page_end=getattr(c, "page_end", None),
            whose=(
                _whose(c.scope, c.owner_user_id, reader_id, c.document_id)
                if reader_id is not None
                else None
            ),
        )
        for c in citations
    ]


def _link_citations(user: Any, citations: list) -> list:
    """Resolve each citation to the library document this caller may open (LUM-1015).

    The key is ``(file_path, scope, owner)`` of the chunk the model was given, so two
    members' ``report.pdf`` never cross. A citation that resolves to nothing loses its
    snippet: the stream's one "no link, no snippet" rule. A lookup failure never fails
    the chat: every citation is returned with no ``document_id`` and no snippet.
    """
    if not citations:
        return citations
    try:
        found = resolve_citation_documents(
            user,
            [(c.file_path, c.scope, c.owner_user_id) for c in citations if c.owner_user_id],
        )
    except Exception as exc:  # noqa: BLE001 — a lookup failure must not fail the chat
        _log.warning("api_v1.chat: citation lookup failed (%s)", type(exc).__name__)
        found = {}
    linked = []
    for c in citations:
        doc_id = found.get((c.file_path, c.scope, c.owner_user_id or ""))
        linked.append(
            dataclasses.replace(
                c, document_id=doc_id, snippet=c.snippet if doc_id is not None else None
            )
        )
    return linked


def _load_attachment_context(
    *,
    user: UserContext,
    turn_ids: TurnIdsIn | None,
    attachment_ids: list[str],
    model: str,
    project_id: str | None = None,
) -> tuple[
    list[attachments_svc.TurnAttachment],
    list[attachments_svc.TurnAttachment],
    attachments_svc.ImageSelection,
]:
    """Check this turn's attachments, then load the chat's context files and choose photos.

    Returns ``(this turn's attachments, the context list, the photo selection)``. Every
    refusal (not found, still reading, failed, in another chat) is raised here, before the
    model runs and before anything is saved. When the member sent attachments, a failure to
    load them refuses the turn (503); a failure to load only the chat's *earlier* files
    (a degraded read) is logged and the turn goes on without them.
    """
    user_id = user.user_id
    empty = attachments_svc.ImageSelection([], 0, [])
    if turn_ids is None:
        return [], [], empty
    current: list[attachments_svc.TurnAttachment] = []
    if attachment_ids:
        try:
            current = attachments_svc.load_for_turn(
                user_id=user_id, ids=attachment_ids, conversation_id=turn_ids.conversation_id
            )
        except Exception as exc:  # noqa: BLE001
            refusal = _attachment_http_error(exc)
            if refusal is not None:
                _log.info(
                    "api_v1.chat: attachments refused user=%s count=%d (%s)",
                    user_id,
                    len(attachment_ids),
                    type(exc).__name__,
                )
                raise refusal from exc
            _log.warning("api_v1.chat: attachment check failed (%s)", type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"error": "attachment_context_failed"},
            ) from exc
    budget = context_budget.get_budget(model)
    try:
        # LUM-1014: earlier files come from the path this turn follows (the shown path, or a
        # replace target's ancestors), never from an abandoned version.
        path_ids = path_ids_for_turn(
            user_id, turn_ids.conversation_id, turn_ids.replaces_message_id
        )
        ctx = attachments_svc.context_attachments(
            user_id=user_id,
            conversation_id=turn_ids.conversation_id,
            current=current,
            path_message_ids=path_ids,
            max_chars=attachments_svc.context_text_chars(budget),
            reader=user,
            # LUM-1040: the chat's project files, after this turn's and before earlier ones.
            **({"project_id": project_id} if project_id else {}),
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("api_v1.chat: attachment context failed (%s)", type(exc).__name__)
        if current:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"error": "attachment_context_failed"},
            ) from exc
        return [], [], empty
    if not ctx:
        return current, [], empty
    try:
        selection = attachments_svc.images_for_model(ctx, model=model, budget_tokens=budget)
    except Exception as exc:  # noqa: BLE001 - no photos is a degraded answer, not a failed turn
        _log.warning("api_v1.chat: photo selection failed (%s)", type(exc).__name__)
        selection = empty
    return current, ctx, selection


def _attachment_turn_info(
    current: list[attachments_svc.TurnAttachment],
    images: attachments_svc.ImageSelection,
    report: dict[str, str],
) -> list[ChatAttachmentTurnInfo]:
    """What this turn did with each attachment it carried (not the chat's earlier ones)."""
    return [
        ChatAttachmentTurnInfo(
            attachment_id=a.id,
            image_sent=a.id in images.attachment_ids,
            text=report.get(a.id, "none"),  # type: ignore[arg-type]
        )
        for a in current
    ]


def _resolve_scoped_injection(
    body: ChatCompletionRequest,
    request: Request,
    *,
    chat_model: str,
    attachments: Sequence[attachments_svc.TurnAttachment] = (),
    image_tokens: int = 0,
    attachment_report: dict[str, str] | None = None,
    member_tokens: int = 0,
    history_fit_out: dict | None = None,
    piece_counts_out: dict | None = None,
    outside_texts_out: list | None = None,
    recall_boundary: projects_svc.RecallBoundary | None = None,
    web: Any = None,
    web_search_kept_out: dict | None = None,
) -> tuple[str, list[dict], set[str], list[DocumentCitationDTO], bool, str | None]:
    """Gather the looked-up context for a turn (the name is kept; tests fake it).

    The document chat branch was removed by LUM-1030: a Library document now enters a turn
    as an attachment (``attachments``), not as a pinned ``document_id``.

    ``member_tokens`` (LUM-1018) is the cost of the member's personal-instructions block,
    which the caller joins into the system string; it comes off the history share.

    ``attachments`` and ``image_tokens`` (LUM-1017) go to ``build_injected_context``;
    ``attachment_report`` is filled with how much of each file's text went in (id to
    "whole", "partial" or "none"). A failed injection normally answers with no context at
    all; with attachments that would answer as if no file were attached, so it is tried
    once more without retrieval, and if that fails the turn is refused (503), unsaved.

    ``history_fit_out`` (LUM-1013) is an out-parameter, like ``attachment_report``: when
    the injection succeeded, ``history_fit_out["fit"]`` is its ``HistoryFit``. The 6-tuple
    return stays as it is, because tests fake this function with that shape.

    ``piece_counts_out`` (LUM-878) is filled with the injection's ``piece_counts`` (how
    many looked-up pieces of each label went in). A failed injection that answers with no
    context reports no pieces.

    ``web`` (LUM-56) is the turn's one web search outcome, passed to both injection calls
    (never searched again here).

    LUM-1102: both injection calls ask for the member's saved pages (``note_pages=True``):
    page text is web text, so it counts in ``piece_counts["web"]`` and turns the tools off.
    ``web_search_kept_out["n"]`` is how many of those web pieces are web search results.
    """
    user = get_user(request)
    question, history = _split_messages(body.messages)
    use_tools = config.get_model_config(chat_model).get("tools", False)
    auto_rag_point_ids: set[str] = set()
    # A model without tools cannot look a file up by its name, so Core does. Only for a model
    # on this computer: no file goes online because of its name.
    find_asked_files = not use_tools and routing.path_of(chat_model, cache={}) == "local"
    try:
        injection = build_injected_context(
            question,
            history,
            chat_model,
            user.user_id,
            auto_rag_point_ids=auto_rag_point_ids,
            attachments=attachments,
            image_tokens=image_tokens,
            member_tokens=member_tokens,
            recall_boundary=recall_boundary,
            web=web,
            note_pages=True,
            find_asked_files=find_asked_files,
        )
    except Exception:
        _log.warning(
            "api_v1.chat unscoped context injection failed user=%s",
            user.user_id,
            exc_info=True,
        )
        if not attachments:
            return question, history, set(), [], use_tools, None
        auto_rag_point_ids = set()
        try:
            injection = build_injected_context(
                question,
                history,
                chat_model,
                user.user_id,
                auto_rag_point_ids=auto_rag_point_ids,
                attachments=attachments,
                image_tokens=image_tokens,
                skip_retrieval=True,
                member_tokens=member_tokens,
                recall_boundary=recall_boundary,
                web=web,
                note_pages=True,
            )
        except Exception as exc:
            _log.warning(
                "api_v1.chat attachment-only context failed user=%s exc=%s",
                user.user_id,
                type(exc).__name__,
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"error": "attachment_context_failed"},
            ) from exc
    if attachment_report is not None:
        attachment_report.update(injection.attachment_text)
    if history_fit_out is not None:
        history_fit_out["fit"] = injection.history_fit
    if piece_counts_out is not None:
        piece_counts_out.update(injection.piece_counts)
    if web_search_kept_out is not None:
        web_search_kept_out["n"] = injection.web_search_kept
    if outside_texts_out is not None:
        outside_texts_out.extend(injection.outside_texts)
    # LUM-308: name the documents the answer drew on, as scoped chat does.
    return (
        question,
        injection.messages,
        auto_rag_point_ids,
        _citations_to_dto(_link_citations(user, injection.citations), user.user_id),
        use_tools,
        injection.system_note,
    )


class _Gathered(NamedTuple):
    """One gathering of a turn's context (LUM-878: a route switch gathers twice)."""

    current_attachments: list
    ctx_attachments: list
    images: Any
    question: str
    history: list[dict]
    auto_rag_point_ids: set[str]
    citation_dtos: list[DocumentCitationDTO]
    use_tools: bool
    system_note: str | None
    attachment_report: dict[str, str]
    history_fit_out: dict
    piece_counts: dict[str, int]
    # LUM-1102: of the ``web`` pieces, the web search results (the rest are saved pages).
    web_search_kept: int
    # LUM-976: plain text of every fragment that went in; the turn's outside text.
    outside_texts: tuple[str, ...] = ()


def _turn_project_or_404(
    user: UserContext, conversation_id: str | None, requested_project_id: str | None
) -> projects_svc.TurnProject:
    """``projects.project_for_turn`` with a project the member cannot see mapped to 404."""
    try:
        return projects_svc.project_for_turn(user, conversation_id, requested_project_id)
    except projects_svc.ProjectNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail={"error": "project_not_found"}
        ) from exc


def _project_block_or_none(turn_project: projects_svc.TurnProject, user: UserContext):
    """The project's instructions block; fail-soft like the member's block (no text logged)."""
    if turn_project.state != "project" or turn_project.project is None:
        return None
    try:
        return projects_svc.project_block(turn_project.project, reader=user)
    except Exception as exc:  # noqa: BLE001 - an answer without the instructions
        _log.warning("api_v1.chat: project instructions failed (%s)", type(exc).__name__)
        return None


def _recall_boundary_for(
    turn_project: projects_svc.TurnProject, user: UserContext
) -> projects_svc.RecallBoundary:
    """Inside a project: its chats only. Outside: no chat in a visible project. Unknown: none."""
    if turn_project.state == "unknown":
        return projects_svc.RecallBoundary("closed")
    return projects_svc.recall_boundary(
        user, turn_project.project_id if turn_project.state == "project" else None
    )


def _gather(
    body: ChatCompletionRequest,
    request: Request,
    *,
    user_id: str,
    turn_ids: TurnIdsIn | None,
    attachment_ids: list[str],
    model: str,
    member_tokens: int,
    project_id: str | None = None,
    recall_boundary: projects_svc.RecallBoundary | None = None,
    web: Any = None,
) -> _Gathered:
    """Load the attachments and inject the looked-up context for ``model``, fresh each call."""
    # LUM-1017: the chat's attached files (this turn's first) and the photos this model
    # may see. Photos are decided on ``model``, after any privacy fallback, so a model the
    # member may not use never receives bytes. Before the injection, because the photos'
    # cost is taken off the files' share of the context.
    current_attachments, ctx_attachments, images = _load_attachment_context(
        user=get_user(request),
        turn_ids=turn_ids,
        attachment_ids=attachment_ids,
        model=model,
        **({"project_id": project_id} if project_id else {}),
    )
    attachment_report: dict[str, str] = {}
    history_fit_out: dict = {}
    piece_counts: dict[str, int] = {}
    web_search_kept_out: dict[str, int] = {}
    outside_texts: list[str] = []
    (
        question,
        history,
        auto_rag_point_ids,
        citation_dtos,
        use_tools,
        system_note,
    ) = _resolve_scoped_injection(
        body,
        request,
        chat_model=model,
        member_tokens=member_tokens,
        history_fit_out=history_fit_out,
        piece_counts_out=piece_counts,
        web_search_kept_out=web_search_kept_out,
        outside_texts_out=outside_texts,
        **({"recall_boundary": recall_boundary} if recall_boundary is not None else {}),
        **({"web": web} if web is not None else {}),
        **(
            {
                "attachments": ctx_attachments,
                "image_tokens": images.image_tokens,
                "attachment_report": attachment_report,
            }
            if ctx_attachments
            else {}
        ),
    )
    return _Gathered(
        current_attachments,
        ctx_attachments,
        images,
        question,
        history,
        auto_rag_point_ids,
        citation_dtos,
        use_tools,
        system_note,
        attachment_report,
        history_fit_out,
        piece_counts,
        web_search_kept_out.get("n", 0),
        tuple(outside_texts),
    )


def _route_counts(
    g: _Gathered,
    *,
    history: list[dict],
    history_class: routing.DataClass,
    has_member_block: bool,
    user_id: str,
    has_project_block: bool = False,
) -> dict[str, int]:
    """How many pieces of each label this request carries (LUM-878).

    The question is ``typed``; each history message carries the history's label; the
    member's block is ``instructions``; each of the chat's attachments is a ``photo`` or
    ``attachment_text``, except a Library document (LUM-1030), which is labelled from its
    path like a looked-up document (email stays ``email``); then the injection's own pieces.
    """
    counts: dict[str, int] = {}
    routing.add_count(counts, routing.DataClass.typed)
    routing.add_count(counts, history_class, len(history))
    if has_member_block:
        routing.add_count(counts, routing.DataClass.instructions)
    if has_project_block:  # LUM-1040: the project's instructions are one more such piece
        routing.add_count(counts, routing.DataClass.instructions)
    library_paths = [a.doc_file_path for a in g.ctx_attachments if a.doc_file_path]
    library_labels = routing.classify_paths(library_paths, user_id=user_id) if library_paths else {}
    for a in g.ctx_attachments:
        if a.source == "library":
            label = (
                library_labels.get(a.doc_file_path or "", routing.DataClass.unlabelled)
                if a.doc_file_path
                else routing.DataClass.unlabelled
            )
            routing.add_count(counts, label)
            continue
        routing.add_count(
            counts,
            routing.DataClass.photo if a.kind == "image" else routing.DataClass.attachment_text,
        )
    for label, n in g.piece_counts.items():
        routing.add_count(counts, label, n)
    return counts


def _provider_preflight(effective_model: str, user_id: str, requested_model: str) -> Any:
    """Check that the answer's model can be reached before anything is sent anywhere.

    Returns the privacy-mode response when the privacy mode blocks the model, ``None``
    when the provider resolves, and raises the 503 ``HTTPException`` otherwise. Used by the
    stream pre-flight and, since LUM-56, before a web search, so an expired cloud key or
    a blocked egress refuses the turn before any word leaves the box.
    """
    from services.privacy_mode import PrivacyModeBlocked

    try:
        config.get_llm_provider(effective_model, user_id=user_id)
    except PrivacyModeBlocked:
        return _privacy_mode_blocked_response(requested_model)
    except ConnectorNotConfigured as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "llm_provider_unavailable", "model": effective_model},
        ) from exc
    except CredentialUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "llm_provider_key_missing", "model": effective_model},
        ) from exc
    except Exception as exc:  # noqa: BLE001 — chat hot path, must surface
        from services.egress_guard import EgressBlockedError

        if isinstance(exc, EgressBlockedError):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"error": "egress_blocked", "model": effective_model},
            ) from exc
        _log.exception(
            "api_v1.chat.stream pre-flight failed model=%s user=%s",
            effective_model,
            user_id,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "llm_provider_unavailable", "model": effective_model},
        ) from exc
    return None


def _finish_web_step(web: Any, kept: int) -> dict | None:
    """The web step of a turn, its count set to the fragments that reached the model.

    The step, "Looked at:" and the model agree: a ran step counts ``kept``; results that
    came back but none of which reached the model read "results not used".
    """
    if web is None:
        return None
    step = dict(web.step)
    if step.get("ran") and web.hit_count:
        if kept > 0:
            step["count"] = kept
        else:
            step["label"] = web_search_svc.LABEL_NOT_USED
            step["count"] = 0
    return step


@router.post("/chat/completions")
def chat_completions(body: ChatCompletionRequest, request: Request) -> Any:
    from services.privacy_mode import PrivacyModeBlocked
    from services.privacy_mode import blocks_remote_models
    from services.privacy_mode import resolve_model_for_request

    user = get_user(request)
    user_id = user.user_id

    _validate_messages(body.messages)
    if body.document_id is not None:
        # LUM-1030: the unsaved document chat is gone; the field stays in the schema so an
        # old client gets a named refusal. Before anything is saved or the model runs.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error": "document_chat_removed",
                "message": "Attach the document instead: POST /api/v1/chat/attachments/library.",
            },
        )
    turn_ids = _validate_turn_ids(body)
    attachment_ids = _validate_attachment_ids(body, turn_ids)
    requested_project_id: str | None = None
    if body.project_id is not None:  # LUM-1040: before anything is read or saved
        requested_project_id = _uuid_or_422(body.project_id, "invalid_project_id")
        if turn_ids is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"error": "project_needs_saved_chat"},
            )
    # LUM-878: "Ask online" is an Auto request only; refused before anything is read.
    if body.route_hint is not None and body.model != routing.AUTO_MODEL_ID:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "route_hint_requires_auto"},
        )

    # LUM-878: the chat router picks the path and the model before the context is
    # gathered (local first under Auto). ``resolve_model_for_request`` below stays the
    # last check on the model it picked.
    route_cache: dict[str, str] = {}
    typed_question, raw_history = _split_messages(body.messages)
    history_class = routing.history_label(
        user_id, turn_ids.conversation_id if turn_ids is not None else None, raw_history
    )
    # LUM-1018: the member's personal instructions (fail-soft; never raises). Their cost
    # comes off the history share inside the context builders, and Auto's "too long"
    # compares the history with that same share. LUM-878: read (with the history label)
    # before the privacy check, because the router needs both to pick the model; a refused
    # request now costs these two reads.
    member = member_instructions_svc.system_block(user_id)
    member_tokens = member.tokens if member else 0
    # LUM-1040: the turn's project, its instructions block and the recall boundary, computed
    # once (Auto's switch gathers again). A project lookup failure is "unknown": no project
    # context and no chat-summary recall (fail closed); a project the member cannot see 404s.
    turn_project = _turn_project_or_404(
        user, turn_ids.conversation_id if turn_ids is not None else None, requested_project_id
    )
    project_block = _project_block_or_none(turn_project, user)
    member_tokens += project_block.tokens if project_block else 0
    # LUM-1042: voice mode asks for a short spoken-style answer. Lumogis's own text, not a
    # routing piece; its tokens come off the history share like the other system layers.
    voice_note = _VOICE_NOTE if body.voice else None
    member_tokens += context_budget.estimate_tokens(voice_note) if voice_note else 0
    recall_boundary = _recall_boundary_for(turn_project, user)
    turn_project_id = turn_project.project_id if turn_project.state == "project" else None
    try:
        candidate = routing.choose_candidate(
            body.model,
            user_id=user_id,
            history_tokens=sum(
                context_budget.estimate_tokens(m.get("content") or "") for m in raw_history
            ),
            member_tokens=member_tokens,
            history_class=history_class,
            route_hint=body.route_hint,
            cache=route_cache,
        )
    except routing.NoLocalModel as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "no_local_model"},
        ) from exc

    blocks_remote = blocks_remote_models(user_id)
    try:
        effective_model, privacy_meta = resolve_model_for_request(candidate.model, user_id)
    except PrivacyModeBlocked:
        return _privacy_mode_blocked_response(body.model)

    if not config.is_model_enabled(
        effective_model,
        user_id=user_id,
        _privacy_blocks_remote=blocks_remote,
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"invalid_model:{effective_model}",
        )

    # LUM-56: one web search per request, after the model and privacy checks and before the
    # first gathering; both gatherings (a route switch gathers twice) reuse its result.
    # The answer's model must resolve first, so an expired key or a blocked egress refuses
    # the turn before any word leaves. Performance: the search runs on this thread before
    # the turn begins, like document retrieval. If searched turns wait more than 5 s
    # (median) before the first byte, begin the turn first and search inside the stream
    # (see the LUM-56 follow-up issue "Web search, next steps").
    web = None
    if body.web_search:
        refusal = _provider_preflight(effective_model, user_id, body.model)
        if refusal is not None:
            return refusal
        web = web_search_svc.run(typed_question, user_id=user_id, turn_model=effective_model)

    gathered = _gather(
        body,
        request,
        user_id=user_id,
        turn_ids=turn_ids,
        attachment_ids=attachment_ids,
        model=effective_model,
        member_tokens=member_tokens,
        project_id=turn_project_id,
        recall_boundary=recall_boundary,
        **({"web": web} if web is not None else {}),
    )
    try:
        decision = routing.finalise(
            candidate,
            _route_counts(
                gathered,
                history=raw_history,
                history_class=history_class,
                has_member_block=member is not None,
                user_id=user_id,
                has_project_block=project_block is not None,
            ),
            user_id=user_id,
            effective_model=effective_model,
            cache=route_cache,
        )
    except routing.NoLocalModel as exc:  # the local model went away since the candidate
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "no_local_model"},
        ) from exc
    if decision.switched:
        # A piece Auto keeps on this computer is in the context of an online candidate:
        # answer locally, with the context gathered again for the local model's budget.
        _log.info("routing: switched to local (reasons=%s)", ",".join(decision.reasons))
        effective_model, privacy_meta = resolve_model_for_request(decision.model, user_id)
        gathered = _gather(
            body,
            request,
            user_id=user_id,
            turn_ids=turn_ids,
            attachment_ids=attachment_ids,
            model=effective_model,
            member_tokens=member_tokens,
            project_id=turn_project_id,
            recall_boundary=recall_boundary,
            **({"web": web} if web is not None else {}),
        )
        decision = routing.with_counts(
            decision,
            _route_counts(
                gathered,
                history=raw_history,
                history_class=history_class,
                has_member_block=member is not None,
                user_id=user_id,
                has_project_block=project_block is not None,
            ),
        )
    route_guard = routing.ToolRouteGuard.for_decision(decision)
    route_payload = routing.route_dto_fields(decision)

    # LUM-976: which text the member wrote and which came from outside, for the tool-call
    # taint check. Built from the final gathering (Auto's switch gathers twice). The
    # member's own instructions, and a project's only when the member owns it, are member
    # text; another member's project instructions are as trusted as a shared document.
    own_project = (
        project_block is not None
        and turn_project.project is not None
        and turn_project.project.is_owner(user)
    )
    provenance = TurnProvenance.for_chat(
        question=typed_question,
        history=raw_history,
        member_blocks=(
            member.text if member else "",
            project_block.text if own_project else "",
        ),
        outside_blocks=(project_block.text if project_block and not own_project else "",),
        outside_texts=gathered.outside_texts,
    )

    current_attachments = gathered.current_attachments
    ctx_attachments = gathered.ctx_attachments
    images = gathered.images
    question = gathered.question
    history = gathered.history
    auto_rag_point_ids = gathered.auto_rag_point_ids
    citation_dtos = gathered.citation_dtos
    use_tools = gathered.use_tools
    # LUM-56: only the pages whose text reached the model are sources (the fitting drops
    # from the tail, so the first ``kept`` hits are the ones kept). A turn whose context
    # holds web text runs without tools: no household tool sits beside attacker-written text.
    # LUM-1102: text read from links saved in the member's notes is web text too (ADR 359):
    # it counts in ``piece_counts["web"]`` and turns tools off, but it is not a web search
    # result, so the sources and the web step count only ``web_search_kept``.
    web_kept = gathered.web_search_kept
    web_pieces = gathered.piece_counts.get("web", 0)
    web_sources = list(web.sources[:web_kept]) if web is not None else []
    web_step = _finish_web_step(web, web_kept)
    pages_kept = web_pieces - web_kept
    # NOTE (LUM-1102): the step says saved pages were used, but their titles are not yet in
    # "Looked at:" / the provenance line; add them from the page hits' host and title here.
    pages_step = (
        {"kind": "web", "label": note_links_svc.LABEL_PAGES_USED, "ran": True, "count": pages_kept}
        if pages_kept > 0
        else None
    )
    if web_pieces:
        use_tools = False
    attachment_report = gathered.attachment_report
    history_fit_out = gathered.history_fit_out
    # One system string: base prompt, then the member's block, then ADR 282's looked-up
    # note, which stays last. Every branch (including a failed injection, which returns
    # no note) gets the block.
    system_note = member_instructions_svc.join_system_text(
        member.text if member else None,
        project_block.text if project_block else None,
        voice_note,
        gathered.system_note,
    )
    attachment_infos = _attachment_turn_info(current_attachments, images, attachment_report)

    # Built before the turn begins: nothing that can raise may sit between ``begin_turn``
    # and the guards that call ``finish_turn``, or the answer stays live (LUM-1050).
    source_refs = (
        _source_refs_for_save(citation_dtos or [], web_sources) if turn_ids is not None else None
    )
    conversation_model = routing.AUTO_MODEL_ID if decision.auto else effective_model

    if body.stream:
        refusal = _provider_preflight(effective_model, user_id, body.model)
        if refusal is not None:
            return refusal

        # NOTE (LUM-994): the server still trusts the browser's history. Reading it from
        # ``web_messages`` instead is the follow-up; ``after_message_id`` guards the
        # multi-device case until then.
        turn = None
        if turn_ids is not None:
            turn = _begin_turn_or_http(
                user_id=user_id,
                ids=turn_ids,
                question=question,
                seed=list(body.messages[:-1]),
                model=effective_model,
                attachment_ids=attachment_ids,
                route=decision,
                conversation_model=conversation_model,
                project_id=turn_project_id,
            )
        finish = None
        if turn is not None:
            finish = _finisher(
                user_id=user_id,
                conversation_id=turn_ids.conversation_id,
                assistant_message_id=turn.assistant_message_id,
                source_refs=source_refs,
                route_guard=route_guard,
                path=decision.path,
            )
        # LUM-878: one audit row per request that reached the model.
        routing.record_route(decision, user_id=user_id, surface="web")
        try:
            return _stream_response(
                question=question,
                history=history,
                effective_model=effective_model,
                use_tools=use_tools,
                user_id=user_id,
                auto_rag_point_ids=auto_rag_point_ids,
                system_note=system_note,
                citation_dtos=citation_dtos,
                privacy_meta=privacy_meta,
                turn=turn,
                turn_ids=turn_ids,
                finish=finish,
                question_images=images.images,
                attachment_infos=attachment_infos,
                history_fit=history_fit_out.get("fit"),
                attachment_paths={a.index_path for a in ctx_attachments if a.index_path},
                attached_read=sum(1 for v in attachment_report.values() if v != "none"),
                route_guard=route_guard,
                provenance=provenance,
                route=route_payload,
                web_step=web_step,
                pages_step=pages_step,
                web_sources=web_sources,
                # LUM-1037: names of entries in the finished answer; a saved turn only.
                link_entries=(
                    (lambda text: entity_links.find_entry_refs(user, text))
                    if turn_ids is not None
                    else None
                ),
            )
        except Exception:
            # The reserved answer would otherwise stay live until Core restarts (LUM-1050).
            if finish is not None:
                finish(content="", status="error")
            raise

    if turn_ids is not None:
        turn = _begin_turn_or_http(
            user_id=user_id,
            ids=turn_ids,
            question=question,
            seed=list(body.messages[:-1]),
            model=effective_model,
            attachment_ids=attachment_ids,
            route=decision,
            conversation_model=conversation_model,
            project_id=turn_project_id,
        )
        finish = _finisher(
            user_id=user_id,
            conversation_id=turn_ids.conversation_id,
            assistant_message_id=turn.assistant_message_id,
            source_refs=source_refs,
            route_guard=route_guard,
            path=decision.path,
        )
    else:
        turn, finish = None, None
    # LUM-878: one audit row per request that reached the model.
    routing.record_route(decision, user_id=user_id, surface="web")
    # The same steps as a streamed turn saves: what an answer used decides later whether it
    # may go online with names and numbers hidden.
    steps = _first_steps(
        web_step,
        pages_step,
        citation_dtos,
        {a.index_path for a in ctx_attachments if a.index_path},
        sum(1 for v in attachment_report.values() if v != "none"),
    )
    try:
        answer = ask(
            question,
            history=history,
            model=effective_model,
            use_tools=use_tools,
            user_id=user_id,
            auto_rag_point_ids=auto_rag_point_ids or None,
            system_note=system_note,
            question_images=images.images or None,
            route_guard=route_guard,
            provenance=provenance,
            on_step=steps.append,
        )
    except PrivacyModeBlocked:
        # The level changed while the answer was being made (LUM-1125).
        if finish is not None:
            finish(content="", status="error")
        return _privacy_mode_blocked_response(body.model)
    except ConnectorNotConfigured as exc:
        if finish is not None:
            finish(content="", status="error")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "llm_provider_unavailable", "model": effective_model},
        ) from exc
    except CredentialUnavailable as exc:
        if finish is not None:
            finish(content="", status="error")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "llm_provider_key_missing", "model": effective_model},
        ) from exc
    except Exception as exc:  # noqa: BLE001
        if finish is not None:
            finish(content="", status="error")
        from services.egress_guard import EgressBlockedError

        if isinstance(exc, EgressBlockedError):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"error": "egress_blocked", "model": effective_model},
            ) from exc
        _log.exception(
            "api_v1.chat.completions failed model=%s user=%s",
            effective_model,
            user_id,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "llm_provider_unavailable", "model": effective_model},
        ) from exc

    entry_refs: list[dict] = []
    # Save before building the response: an exception below must not leave the answer
    # live (LUM-1050).
    if finish is not None:
        # NOTE (LUM-1015): this path saves no cut-off flag even when the model hit its
        # length limit (``ask()`` has no such signal). Only Lumogis Web's streamed turns
        # show "Cut off" and Continue.
        status_, content = _final_status(storable(answer), False, True)
        # LUM-1037: only a complete answer is matched. ``find_entry_refs`` never raises: nothing
        # may raise between here and ``finish`` (LUM-1050).
        entry_refs = (
            entity_links.find_entry_refs(user, content)
            if finish is not None and status_ == "complete"
            else []
        )
        extra: dict[str, Any] = {}
        if steps:
            extra["steps"] = [_short_step(s) for s in steps]
        if entry_refs:
            extra["entity_refs"] = entry_refs
        finish(content=content, status=status_, **extra)

    lumogis = LumogisChatExtensions(
        context_citations=citation_dtos or [],
        privacy=privacy_meta,
        attachments=attachment_infos or None,
        route=ChatRouteDTO(**route_payload),
        entities=[EntryRefDTO(**r) for r in entry_refs] or None,
        web_sources=[WebSourceDTO(**s) for s in web_sources] or None,
        conversation=(
            {
                "conversation_id": turn_ids.conversation_id,
                "user_message_id": turn.user_message_id,
                "assistant_message_id": turn.assistant_message_id,
            }
            if turn is not None
            else None
        ),
    )

    return ChatCompletionResponse(
        id=f"chatcmpl-{uuid4().hex[:12]}",
        model=effective_model,
        message=ChatMessageDTO(role="assistant", content=answer),
        finished_at=_utcnow(),
        lumogis=lumogis,
    )


def _documents_steps(
    citation_dtos: Sequence[DocumentCitationDTO],
    attachment_paths: set[str],
    attached_read: int = 0,
) -> list[dict]:
    """The "documents" steps of a turn: searched documents and attached files, counted apart.

    A citation whose ``file_path`` is one of this turn's attachments is a retrieval hit
    inside an attached file, not a search hit (LUM-1013), so it is left out of "Searched
    your documents". ``attached_read`` is how many attached files the answer got any text of
    (from the injection's report): a file whose text fits whole adds no citation at all, so
    the citations alone would miss it. Counts are distinct documents.

    A file looked up because the question names it has a step of its own: much more of it
    reached the answer than the snippet of its citation shows, so a cleaned online question
    must not take such an answer for one made from the passages it lists.
    """
    searched: set[Any] = set()
    named: set[Any] = set()
    attached: set[Any] = set()
    for c in citation_dtos or []:
        key = c.document_id if c.document_id is not None else c.file_path
        if c.score_kind == "name":
            named.add(key)
        else:
            (attached if c.file_path in attachment_paths else searched).add(key)
    attached_count = max(attached_read, len(attached))
    steps: list[dict] = []
    if named:
        steps.append({"kind": "documents", "label": "Looked up files by name", "count": len(named)})
    if searched:
        steps.append(
            {"kind": "documents", "label": "Searched your documents", "count": len(searched)}
        )
    if attached_count:
        steps.append(
            {"kind": "documents", "label": "Read your attached files", "count": attached_count}
        )
    return steps


def _first_steps(
    web_step: dict | None,
    pages_step: dict | None,
    citation_dtos: Sequence[DocumentCitationDTO],
    attachment_paths: set[str],
    attached_read: int,
) -> list[dict]:
    """The steps a turn has before the model runs, in the order they are shown and saved."""
    # LUM-56: the web step goes before the documents steps; LUM-1102: the saved-pages step
    # (the reason tools are off) follows it.
    return (
        ([web_step] if web_step else [])
        + ([pages_step] if pages_step else [])
        + _documents_steps(citation_dtos, attachment_paths, attached_read)
    )


def _prepend_events(first: Sequence[StreamEvent], events: Any):
    """The documents step(s) first, then the model's events; closing it closes ``events``
    (``itertools.chain`` cannot, LUM-1055)."""
    try:
        yield from first
        # A plain loop, not ``yield from``: with ``yield from`` an error raised by the
        # teardown of ``events`` would escape ``close()`` past ``_close_quietly``.
        for event in events:
            yield event
    finally:
        _close_quietly(events)


def _stream_response(
    *,
    question: str,
    history: list[dict],
    effective_model: str,
    use_tools: bool,
    user_id: str,
    auto_rag_point_ids: set[str],
    system_note: str | None,
    citation_dtos: list[DocumentCitationDTO],
    privacy_meta: dict | None,
    turn: Any,
    turn_ids: TurnIdsIn | None,
    finish: Callable[..., None] | None,
    question_images: list | None = None,
    attachment_infos: list[ChatAttachmentTurnInfo] | None = None,
    history_fit: Any = None,
    attachment_paths: set[str] | None = None,
    attached_read: int = 0,
    route_guard: Any = None,
    provenance: Any = None,
    route: dict | None = None,
    link_entries: Callable[[str], list[dict]] | None = None,
    web_step: dict | None = None,
    pages_step: dict | None = None,
    web_sources: Sequence[dict] | None = None,
) -> StreamingResponse:
    """Build the SSE response: a saving one for a saved turn, else a closing one.

    ``route`` (LUM-878) rides on the first chunk as ``lumogis.route``.
    """
    from models.context_injection import DocumentCitation

    events = ask_stream(
        question,
        history=history,
        model=effective_model,
        use_tools=use_tools,
        user_id=user_id,
        auto_rag_point_ids=auto_rag_point_ids or None,
        system_note=system_note,
        question_images=question_images or None,
        thinking=True,  # LUM-1013: only Lumogis Web shows it; legacy /v1 never asks
        route_guard=route_guard,
        provenance=provenance,
    )
    # LUM-1013: the documents step comes first, so the recorder saves it and the browser
    # sees it before any text.
    first_steps = _first_steps(
        web_step, pages_step, citation_dtos, attachment_paths or set(), attached_read
    )
    if first_steps:
        events = _prepend_events(
            [StreamEvent(type="step", content="", data=s) for s in first_steps], events
        )
    context_extra = (
        {"context": {"history_dropped": history_fit.dropped, "history_share": history_fit.share}}
        if history_fit is not None
        else {}
    )
    if route is not None:
        context_extra["route"] = route
    if web_sources:
        context_extra["web_sources"] = [dict(s) for s in web_sources]
    context_citations = (
        [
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
            for c in citation_dtos
        ]
        if citation_dtos
        else None
    )

    if turn is None or finish is None or turn_ids is None:
        return _ClosingStreamingResponse(
            _iterate_abandonable(
                stream_completion(
                    events,
                    effective_model,
                    prepend_loading_note=should_prepend_local_loading_note(effective_model),
                    context_citations=context_citations,
                    privacy_metadata=privacy_meta,
                    extra_lumogis=context_extra or None,
                ),
                heartbeat_s=_HEARTBEAT_S,
            ),
            media_type="text/event-stream",
        )

    # LUM-1055: stream_completion's frame must hold the only reference to iter(recorder) and
    # to the prepend; closing it then finalises them by refcount and the close reaches the
    # model. Do not keep them in a closure, a list or a second wrapper.
    recorder = _TurnRecorder(events, finish, link_entries)
    return _SavingStreamingResponse(
        _iterate_abandonable(
            stream_completion(
                recorder,
                effective_model,
                prepend_loading_note=should_prepend_local_loading_note(effective_model),
                context_citations=context_citations,
                privacy_metadata=privacy_meta,
                extra_lumogis={
                    "conversation": {
                        "conversation_id": turn_ids.conversation_id,
                        "user_message_id": turn.user_message_id,
                        "assistant_message_id": turn.assistant_message_id,
                    },
                    **(
                        {"attachments": [i.model_dump() for i in attachment_infos]}
                        if attachment_infos
                        else {}
                    ),
                    **context_extra,
                },
            ),
            heartbeat_s=_HEARTBEAT_S,
        ),
        on_close=recorder.finalize,
        media_type="text/event-stream",
    )


def _utcnow():
    from datetime import datetime
    from datetime import timezone

    return datetime.now(timezone.utc)


# NOTE (LUM-881): if LUM-877 ships its own "skipped because of privacy mode"
# wording first, reuse it in ``clients/lumogis-web/src/features/_shared/
# privacyBlockCopy.ts`` rather than adding a second phrasing.
@router.get("/models", response_model=ModelsResponse)
def list_models(request: Request) -> ModelsResponse:
    # Function-local imports on purpose: they read the module attribute at call
    # time, so tests patch the source modules (as ``routes/chat.py`` does).
    from services.admin_ollama import friendly_model_name
    from services.default_model import household_default_model
    from services.llm_connector_map import get_user_credentials_snapshot
    from services.privacy_mode import blocks_remote_models

    user_id = get_user(request).user_id
    # One policy lookup and one credential lookup per request, not per model.
    # Auth-off needs the snapshot too (LUM-889): a key saved in Lumogis Web sits
    # in the credential tiers under the single "default" user.
    blocks_remote = blocks_remote_models(user_id)
    present = get_user_credentials_snapshot(user_id)
    everything = config.get_all_models_config()
    raw = config.offered_models(everything)
    descriptors: list[ModelDescriptor] = []
    # Each dynamic Ollama model still costs up to three uncached Ollama
    # listings per request (``is_local_model``, ``get_model_config`` and
    # ``is_local_model`` again in the privacy check); caching is out of scope.
    for name, cfg in raw.items():
        try:
            reason = config.model_disabled_reason(
                name,
                user_id=user_id,
                _credentials_present=present,
                _privacy_blocks_remote=blocks_remote,
            )
        except config.UnknownModelError:
            # A dynamic Ollama model deleted (or Ollama stopped answering)
            # between ``get_all_models_config()`` and the lookup. Only the
            # subclass is caught: any other error still surfaces as a 500.
            if name in config._load_models_yaml():
                _log.warning("model %r vanished from the YAML catalog mid-request", name)
            else:
                _log.debug("dynamic model %r vanished mid-request; not listed", name)
            continue
        provider = (cfg.get("provider") or _provider_from_base_url(cfg)).lower()
        label = cfg.get("label")
        if not label:
            # LUM-1061: one name for an Ollama model everywhere (chat picker,
            # Settings → AI models, the default sentence).
            label = friendly_model_name(cfg["model"]) if _ollama_tag(cfg) else name
        is_local = config.is_local_model(name)
        descriptors.append(
            ModelDescriptor(
                id=name,
                label=label,
                is_local=is_local,
                enabled=reason is None,
                provider=provider,
                disabled_reason=reason,
                accepts_images=config.model_accepts_images(name, cfg),
                # LUM-1047: display grouping only. YAML ``true`` alone counts; a local model
                # stays "On this computer" whatever the key says.
                subscription=cfg.get("subscription") is True and not is_local,
            )
        )
    descriptors.sort(key=lambda m: (not m.enabled, m.label.lower()))
    # LUM-878: "Auto" first. It may go online, so it is not ``is_local`` (the web reads
    # ``provider == "lumogis"``). It sees photos and uses tools only when the local model
    # it starts on does: a photo under Auto is answered on this computer.
    route_cache: dict[str, str] = {}
    try:
        auto_local = routing.resolve_chat_local(user_id, cache=route_cache)
        auto_cfg = raw.get(auto_local) if auto_local else None
        descriptors.insert(
            0,
            ModelDescriptor(
                id=routing.AUTO_MODEL_ID,
                label="Auto",
                is_local=False,
                # Auto needs an on-box model to start on; without one it would answer 503.
                enabled=auto_local is not None,
                provider="lumogis",
                accepts_images=bool(auto_cfg) and config.model_accepts_images(auto_local, auto_cfg),
            ),
        )
        can_go_online = routing.auto_can_go_online(
            user_id, cache=route_cache, blocks_remote=blocks_remote, credentials_present=present
        )
    except Exception as exc:  # noqa: BLE001 - the model list must still load
        _log.warning("list_models: Auto unavailable — %s", type(exc).__name__)
        can_go_online = False
    # The stored household default if it is configured, else None: no enablement
    # walk on every chat page load; Lumogis Web's pickStartModel applies the same
    # fallback per member (LUM-1061).
    try:
        default_model_id = household_default_model(raw, fallback=False)
    except Exception as exc:  # noqa: BLE001 - the model list must still load
        _log.warning("list_models: household default unavailable — %s", type(exc).__name__)
        default_model_id = None
    try:
        model_notice = standard_model.notice(
            is_admin=get_user(request).role == "admin", all_models=everything
        )
    except Exception as exc:  # noqa: BLE001 - the model list must still load
        _log.warning("standard model notice unavailable (%s)", type(exc).__name__)
        model_notice = None
    return ModelsResponse(
        model_notice=model_notice,
        models=descriptors,
        default_model_id=default_model_id,
        auto_can_go_online=can_go_online,
        cleaned_models=cleaned_question.online_models(user_id, credentials_present=present),
    )


def _ollama_tag(cfg: dict) -> bool:
    model = cfg.get("model")
    return isinstance(model, str) and bool(model) and config.is_ollama_config(cfg)


def _provider_from_base_url(cfg: dict) -> str:
    """Best-effort provider tag for a YAML row that omits ``provider``."""
    base = (cfg.get("base_url") or "").lower()
    if "ollama" in base:
        return "ollama"
    if "anthropic" in base:
        return "anthropic"
    if "openai" in base:
        return "openai"
    return "unknown"
