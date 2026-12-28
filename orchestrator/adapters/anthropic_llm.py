# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Anthropic LLM adapter — talks directly to the Anthropic API.

Translates canonical (OpenAI-style) messages and tools into Anthropic's
format internally. Supports both synchronous chat() and streaming
chat_stream(). If a proxy_url is provided (e.g. LiteLLM), routes
requests through it without any code changes.
"""

import logging
from typing import Generator

import anthropic
from anthropic import Anthropic
from models.llm import LLMEvent
from models.llm import LLMResponse
from models.llm import LLMToolCall
from models.llm import StopReason

from services import llm_truncation

_log = logging.getLogger(__name__)


def _stop_reason(stop_reason: str | None) -> StopReason:
    if stop_reason == "tool_use":
        return "tool_calls"
    if stop_reason == "max_tokens":
        return "length"
    return "stop"


_THINKING_MODES = ("off", "budget", "adaptive")
_ADAPTIVE_ALLOWANCE = 8192
_MIN_THINKING_BUDGET = 1024
_PROVIDER_BLOCK_KEYS = {
    "thinking": ("type", "thinking", "signature"),
    "redacted_thinking": ("type", "data"),
    "text": ("type", "text"),
    "tool_use": ("type", "id", "name", "input"),
}


def _provider_blocks(final) -> list[dict] | None:
    """The final message's blocks, whitelisted, when it holds a thinking block.

    Anthropic requires the thinking blocks of an assistant turn to come back verbatim
    (with their signature) on the tool-result turn. ``None`` when there are none. Other
    block types are dropped. Lives for one request: never saved or logged (LUM-1013).
    """
    blocks = list(getattr(final, "content", None) or [])
    if not any(getattr(b, "type", None) in ("thinking", "redacted_thinking") for b in blocks):
        return None
    out: list[dict] = []
    for b in blocks:
        keys = _PROVIDER_BLOCK_KEYS.get(getattr(b, "type", None))
        if keys:
            out.append({k: getattr(b, k, None) for k in keys})
    return out


class AnthropicLLM:
    def __init__(
        self,
        model: str,
        api_key: str,
        base_url: str | None = None,
        thinking: str = "off",
        thinking_budget: int = 2048,
    ):
        self._model = model
        if thinking is False:
            # YAML 1.1 reads a bare ``off`` as False; that is the documented "off", not a typo.
            thinking = "off"
        if thinking not in _THINKING_MODES:
            _log.warning(
                "model_thinking_invalid: model=%s value not off|budget|adaptive; thinking off",
                model,
            )
            thinking = "off"
        self._thinking_mode = thinking
        if not isinstance(thinking_budget, int) or isinstance(thinking_budget, bool):
            thinking_budget = 2048
        self._thinking_budget = max(_MIN_THINKING_BUDGET, thinking_budget)
        # Set once Anthropic refuses a request that carried thinking: later calls on this
        # instance stop asking, so the answer path stays the one that works.
        self._thinking_rejected = False
        kwargs: dict = {"api_key": api_key, "timeout": 120.0}
        if base_url:
            kwargs["base_url"] = base_url
        self._client = Anthropic(**kwargs)

    # -- Public API (matches LLMProvider protocol) -------------------------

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
        # thinking is accepted and never needed: chat() asks for none (asked=False below).
        # response_schema is accepted and ignored: cloud structured outputs are Later work
        # in LUM-975. The caller still validates the reply.
        # temperature is accepted and never sent: refused by the API since version
        # 2026-10-21 and gone from SDK 2.x.
        _, limit = self._thinking_kwargs(max_tokens, asked=False)
        kwargs = self._build_kwargs(messages, tools, system, limit, replay=False)
        response = self._client.messages.create(**kwargs)
        resp = self._parse_response(response)
        if resp.stop_reason == "length":
            llm_truncation.record_output_truncated(model=self._model, max_tokens=limit)
        return resp

    def chat_stream(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        system: str | None = None,
        max_tokens: int = 4096,
        thinking: bool = False,
    ) -> Generator[LLMEvent, None, None]:
        # Without the tools the thinking blocks were made with, Claude refuses them.
        replay = not self._thinking_rejected and bool(tools)
        # "budget" thinking is refused when a tool turn comes back without its blocks.
        dropped = not replay and any(m.get("_provider_blocks") for m in messages)
        asked = thinking and not (dropped and self._thinking_mode == "budget")
        thinking_cfg, effective_max = self._thinking_kwargs(max_tokens, asked=asked)
        kwargs = self._build_kwargs(messages, tools, system, effective_max, replay=replay)
        if thinking_cfg:
            kwargs["thinking"] = thinking_cfg
        yielded = False
        said = False
        try:
            with self._client.messages.stream(**kwargs) as stream:
                for event in stream:
                    ev = self._translate_event(event)
                    if ev is not None:
                        yielded = True
                        said = said or ev.type == "text"
                        yield ev
                final = stream.get_final_message()
        except anthropic.BadRequestError as exc:
            sent = bool(thinking_cfg) or (
                replay and any(m.get("_provider_blocks") for m in messages)
            )
            if yielded or not sent or "thinking" not in str(exc).lower():
                raise
            # Anthropic refused thinking (a value the model does not take, a proxy that
            # drops the field, a replay it rejects). Answer without it: once per instance.
            if not self._thinking_rejected:
                _log.warning(
                    "model_thinking_rejected: model=%s; answering without thinking",
                    self._model,
                )
            self._thinking_rejected = True
            _, effective_max = self._thinking_kwargs(max_tokens, asked=False)
            kwargs = self._build_kwargs(messages, tools, system, effective_max, replay=False)
            with self._client.messages.stream(**kwargs) as stream:
                for event in stream:
                    ev = self._translate_event(event)
                    if ev is not None:
                        said = said or ev.type == "text"
                        yield ev
                final = stream.get_final_message()
        stop = _stop_reason(final.stop_reason)
        if stop == "length":
            # A tool_use block cut at max_tokens can carry well-formed partial input; the
            # loop never runs a call from a "length" end (LUM-974).
            llm_truncation.record_output_truncated(model=self._model, max_tokens=effective_max)
        if final.stop_reason == "refusal":
            # Never an empty answer.
            sentence = "Claude declined to answer this."
            yield LLMEvent(type="text", content=("\n\n" if said else "") + sentence)
        yield LLMEvent(type="end", stop_reason=stop, provider_blocks=_provider_blocks(final))

    @staticmethod
    def _translate_event(event) -> LLMEvent | None:
        if event.type == "text":
            return LLMEvent(type="text", content=event.text)
        if event.type == "thinking":
            text = getattr(event, "thinking", "")
            return LLMEvent(type="thinking", content=text) if text else None
        if event.type == "content_block_stop":
            block = event.content_block
            if hasattr(block, "type") and block.type == "tool_use":
                return LLMEvent(
                    type="tool_call",
                    tool_call=LLMToolCall(id=block.id, name=block.name, arguments=block.input),
                )
        return None

    # -- Internals ---------------------------------------------------------

    def _thinking_kwargs(self, max_tokens: int, *, asked: bool) -> tuple[dict | None, int]:
        """The ``thinking`` request parameter and the ``max_tokens`` to send with it.

        Thinking tokens count against ``max_tokens``, and current Claude models think
        whatever the entry says, so room is always added on top of the answer's own limit.
        It is a cap, not a use. The mode decides only the parameter.
        """
        limit = max_tokens + _ADAPTIVE_ALLOWANCE
        if not asked or self._thinking_rejected or self._thinking_mode == "off":
            return None, limit
        if self._thinking_mode == "budget":
            b = self._thinking_budget
            return {"type": "enabled", "budget_tokens": b}, limit + b
        return {"type": "adaptive", "display": "summarized"}, limit

    def _build_kwargs(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        system: str | None,
        max_tokens: int,
        replay: bool = True,
    ) -> dict:
        anthropic_messages = [self._translate_message(m, replay=replay) for m in messages]
        kwargs: dict = {
            "model": self._model,
            "max_tokens": max_tokens,
            "messages": anthropic_messages,
        }
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = [self._translate_tool(t) for t in tools]
        return kwargs

    @staticmethod
    def _translate_message(msg: dict, *, replay: bool = True) -> dict:
        """Canonical (OpenAI-style) message -> Anthropic message format.

        ``_provider_blocks`` (set by the loop on a tool-call turn, LUM-1013) holds the
        assistant turn's content blocks including its thinking; they go back verbatim.
        """
        role = msg["role"]

        if role == "tool":
            return {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": msg["tool_call_id"],
                        "content": msg["content"],
                    }
                ],
            }

        if role == "assistant":
            content = msg.get("content", "")
            tool_calls = msg.get("tool_calls", [])
            provider_blocks = msg.get("_provider_blocks")
            if replay and provider_blocks:
                return {"role": "assistant", "content": list(provider_blocks)}
            if not tool_calls:
                return {"role": "assistant", "content": content or ""}

            blocks: list[dict] = []
            if content:
                blocks.append({"type": "text", "text": content})
            for tc in tool_calls:
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": tc["id"],
                        "name": tc["name"],
                        "input": tc["arguments"],
                    }
                )
            return {"role": "assistant", "content": blocks}

        images = msg.get("images") if role == "user" else None
        if images:
            # LUM-1017: text drawn in an image is outside the ADR 039 envelope; revisit before write tools run in a turn with images (LUM-976).  # noqa: E501
            # Images before the text, as Anthropic recommends.
            blocks = [
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": img["mime_type"],
                        "data": img["data_b64"],
                    },
                }
                for img in images
            ]
            text = msg.get("content", "")
            if text:
                blocks.append({"type": "text", "text": text})
            return {"role": role, "content": blocks}

        return {"role": role, "content": msg.get("content", "")}

    @staticmethod
    def _translate_tool(tool: dict) -> dict:
        """Canonical tool definition -> Anthropic tool format."""
        return {
            "name": tool["name"],
            "description": tool.get("description", ""),
            "input_schema": tool.get("parameters", tool.get("input_schema", {})),
        }

    @staticmethod
    def _parse_response(response) -> LLMResponse:
        text_parts: list[str] = []
        tool_calls: list[LLMToolCall] = []

        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                tool_calls.append(LLMToolCall(id=block.id, name=block.name, arguments=block.input))

        return LLMResponse(
            text="".join(text_parts),
            tool_calls=tool_calls,
            stop_reason=_stop_reason(response.stop_reason),
        )
