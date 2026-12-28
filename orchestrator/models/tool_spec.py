# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""ToolSpec: mandatory metadata for every tool (core and plugin).

Permission enforcement in run_tool() reads these fields structurally;
there is no way to register a tool without declaring its safety metadata.
"""

from dataclasses import dataclass
from dataclasses import field
from typing import Callable
from typing import Literal
from typing import Mapping


@dataclass(frozen=True)
class ToolSpec:
    name: str
    connector: str
    action_type: str
    is_write: bool
    definition: dict
    handler: Callable
    # LUM-908: a tool that exists only while something is set up (the house tools need a
    # connected Home Assistant). ``available`` is read when the model's tool list is built
    # and again when the tool is called; ``None`` means always available.
    available: Callable[[], bool] | None = None
    unavailable_reason: str | None = None
    # LUM-976: the tool sends data outside the household (a page fetch, an external API).
    # A read that reaches the internet is sensitive: declare it honestly.
    egress: bool = False
    # LUM-976: per-argument policy. "closed_set" = checked against a list the household
    # controls by the handler itself; exempt from the argument rule only. "sensitive" =
    # the whole value is one sensitive value. Only in-process tools declare it.
    arg_policy: Mapping[str, Literal["sensitive", "closed_set"]] = field(default_factory=dict)
    # LUM-907: the result is built only from Core words and validated ids, so it is not outside
    # text for the chat taint check. Never for a result that carries Home Assistant or document
    # text.
    result_is_core_text: bool = False
    # LUM-1111: the principal this tool always acts as, whoever the turn runs for. House commands
    # stay the household's (its Ask/Do setting, its log) when a member is identified at a speaker.
    runs_as: str | None = None
