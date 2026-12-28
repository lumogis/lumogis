# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Port: LLM provider protocol.

Any adapter that implements chat() and chat_stream() with the canonical
message/tool format can be plugged in via config.get_llm_provider().
"""

from typing import Generator
from typing import Protocol

from models.llm import LLMEvent
from models.llm import LLMResponse


class LLMProvider(Protocol):
    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        system: str | None = None,
        max_tokens: int = 4096,
        temperature: float | None = None,
        response_schema: dict | None = None,
        thinking: bool | None = None,
    ) -> LLMResponse:
        """Return one complete reply.

        ``temperature=None`` means "provider default": nothing is sent. Callers pass a value
        only for JSON tasks (LUM-1063: entity extraction asks for 0.2). Some cloud reasoning
        models reject any value but their default with HTTP 400, so don't pass it on a path a
        cloud model can serve without checking. A wrapper must forward it only when it is not
        ``None``, so a provider written before this keyword still works.

        ``response_schema=None`` likewise sends nothing. A JSON schema (LUM-975, built by
        ``services.structured_output.schema_for``) asks a provider that can constrain its
        reply to it to do so; an adapter that cannot constrain ignores it. A wrapper must
        forward it only when it is not ``None``, and any new wrapper must forward it.

        ``thinking=None`` leaves the model's own setting; ``False`` asks it not to think. A
        wrapper forwards it only when it is not ``None``.
        """
        ...

    def chat_stream(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        system: str | None = None,
        max_tokens: int = 4096,
        thinking: bool = False,
    ) -> Generator[LLMEvent, None, None]:
        """Stream a reply as ``LLMEvent``s.

        ``thinking=True`` asks a provider that supports it to think; adapters must still
        separate reasoning from answer text when it is False. Reasoning is emitted as
        ``LLMEvent("thinking")``, never as ``"text"`` (LUM-1013). A caller omits the
        keyword for "off", so a provider written before this keyword still works.
        """
        ...
