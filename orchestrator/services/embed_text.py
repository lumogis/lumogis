# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The text behind each search vector.

The writers and the renewal of the search index (``services/search_refresh.py``)
call the same function, so a renewed vector means what the written one meant.
"""

from __future__ import annotations


def document_chunk(heading_path: object, text: str) -> str:
    """A passage with its headings in front; anything but a list of strings is ignored."""
    if isinstance(heading_path, list) and heading_path:
        if all(isinstance(h, str) for h in heading_path):
            return " > ".join(heading_path) + "\n\n" + text
    return text


def session(summary: str, topics: list[str]) -> str:
    return f"{summary} Topics: {', '.join(topics)}"


def entity(name: str, entity_type: str, context_tags: list[str]) -> str:
    text = f"{name} ({entity_type})"
    if context_tags:
        text += f": {', '.join(context_tags)}"
    return text


def shared_entity(name: str, entity_type: str) -> str:
    return f"{name} {entity_type}"


def shared_signal(title: str, summary: str) -> str:
    return f"{title} {summary}"
