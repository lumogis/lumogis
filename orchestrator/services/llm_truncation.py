# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Record and classify silent LLM data loss (LUM-974).

Three events used to pass without a trace: Ollama dropping the front of a prompt that
did not fit its context, an answer cut off at ``max_tokens``, and tool-call arguments
that were not a JSON object. The three ``record_*`` functions are the single place each
event is reported (a ``WARNING`` with a stable code); a later counter or admin surface
(LUM-1013) counts from inside them. ``require_complete`` gives a background caller that
parses the answer one way to refuse a cut-off one.

No module state. **No log line ever contains message text or raw tool arguments:**
``error`` is built by the adapter from the parser's position message or a type name,
never from the payload.
"""

import logging

from models.llm import LLMResponse

import config

_log = logging.getLogger(__name__)

# Ollama dropped part of the prompt when the real count is under half of Core's estimate
# of what was sent (estimate >= floor). Calibrated against the chars/4 estimate, which
# runs about 0.85x the real count on household chats (LUM-974 Pass 0 step 3).
PROMPT_SHORTFALL_RATIO: float = 0.5
PROMPT_SHORTFALL_FLOOR_TOKENS: int = 512

_TOOL_NAME_LOG_CHARS = 64


class LLMOutputTruncated(RuntimeError):
    """The model stopped at max_tokens; the answer is incomplete. Carries no content."""

    def __init__(self, task: str):
        super().__init__(f"LLM answer cut off at max_tokens (task={task})")
        self.task = task


def prompt_shortfall(sent_estimate: int, prompt_tokens: int | None) -> bool:
    """True when the provider counted far fewer prompt tokens than Core sent."""
    return (
        prompt_tokens is not None
        and sent_estimate >= PROMPT_SHORTFALL_FLOOR_TOKENS
        and prompt_tokens < PROMPT_SHORTFALL_RATIO * sent_estimate
    )


def record_prompt_truncated(*, model: str, sent_estimate: int, prompt_tokens: int) -> None:
    _log.warning(
        "llm_prompt_truncated: model=%s sent_estimate=%d prompt_tokens=%d "
        "OLLAMA_CONTEXT_LENGTH=%d — Ollama dropped part of the prompt; raise "
        "OLLAMA_CONTEXT_LENGTH or shorten the chat",
        model,
        sent_estimate,
        prompt_tokens,
        config.get_ollama_context_length(),
    )


def record_output_truncated(*, model: str, max_tokens: int) -> None:
    _log.warning(
        "llm_output_truncated: model=%s max_tokens=%d — the answer was cut off "
        "(it reached max_tokens, or the model's context filled while answering)",
        model,
        max_tokens,
    )


def record_tool_arguments_invalid(*, model: str, tool: str, length: int, error: str) -> None:
    # The tool name is model output: cut it, and log it with %r so a newline cannot
    # forge a log line.
    _log.warning(
        "llm_tool_arguments_invalid: model=%s tool=%r length=%d error=%s — not executed",
        model,
        tool[:_TOOL_NAME_LOG_CHARS],
        length,
        error,
    )


def is_cut_off(response: LLMResponse) -> bool:
    """True when the answer stopped at ``max_tokens`` (canonical ``stop_reason`` "length")."""
    # getattr: callers' test fakes are not always full LLMResponse objects.
    return getattr(response, "stop_reason", "stop") == "length"


def require_complete(response: LLMResponse, *, task: str) -> LLMResponse:
    """Return ``response`` unless it was cut off at ``max_tokens``; then raise.

    Logs nothing: the adapter already logged the event. For callers that parse the answer.
    """
    if is_cut_off(response):
        raise LLMOutputTruncated(task)
    return response
