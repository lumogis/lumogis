# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Canonical LLM response types shared across all providers."""

from dataclasses import dataclass
from dataclasses import field
from typing import Literal

# "length": the model stopped at max_tokens (or its context filled), so the answer is
# incomplete. Consumers must not assume a two-value set (LUM-974).
StopReason = Literal["stop", "tool_calls", "length"]


@dataclass
class LLMToolCall:
    id: str
    name: str
    arguments: dict
    # Set by the adapter when the provider's argument text was not a JSON object.
    # ``arguments`` is then ``{}`` and the call must not run (LUM-974). A new adapter
    # must set this instead of substituting ``{}`` silently. None = parsed (or empty).
    argument_error: str | None = None


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[LLMToolCall] = field(default_factory=list)
    stop_reason: StopReason = "stop"
    # Set only by OpenAILLM when the server rejected the request's JSON-schema grammar and the
    # reply came from the same request sent again without it (LUM-975). Declared last and
    # defaulted so positional LLMResponse(...) fakes keep working.
    schema_rejected: bool = False


@dataclass
class LLMEvent:
    type: str  # "text" | "thinking" | "tool_call" | "end"
    content: str = ""
    tool_call: LLMToolCall | None = None
    stop_reason: StopReason | None = None  # set on "end"
    # Anthropic only, on "end" of a stream whose final message holds a thinking or
    # redacted_thinking block (whether or not thinking was requested: some models think
    # on their own): the final message's content blocks, to send back verbatim on the
    # tool-result turn. Lives for one request; never saved or logged (LUM-1013).
    provider_blocks: list[dict] | None = None
