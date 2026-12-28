# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``POST /api/v1/chat/followups`` — suggested follow-up questions (LUM-1041).

Lumogis Web calls this after an answer has streamed to completion, with that answer's
model, question and answer. Core re-runs the chat route's model checks for this member,
makes one short call on that model (``services/chat_followups.py``) and always answers
200 with at most three suggestions — an empty list on every model-side failure. Nothing
is stored. Only auth (401) and validation (422) fail.

Kept out of ``routes/api_v1/chat.py`` on purpose: the chat hot path is not modified.

Concurrency:

* one **running** worker per member (``_MemberSlots``): a newer call cancels the older
  worker and waits up to ``_PREV_WAIT_S`` for its thread to end, else answers ``busy``;
* the household cap is ``local_llm_task``'s (``submit_bounded(..., opportunistic=True)``):
  at most 2 follow-up workers inside the shared on-demand cap of 3;
* workers run on ``local_llm_task``'s private executors, never in anyio's pool.

LUM-1046: the sensitivity router must clean this call too. It passes
``privacy_mode.resolve_model_for_request`` (through ``resolve_job_model``) below, the
same checkpoint as the chat route.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass
from dataclasses import field
from functools import partial
from typing import Any
from urllib.parse import urlparse

from auth import get_user
from authz import require_user
from fastapi import APIRouter
from fastapi import Depends
from fastapi import Request
from models.api_v1 import ChatFollowUpsRequest
from models.api_v1 import ChatFollowUpsResponse
from rate_limit import RequestRateLimiter
from starlette.concurrency import run_in_threadpool

import config
from services import chat_followups as chat_followups_service
from services import cleaned_question
from services import local_llm_task
from services import privacy_mode

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1",
    tags=["v1-chat"],
    dependencies=[Depends(require_user)],
)

_limiter = RequestRateLimiter(max_requests=30, window_seconds=60.0)

# How long a new call waits for the member's previous worker thread to end after
# cancelling it. A generating worker stops at its next token, well inside this; one
# stuck in an Ollama prefill does not, and the newer answer then gets no suggestions.
_PREV_WAIT_S = 2.0
_POLL_S = 0.5

# A search-grounded model would run a second billed web search seeded with the answer
# (and its "[n]" citation markers fail the cleaning anyway).
_SEARCH_GROUNDED_HOSTS = frozenset({"api.perplexity.ai"})


@dataclass(eq=False)
class _Slot:
    cancel: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)


class _MemberSlots:
    """One running follow-up worker per member.

    A member's record is removed **only** when that slot is released, so a ``busy``
    answer never erases the record of a worker that is still running.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: dict[str, _Slot] = {}

    def claim(self, user_id: str) -> _Slot | None:
        """A new slot, or ``None`` after cancelling the member's running worker."""
        with self._lock:
            cur = self._running.get(user_id)
            if cur is None or cur.done.is_set():
                slot = _Slot()
                self._running[user_id] = slot
                return slot
            cur.cancel.set()
            return None

    def release(self, user_id: str, slot: _Slot) -> None:
        slot.done.set()
        with self._lock:
            if self._running.get(user_id) is slot:
                del self._running[user_id]

    def running(self, user_id: str) -> _Slot | None:
        """Tests only."""
        with self._lock:
            return self._running.get(user_id)


_slots = _MemberSlots()


def _run_worker(
    slot: _Slot,
    provider: Any,
    question: str,
    answer: str,
    deadline_s: float,
    local: bool,
    model: str,
) -> chat_followups_service.FollowUpResult:
    """Runs on ``local_llm_task``'s executor. The route releases the slot from the future's
    done-callback, i.e. after ``submit_bounded`` gave the permits back, so a newer call that
    wins the slot also finds the permit."""
    return chat_followups_service.suggest(
        provider,
        question,
        answer,
        deadline_s=deadline_s,
        cancel=slot.cancel,
        local=local,
        model=model,
    )


async def _wait_disconnect(request: Request) -> None:
    """Return when the client goes away.

    ``request.is_disconnected()`` is not used: behind Core's two ``app.middleware("http")``
    layers it never reports the disconnect of a plain JSON route (probe in the dev image,
    Starlette 1.10.0: 0 middlewares 0.51 s, 2 middlewares never in 3 s). Awaiting
    ``receive()`` until ``http.disconnect`` sees it in 0.49 s with the same two layers.
    The JSON body has already been read by FastAPI.
    """
    while True:
        message = await request.receive()
        if message["type"] == "http.disconnect":
            return


def _release_when_done(slots: _MemberSlots, user_id: str, slot: _Slot, _fut: Any) -> None:
    slots.release(user_id, slot)


def _consume_result(fut: asyncio.Future[Any]) -> None:
    """Retrieve a late exception of an abandoned worker, so it is never logged unretrieved."""
    if not fut.cancelled():
        fut.exception()


def _base_url_host(model: str) -> str:
    try:
        base = config.get_model_config(model).get("base_url") or ""
    except Exception:  # noqa: BLE001 — unknown model: no host
        return ""
    return (urlparse(base).hostname or "").lower()


