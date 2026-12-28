# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Stream event types for the ask_stream() generator."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class StreamEvent:
    """One event of an answer stream.

    ``cut_off`` (LUM-1015) carries ``content=""``: the model ended the answer at its
    length limit. It is the last event of a turn, and a consumer that does not know
    it ignores it.

    LUM-1013 adds three types; a consumer that does not know one ignores it:

    - ``thinking``: ``content`` is a delta of the model's thinking. Display data, never
      part of the answer.
    - ``step``: ``content`` is ``""`` and ``data`` is one step dict (documents searched,
      a tool call).
    - ``model``: ``content`` is the model the loop actually ran (sent only when it
      differs from the requested one).

    LUM-1037 adds ``entries``: ``content`` is ``""`` and ``data`` is
    ``{"entities": [{"entity_id", "text"}, ...]}``. It is the last event of a saved Lumogis
    Web answer that finished and named an entry the asker can see; only the api_v1 turn
    recorder produces it. A consumer that does not know it ignores it.
    """

    type: Literal["text", "tool_status", "error", "cut_off", "thinking", "step", "model", "entries"]
    content: str
    data: dict | None = None
