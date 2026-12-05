# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""
Tool-calling loop for the Lumogis orchestrator.

Provider-agnostic: uses the LLMProvider protocol from config.get_llm_provider().
Tool capability and model selection are driven by config/models.yaml.

Exports:
    ask()        — synchronous, returns final text
    ask_stream() — generator, yields StreamEvent objects for real-time streaming
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import replace
from typing import Generator

import hooks
from events import Event
from models.llm import LLMResponse
from models.llm import LLMToolCall
from models.session_state import SessionLoopEvent
from models.session_state import SessionParams
from models.session_state import SessionState
from models.session_state import SessionTerminal
from models.session_state import ToolChainBudget  # noqa: F401 — re-export for test compat
from models.session_state import TransitionReason
from models.session_state import initial_session_state
from models.stream import StreamEvent
from services.tools import TOOL_SPECS
from services.tools import TOOLS
from services.tools import UNKNOWN_TOOL_LABEL as _UNKNOWN_TOOL_LABEL
from services.tools import run_tool
from services.tools import tool_step
from services.unified_tools import OOP_TOOL_ROUTES
from services.unified_tools import finish_llm_tools_request
from services.unified_tools import oop_routes_scope
from services.unified_tools import prepare_llm_tools_for_request

import config

_log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 2

SYSTEM_PROMPT_TOOLS = (
    "You are Lumogis, a local-first AI assistant. "
    "You have access to tools that search and read the user's local files. "
    "IMPORTANT: Be efficient with tool calls. Search once with a broad query, "
    "then answer using the results you get. Do NOT search repeatedly with "
    "slight variations. If the first search returns relevant results, "
    "use read_file on the most promising one and then give your answer. "
    "Aim to answer within 1-2 tool calls."
)

SYSTEM_PROMPT_NO_TOOLS = (
    "You are Lumogis, a local-first AI assistant running on the household's own computer. "
    "You cannot search, open or read files yourself and you cannot call tools, so never "
    "pretend to. Sometimes Lumogis looks things up in the person's files and earlier "
    "chats before you answer; when it has, the note below says so and you should use "
    "what it found. If the person asks about their own things, such as their documents, "
    "bills or earlier chats, and nothing Lumogis found answers it, say you could not "
    "find that in their files, then help as best you can. Otherwise answer from your "
    "own knowledge, and never invent file names or what a file says."
)


def _lumogis_blocked_payload(tool_name: str, budget: ToolChainBudget) -> str:
    return json.dumps(
        {
            "lumogis_blocked": True,
            "reason": "tool_chain_cap",
            "blocked_tool": tool_name,
            "cap": budget.cap,
            "observed": budget.observed,
        }
    )


def _cap_tripped(budget: ToolChainBudget | None) -> bool:
    """True when the chain cap is spent: the next dispatch returns the blocked stub."""
    return budget is not None and budget.cap > 0 and budget.observed >= budget.cap


def dispatch_tool_under_cap(
    tool_name: str,
    arguments: dict,
    *,
    user_id: str,
    budget: ToolChainBudget | None,
    auto_rag_point_ids: set[str] | None = None,
) -> str:
    """Increment pessimistic budget before ``run_tool``; return stub JSON when tripped."""

    if budget is None or budget.cap <= 0:
        return run_tool(
            tool_name,
            arguments,
            user_id=user_id,
            auto_rag_point_ids=auto_rag_point_ids,
        )

    if _cap_tripped(budget):
        if not budget.tripped_event:
            budget.tripped_event = True
            hooks.fire_background(
                Event.TOOL_CHAIN_CAP_TRIPPED,
                user_id=user_id,
                cap=budget.cap,
                observed=budget.observed,
            )
        return _lumogis_blocked_payload(tool_name, budget)

    budget.observed += 1
    return run_tool(tool_name, arguments, user_id=user_id, auto_rag_point_ids=auto_rag_point_ids)


def _system_prompt(use_tools: bool) -> str:
    return SYSTEM_PROMPT_TOOLS if use_tools else SYSTEM_PROMPT_NO_TOOLS


