# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Frozen session state types for the orchestrator chat tool loop (LUM-128)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any
from typing import Mapping


@dataclass
class ToolChainBudget:
    """Per-request pessimistic dispatch counter for abusive tool-loop fan-out."""

    cap: int
    observed: int = 0
    tripped_event: bool = False


class TransitionReason(Enum):
    MODEL_CALL = "model_call"
    TOOL_DISPATCH = "tool_dispatch"
    TURN_ADVANCE = "turn_advance"
    TERMINATE = "terminate"


class SessionTerminal(Enum):
    COMPLETED = "completed"
    MAX_TOOL_ROUNDS = "max_tool_rounds"
    STOPPED = "stopped"  # LUM-1120: the caller's ``stop_when`` ended the loop after a tool round


class ContinueSite(Enum):
    PRE_REQUEST = "pre_request"
    MODEL_CALL = "model_call"
    TOOL_DISPATCH = "tool_dispatch"
    TURN_ADVANCE = "turn_advance"


class SessionLoopEvent(Enum):
    SITE_MODEL_CALL = "site_model_call"
    SITE_TOOL_DISPATCH = "site_tool_dispatch"
    SITE_TURN_ADVANCE = "site_turn_advance"
    SITE_TERMINATE = "site_terminate"


@dataclass(frozen=True)
class SessionParams:
    user_id: str
    system: str
    tools: list[dict] | None
    use_tools: bool
    model: str
    auto_rag_point_ids: set[str] | None
    # LUM-1017: True on a turn that sends photos. Only the tools in ``tools`` may run; a
    # call naming any other tool is refused, not dispatched by name (ADR 291).
    offered_tools_only: bool = False
    # LUM-1013: ask the provider to think (Lumogis Web stream only; legacy /v1 never asks).
    thinking: bool = False
    # LUM-1013: the request's capability tool routes, pinned here and set only around each
    # dispatch step (a ContextVar token must not span a ``yield`` of a streamed generator).
    oop_routes: Mapping[str, Any] | None = None
    # LUM-878: the chat router's per-request tool guard (``services.routing.ToolRouteGuard``);
    # None outside Lumogis Web chat.
    route_guard: Any = None
    # LUM-976: ``services.turn_taint.TurnProvenance`` built by the chat routes (which text the
    # member wrote, which came from outside). ``None`` means every sensitive call asks.
    provenance: Any = None
    # LUM-907: the surface a turn runs on (``"ha_endpoint"`` for a Home Assistant speaker; None
    # for Lumogis Web and every other caller) and the hook that turns a call the taint check
    # forced, or that Ask mode refused, into a request on a member's phone. The hook gets
    # (tool name, arguments, reason) and returns the tool message the model sees, or None.
    surface: str | None = None
    on_forced_call: Callable[[str, dict, str | None], str | None] | None = None
    # LUM-1120: a speaker turn that will speak a fixed sentence ends the loop after a tool round
    # instead of asking the model for text that is thrown away. None for Lumogis Web.
    stop_when: Callable[[], bool] | None = None
    # LUM-1201: an agent run reads for more rounds and writes shorter replies than chat.
    # None means ``loop.MAX_TOOL_ROUNDS``, read when the loop runs.
    max_tool_rounds: int | None = None
    max_reply_tokens: int = 4096


@dataclass(frozen=True)
class SessionState:
    messages: tuple[dict, ...]
    turn_count: int
    tool_chain_budget: ToolChainBudget | None
    transition: TransitionReason | None
    terminal: SessionTerminal | None


def initial_session_state(
    *,
    messages: list[dict] | tuple[dict, ...],
    chain_budget: ToolChainBudget | None,
) -> SessionState:
    return SessionState(
        messages=tuple(messages),
        turn_count=0,
        tool_chain_budget=chain_budget,
        transition=None,
        terminal=None,
    )
