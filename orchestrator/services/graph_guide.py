# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The graph guide for AI models: ``docs/LUMOGIS_SCHEMA.md`` (LUM-366).

One document, three uses: the ``chat`` part goes into the chat's system note when graph
lines were looked up (``routes/chat.py``), with the ``chat-only-graph`` part after it when
nothing else was; the ``mcp`` part goes into the MCP server's instructions; and the whole
text is an MCP resource (``mcp_server.py``).

The guide is a help, never a requirement: when the file or a part is missing, callers get
``None`` and behave as if there were no guide. The parts are prompt text, so an edit to
them changes what a model does.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache
from pathlib import Path

_log = logging.getLogger(__name__)

RESOURCE_URI = "lumogis://graph-guide"
# Every line of a graph lookup starts with this (graph/query.py, on_context_building).
GRAPH_LINE_PREFIX = "[Graph] "

_FILE_NAME = "LUMOGIS_SCHEMA.md"
IMAGE_PATH = Path("/opt/lumogis/docs") / _FILE_NAME  # COPY in orchestrator/Dockerfile
_CANDIDATES = (
    Path(__file__).resolve().parents[2] / "docs" / _FILE_NAME,  # a git checkout
    IMAGE_PATH,
)


@lru_cache(maxsize=1)
def full_text() -> str | None:
    """The whole document, or ``None`` (logged once) when it cannot be read."""
    for path in _CANDIDATES:
        if not path.is_file():
            continue
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            _log.warning("graph guide unreadable at %s: %s", path, type(exc).__name__)
    _log.warning("graph guide %s not available; AI models work without it", _FILE_NAME)
    return None


@lru_cache(maxsize=None)
def part(name: str) -> str | None:
    """The text between ``<!-- guide:NAME:start -->`` and ``<!-- guide:NAME:end -->``."""
    text = full_text()
    if text is None:
        return None
    marked = re.search(
        rf"<!-- guide:{re.escape(name)}:start -->(.*?)<!-- guide:{re.escape(name)}:end -->",
        text,
        re.DOTALL,
    )
    body = marked.group(1).strip() if marked else ""
    if not body:
        _log.warning("graph guide has no %r part", name)
        return None
    return body