def _compose_system(use_tools: bool, system_note: str | None) -> str:
    """Base system prompt plus the per-request note about looked-up material, if any.

    Size (LUM-1006): with the longest note this is about 380 tokens (no tools) or 330
    (tools). That fits the allocator's 10% system slot at 4096 (bounded by
    test_system_text_fits_system_slot_at_4096) but not at the 2048 fallback budget used by
    non-Ollama models without ``context_budget`` in models.yaml (slot 204; Ollama models
    use the Ollama planning ceiling, LUM-974). Nothing trims the system
    slot, so the turn runs slightly over the planned budget; give such a model a
    ``context_budget`` if that matters.

    The note may now start with the member's personal-instructions block (LUM-1018,
    at most about 760 estimated tokens). That cost is taken off the history share by
    the caller (``member_tokens``), not out of the system slot, and the looked-up note
    stays last in the string.
    """
    base = _system_prompt(use_tools)
    return f"{base}\n\n{system_note}" if system_note else base


def _fire_loop_event(
    on_loop_event: Callable[[SessionLoopEvent, SessionState], None] | None,
    event: SessionLoopEvent,
    state: SessionState,
) -> None:
    if on_loop_event is not None:
        on_loop_event(event, state)


def _finish_session_loop(
    gen: Generator[StreamEvent, None, tuple[SessionTerminal, SessionState]],
) -> tuple[SessionTerminal, SessionState]:
    try:
        while True:
            next(gen)
    except StopIteration as exc:
        return exc.value


def _tool_definition(tools: list[dict] | None, name: str) -> dict | None:
    for tool in tools or []:
        if tool.get("name") == name:
            return tool
    return None


def _call_error(tc: LLMToolCall, tools: list[dict] | None) -> str | None:
    """Why a tool call must not run, or None (LUM-974).

    Not run: the provider's argument text was not a JSON object (``argument_error``), or the
    arguments miss a key the tool's own schema marks ``required``. Only presence is checked;
    types and extra keys belong to the handlers. An unknown tool name keeps today's path:
    ``run_tool`` answers "Unknown tool".
    """
    if tc.argument_error:
        return tc.argument_error
    tool = _tool_definition(tools, tc.name)
    if tool is None:
        return None
    schema = tool.get("parameters") or tool.get("input_schema") or {}
    required = schema.get("required") or []
    missing = [k for k in required if k not in tc.arguments]
    if missing:
        # The names come from Core's own schema, never from model output.
        return f"missing required arguments: {', '.join(missing)}"
    return None


def _invalid_arguments_result(tool_label: str, error: str) -> str:
    return (
        f"Error: the arguments for {tool_label} were not valid ({error}). "
        f"The tool was not run. Call {tool_label} again with a JSON object that matches "
        f"its parameters."
    )


def _tool_result(tc: LLMToolCall, params: SessionParams, state: SessionState) -> tuple[str, bool]:
    """Run one tool call under the chain cap, or answer why it was not run.

    Returns ``(result, ran)``. ``ran`` is False only for calls the loop itself refused (not
    offered, invalid arguments, chain cap spent). A refusal inside the tool (a connector in
    ASK mode, a capability's own error) is ``ran=True`` (LUM-1013).
    """
    if params.offered_tools_only and _tool_definition(params.tools, tc.name) is None:
        # LUM-1017 /verify-plan: a turn with photos offers only read-only base tools, but
        # ``run_tool`` dispatches any registered name (a plugin write tool included). Text
        # drawn in a photo is outside the ADR 039 envelope, so a tool that was not offered
        # never runs here. No model-chosen string enters the result.
        _log.info("loop: tool call not offered on a turn with images; not run")
        return "Error: this tool is not available for this answer. The tool was not run.", False
    error = _call_error(tc, params.tools)
    if error is None:
        ran = not _cap_tripped(state.tool_chain_budget)
        result = dispatch_tool_under_cap(
            tc.name,
            tc.arguments,
            user_id=params.user_id,
            budget=state.tool_chain_budget,
            auto_rag_point_ids=params.auto_rag_point_ids,
        )
        return result, ran
    known = _tool_definition(params.tools, tc.name) is not None
    if error.startswith("missing required arguments"):
        _log.info(
            "loop: tool call missing required arguments; not run (tool=%s, missing=%d)",
            tc.name if known else "?",
            error.count(",") + 1,
        )
    # No model-chosen string enters the result: the name only when Core sent that tool.
    return _invalid_arguments_result(tc.name if known else "this tool", error), False


