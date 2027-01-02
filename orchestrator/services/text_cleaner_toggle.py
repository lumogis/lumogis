# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Turn the text cleaner (the optional lumogis-cleaner service) on and off from Admin (LUM-1124).

Same shape as :mod:`services.web_search_toggle`, with two differences: it needs a computer with
enough memory, and after Turn on it stays ``starting`` until its models have loaded.
"""

from __future__ import annotations

import os
from datetime import datetime
from datetime import timedelta
from typing import Any
from typing import Final

from services.graph_toggle import Blocked

import config
from services import compose_toggle
from services import graph_status
from services import graph_toggle

PROFILE = "cleaner"
SERVICE = "lumogis-cleaner"
CLEANER_URL = "http://lumogis-cleaner:8002"
KEY_URL = "TEXT_CLEANER_URL"

_GIB: Final = 1024**3
# 8 GB for Lumogis, the service's 5 GB ceiling and 1 GB to spare. Measured use: 3.7 GB.
CLEANER_MIN_TOTAL_MEMORY_BYTES: Final = 14 * _GIB
# The models take up to three minutes; after this a cleaner that still loads needs attention.
LOADING_LIMIT = timedelta(minutes=10)

SPEC = compose_toggle.ToggleSpec(
    name="text_cleaner",
    settings_prefix="text_cleaner_toggle",
    start_path="/cleaner/start",
    stop_path="/cleaner/stop",
    start_window=graph_toggle.START_WINDOW,
    stop_window=graph_toggle.STOP_WINDOW,
    service=SERVICE,
    profile=PROFILE,
    audit_on="text_cleaner.turned_on",
    audit_off="text_cleaner.turned_off",
    failed_codes=("compose_failed", "timeout", "unreachable", "busy"),
)


def _memory_block(total: int | None) -> str | None:
    if total is None:
        return "memory_unknown"
    floor = int(CLEANER_MIN_TOTAL_MEMORY_BYTES * graph_status.MEMTOTAL_TOLERANCE)
    return None if total >= floor else "low_memory"


def readiness() -> str:
    """For the privacy page, without asking the service: ``on``, ``off`` or ``low_memory``."""
    if config.get_text_cleaner() is not None:
        return "on"
    return (
        "low_memory" if _memory_block(graph_status.total_memory_bytes()) == "low_memory" else "off"
    )


def status(now: datetime | None = None) -> dict[str, Any]:
    """The state and which buttons are offered; computed here, never in the client."""
    now = now or graph_toggle._now()
    rec = compose_toggle.read_record(SPEC)
    cleaner = config.get_text_cleaner()
    health = cleaner.health() if cleaner is not None else "down"
    # A rejected address builds no cleaner: it is still set, so Turn off stays offered.
    configured = cleaner is not None or bool(os.environ.get(KEY_URL, "").strip())
    state = compose_toggle.part_state(
        rec, now, configured=configured, healthy=lambda: health == "ok"
    )
    loading = (
        state == "unreachable"
        and health == "loading"
        and now - graph_toggle.CORE_STARTED_AT < LOADING_LIMIT
    )
    if loading:
        state = "starting"
    total = graph_status.total_memory_bytes()
    on, off = compose_toggle.buttons(
        state,
        block=compose_toggle.install_block(SPEC),
        on_block=_memory_block(total),
        other_busy=bool(compose_toggle.in_flight(now, exclude=SPEC.name)),
        off_while_starting=loading,
    )
    return {
        "state": state,
        "install_kind": graph_toggle.install_kind(),
        "turn_on": on,
        "turn_off": off,
        "failed_code": rec.failed_code if rec.failed() else None,
        "needs_memory_gb": CLEANER_MIN_TOTAL_MEMORY_BYTES // _GIB,
        "has_memory_gb": None if total is None else round(total / _GIB),
    }


def enable(*, actor: str, now: datetime | None = None) -> None:
    """Record and write the settings for Turn on. Raises a ``graph_toggle.ToggleError``."""
    _change("start", "turn_on", SPEC.audit_on, actor, now, _write_enable_keys)


def disable(*, actor: str, now: datetime | None = None) -> None:
    """Record and write the settings for Turn off. Raises a ``graph_toggle.ToggleError``."""
    _change("stop", "turn_off", SPEC.audit_off, actor, now, _write_disable_keys)


def _change(op: graph_toggle.ToggleOp, button: str, audit: str, actor: str, now, write_env) -> None:
    now = now or graph_toggle._now()
    with graph_toggle.TOGGLE_LOCK:
        compose_toggle.refuse_if_busy(SPEC, now)
        st = status(now)
        if not st[button]["available"]:
            raise Blocked(st[button]["block"] or "blocked")
        compose_toggle.begin_then(SPEC, op, now, write_env)
    graph_toggle._audit(audit, actor, {"install_kind": st["install_kind"]})


def _write_enable_keys() -> None:
    compose_toggle.edit_env(
        "Text cleaner",
        lambda content: compose_toggle.with_part(content, SPEC, KEY_URL, CLEANER_URL),
    )


def _write_disable_keys() -> None:
    compose_toggle.edit_env(
        "Text cleaner", lambda content: compose_toggle.without_part(content, SPEC, KEY_URL)
    )


def run(op: graph_toggle.ToggleOp) -> None:
    compose_toggle.run(SPEC, op)
