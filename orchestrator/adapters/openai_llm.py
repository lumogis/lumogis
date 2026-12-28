# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""OpenAI-compatible LLM adapter.

Works with any backend that speaks the OpenAI chat completions API:
Ollama, ChatGPT, Perplexity, Groq, Mistral, Together AI, etc.

Supports both synchronous chat() and real token-by-token streaming via
chat_stream(). If a proxy_url is configured, it overrides base_url to
route through LiteLLM (or any compatible proxy) for rate limiting and
observability.
"""

import contextlib
import json
import logging
import re
from typing import Generator

import httpx
import openai
from adapters._think_split import ThinkSplitter
from adapters._think_split import strip_leading_think
from models.llm import LLMEvent
from models.llm import LLMResponse
from models.llm import LLMToolCall
from models.llm import StopReason
from openai import OpenAI
from services.context_budget import estimate_tokens
from services.image_constants import IMAGE_TOKENS

from services import llm_truncation

_log = logging.getLogger(__name__)

# Server answers that mean "I could not use the grammar" (LUM-975): 400, 422, and 500 (Ollama's
# runner fails when it cannot compile one).
_GRAMMAR_REJECTED = (
    openai.BadRequestError,
    openai.UnprocessableEntityError,
    openai.InternalServerError,
)

# Ollama's own parser for Gemma's tool calls fails now and then; the same request usually
# works the second time. Only its messages, so no other failure is sent twice.
_TOOL_CALL_UNREADABLE = (
    "expected 'call:' prefix",
    "expected '{' in tool call",
    "invalid arguments in call to tool",
)


def _schema_name(schema: dict) -> str:
    """The ``json_schema.name`` for a request: the schema's title, safe for the API."""
    title = schema.get("title") if isinstance(schema, dict) else None
    name = re.sub(r"[^A-Za-z0-9_-]", "_", title) if isinstance(title, str) else ""
    return name[:64] or "reply"


_NOT_GIVEN = object()

# LUM-974. A local model on a CPU-only box can take minutes to read an 8192-token prompt
# before the first token (Pass 0 step 6, 2026-11-23: llama3.2:1b, Ryzen 9 5900X shared
# VM, 7,057 real tokens: median 88 s to the first token; the 3B model is about 2.6x that).
# Cloud calls keep the shorter limit. Caddy's API route has no header timeout, so this is
# the binding one.
_OLLAMA_TIMEOUT_S = 300.0
_CLOUD_TIMEOUT_S = 120.0

# Pass 0 step 4 (2026-11-23): Ollama 0.20.3 counts the whole prompt in ``usage.prompt_tokens``
# whether or not the runner served it from its prompt cache, so the shortfall check is kept.
# Pass 0 step 2: the streamed usage chunk (``choices == []``) does arrive on /v1 streams.
SHORTFALL_CHECK_KEPT = True


# LUM-1013. Where an OpenAI-compatible server puts a reasoning model's thinking.
# Ollama 0.20.3 on /v1 sends ``delta.reasoning`` (recorded 2026-11-25 for qwen3:0.6b and
# deepseek-r1:1.5b); other servers use ``reasoning_content`` or an inline <think> block.
_REASONING_KEYS = ("reasoning", "reasoning_content")


def _delta_reasoning(delta) -> str:
    """The reasoning text of a stream delta ("" when absent or not a string)."""
    for key in _REASONING_KEYS:
        value = getattr(delta, key, None)
        if isinstance(value, str) and value:
            return value
    return ""


def _part_field(part, name: str):
    """A field of a content part, which may be a dict or an object."""
    return part.get(name) if isinstance(part, dict) else getattr(part, name, None)