def _dispatch_calls(
    calls: list[LLMToolCall], params: SessionParams, state: SessionState
) -> tuple[list[dict], list[dict]]:
    """Run each call; return the tool messages and one step dict per call.

    The request's capability routes are set only around this step (no ``yield`` inside),
    so a streamed turn, whose every ``next()`` runs in its own context copy, still sees
    them (LUM-1013).
    """
    tool_messages: list[dict] = []
    steps: list[dict] = []
    with oop_routes_scope(params.oop_routes):
        for tc in calls:
            result, ran = _tool_result(tc, params, state)
            label, write = tool_step(tc.name)
            tool_messages.append({"role": "tool", "tool_call_id": tc.id, "content": result})
            # A name neither Core nor a capability defines is model text: not saved.
            known = label != _UNKNOWN_TOOL_LABEL
            steps.append(
                {
                    "kind": "tool",
                    "tool": tc.name if known else None,
                    "label": label,
                    "write": write,
                    "ran": ran,
                }
            )
    return tool_messages, steps


def _assistant_from_llm_response(response: LLMResponse) -> dict:
    assistant_msg: dict = {"role": "assistant", "content": response.text}
    # A cut-off response never runs its calls, so the history must not hold calls
    # without results (LUM-974).
    if response.tool_calls and response.stop_reason != "length":
        assistant_msg["tool_calls"] = [
            {"id": tc.id, "name": tc.name, "arguments": tc.arguments} for tc in response.tool_calls
        ]
    return assistant_msg


def _sync_should_dispatch(response: LLMResponse) -> bool:
    return response.stop_reason == "tool_calls" and bool(response.tool_calls)


