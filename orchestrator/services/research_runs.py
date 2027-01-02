# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Starts, tracks, stops and ends deep research runs (LUM-48).

A run lives in this process only (Core is one process): a thread per run, one run working at
a time, one unfinished run per member. Core's answer says :data:`STARTED` until the report
replaces it; an answer a restart left like that is put right at the next start.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from dataclasses import field
from typing import Any

from models.research import ResearchStep
from services.agent_run import refusal
from services.task_models import resolve_task_model

import config
from services import conversations
from services import research
from services import web_search

_log = logging.getLogger(__name__)

MAX_QUESTION_CHARS = 2000
STREAM_WAIT_S = 10.0
STREAM_PAUSE_S = 0.5
WRITE_TRIES = 3
WRITE_PAUSE_S = 5.0

STARTED = (
    "I'm researching this on the web. It takes a few minutes, and the report will appear here. "
    "You can leave this page."
)
NEEDS_SAVED_CHAT = (
    "I can only research in a saved chat, because the report comes a few minutes later."
)
NO_FILES = "Deep research works from your question alone. Send it without the file."
SEARCH_OFF = (
    "Web search is off, so I can't research. An admin can turn it on in Settings, under Web search."
)
LOCAL_ONLY = (
    "Your privacy level is Local only, so I can't research on the web. You can change it in "
    "Settings, under Privacy."
)
NO_MODEL = "Deep research needs Lumogis's standard model, Gemma 4 12B, on this computer."
TOO_LONG = "That is too long to research in one go. Ask one question in a few sentences."
STILL_RESEARCHING = (
    "I'm still researching another question of yours. Stop that one first, or wait for its report."
)
NOT_STARTED = "Something went wrong, so there is no report. Try again."

STOPPED = "Stopped. There is no report."
RESTARTED = (
    "Lumogis restarted during this research, so there is no report. Ask again to start over."
)
NO_REPORT = {
    "nothing": "I searched the web but found nothing I could use for this. Try naming the thing "
    "more exactly.",
    "engines": "The search engines didn't answer, so there is no report. Try again later.",
    "private": "I didn't search, because the search words looked private.",
    "off": "Web search was switched off, so I stopped.",
    "model": "The model on your computer didn't answer, so there is no report. Try again in a "
    "few minutes.",
}


@dataclass
class Run:
    id: str  # the answer's message id
    user_id: str
    conversation_id: str
    stop: threading.Event = field(default_factory=threading.Event)
    step: ResearchStep = "waiting"
    done: int = 0  # pages read
    total: int = 0  # pages to read
    ended: bool = False


#: member -> their run, until its last text is written
_runs: dict[str, Run] = {}
_lock = threading.Lock()
#: held by the one run of the household that works
_working = threading.Lock()


def model_ready(user_id: str) -> bool:
    """Whether a model at home that is marked good enough would do the research."""
    try:
        model = resolve_task_model("research", user_id=user_id)
        return model is not None and refusal(model) is None and config.is_research_tested(model)
    except Exception as exc:  # noqa: BLE001
        _log.warning("research: no model (%s)", type(exc).__name__)
        return False


# -- starting ---------------------------------------------------------------------------------


@dataclass
class Reply:
    """Core's answer. With a ``question`` the text is known once the answer has its id."""

    user_id: str
    text: str = NOT_STARTED
    question: str | None = None
    started: bool = False  # a run started for this answer

    def begin(self, answer_id: str) -> str:
        """Start the run for this answer. Never raises."""
        if self.question is None:
            return self.text
        try:
            self.started = _start(self.user_id, self.question, answer_id)
            return STARTED if self.started else STILL_RESEARCHING
        except Exception as exc:  # noqa: BLE001 - never the question in the log
            _log.warning("research: no run was started (%s)", type(exc).__name__)
            return NOT_STARTED


def answer(user_id: str, question: str, *, saved: bool, has_files: bool) -> Reply:
    """What Core answers to a message the member sent with *Deep research* on."""
    if not saved:
        return Reply(user_id, NEEDS_SAVED_CHAT)
    if has_files:
        return Reply(user_id, NO_FILES)
    availability = web_search.availability(user_id)
    if availability == "off":
        return Reply(user_id, SEARCH_OFF)
    if availability == "privacy_level":
        return Reply(user_id, LOCAL_ONLY)
    if not model_ready(user_id):
        return Reply(user_id, NO_MODEL)
    if len(question) > MAX_QUESTION_CHARS:
        return Reply(user_id, TOO_LONG)
    return Reply(user_id, question=question)


def _chat_of(user_id: str, answer_id: str) -> str | None:
    return conversations.core_answer_chat(
        config.get_metadata_store(), user_id=user_id, message_id=answer_id
    )


