# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Turn web search (the optional SearXNG service) on and off from Admin (LUM-56).

Same shape as :mod:`services.graph_toggle`: Core decides and records, writes the install
folder's ``.env`` through :mod:`services.host_env`, then asks the stack-control sidecar
to start or stop the container after the HTTP answer has gone out (the sequence ends by
recreating Core). The generic record and run live in :mod:`services.compose_toggle`.
"""

from __future__ import annotations

import os
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any

from services.graph_toggle import Blocked
from services.graph_toggle import NeedsConfirmation
from services.graph_toggle import ToggleError  # noqa: F401 - re-exported for the route

import config
from services import compose_toggle
from services import graph_toggle
from services import host_env

PROFILE = "websearch"
SERVICE = "searxng"
SEARXNG_URL = "http://searxng:8080"
KEY_URL = "WEB_SEARCH_SEARXNG_URL"
KEY_SECRET = "WEB_SEARCH_SEARXNG_SECRET"

SPEC = compose_toggle.ToggleSpec(
    name="web_search",
    settings_prefix="web_search_toggle",
    start_path="/websearch/start",
    stop_path="/websearch/stop",
    # The pull budget of stack-control (1500 s) plus the recreate, as the graph's window.
    start_window=graph_toggle.START_WINDOW,
    stop_window=graph_toggle.STOP_WINDOW,
    service=SERVICE,
    profile=PROFILE,
    audit_on="web_search.turned_on",
    audit_off="web_search.turned_off",
    failed_codes=("compose_failed", "timeout", "unreachable", "busy"),
)


def _now() -> datetime:
    return graph_toggle._now()


def config_dir() -> Path:
    return Path(os.environ.get("SEARXNG_CONFIG_DIR", "/searxng-config"))


def config_written() -> bool:
    try:
        return (config_dir() / "settings.yml").is_file()
    except OSError:
        return False


def _provider_healthy() -> bool:
    provider = config.get_web_search_provider()
    return bool(provider is not None and provider.healthy())


def _state(now: datetime, rec: compose_toggle.ToggleRecord) -> str:
    configured = config.get_web_search_provider() is not None
    return compose_toggle.part_state(rec, now, configured=configured, healthy=_provider_healthy)


def status(now: datetime | None = None) -> dict[str, Any]:
    """The state and which buttons are offered; computed here, never in the client."""
    now = now or _now()
    rec = compose_toggle.read_record(SPEC)
    state = _state(now, rec)
    on, off = compose_toggle.buttons(
        state,
        block=compose_toggle.install_block(SPEC),
        other_busy=bool(compose_toggle.in_flight(now, exclude=SPEC.name)),
    )
    return {
        "state": state,
        "install_kind": graph_toggle.install_kind(),
        "turn_on": on,
        "turn_off": off,
        "failed_code": rec.failed_code if rec.failed() else None,
        "config_written": config_written(),
    }


def _write_enable_keys() -> None:
    def apply(content: str) -> str:
        content = compose_toggle.with_part(content, SPEC, KEY_URL, SEARXNG_URL)
        if host_env.get_value(content, KEY_SECRET) in host_env.PLACEHOLDERS | {None}:
            content = host_env.set_key(content, KEY_SECRET, secrets.token_hex(32))
        return content

    compose_toggle.edit_env("Web search", apply)


def _write_disable_keys() -> None:
    compose_toggle.edit_env(
        "Web search", lambda content: compose_toggle.without_part(content, SPEC, KEY_URL)
    )


def enable(*, confirm: bool, actor: str, now: datetime | None = None) -> None:
    """Record and write the settings for Turn on. Raises a :class:`ToggleError`."""
    now = now or _now()
    with graph_toggle.TOGGLE_LOCK:
        compose_toggle.refuse_if_busy(SPEC, now)
        st = status(now)
        if not st["turn_on"]["available"]:
            raise Blocked(st["turn_on"]["block"] or "blocked")
        if not confirm:
            raise NeedsConfirmation()
        compose_toggle.begin_then(SPEC, "start", now, _write_enable_keys)
    graph_toggle._audit(
        SPEC.audit_on, actor, {"confirmed": True, "install_kind": st["install_kind"]}
    )


def disable(*, actor: str, now: datetime | None = None) -> None:
    """Record and write the settings for Turn off. Raises a :class:`ToggleError`."""
    now = now or _now()
    with graph_toggle.TOGGLE_LOCK:
        compose_toggle.refuse_if_busy(SPEC, now)
        st = status(now)
        if not st["turn_off"]["available"]:
            raise Blocked(st["turn_off"]["block"] or "blocked")
        compose_toggle.begin_then(SPEC, "stop", now, _write_disable_keys)
    graph_toggle._audit(SPEC.audit_off, actor, {"install_kind": st["install_kind"]})


def run(op: graph_toggle.ToggleOp) -> None:
    compose_toggle.run(SPEC, op)