def _run_session_loop(
    state: SessionState,
    params: SessionParams,
    *,
    provider,
    stream: bool,
    on_loop_event: Callable[[SessionLoopEvent, SessionState], None] | None = None,
) -> Generator[StreamEvent, None, tuple[SessionTerminal, SessionState]]:
    """Shared sync/stream tool loop with atomic SessionState transitions."""

    for _round_index in range(MAX_TOOL_ROUNDS + 1):
        messages_for_provider = list(state.messages)

        if not stream:
            response: LLMResponse = provider.chat(
                messages_for_provider,
                tools=params.tools,
                system=params.system,
                max_tokens=4096,
            )
            assistant_msg = _assistant_from_llm_response(response)
            state = replace(state, transition=TransitionReason.MODEL_CALL)
            _fire_loop_event(on_loop_event, SessionLoopEvent.SITE_MODEL_CALL, state)

            if not _sync_should_dispatch(response):
                state = replace(
                    state,
                    messages=state.messages + (assistant_msg,),
                    transition=TransitionReason.TERMINATE,
                    terminal=SessionTerminal.COMPLETED,
                )
                _fire_loop_event(on_loop_event, SessionLoopEvent.SITE_TERMINATE, state)
                return SessionTerminal.COMPLETED, state

            tool_messages, _steps = _dispatch_calls(response.tool_calls, params, state)

            state = replace(
                state,
                messages=state.messages + (assistant_msg,) + tuple(tool_messages),
                transition=TransitionReason.TOOL_DISPATCH,
            )
            _fire_loop_event(on_loop_event, SessionLoopEvent.SITE_TOOL_DISPATCH, state)

            state = replace(
                state,
                turn_count=state.turn_count + 1,
                transition=TransitionReason.TURN_ADVANCE,
            )
            _fire_loop_event(on_loop_event, SessionLoopEvent.SITE_TURN_ADVANCE, state)
            continue

        text_parts: list[str] = []
        calls: list[LLMToolCall] = []
        end_reason: str | None = None
        provider_blocks: list[dict] | None = None
        # Absent = off: a provider written before the keyword keeps working (LUM-1013).
        extra = {"thinking": True} if params.thinking else {}

        for event in provider.chat_stream(
            messages_for_provider,
            tools=params.tools,
            system=params.system,
            max_tokens=4096,
            **extra,
        ):
            if event.type == "text":
                text_parts.append(event.content)
                yield StreamEvent(type="text", content=event.content)
            elif event.type == "thinking" and event.content:
                yield StreamEvent(type="thinking", content=event.content)
            elif event.type == "tool_call" and event.tool_call:
                calls.append(event.tool_call)
            elif event.type == "end":
                end_reason = event.stop_reason
                provider_blocks = event.provider_blocks
                break

        if end_reason == "length":
            # Cut off at max_tokens: its tool calls (even well-formed-looking partial
            # ones) never run. Same outcome as the sync path for a non-dispatchable
            # response: the turn ends with the text so far (LUM-974).
            calls = []

        tool_calls = [{"id": tc.id, "name": tc.name, "arguments": tc.arguments} for tc in calls]
        assistant_msg = {"role": "assistant", "content": "".join(text_parts)}
        if tool_calls:
            assistant_msg["tool_calls"] = tool_calls
            if provider_blocks:
                # Claude needs its thinking blocks back, unchanged, on the tool-result
                # turn. One request only: never saved or logged (LUM-1013).
                assistant_msg["_provider_blocks"] = provider_blocks

        state = replace(state, transition=TransitionReason.MODEL_CALL)
        _fire_loop_event(on_loop_event, SessionLoopEvent.SITE_MODEL_CALL, state)

        if not calls:
            state = replace(
                state,
                messages=state.messages + (assistant_msg,),
                transition=TransitionReason.TERMINATE,
                terminal=SessionTerminal.COMPLETED,
            )
            _fire_loop_event(on_loop_event, SessionLoopEvent.SITE_TERMINATE, state)
            if end_reason == "length":
                # LUM-1015: tell the route the answer ended at the length limit, so the
                # stream reports finish_reason "length" and the saved turn is marked.
                yield StreamEvent(type="cut_off", content="")
            return SessionTerminal.COMPLETED, state

        tool_messages, steps = _dispatch_calls(calls, params, state)
        for step in steps:
            yield StreamEvent(type="step", content="", data=step)

        state = replace(
            state,
            messages=state.messages + (assistant_msg,) + tuple(tool_messages),
            transition=TransitionReason.TOOL_DISPATCH,
        )
        _fire_loop_event(on_loop_event, SessionLoopEvent.SITE_TOOL_DISPATCH, state)

        state = replace(
            state,
            turn_count=state.turn_count + 1,
            transition=TransitionReason.TURN_ADVANCE,
        )
        _fire_loop_event(on_loop_event, SessionLoopEvent.SITE_TURN_ADVANCE, state)
        yield StreamEvent(type="text", content="\n\n")

    _log.warning("Tool loop hit MAX_TOOL_ROUNDS=%d, forcing final answer", MAX_TOOL_ROUNDS)
    messages_for_provider = list(state.messages)

    if not stream:
        final = provider.chat(messages_for_provider, system=params.system, max_tokens=4096)
        assistant_msg = _assistant_from_llm_response(final)
        state = replace(state, transition=TransitionReason.MODEL_CALL)
        _fire_loop_event(on_loop_event, SessionLoopEvent.SITE_MODEL_CALL, state)
        state = replace(
            state,
            messages=state.messages + (assistant_msg,),
            transition=TransitionReason.TERMINATE,
            terminal=SessionTerminal.MAX_TOOL_ROUNDS,
        )
        _fire_loop_event(on_loop_event, SessionLoopEvent.SITE_TERMINATE, state)
        return SessionTerminal.MAX_TOOL_ROUNDS, state

    text_parts = []
    final_end_reason: str | None = None
    for event in provider.chat_stream(
        messages_for_provider,
        system=params.system,
        max_tokens=4096,
        **({"thinking": True} if params.thinking else {}),
    ):
        if event.type == "text":
            text_parts.append(event.content)
            yield StreamEvent(type="text", content=event.content)
        elif event.type == "thinking" and event.content:
            yield StreamEvent(type="thinking", content=event.content)
        elif event.type == "end":
            final_end_reason = event.stop_reason
            break

    assistant_msg = {"role": "assistant", "content": "".join(text_parts)}
    state = replace(state, transition=TransitionReason.MODEL_CALL)
    _fire_loop_event(on_loop_event, SessionLoopEvent.SITE_MODEL_CALL, state)
    state = replace(
        state,
        messages=state.messages + (assistant_msg,),
        transition=TransitionReason.TERMINATE,
        terminal=SessionTerminal.MAX_TOOL_ROUNDS,
    )
    _fire_loop_event(on_loop_event, SessionLoopEvent.SITE_TERMINATE, state)
    if final_end_reason == "length":
        yield StreamEvent(type="cut_off", content="")  # LUM-1015
    return SessionTerminal.MAX_TOOL_ROUNDS, state


