# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The devices a speaker conversation just talked about, for "it", "them" or "both" (LUM-1214).

Kept in this process only (Core runs as one), per conversation copy and member, as long as the
copy lives. Only entity ids, never names. It gives no rights: every id goes through the same
check as a named one. Lost at a restart or for another recognised person: Lumogis then asks.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence

from services.house.targets import Recent
from services.speaker import CONVERSATION_TTL_SEC

MAX_ENTRIES = 100
_Key = tuple[str, str | None]  # conversation copy, member (``None``: the household)

_lock = threading.Lock()
_entries: dict[_Key, tuple[Recent, float]] = {}  # with the time it was written


def _live(key: _Key) -> Recent | None:
    entry = _entries.get(key)
    if entry is None or time.monotonic() - entry[1] >= CONVERSATION_TTL_SEC:
        return None
    return entry[0]


def get(key: _Key) -> Recent | None:
    with _lock:
        return _live(key)


def clear(key: _Key) -> None:
    with _lock:
        _entries.pop(key, None)


def note(key: _Key, *, switched: Sequence[str], offered: Sequence[str], first: bool) -> None:
    """Remember what one command meant: *switched* (also asked for on the phone, or failed), or
    *offered* in a "which one". The first command of a turn replaces the entry, also with
    nothing; later ones add to it, and after a "which one" only what was offered counts."""
    with _lock:
        old = None if first else _live(key)
        if offered or (old and old.how == "offered"):
            before = old.ids if old and old.how == "offered" else ()
            ids, how = (*before, *offered), "offered"
        else:
            ids, how = (*(old.ids if old else ()), *switched), "switched"
        _entries.pop(key, None)  # re-inserted last: the oldest is first
        if not ids:
            return
        _entries[key] = (Recent(tuple(dict.fromkeys(ids)), how), time.monotonic())
        while len(_entries) > MAX_ENTRIES:
            del _entries[next(iter(_entries))]
