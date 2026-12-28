# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Bounded reads of an HTTP response body: a byte cap and a wall-clock deadline.

httpx's read timeout restarts on every chunk, so a host that drips one byte every few
seconds never trips it. The house reads, the paperless overlap read and the update manifest
read stream through :func:`read_capped_body`, which checks the deadline on each chunk.
"""

from __future__ import annotations

import time
from typing import Protocol


class BodyTooLarge(ValueError):
    """The body is larger than the byte cap."""


class BodyDeadline(ValueError):
    """The wall-clock deadline passed while the body was still arriving."""


class _Streamed(Protocol):
    def iter_bytes(self) -> "object": ...


def read_capped_body(resp: _Streamed, *, max_bytes: int, deadline: float | None) -> bytes:
    """Read a streamed httpx response, stopping at *max_bytes* or past *deadline*.

    *deadline* is a ``time.monotonic()`` instant, or ``None`` for no wall-clock bound.
    Raises :class:`BodyTooLarge` / :class:`BodyDeadline` (both ``ValueError``). The check
    runs before a chunk is counted, so at most one chunk past the cap is ever held.
    """
    chunks: list[bytes] = []
    size = 0
    for chunk in resp.iter_bytes():  # type: ignore[attr-defined]
        if deadline is not None and time.monotonic() > deadline:
            raise BodyDeadline("body read passed its deadline")
        size += len(chunk)
        if size > max_bytes:
            raise BodyTooLarge("body over the byte cap")
        chunks.append(chunk)
    return b"".join(chunks)