def _image_part(image) -> dict:
    """One question image (``ModelImage`` or a dict) -> the canonical ``{mime_type, data_b64}``."""
    if isinstance(image, dict):
        return {"mime_type": image["mime_type"], "data_b64": image["data_b64"]}
    return {"mime_type": image.mime_type, "data_b64": image.data_b64}


def _images_for_effective_model(
    question_images: list | None, *, requested_model: str, effective_model: str
) -> list | None:
    """Keep the question's images only for the model they were chosen for (LUM-1017).

    The route picked the images for ``requested_model``. The loop resolves the model again
    (privacy mode); if that gives another model, photos chosen for the first one must not
    reach the second, so they are dropped. Never logs image data or the model name.
    """
    if not question_images:
        return None
    if effective_model != requested_model:
        _log.info(
            "chat_images_dropped_model_changed: images=%d (the model changed after the images "
            "were chosen)",
            len(question_images),
        )
        return None
    return list(question_images)


def _read_only_base_tools() -> list[dict]:
    """Definitions of the in-process tools whose spec says ``is_write=False`` (LUM-1017).

    Text drawn in a photo reaches the model outside ADR 039's envelope, and the full list
    can hold out-of-process capability tools (``prepare_llm_tools_for_request``). A turn
    with images is offered only these.
    """
    return [spec.definition for spec in TOOL_SPECS if not spec.is_write]


def _build_session_params_and_state(
    *,
    question: str,
    history: list | None,
    model: str,
    use_tools: bool,
    user_id: str,
    tools: list[dict] | None,
    system: str,
    chain_budget: ToolChainBudget | None,
    auto_rag_point_ids: set[str] | None,
    question_images: list | None = None,
    thinking: bool = False,
    oop_routes: dict | None = None,
) -> tuple[SessionParams, SessionState]:
    messages = list(history) if history else []
    question_msg: dict = {"role": "user", "content": question}
    if question_images:
        # Only the question carries images, in every tool round (the provider is stateless).
        question_msg["images"] = [_image_part(i) for i in question_images]
    messages.append(question_msg)
    params = SessionParams(
        user_id=user_id,
        system=system,
        tools=tools,
        use_tools=use_tools,
        model=model,
        auto_rag_point_ids=auto_rag_point_ids,
        offered_tools_only=bool(question_images),
        thinking=thinking,
        oop_routes=oop_routes,
    )
    state = initial_session_state(messages=messages, chain_budget=chain_budget)
    return params, state


def ask(
    question: str,
    history: list | None = None,
    model: str = "claude",
    use_tools: bool = True,
    *,
    user_id: str,
    auto_rag_point_ids: set[str] | None = None,
    system_note: str | None = None,
    question_images: list | None = None,
) -> str:
    """Synchronous tool-loop. ``user_id`` is keyword-only and required.

    ``question_images`` (LUM-1017, keyword-only) are the photos for the question message;
    they are dropped when the privacy re-resolve below gives another model, and a turn that
    keeps them is offered only the read-only base tools.
    """
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("loop.ask: user_id (keyword-only) is required")

    from services.privacy_mode import resolve_model_for_request

    effective_model, _meta = resolve_model_for_request(model, user_id)
    provider = config.get_llm_provider(effective_model, user_id=user_id)
    images = _images_for_effective_model(
        question_images, requested_model=model, effective_model=effective_model
    )

    oop_tok = None
    if use_tools and images:
        tools = _read_only_base_tools()
    elif use_tools:
        try:
            tools, oop_tok = prepare_llm_tools_for_request(user_id)
        except Exception:  # noqa: BLE001 — fail closed to unextended TOOLS
            _log.warning("prepare_llm_tools_for_request failed; using default TOOLS", exc_info=True)
            tools, oop_tok = TOOLS, None
    else:
        tools = None
    oop_routes = OOP_TOOL_ROUTES.get() if oop_tok is not None else None
    system = _compose_system(use_tools, system_note)

    cap_cfg = config.get_tool_chain_cap()
    chain_budget = ToolChainBudget(cap=cap_cfg) if cap_cfg > 0 else None

    params, state = _build_session_params_and_state(
        question=question,
        history=history,
        model=effective_model,
        use_tools=use_tools,
        user_id=user_id,
        tools=tools,
        system=system,
        chain_budget=chain_budget,
        auto_rag_point_ids=auto_rag_point_ids,
        question_images=images,
        oop_routes=oop_routes,
    )

    try:
        _terminal, final_state = _finish_session_loop(
            _run_session_loop(state, params, provider=provider, stream=False)
        )
        last = final_state.messages[-1]
        content = last.get("content", "")
        return content if isinstance(content, str) else str(content)
    finally:
        if oop_tok is not None:
            finish_llm_tools_request(oop_tok)


