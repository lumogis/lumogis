# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""One bounded run of the household's own model with reading tools (LUM-1201).

:func:`run_agent` has no caller today: the morning brief stopped letting the model search. It is
kept, with its tests, for the household's own routines (LUM-1133); the brief still uses
:class:`SourceBook` and :func:`present`.

:func:`run_agent` knows nothing about briefs: it takes a task, what is already known (the
seed) and the tools, lets the model read, and returns everything it saw as numbered sources.
The limits are code, not prompt: the model must run on this computer, only the offered
reading tools run, and reading ends at a number of rounds and calls, after a time, or before
the next prompt would pass what Ollama keeps.

:func:`present` is the only way outside text gets into a prompt: cleaned, cut, wrapped.
"""

from __future__ import annotations

import json
import logging
import time
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import replace
from datetime import datetime
from datetime import timezone
from xml.sax.saxutils import escape

import loop
from models.agent import AgentRunResult
from models.agent import AgentSource
from models.agent import Found
from models.agent import RunError
from models.session_state import SessionLoopEvent
from models.session_state import SessionParams
from models.session_state import SessionState
from models.session_state import SessionTerminal
from models.session_state import ToolChainBudget
from models.session_state import initial_session_state
from models.tool_spec import ToolSpec
from services.chat_attachments import PASSAGES_SEPARATOR
from services.injection_sanitiser import wrap_retrieved_chunk
from services.model_errors import is_model_gone
from services.privacy_mode import PrivacyModeBlocked
from services.structured_output import classify_failure
from services.task_models import is_house_address
from services.tool_result_scanner import log_scan_error
from services.tool_result_scanner import scan_chunk

import config

_log = logging.getLogger(__name__)

SURFACE = "agent"
BREAKER_SCOPE = "agent"
LEFT_OUT = "[left out]"
SEED_CHARS = 120
OPENED_CHARS = 2100
LISTED_CHARS = 300
_TITLE_CHARS = 120
# A shorter run of the same characters in two openings is chance, not a repeat.
_OVERLAP_CHARS = 40
# Fewer tokens than this left for reading, and a run is not worth starting.
_MIN_READING_TOKENS = 1500


@dataclass(frozen=True)
class AgentLimits:
    tool_rounds: int = 6
    tool_calls: int = 8
    reply_tokens: int = 600
    result_tokens: int = 650  # one tool result: the text, the wrappers and Core's lines
    seconds: float = 480


def scan(text: str) -> tuple[str, bool]:
    """(safe text, flagged). A scan that fails leaves the text out."""
    if not text:
        return "", False
    try:
        result = scan_chunk(text)
    except Exception as exc:  # noqa: BLE001
        log_scan_error(exc)
        return LEFT_OUT, True
    return result.text, result.flagged


def agent_tokens(text: str) -> int:
    """The estimate a run plans with, stricter than ``context_budget.estimate_tokens``.

    A digit or a letter of a non-Latin alphabet counts as one token, all other characters as
    four per token: a number-heavy bill took twice the shared estimate, and Ollama silently
    drops the oldest text of a prompt that is too long.
    """
    single = sum(
        1
        for c in text
        if c.isdigit()
        or (not c.isascii() and c.isalpha() and not unicodedata.name(c, "").startswith("LATIN"))
    )
    return single + (len(text) - single + 3) // 4


def clean(text: str) -> str:
    """``text`` as it may go to the model."""
    return scan(text)[0]


def cut(text: str, max_chars: int) -> str:
    """The longest beginning of ``text`` that the wrapper writes in ``max_chars`` characters
    (it escapes ``&``, ``<`` and ``>``)."""
    text = text[: max(0, max_chars)]
    written = 0
    for at, char in enumerate(text):
        written += len(escape(char))
        if written > max_chars:
            return text[:at]
    return text


def wrap(text: str, *, source: str, flagged: bool = False) -> str:
    """Outside text inside the ``retrieved_chunk`` wrapper (escaped, so it cannot close it)."""
    return wrap_retrieved_chunk(
        text,
        {
            "trusted": False,
            "scope": "unknown",
            "source": source,
            "session_id": None,
            "ingested": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "pattern_hits": [],
        },
        injection_flagged=flagged,
    )


def present(source: AgentSource, *, max_chars: int, with_id: bool) -> str:
    """A source as the model reads it: a line by Core, then title and text, wrapped.

    ``with_id`` (while reading) puts the id a document's or a note's reading tool takes into
    Core's line. A passage that Core put forward is written first and in full; ``max_chars``
    is for it and the text together, so the text gets what is left. The title has a cut of
    its own.
    """
    title, title_flagged = scan(source.title)
    passage, passage_flagged = scan(source.passage)
    text, text_flagged = scan(source.text)
    head = f"[{source.id}] {source.kind}"
    if with_id and source.kind == "document":
        head += f", document_id {source.ref}"
    elif with_id and source.kind == "note":
        head += f", note_id {source.ref}"
    if source.when:
        head += f", {source.when}"
    parts = (
        cut(" ".join(title.split()), _TITLE_CHARS),
        passage,
        cut(text, max_chars - len(escape(passage))),
    )
    body = "\n".join(p for p in parts if p)
    flagged = title_flagged or passage_flagged or text_flagged
    return f"{head}\n" + wrap(body, source=f"agent:{source.kind}", flagged=flagged)


def _with_earlier(newer: str, older: str) -> str:
    """``newer``, then what ``older`` adds to it, within ``OPENED_CHARS`` as written.

    Line by line: a line the newer text holds is left out, and of a longer one the beginning
    or end that the newer text holds (two cuts of one long paragraph overlap).
    """
    lines = set(newer.split("\n"))
    if older in newer:
        return newer
    if newer in older:
        return older
    added = []
    for line in older.split("\n"):
        if not line.strip() or line == "…" or line in lines:
            continue
        line = _without_overlap(line, newer)
        if line:
            added.append(line)
    if not added:
        return newer
    joined = f"{newer}{PASSAGES_SEPARATOR}"
    room = OPENED_CHARS - len(escape(joined))
    rest = cut("\n".join(added), room)
    return joined + rest if rest else newer


def _without_overlap(line: str, other: str) -> str:
    """``line`` without a beginning or end of ``_OVERLAP_CHARS`` or more that ``other`` holds."""
    if len(line) < _OVERLAP_CHARS:
        return line
    if line in other:
        return ""
    for _ in range(2):  # the beginning, then, turned round, the end
        low, high = 0, len(line)
        while low < high:  # the longest beginning that ``other`` holds
            middle = (low + high + 1) // 2
            if line[:middle] in other:
                low = middle
            else:
                high = middle - 1
        if low >= _OVERLAP_CHARS:
            line = line[low:]
        line, other = line[::-1], other[::-1]
    return line.strip()


class SourceBook:
    """Everything a run has seen, each thing once, with the id the model names it by."""

    def __init__(self, *, result_tokens: int = AgentLimits.result_tokens) -> None:
        # In characters, 4 a token. A number-heavy result costs more than that; the check
        # before the next request (``agent_tokens``) still holds the ceiling.
        self._result_chars = result_tokens * 4
        self._by_key: dict[tuple[str, str], AgentSource] = {}

    @property
    def sources(self) -> tuple[AgentSource, ...]:
        return tuple(self._by_key.values())

    def add(self, found: Found, *, opened: bool = False) -> AgentSource:
        """Register ``found``; the same ``(kind, ref)`` keeps its id.

        A later longer text replaces a shorter one, up to 300 characters. Opening replaces
        the text by what the model was shown, and no later search hit shortens that. Opened
        again, the new text stays whole and the earlier one fills the rest of the room.
        """
        key = (found.kind, found.ref)
        old = self._by_key.get(key)
        text = cut(clean(found.text), OPENED_CHARS if opened else LISTED_CHARS)
        if old is None:
            source = AgentSource(
                id=f"s{len(self._by_key) + 1}",
                kind=found.kind,
                ref=found.ref,
                title=clean(found.title),
                when=found.when,
                text=text,
                opened=opened,
                day=found.day,
                passage=clean(found.passage),
                created=found.created,
            )
        elif opened:
            if old.opened:
                text = _with_earlier(text, old.text)
            source = replace(old, text=text, opened=True)
        elif not old.opened and len(text) > len(old.text):
            source = replace(old, text=text)
        else:
            return old
        self._by_key[key] = source
        return source

    def apply(self, name: str, raw: str, *, user_id: str) -> str:
        """``services.tools.run_tool``'s route guard: register a result's items, present them.

        Anything that is not a list of items (a guard's plain text, an error) is passed on,
        cut, and adds no source. Never raises.
        """
        try:
            payload = json.loads(raw)
            founds = [
                Found(i["kind"], str(i["ref"]), str(i["title"]), str(i["when"]), str(i["text"]))
                for i in payload["items"]
            ]
            opened = payload.get("opened") is True
        except (ValueError, KeyError, TypeError, RecursionError):
            return raw[: self._result_chars]
        if not founds:
            return "Nothing was found."
        share = (self._result_chars - 2 * (len(founds) - 1)) // len(founds)
        out = []
        for found in founds:
            shown = AgentSource("s999", found.kind, found.ref, found.title, found.when, "")
            room = share - len(present(shown, max_chars=0, with_id=True)) - 1
            found = replace(found, text=cut(clean(found.text), min(room, OPENED_CHARS)))
            source = self.add(found, opened=opened)
            out.append(present(replace(source, text=found.text), max_chars=room, with_id=True))
        return "\n\n".join(out)


def _prompt_tokens(system: str, definitions: list[dict], messages: Sequence[dict]) -> int:
    """Core's estimate of one request: instructions, tool descriptions, messages and calls."""
    total = agent_tokens(system) + agent_tokens(json.dumps(definitions))
    for message in messages:
        total += agent_tokens(message.get("content") or "")
        for call in message.get("tool_calls") or []:
            total += agent_tokens(json.dumps(call, ensure_ascii=False))
    return total


def failure_code(exc: Exception) -> RunError | None:
    """What a provider's exception means for a run; None when it is not a provider's."""
    if is_model_gone(exc):
        return RunError.MODEL_UNAVAILABLE
    outcome, from_provider = classify_failure(exc)
    if not from_provider:
        return None
    if outcome in ("timeout", "unavailable"):
        return RunError.MODEL_UNAVAILABLE
    return RunError.MODEL_ERROR


def refusal(model: str) -> RunError | None:
    """Why ``model`` may not run here: it must be in the house and reached directly (no
    ``proxy_url`` in between). A name nobody knows is gone, or Ollama does not answer."""
    try:
        cfg = config.get_model_config(model)
    except config.UnknownModelError:
        return RunError.MODEL_UNAVAILABLE
    direct = not cfg.get("proxy_url") and is_house_address(cfg.get("base_url"))
    return None if direct and config.is_local_config(cfg) else RunError.NOT_ON_BOX


def run_agent(
    *,
    user_id: str,
    model: str,
    system: str,
    task: str,
    seed: Sequence[Found],
    tools: Sequence[ToolSpec],
    limits: AgentLimits = AgentLimits(),
) -> AgentRunResult:
    """Let ``model`` read for ``user_id``. ``tools`` must be reading tools of this surface.

    A provider's failure comes back as ``error`` with the sources seen so far; anything
    unexpected is raised.
    """
    if any(spec.is_write or spec.egress for spec in tools):
        raise ValueError("an agent run gets reading tools only")
    refused = refusal(model)
    if refused is not None:
        return AgentRunResult((), "", "done", 0, refused)

    started = time.monotonic()
    definitions = [spec.definition for spec in tools]
    ceiling = config.get_ollama_planning_ceiling()
    kept = list(seed)
    while True:
        book = SourceBook(result_tokens=limits.result_tokens)
        for found in kept:
            book.add(found)
        content = "\n\n".join(
            [task, *(present(s, max_chars=SEED_CHARS, with_id=True) for s in book.sources)]
        )
        messages = [{"role": "user", "content": content}]
        room = ceiling - _prompt_tokens(system, definitions, messages) - limits.reply_tokens
        if room >= _MIN_READING_TOKENS or not kept:
            break
        kept.pop()  # the seed is in order of importance: the last goes first
    if room < _MIN_READING_TOKENS or (seed and not kept):
        return AgentRunResult(book.sources, "", "space", 0, RunError.CONTEXT_TOO_SMALL)
    if len(kept) < len(seed):
        _log.info("agent_run: user_id=%s seed_left_out=%d", user_id, len(seed) - len(kept))

    try:
        provider = config.get_llm_provider(
            model, user_id=user_id, breaker_scope=BREAKER_SCOPE, local_only=True
        )
    except PrivacyModeBlocked:  # the name stands for another model since the check above
        return AgentRunResult(book.sources, "", "done", 0, RunError.NOT_ON_BOX)
    except config.UnknownModelError:  # Ollama stopped answering since then
        return AgentRunResult(book.sources, "", "done", 0, RunError.MODEL_UNAVAILABLE)
    budget = ToolChainBudget(cap=limits.tool_calls)
    state = initial_session_state(messages=messages, chain_budget=budget)
    latest = state
    ended = "done"

    def watch(event: SessionLoopEvent, current: SessionState) -> None:
        nonlocal latest
        latest = current

    def stop() -> bool:
        # Asked after each round, before the next request is sent.
        nonlocal ended
        if time.monotonic() - started >= limits.seconds:
            ended = "time"
            return True
        next_prompt = _prompt_tokens(system, definitions, latest.messages)
        if next_prompt + limits.reply_tokens > ceiling:
            ended = "space"
            return True
        return False

    params = SessionParams(
        user_id=user_id,
        system=system,
        tools=definitions,
        use_tools=True,
        model=model,
        auto_rag_point_ids=None,
        offered_tools_only=True,
        surface=SURFACE,
        route_guard=book,
        stop_when=stop,
        # The loop runs max_tool_rounds + 1 rounds of tools, then asks once without them.
        max_tool_rounds=limits.tool_rounds - 1,
        max_reply_tokens=limits.reply_tokens,
    )
    notes = ""
    error = None
    try:
        terminal, final = loop.run_tool_loop(params, state, provider=provider, on_loop_event=watch)
    except Exception as exc:
        error = failure_code(exc)
        if error is None:
            raise
        _log.warning("agent_run: user_id=%s model failed: %s", user_id, type(exc).__name__)
    else:
        if terminal is SessionTerminal.MAX_TOOL_ROUNDS:
            ended = "rounds"
        if terminal is not SessionTerminal.STOPPED:
            notes = clean(final.messages[-1].get("content") or "")
    _log.info(
        "agent_run: user_id=%s ended=%s tool_calls=%d sources=%d error=%s seconds=%.0f",
        user_id,
        ended,
        budget.observed,
        len(book.sources),
        error,
        time.monotonic() - started,
    )
    return AgentRunResult(book.sources, notes, ended, budget.observed, error)
