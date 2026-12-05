# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Bounded, deadline-guarded on-box LLM completion, shared across on-demand
composer LLM features (LUM-684).

``run_bounded_completion`` is the machinery extracted from
``email_reply_draft._complete_with_deadline``: a single completion behind an
explicit deadline (the provider's ``chat()`` takes no timeout) and a **shared**
global concurrency cap. The cap protects the one on-box model the whole household
also uses — so the reply-draft and the compose-refine features **draw from the
same semaphore** rather than each spawning their own quota against Ollama.

Exception contract: returns ``""`` on **cap-reached**, on **TimeoutError** and when the
answer was cut off at ``max_tokens`` (LUM-974); a
**provider exception inside the completion re-raises** (the "never raises"
guarantee belongs to each caller's own try/except, as in ``suggest_reply_draft``).
The permit is always released in the ``_call`` ``finally`` — even on that raise
and even past the deadline (a lingering call still counts against the cap until it
actually finishes, so a slow model can't be double-spent).

``submit_bounded`` (LUM-1041) is the cap-and-release machinery on its own, for work
that is not a single ``chat()`` call. Its one **opportunistic** user is chat follow-up
suggestions: work the member did not ask for, run after every answer. Opportunistic
tasks also need a permit from a sub-cap of 2, so they hold at most 2 of the 3 shared
permits and a requested reply draft or compose refine always finds a permit (a permit,
not Ollama time: Ollama may still queue it behind a follow-up's prefill).
"""

from __future__ import annotations

import concurrent.futures
import logging
import threading
from collections.abc import Callable
from typing import TypeVar

import config
from services import llm_truncation

_log = logging.getLogger(__name__)

# The single cap shared by every on-demand composer LLM feature (reply-draft,
# compose-refine). Email classification runs its own path; this bounds the
# on-demand features' concurrent load on the shared on-box model.
_MAX_CONCURRENT_LLM_TASKS = 3
_LLM_TASK_SLOTS = threading.BoundedSemaphore(_MAX_CONCURRENT_LLM_TASKS)

# LUM-1041: opportunistic work (follow-up suggestions) also needs one of these, so it
# can never hold the last shared permit that requested work needs.
_MAX_OPPORTUNISTIC_TASKS = 2
_OPPORTUNISTIC_SLOTS = threading.BoundedSemaphore(_MAX_OPPORTUNISTIC_TASKS)

T = TypeVar("T")


def submit_bounded(
    fn: Callable[[], T], *, opportunistic: bool = False
) -> concurrent.futures.Future[T] | None:
    """Run ``fn`` on a private one-thread executor under the shared cap.

    ``None`` when a permit is not free (fail-fast, no thread spawned). The permits are
    held until ``fn`` really ends, past any deadline the caller applies, and released in
    the worker's ``finally``. The executor is never waited on.
    """
    # Read at call time so tests can swap in fresh semaphores.
    opp_slots = _OPPORTUNISTIC_SLOTS
    shared_slots = _LLM_TASK_SLOTS
    if opportunistic and not opp_slots.acquire(blocking=False):
        return None
    if not shared_slots.acquire(blocking=False):
        if opportunistic:
            opp_slots.release()
        return None

    def _release() -> None:
        shared_slots.release()
        if opportunistic:
            opp_slots.release()

    def _call() -> T:
        try:
            return fn()
        finally:
            _release()

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="llm-task")
    try:
        future = executor.submit(_call)
    except BaseException:
        # The worker never runs (e.g. interpreter shutdown): no permit may leak.
        _release()
        raise
    finally:
        executor.shutdown(wait=False)
    return future


def run_bounded_completion(
    model: str,
    *,
    system: str,
    prompt: str,
    user_id: str,
    max_tokens: int,
    deadline_seconds: float,
) -> str:
    """One completion under an explicit deadline and the shared concurrency cap.

    ``""`` when the cap is reached (fail-fast, no thread spawned) or on timeout.
    Re-raises a provider exception (callers wrap for their "never raises").
    """

    def _call() -> str:
        # The permit is held for the FULL real completion (even past the deadline),
        # so a lingering call still counts against the cap until it finishes.
        llm = config.get_llm_provider(model, user_id=user_id)
        response = llm.chat(
            messages=[{"role": "user", "content": prompt}],
            system=system,
            max_tokens=max_tokens,
        )
        if llm_truncation.is_cut_off(response):
            # A reply draft that stops mid-sentence is easy to send by mistake and a
            # cut rewrite would drop the end of the user's own text: no suggestion.
            _log.info("local_llm_task: answer cut off; returning blank")
            return ""
        return (response.text or "").strip()

    future = submit_bounded(_call)
    if future is None:
        _log.info("local_llm_task: concurrency cap reached; returning blank")
        return ""
    try:
        return future.result(timeout=deadline_seconds)
    except concurrent.futures.TimeoutError:
        _log.info("local_llm_task: LLM deadline exceeded; returning blank")
        return ""