def _start(user_id: str, question: str, answer_id: str) -> bool:
    """``False`` when the member already has a run."""
    conversation_id = _chat_of(user_id, answer_id)
    if conversation_id is None:
        raise LookupError("no answer row")
    # A run of this chat whose question was edited away, or whose chat is gone, makes room.
    stop_replaced(user_id, answer_id)
    old = _runs.get(user_id)
    if old is not None and not _go_on(old):
        stop(user_id, old.id)
    with _lock:
        current = _runs.get(user_id)
        if current is not None and not current.ended:
            return False
        run = _runs[user_id] = Run(answer_id, user_id, conversation_id)
    try:
        threading.Thread(target=_work, args=(run, question), name="research", daemon=True).start()
    except Exception:
        _forget(run)
        raise
    return True


# -- working ----------------------------------------------------------------------------------


def _go_on(run: Run) -> bool:
    """``False`` once stopped, or when the answer is gone (chat or member deleted)."""
    if run.stop.is_set():
        return False
    try:
        return _chat_of(run.user_id, run.id) is not None
    except Exception as exc:  # noqa: BLE001 - nothing is written without the database anyway
        _log.warning("research: answer not looked up (%s)", type(exc).__name__)
        return True


def _progress(run: Run, step: ResearchStep, done: int, total: int) -> None:
    run.step, run.done, run.total = step, done, total


def _work(run: Run, question: str) -> None:
    while not _working.acquire(timeout=1):
        if not _go_on(run):
            end(run, STOPPED)
            return
    try:
        if run.stop.is_set():
            return  # Stop has written its sentence
        report = False
        try:
            text = research.run(
                question,
                user_id=run.user_id,
                go_on=lambda: _go_on(run),
                progress=lambda *at: _progress(run, *at),
            )
            report = True
        except research.Stopped:
            text = STOPPED
        except research.NoReport as exc:
            text = NO_REPORT[exc.kind]
        except Exception as exc:  # noqa: BLE001 - never the question or a page in the log
            _log.warning("research: failed (%s)", type(exc).__name__)
            text = NOT_STARTED
        end(run, text, report=report)
    finally:
        _working.release()


# -- ending -----------------------------------------------------------------------------------


def _forget(run: Run) -> None:
    with _lock:
        if _runs.get(run.user_id) is run:
            del _runs[run.user_id]


def end(run: Run, text: str, *, report: bool = False) -> None:
    """The one way a run ends: the first caller's text is written, later ones do nothing.

    ``report``: the text is a report the model at home wrote, not a fixed sentence.
    """
    with _lock:
        if run.ended:
            return
        run.ended = True
    try:
        _write(run, text, report=report)
    finally:
        _forget(run)  # only now, so no reader sees "no run" with the old text


def _write(run: Run, text: str, *, report: bool) -> None:
    for attempt in range(1, WRITE_TRIES + 1):
        try:
            ms = config.get_metadata_store()
            # The first answer may still be on its way to the database. Asked before the
            # write: an answer never goes back to streaming.
            until = time.monotonic() + STREAM_WAIT_S
            while conversations.answer_is_streaming(ms, user_id=run.user_id, message_id=run.id):
                if time.monotonic() >= until:
                    break
                time.sleep(STREAM_PAUSE_S)
            conversations.replace_core_answer(
                ms, user_id=run.user_id, message_id=run.id, content=text, home_model=report
            )
            return
        except Exception as exc:  # noqa: BLE001
            _log.warning("research: answer not written (%s)", type(exc).__name__)
            if attempt < WRITE_TRIES:
                time.sleep(WRITE_PAUSE_S)


def stop(user_id: str, run_id: str) -> bool:
    """End the member's run now. ``False`` when it is not their unfinished run."""
    run = _runs.get(user_id)
    if run is None or run.id != run_id or run.ended:
        return False
    run.stop.set()
    end(run, STOPPED)
    return True


def stop_replaced(user_id: str, answer_id: str) -> None:
    """Stop the run of this chat whose answer is not on the path down to ``answer_id``
    (its question was edited or asked again). Never raises."""
    try:
        run = _runs.get(user_id)
        if run is None or run.ended or _chat_of(user_id, answer_id) != run.conversation_id:
            return
        if not conversations.is_on_path(
            config.get_metadata_store(),
            user_id=user_id,
            conversation_id=run.conversation_id,
            leaf_id=answer_id,
            message_id=run.id,
        ):
            stop(user_id, run.id)
    except Exception as exc:  # noqa: BLE001 - the turn goes on
        _log.warning("research: replaced run not stopped (%s)", type(exc).__name__)


# -- reading ----------------------------------------------------------------------------------


def active_in_chat(user_id: str, conversation_id: str) -> dict[str, dict[str, Any]]:
    """The member's run in this chat, by the id of the answer it belongs to."""
    run = _runs.get(user_id)
    if run is None or run.conversation_id != conversation_id:
        return {}
    return {run.id: {"id": run.id, "step": run.step, "done": run.done, "total": run.total}}