def _content_parts(content) -> list[tuple[str, str]]:
    """``content`` as ``(kind, text)`` pairs, kind ``"thinking"`` or ``"text"``.

    Usually a string. Mistral's reasoning models send a list of parts, the thinking one
    holding a list of text parts. Other part types are skipped, so thinking is never
    taken for answer text.
    """
    if isinstance(content, str):
        return [("text", content)] if content else []
    if not isinstance(content, list):
        return []
    out: list[tuple[str, str]] = []
    for part in content:
        kind = _part_field(part, "type")
        if kind == "text":
            text = _part_field(part, "text")
        elif kind == "thinking":
            inner = _part_field(part, "thinking")
            text = "".join(t for k, t in _content_parts(inner) if k == "text")
        else:
            continue
        if isinstance(text, str) and text:
            out.append((kind, text))
    return out


def _parse_tool_arguments(raw: str | None) -> tuple[dict, str | None]:
    """Provider argument text -> (arguments, error).

    Empty text is a call with no arguments (a tool without parameters sends nothing).
    Anything that is not a JSON object returns ``{}`` and a fixed-shape error; the error
    never contains the argument text (it can carry user content).
    """
    if raw is None or not raw.strip():
        return {}, None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {}, f"not valid JSON ({exc.msg} at char {exc.pos})"
    if not isinstance(value, dict):
        return {}, f"expected a JSON object, got {type(value).__name__}"
    return value, None


def _stop_reason(finish_reason: str | None) -> StopReason:
    if finish_reason == "tool_calls":
        return "tool_calls"
    if finish_reason == "length":
        return "length"
    return "stop"


def _sent_estimate(oai_messages: list[dict], kind: str = "ollama") -> int:
    """Core's estimate of the tokens in the final request messages (system included).

    ``kind`` (``"ollama"`` or ``"cloud"``) picks the fixed ``IMAGE_TOKENS`` figure added for
    each ``image_url`` part of a list-valued content (LUM-1017).
    """
    total = 0
    for m in oai_messages:
        content = m.get("content")
        if isinstance(content, str):
            total += estimate_tokens(content)
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    total += estimate_tokens(part.get("text") or "")
                elif part.get("type") == "image_url":
                    total += IMAGE_TOKENS[kind]
        for tc in m.get("tool_calls") or []:
            args = (tc.get("function") or {}).get("arguments")
            if isinstance(args, str):
                total += estimate_tokens(args)
    return total


