# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Names a household wants hidden before a question goes online (LUM-1128).

One text in ``app_settings``: one person per line, the person's other names after commas, so
that they share a label. A name on more than one line (two grandmothers who are both "Oma") is
a person of its own, so that it does not make one person of them. Every member may change the
list; the last save wins. A read or write that fails raises, so a question stays home. The
names are never logged.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from services.labels import fold
from settings_store import get_setting
from settings_store import put_settings

import config

_KEY = "hidden_names"


def saved_lines() -> list[str]:
    """The lines of the list as they were saved."""
    stored = get_setting(_KEY, config.get_metadata_store())
    return stored.split("\n") if stored else []


def people() -> list[tuple[str, ...]]:
    """The people of the list, each with all their names, as the cleaner and the labels take them.

    A name on more than one line leaves those lines and is added once as a person of its own.
    """
    # By folded name, so that a line written twice counts once.
    lines = [{fold(n): n for n in names} for names in _split(saved_lines())]
    lines = list({frozenset(line): line for line in lines}.values())
    count = Counter(key for line in lines for key in line)
    shared = {key: n for line in lines for key, n in line.items() if count[key] > 1}
    own = (tuple(n for key, n in line.items() if key not in shared) for line in lines)
    return [names for names in own if names] + [(n,) for n in shared.values()]


def tidied(lines: Iterable[str]) -> list[str]:
    """``lines`` as they are saved: names tidied, empty names and lines dropped."""
    return [", ".join(names) for names in _split(lines)]


def save(lines: list[str]) -> None:
    """Replace the list with ``lines``, which :func:`tidied` made."""
    put_settings(config.get_metadata_store(), {_KEY: "\n".join(lines)})


def _split(lines: Iterable[str]) -> list[tuple[str, ...]]:
    from services.cleaned_question import tidy

    out = []
    for line in lines:
        # A line break inside a name would make two people of one when it is read back.
        names = tuple(n for n in (" ".join(tidy(p).split()) for p in line.split(",")) if n)
        if names:
            out.append(names)
    return out