def ask_stream(
    question: str,
    history: list | None = None,
    model: str = "claude",
    use_tools: bool = True,
    *,
    user_id: str,
    auto_rag_point_ids: set[str] | None = None,
    system_note: str | None = None,
    question_images: list | None = None,
    thinking: bool = False,
) -> Generator[StreamEvent, None, None]:
    """Stream responses token-by-token. ``user_id`` is keyword-only and required.

    ``question_images`` behave as in :func:`ask`. ``thinking=True`` (LUM-1013) asks the
    provider to think and streams it as ``thinking`` events; only Lumogis Web asks.
    A ``model`` event comes first when privacy mode ran a different model than asked.
    """
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("loop.ask_stream: user_id (keyword-only) is required")

    oop_tok = None
    system = _compose_system(use_tools, system_note)

    cap_cfg = config.get_tool_chain_cap()
    chain_budget = ToolChainBudget(cap=cap_cfg) if cap_cfg > 0 else None

    try:
        try:
            from services.privacy_mode import resolve_model_for_request

            effective_model, _meta = resolve_model_for_request(model, user_id)
            if effective_model != model:
                yield StreamEvent(type="model", content=effective_model)
            # Resolved before the tool list is built: whether images stay decides the tools.
            images = _images_for_effective_model(
                question_images, requested_model=model, effective_model=effective_model
            )
            if use_tools and images:
                tools = _read_only_base_tools()
            elif use_tools:
                try:
                    tools, oop_tok = prepare_llm_tools_for_request(user_id)
                except Exception:  # noqa: BLE001 — fail closed to unextended TOOLS
                    _log.warning(
                        "prepare_llm_tools_for_request failed; using default TOOLS (stream)",
                        exc_info=True,
                    )
                    tools, oop_tok = TOOLS, None
            else:
                tools = None
            # Pin the request's capability routes on the params and release the
            # ContextVar now: a token must not be held across a ``yield`` (each next()
            # of this generator runs in its own context copy). LUM-1013.
            oop_routes = OOP_TOOL_ROUTES.get() if oop_tok is not None else None
            if oop_tok is not None:
                finish_llm_tools_request(oop_tok)
                oop_tok = None
            provider = config.get_llm_provider(effective_model, user_id=user_id)
            params, state = _build_session_params_and_state(
                question=question,
                history=history,
                model=effective_model,
                use_tools=use_tools,
                user_id=user_id,
                tools=tools,
                system=system,
                chain_budget=chain_budget,
                auto_rag_point_ids=auto_rag_point_ids,
                question_images=images,
                thinking=thinking,
                oop_routes=oop_routes,
            )
            yield from _run_session_loop(state, params, provider=provider, stream=True)
        except Exception as exc:
            _log.exception("ask_stream failed for model=%s", model)
            yield StreamEvent(type="error", content=_friendly_error(exc))
    finally:
        if oop_tok is not None:
            finish_llm_tools_request(oop_tok)


def _friendly_error(exc: Exception) -> str:
    """Turn raw API exceptions into short, user-facing messages."""
    from services.egress_guard import EgressBlockedError

    if isinstance(exc, EgressBlockedError):
        return "Connection blocked by egress guard. Check allowlist configuration."
    msg = str(exc).lower()
    if "rate_limit" in msg or "429" in msg:
        return "The AI provider's rate limit was reached. Please wait a minute and try again."
    if "401" in msg or "auth" in msg:
        return "Authentication failed. Check your API key in .env."
    if "timeout" in msg:
        return "The request timed out. Please try again."
    return "Sorry, something went wrong. Check the orchestrator logs for details."