class OpenAILLM:
    def __init__(
        self,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        context_budget: int | None = None,
        is_ollama: bool | None = None,
        thinking_room: int = 0,
        tools_reasoning_effort: str | None = None,
        thinking_off: bool = False,
    ):
        self._model = model
        # The model entry says ``thinking: "off"``: the standing choice for every request.
        self._thinking_off = thinking_off
        # get_llm_provider passes config.is_ollama_config(cfg) and not proxy: an Ollama at
        # an IP address counts, an Ollama behind a LiteLLM proxy_url does not (the adapter
        # talks to the proxy). None (direct construction) tests the base URL. (LUM-974)
        # New Ollama-only behaviour should key on this, not on the URL.
        self._is_ollama = (
            is_ollama if is_ollama is not None else "ollama" in (base_url or "").lower()
        )
        # Kept for callers; Ollama's /v1 ignores a per-request context size, so it is no
        # longer sent. The size is set on the ollama service (OLLAMA_CONTEXT_LENGTH).
        self._context_budget = context_budget
        # Online reasoning counts against the output limit: room added on top of it.
        if (
            not isinstance(thinking_room, int)
            or isinstance(thinking_room, bool)
            or thinking_room < 0
        ):
            _log.warning("model_thinking_room_invalid: model=%s; no room added", model)
            thinking_room = 0
        self._thinking_room = thinking_room
        # gpt-6 models call function tools on Chat Completions only with "none".
        self._tools_reasoning_effort = tools_reasoning_effort
        kwargs: dict = {
            "timeout": (
                openai.Timeout(_OLLAMA_TIMEOUT_S, connect=10.0)
                if self._is_ollama
                else _CLOUD_TIMEOUT_S
            )
        }
        if self._is_ollama:
            # The SDK retries a timed-out request twice, which would turn the 300 s limit
            # into about 15 minutes of resending the same long prompt (LUM-974 review).
            kwargs["max_retries"] = 0
        if base_url:
            kwargs["base_url"] = base_url
        kwargs["api_key"] = api_key or "not-needed"
        self._client = OpenAI(**kwargs)
        # From the client, so an unset base_url counts and a proxy does not.
        self._is_openai = self._client.base_url.host == "api.openai.com"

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
        kwargs = self._build_kwargs(
            messages,
            tools,
            system,
            max_tokens,
            temperature=temperature,
            response_schema=response_schema,
            reasoning_off=thinking is False or (thinking is None and self._thinking_off),
        )
        schema_rejected = False
        try:
            response = self._create(**kwargs)
        except _GRAMMAR_REJECTED as exc:
            # InternalServerError covers every 5xx; only 400, 422 and 500 mean "the grammar".
            # An unreadable tool call is a 500 too and says nothing about the schema.
            if (
                "response_format" not in kwargs
                or getattr(exc, "status_code", None) not in (400, 422, 500)
                or self._is_unreadable_tool_call(exc)
            ):
                raise
            # The server could not use the grammar (LUM-975): send the same request once
            # without it, so a schema Ollama cannot compile never reaches the circuit breaker
            # on its own. Only a failure of this second request is raised.
            _log.warning(
                "llm_response_format_rejected: model=%s status=%s",
                self._model,
                getattr(exc, "status_code", None),
            )
            kwargs = {k: v for k, v in kwargs.items() if k != "response_format"}
            response = self._create(**kwargs)
            schema_rejected = True
        resp = self._parse_response(response)
        resp.schema_rejected = schema_rejected
        usage = getattr(response, "usage", None)
        self._check_usage(kwargs, getattr(usage, "prompt_tokens", None))
        if resp.stop_reason == "length":
            llm_truncation.record_output_truncated(
                model=self._model, max_tokens=self._sent_limit(kwargs)
            )
        raw_calls = response.choices[0].message.tool_calls or []
        for tc, raw_tc in zip(resp.tool_calls, raw_calls):
            if tc.argument_error:
                raw = raw_tc.function.arguments
                llm_truncation.record_tool_arguments_invalid(
                    model=self._model,
                    tool=tc.name,
                    length=len(raw or ""),
                    error=tc.argument_error,
                )
        return resp

    def chat_stream(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        system: str | None = None,
        max_tokens: int = 4096,
        thinking: bool = False,
    ) -> Generator[LLMEvent, None, None]:
        """Stream text and thinking, then tool calls, then exactly one ``end`` event.

        On Ollama the trailing usage chunk (``choices == []``) is read, so the tool calls
        and ``end`` come after the stream is exhausted; text is delayed only by the first
        few characters while the splitter checks for a leading ``<think>``. Cloud
        streams end on the chunk that carries ``finish_reason``.

        ``thinking`` is accepted and unused (LUM-1013): a local reasoning model reasons on
        its own, and reasoning is always separated from the answer, asked for or not.
        An entry with ``thinking: "off"`` wins over it: Lumogis Web always asks.
        """
        kwargs = self._build_kwargs(
            messages,
            tools,
            system,
            max_tokens,
            reasoning_off=self._thinking_off,
        )
        kwargs["stream"] = True
        read_usage = self._is_ollama and SHORTFALL_CHECK_KEPT
        if read_usage:
            # Never sent to cloud providers: some reject unknown fields.
            kwargs["stream_options"] = {"include_usage": True}

        yielded = False
        try:
            with contextlib.closing(self._stream_once(kwargs, read_usage)) as events:
                for event in events:
                    yielded = True
                    yield event
        except openai.APIError as exc:
            # After the first event a second try would show the answer twice.
            if yielded or not self._is_unreadable_tool_call(exc):
                raise
            self._log_unreadable_tool_call()
            yield from self._stream_once(kwargs, read_usage)

    def _stream_once(self, kwargs: dict, read_usage: bool) -> Generator[LLMEvent, None, None]:
        """One streamed request, from creation to the ``end`` event."""
        stream = self._client.chat.completions.create(**kwargs)

        # LUM-1041: closing this generator (a follow-up cancel, a chat Stop) closes the
        # SDK stream, so the HTTP connection drops and Ollama can stop generating.
        try:
            tool_calls_acc: dict[int, dict] = {}
            finish_reason: str | None = None
            prompt_tokens: int | None = None
            splitter = ThinkSplitter()

            def _flushed() -> Generator[LLMEvent, None, None]:
                if splitter.in_block:
                    # Length only: thinking text is never logged.
                    _log.info("openai_llm: think block not closed")
                for kind, part in splitter.flush():
                    yield LLMEvent(type=kind, content=part)

            try:
                for chunk in stream:
                    usage = getattr(chunk, "usage", None)
                    if usage is not None:
                        pt = getattr(usage, "prompt_tokens", None)
                        if isinstance(pt, int):
                            prompt_tokens = pt
                    choice = chunk.choices[0] if chunk.choices else None
                    if not choice:
                        continue
                    delta = choice.delta

                    if delta:
                        reasoning = _delta_reasoning(delta)
                        if reasoning:
                            yield LLMEvent(type="thinking", content=reasoning)
                    if delta and delta.content:
                        for kind, text in _content_parts(delta.content):
                            if kind == "thinking":
                                yield LLMEvent(type="thinking", content=text)
                                continue
                            for split_kind, part in splitter.feed(text):
                                yield LLMEvent(type=split_kind, content=part)

                    if delta and delta.tool_calls:
                        for tc_delta in delta.tool_calls:
                            idx = tc_delta.index
                            if idx not in tool_calls_acc:
                                tool_calls_acc[idx] = {
                                    "id": tc_delta.id or "",
                                    "name": "",
                                    "arguments": "",
                                }
                            acc = tool_calls_acc[idx]
                            if tc_delta.id:
                                acc["id"] = tc_delta.id
                            if tc_delta.function and tc_delta.function.name:
                                acc["name"] = tc_delta.function.name
                            if tc_delta.function and tc_delta.function.arguments:
                                acc["arguments"] += tc_delta.function.arguments

                    if choice.finish_reason:
                        finish_reason = choice.finish_reason
                        if not read_usage:
                            yield from _flushed()
                            yield from self._finish_events(
                                tool_calls_acc, finish_reason, kwargs, None
                            )
                            return
            except (httpx.TransportError, openai.APIConnectionError):
                # The answer was complete when the connection dropped (only the trailing
                # usage chunk was still to come): keep it. Before the finish chunk it is a
                # real failure and propagates, so the circuit breaker counts it.
                if finish_reason is None:
                    raise
                _log.debug("openai_llm: stream ended uncleanly after finish_reason; answer kept")

            yield from _flushed()
            if finish_reason is None:
                # No chunk carried a finish_reason: end as before, without tool calls.
                yield LLMEvent(type="end", stop_reason="stop")
                return
            yield from self._finish_events(tool_calls_acc, finish_reason, kwargs, prompt_tokens)
        finally:
            _close = getattr(stream, "close", None)
            if callable(_close):
                with contextlib.suppress(Exception):
                    _close()

    def _finish_events(
        self,
        tool_calls_acc: dict[int, dict],
        finish_reason: str | None,
        kwargs: dict,
        prompt_tokens: int | None,
    ) -> Generator[LLMEvent, None, None]:
        """Tool-call events, usage and truncation records, then the single ``end`` event."""
        for acc in tool_calls_acc.values():
            args, error = _parse_tool_arguments(acc["arguments"])
            if error:
                llm_truncation.record_tool_arguments_invalid(
                    model=self._model,
                    tool=acc["name"],
                    length=len(acc["arguments"]),
                    error=error,
                )
            yield LLMEvent(
                type="tool_call",
                tool_call=LLMToolCall(
                    id=acc["id"], name=acc["name"], arguments=args, argument_error=error
                ),
            )
        self._check_usage(kwargs, prompt_tokens)
        stop = _stop_reason(finish_reason)
        if stop == "length":
            llm_truncation.record_output_truncated(
                model=self._model, max_tokens=self._sent_limit(kwargs)
            )
        yield LLMEvent(type="end", stop_reason=stop)

    # -- Internals ---------------------------------------------------------

    def _create(self, **kwargs):
        """``chat.completions.create``, sent once more when Ollama could not read a tool call."""
        try:
            return self._client.chat.completions.create(**kwargs)
        except openai.APIError as exc:
            if not self._is_unreadable_tool_call(exc):
                raise
            self._log_unreadable_tool_call()
            return self._client.chat.completions.create(**kwargs)

    def _is_unreadable_tool_call(self, exc: Exception) -> bool:
        if not (self._is_ollama and isinstance(exc, openai.APIError)):
            return False
        # For an error inside a stream the SDK puts a general message on the exception
        # and leaves a plain-text error only in ``body``.
        body = exc.body
        if isinstance(body, dict):
            body = body.get("message")
        text = f"{exc.message}\n{body}"
        return any(marker in text for marker in _TOOL_CALL_UNREADABLE)

    def _log_unreadable_tool_call(self) -> None:
        # The error text quotes the model's reply, so it is not logged.
        _log.warning("llm_tool_call_unreadable: model=%s retried=true", self._model)

    @staticmethod
    def _sent_limit(kwargs: dict) -> int:
        """The output limit the request carried."""
        return kwargs.get("max_completion_tokens", kwargs.get("max_tokens"))

    def _check_usage(self, kwargs: dict, prompt_tokens: int | None) -> None:
        """Ollama only: log when it read far fewer tokens than Core sent (prompt dropped)."""
        if not (self._is_ollama and SHORTFALL_CHECK_KEPT) or not isinstance(prompt_tokens, int):
            return
        est = _sent_estimate(kwargs["messages"], "ollama")
        if llm_truncation.prompt_shortfall(est, prompt_tokens):
            llm_truncation.record_prompt_truncated(
                model=self._model, sent_estimate=est, prompt_tokens=prompt_tokens
            )

    def _build_kwargs(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        system: str | None,
        max_tokens: int,
        temperature: float | None = None,
        response_schema: dict | None = None,
        reasoning_off: bool = False,
    ) -> dict:
        oai_messages: list[dict] = []
        if system:
            oai_messages.append({"role": "system", "content": system})

        canonical = list(messages)
        if not self._is_ollama:
            # Strict providers want alternating user/assistant turns; Ollama accepts
            # (and the measured prompt shape relies on) two separate user messages.
            # LUM-1017: merge first, translate second. A question with photos translates
            # to a list-valued content, which the merge (plain text only) would skip and
            # so leave two user messages in a row.
            canonical = self._merge_adjacent_user_messages(canonical)
        oai_messages.extend(self._translate_message(msg) for msg in canonical)

        # api.openai.com: reasoning models refuse max_tokens and a temperature. Other
        # servers may not know the newer field name.
        limit_key = "max_completion_tokens" if self._is_openai else "max_tokens"
        kwargs: dict = {
            "model": self._model,
            limit_key: max_tokens if self._is_ollama else max_tokens + self._thinking_room,
            "messages": oai_messages,
        }
        if temperature is not None and not self._is_openai:
            # Absent means the server's default (LUM-1063); 0.0 is a real value.
            kwargs["temperature"] = temperature
        if response_schema is not None and self._is_ollama:
            # Ollama turns the schema into a grammar (LUM-975). Keyed on is_ollama, not the
            # URL (ADR 283). Never paired with tool_choice; it works beside reasoning_effort.
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": _schema_name(response_schema), "schema": response_schema},
            }
        if tools:
            kwargs["tools"] = [self._translate_tool(t) for t in tools]
            if self._tools_reasoning_effort is not None:
                kwargs["reasoning_effort"] = self._tools_reasoning_effort
        if reasoning_off and self._is_ollama:
            # Ollama reads "none" as think=false; a model that can't think ignores it.
            kwargs["reasoning_effort"] = "none"
        return kwargs

    @staticmethod
    def _merge_adjacent_user_messages(msgs: list[dict]) -> list[dict]:
        """Join each run of consecutive plain-text user messages into one (new list).

        Runs on canonical messages (string content). A merged message keeps the ``images`` of
        every message it absorbed, in order (LUM-1017).

        LUM-1054: chat puts the looked-up block above the history, so on a cloud provider it
        is merged with the person's *first* question in the chat (before, with the latest),
        after the envelope's closing tag or the plain block's "End of what Lumogis found."
        line. Unmeasured on a live cloud model; see the LUM-1054 ADR's revisit conditions.
        """
        out: list[dict] = []
        for m in msgs:
            prev = out[-1] if out else None
            if (
                prev is not None
                and m.get("role") == "user"
                and prev.get("role") == "user"
                and isinstance(m.get("content", ""), str)
                and isinstance(prev.get("content", ""), str)
            ):
                merged = {
                    **prev,
                    "content": prev.get("content", "") + "\n\n" + m.get("content", ""),
                }
                images = list(prev.get("images") or []) + list(m.get("images") or [])
                if images:
                    merged["images"] = images
                out[-1] = merged
            else:
                out.append(m)
        return out

    @staticmethod
    def _translate_message(msg: dict) -> dict:
        """Canonical message -> OpenAI message format."""
        role = msg["role"]

        if role == "tool":
            return {
                "role": "tool",
                "tool_call_id": msg["tool_call_id"],
                "content": msg["content"],
            }

        if role == "assistant":
            tool_calls = msg.get("tool_calls", [])
            if not tool_calls:
                return {"role": "assistant", "content": msg.get("content", "")}
            oai_tool_calls = [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {
                        "name": tc["name"],
                        "arguments": json.dumps(tc["arguments"])
                        if isinstance(tc["arguments"], dict)
                        else tc["arguments"],
                    },
                }
                for tc in tool_calls
            ]
            result: dict = {
                "role": "assistant",
                "tool_calls": oai_tool_calls,
            }
            content = msg.get("content", "")
            if content:
                result["content"] = content
            return result

        images = msg.get("images") if role == "user" else None
        if images:
            # LUM-1017: text drawn in an image is outside the ADR 039 envelope; revisit before write tools run in a turn with images (LUM-976).  # noqa: E501
            text = msg.get("content", "")
            parts: list[dict] = [{"type": "text", "text": text}] if text else []
            parts.extend(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{img['mime_type']};base64,{img['data_b64']}"},
                }
                for img in images
            )
            return {"role": role, "content": parts}

        return {"role": role, "content": msg.get("content", "")}

    @staticmethod
    def _translate_tool(tool: dict) -> dict:
        """Canonical tool definition -> OpenAI tool format."""
        return {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool.get("description", ""),
                "parameters": tool.get("parameters", tool.get("input_schema", {})),
            },
        }

    @staticmethod
    def _parse_response(response) -> LLMResponse:
        choice = response.choices[0]
        message = choice.message

        # A leading <think> block is thinking, not answer: background callers (summaries,
        # entity extraction) must never save it. A block never closed gives "" (LUM-1013).
        answer = [t for kind, t in _content_parts(message.content) if kind == "text"]
        text = strip_leading_think("".join(answer))
        tool_calls: list[LLMToolCall] = []

        if message.tool_calls:
            for tc in message.tool_calls:
                args, error = _parse_tool_arguments(tc.function.arguments)
                tool_calls.append(
                    LLMToolCall(
                        id=tc.id, name=tc.function.name, arguments=args, argument_error=error
                    )
                )

        return LLMResponse(
            text=text,
            tool_calls=tool_calls,
            stop_reason=_stop_reason(choice.finish_reason),
        )