def _check_model(
    requested: str, user_id: str, answer: str = ""
) -> tuple[str, Any, bool, str | None, str | None]:
    """(effective model, provider, local?, outcome when skipped, exception class name).

    Runs in the thread pool: ``config.get_model_config`` (behind ``is_local_model``) may ask
    Ollama for its model list over HTTP, so none of it may run on the event loop.
    """
    blocks_remote = privacy_mode.blocks_remote_models(user_id)
    effective = privacy_mode.resolve_job_model(requested, user_id)
    if effective is None:
        return requested, None, False, "privacy_blocked", None
    if not config.is_model_enabled(
        effective, user_id=user_id, _privacy_blocks_remote=blocks_remote
    ):
        return effective, None, False, "model_disabled", None
    if _base_url_host(effective) in _SEARCH_GROUNDED_HOSTS:
        return effective, None, False, "search_model", None
    # LUM-1126: an answer made from cleaned text holds the real names again.
    if not config.is_local_model(effective) and cleaned_question.is_cleaned_answer(user_id, answer):
        return effective, None, False, "cleaned_answer", None
    try:
        provider = config.get_llm_provider(effective, user_id=user_id)
    except Exception as exc:  # noqa: BLE001 — every pre-flight failure is "no suggestions"
        return effective, None, False, "provider_unavailable", type(exc).__name__
    local = config.is_local_model(effective)
    # Pass 2b (Pass 0 turned the slow-model rule on): no follow-ups on a local model
    # that Ollama runs mostly on the CPU.
    if local and chat_followups_service.is_cpu_bound_local(effective):
        return effective, None, local, "slow_model", None
    return effective, provider, local, None, None


@router.post("/chat/followups", response_model=ChatFollowUpsResponse)
async def chat_followups(body: ChatFollowUpsRequest, request: Request) -> ChatFollowUpsResponse:
    # First thing: a browser that aborts during the checks or the previous-worker wait is
    # seen before any worker starts.
    watcher = asyncio.ensure_future(_wait_disconnect(request))
    t0 = time.monotonic()
    slots = _slots
    user_id = get_user(request).user_id
    effective = body.model
    outcome = "ok"
    error: str | None = None
    suggestions: list[str] = []
    owned: _Slot | None = None  # a slot no worker owns yet
    slot: _Slot | None = None
    worker: asyncio.Future[Any] | None = None

    try:
        if not _limiter.check(user_id):
            outcome = "rate_limited"
            return ChatFollowUpsResponse(skipped="rate_limited")

        try:
            effective, provider, local, skip, error = await run_in_threadpool(
                _check_model, body.model, user_id, body.answer
            )
        except Exception as exc:  # noqa: BLE001 — still 200 with no suggestions
            outcome, error = "error", type(exc).__name__
            return ChatFollowUpsResponse()
        if skip is not None:
            outcome = skip
            if skip == "slow_model":
                return ChatFollowUpsResponse(skipped="slow_model")
            return ChatFollowUpsResponse()

        if watcher.done():
            outcome = "cancelled"
            return ChatFollowUpsResponse()

        slot = slots.claim(user_id)
        wait_start = time.monotonic()
        while slot is None:
            await asyncio.wait({watcher}, timeout=0.1)
            if watcher.done():
                outcome = "cancelled"
                return ChatFollowUpsResponse()
            if time.monotonic() - wait_start >= _PREV_WAIT_S:
                # Nothing was stored for this call: the still-running worker stays
                # recorded, so a third call waits for it too instead of starting another.
                outcome = "busy"
                return ChatFollowUpsResponse()
            slot = slots.claim(user_id)
        owned = slot

        deadline = (
            chat_followups_service.LOCAL_DEADLINE_S
            if local
            else chat_followups_service.CLOUD_DEADLINE_S
        )

        if watcher.done():
            outcome = "cancelled"
            return ChatFollowUpsResponse()

        future = local_llm_task.submit_bounded(
            partial(
                _run_worker,
                slot,
                provider,
                body.question,
                body.answer,
                deadline,
                local,
                effective,
            ),
            opportunistic=True,
        )
        if future is None:
            outcome = "busy"
            return ChatFollowUpsResponse()
        # From here the future owns the slot (released when the worker really ends, after
        # its permits), submit_bounded the permits.
        owned = None
        future.add_done_callback(partial(_release_when_done, slots, user_id, slot))
        t_submit = time.monotonic()
        worker = asyncio.wrap_future(future)

        while True:
            done, _ = await asyncio.wait(
                {worker, watcher}, timeout=_POLL_S, return_when=asyncio.FIRST_COMPLETED
            )
            if worker in done:
                try:
                    result = worker.result()
                except Exception as exc:  # noqa: BLE001 — "always 200": no suggestions
                    outcome, error = "error", type(exc).__name__
                    return ChatFollowUpsResponse()
                suggestions = list(result.suggestions)
                outcome, error = result.outcome, result.error
                return ChatFollowUpsResponse(suggestions=suggestions)
            if watcher in done:
                slot.cancel.set()
                outcome = "cancelled"
                return ChatFollowUpsResponse()
            if time.monotonic() - t_submit > deadline + 1.0:
                slot.cancel.set()
                outcome = "timeout"
                return ChatFollowUpsResponse()
    finally:
        watcher.cancel()
        if owned is not None:
            slots.release(user_id, owned)
        if worker is not None and not worker.done():
            # The worker thread releases its slot and permits when it really ends.
            if slot is not None:
                slot.cancel.set()
            worker.add_done_callback(_consume_result)
        _log.info(
            "chat_followups model=%s outcome=%s count=%d ms=%d%s",
            effective,
            outcome,
            len(suggestions),
            int((time.monotonic() - t0) * 1000),
            f" error={error}" if error else "",
        )
