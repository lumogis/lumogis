# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Generic record-and-run for turning an optional Compose part on and off (LUM-56).

Web search is the first user, the text cleaner the second. The knowledge graph's
:mod:`services.graph_toggle` still carries its own copy of the record and the run; converging
it onto this module is a LUM-1057 follow-up. One deliberate difference to settle then:
``graph_toggle.run`` logs stack-control's ``busy`` and records nothing, while :func:`run` here
records it as the failure code ``busy`` (so the page offers Retry instead of waiting on a
``.env`` that was already edited).

Imported from ``graph_toggle`` rather than copied: ``install_kind``,
``stack_control_reachable``, the ``ToggleError`` family, ``TOGGLE_LOCK``,
``RUN_TIMEOUT_SEC`` and ``UNREACHABLE_RETRY_*``.

Every optional part is listed in :data:`KNOWN_PARTS`; a :class:`ToggleSpec` refuses to
exist for a part that is not, so a new part cannot be built without the others seeing
its record (:func:`in_flight`).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Any
from typing import Callable

import httpx
import settings_store
import yaml

import config
from services import graph_toggle
from services import host_env
from services import stack_control

_log = logging.getLogger(__name__)

ToggleOp = graph_toggle.ToggleOp


@dataclass(frozen=True)
class PartRecord:
    """One optional part whose toggle record other parts must be able to read."""

    name: str
    settings_prefix: str
    start_window: timedelta
    stop_window: timedelta


KNOWN_PARTS: tuple[PartRecord, ...] = (
    PartRecord("graph", "graph_toggle", graph_toggle.START_WINDOW, graph_toggle.STOP_WINDOW),
    PartRecord(
        "web_search", "web_search_toggle", graph_toggle.START_WINDOW, graph_toggle.STOP_WINDOW
    ),
    PartRecord(
        "text_cleaner", "text_cleaner_toggle", graph_toggle.START_WINDOW, graph_toggle.STOP_WINDOW
    ),
)


@dataclass(frozen=True)
class ToggleSpec:
    name: str
    settings_prefix: str
    start_path: str
    stop_path: str
    start_window: timedelta
    stop_window: timedelta
    service: str
    profile: str
    audit_on: str
    audit_off: str
    failed_codes: tuple[str, ...]

    def __post_init__(self) -> None:
        if (self.name, self.settings_prefix) not in {
            (p.name, p.settings_prefix) for p in KNOWN_PARTS
        }:
            raise ValueError(f"{self.name!r} is not in KNOWN_PARTS")

    def key(self, suffix: str) -> str:
        return f"{self.settings_prefix}_{suffix}"

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(self.key(s) for s in ("op", "started_at", "failed_at", "failed_code"))


@dataclass(frozen=True)
class ToggleRecord:
    """The last Turn on / Turn off and, if it failed, when and how."""

    op: ToggleOp | None = None
    started_at: datetime | None = None
    failed_at: datetime | None = None
    failed_code: str | None = None
    start_window: timedelta = graph_toggle.START_WINDOW
    stop_window: timedelta = graph_toggle.STOP_WINDOW

    def window(self) -> timedelta:
        return self.stop_window if self.op == "stop" else self.start_window

    def failed(self) -> bool:
        return bool(
            self.op
            and self.failed_at is not None
            and self.started_at is not None
            and self.failed_at >= self.started_at
        )

    def in_window(self, now: datetime) -> bool:
        return bool(
            self.op
            and self.started_at is not None
            and not self.failed()
            and timedelta(0) <= now - self.started_at < self.window()
        )


def in_flight_now(rec: ToggleRecord, now: datetime) -> bool:
    """The operation is still running: inside its window, not failed, and Core has not been
    recreated since it started (the recreate is the last step of every sequence, so a Core
    that started after ``started_at`` means it is over and the next action may begin)."""
    return bool(
        rec.in_window(now)
        and rec.started_at is not None
        and graph_toggle.CORE_STARTED_AT <= rec.started_at
    )


_RECORD_SQL = "SELECT key, value FROM app_settings WHERE key = ANY(%s)"


def _fetch(keys: tuple[str, ...]) -> dict[str, str]:
    rows = config.get_metadata_store().fetch_all(_RECORD_SQL, (list(keys),))
    return {r.get("key"): r.get("value") or "" for r in rows or []}


def _read(
    prefix: str, start_window: timedelta, stop_window: timedelta, failed_codes: tuple[str, ...]
) -> ToggleRecord:
    keys = tuple(f"{prefix}_{s}" for s in ("op", "started_at", "failed_at", "failed_code"))
    try:
        values = _fetch(keys)
    except Exception:  # noqa: BLE001 - status must render without the store
        _log.debug("compose_toggle: could not read the %s record", prefix, exc_info=True)
        return ToggleRecord(start_window=start_window, stop_window=stop_window)
    op = values.get(keys[0])
    code = values.get(keys[3])
    return ToggleRecord(
        op=op if op in ("start", "stop") else None,
        started_at=graph_toggle._parse_dt(values.get(keys[1])),
        failed_at=graph_toggle._parse_dt(values.get(keys[2])),
        failed_code=code if code in failed_codes else None,
        start_window=start_window,
        stop_window=stop_window,
    )


def read_record(spec: ToggleSpec) -> ToggleRecord:
    """The saved record; an unreadable store reads as "nothing happened"."""
    return _read(spec.settings_prefix, spec.start_window, spec.stop_window, spec.failed_codes)


def switched_off(spec: ToggleSpec) -> bool:
    """The last operation is a Turn off. Raises when the store can't be read, unlike
    :func:`read_record`, so a caller that gates on the switch can fail closed."""
    key = spec.key("op")
    return _fetch((key,)).get(key) == "stop"


def in_flight(now: datetime, *, exclude: str | None = None) -> list[str]:
    """Names of every known part (except ``exclude``) whose operation is inside its window."""
    busy: list[str] = []
    for part in KNOWN_PARTS:
        if part.name == exclude:
            continue
        rec = _read(part.settings_prefix, part.start_window, part.stop_window, ())
        if in_flight_now(rec, now):
            busy.append(part.name)
    return busy


def _save(updates: dict[str, str]) -> None:
    settings_store.put_settings(config.get_metadata_store(), updates)


def _raw_record(spec: ToggleSpec) -> dict[str, str]:
    try:
        values = _fetch(spec.keys)
    except Exception:  # noqa: BLE001
        return {k: "" for k in spec.keys}
    return {k: values.get(k, "") for k in spec.keys}


def begin_then(
    spec: ToggleSpec, op: ToggleOp, now: datetime, write_env: Callable[[], None]
) -> None:
    """Record the operation, then write ``.env``; undo the record if the write fails."""
    previous = _raw_record(spec)
    # A new operation clears the old failure, so a Retry never reads as failed.
    _save(
        {
            spec.key("op"): op,
            spec.key("started_at"): now.isoformat(),
            spec.key("failed_at"): "",
            spec.key("failed_code"): "",
        }
    )
    try:
        write_env()
    except BaseException:
        try:
            _save(previous)
        except Exception:  # noqa: BLE001
            _log.exception("compose_toggle: could not restore the %s record", spec.name)
        raise


def record_failure(spec: ToggleSpec, code: str, now: datetime) -> None:
    _save({spec.key("failed_at"): now.isoformat(), spec.key("failed_code"): code})


def _safe_failure(spec: ToggleSpec, code: str, now: datetime) -> None:
    try:
        record_failure(spec, code, now)
    except Exception:  # noqa: BLE001
        _log.exception("compose_toggle: could not record the %s failure", spec.name)


def run(
    spec: ToggleSpec,
    op: ToggleOp,
    *,
    now: Callable[[], datetime] = graph_toggle._now,
    _sleep: Callable[[float], None] = time.sleep,
    _mono: Callable[[], float] = time.monotonic,
) -> None:
    """Ask stack-control to carry out ``op``; record a failure that Core survives.

    Same handling as ``graph_toggle.run`` (refused connects retried, a connection that
    ends mid-call means Core was recreated), except ``busy`` is recorded as a failure.
    """
    path = spec.start_path if op == "start" else spec.stop_path
    deadline = _mono() + graph_toggle.UNREACHABLE_RETRY_SEC
    while True:
        try:
            response = stack_control.post(
                path, timeout=httpx.Timeout(graph_toggle.RUN_TIMEOUT_SEC, connect=5.0)
            )
            break
        except (httpx.ConnectError, httpx.ConnectTimeout):
            if _mono() + graph_toggle.UNREACHABLE_RETRY_INTERVAL_SEC > deadline:
                _safe_failure(spec, "unreachable", now())
                return
            _log.info("compose_toggle: %s %s: stack-control not reachable yet", spec.name, op)
            _sleep(graph_toggle.UNREACHABLE_RETRY_INTERVAL_SEC)
        except httpx.HTTPError:
            _log.info(
                "compose_toggle: %s %s: connection ended mid-call (Core recreated)", spec.name, op
            )
            return
        except Exception:  # noqa: BLE001
            _log.exception(
                "compose_toggle: %s %s: unexpected error calling stack-control", spec.name, op
            )
            return
    if response.status_code != 200:
        _safe_failure(spec, "compose_failed", now())
        return
    try:
        body = response.json()
    except ValueError:
        _safe_failure(spec, "compose_failed", now())
        return
    if not isinstance(body, dict):
        _safe_failure(spec, "compose_failed", now())
        return
    if body.get("ok") is True:
        return
    code = body.get("code")
    _safe_failure(spec, code if code in spec.failed_codes else "compose_failed", now())


_service_cache: dict[tuple[str, str], tuple[tuple[str, int, int], bool]] = {}


def release_has_service(service: str, profile: str, path: Path | None = None) -> bool:
    """The compose file defines ``service`` under ``profile``. Cached on (path, mtime, size)."""
    path = path if path is not None else graph_toggle.COMPOSE_PATH
    try:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
        cached = _service_cache.get((service, profile))
        if cached is not None and cached[0] == key:
            return cached[1]
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        svc = (doc.get("services") or {}).get(service) or {}
        result = profile in (svc.get("profiles") or [])
    except Exception:  # noqa: BLE001 - an unreadable file simply has no such part
        return False
    _service_cache[(service, profile)] = (key, result)
    return result


def part_state(
    rec: ToggleRecord, now: datetime, *, configured: bool, healthy: Callable[[], bool]
) -> str:
    """What the part's page says. ``configured`` means Core holds the part's address."""
    if rec.failed():
        return "start_failed" if rec.op == "start" else "stop_failed"
    if rec.in_window(now):
        # Once Core was recreated the sequence is over (``in_flight_now``), so an unhealthy
        # part or a URL still held reads as "needs attention" with Turn off offered, not
        # as a 35-minute "starting" that disables both buttons.
        running = in_flight_now(rec, now)
        if rec.op == "start":
            if configured and healthy():
                return "on"
            return "starting" if running else ("unreachable" if configured else "off")
        if not configured:
            return "off"
        return "stopping" if running else "stop_failed"
    if configured:
        if rec.op == "stop":
            return "stop_failed"  # the window ran out and Core still holds the URL
        # Configured by a started window that ran out, or by hand in .env.
        return "on" if healthy() else "unreachable"
    return "off"


def install_block(spec: ToggleSpec) -> str | None:
    """Why this install cannot switch the part from the page, or ``None``."""
    if graph_toggle.install_kind() != "release":
        return "checkout"
    if not release_has_service(spec.service, spec.profile):
        return "compose_too_old"
    if not graph_toggle.stack_control_reachable():
        return "stack_control_unreachable"
    if not host_env.writable():
        return "env_unwritable"
    return None


def buttons(
    state: str,
    *,
    block: str | None,
    on_block: str | None = None,
    other_busy: bool,
    off_while_starting: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(turn_on, turn_off)``. ``on_block`` stops Turn on only; ``off_while_starting`` is for
    a part that is up but not ready yet."""
    if other_busy or (state in ("starting", "stopping") and not off_while_starting):
        busy = {"available": False, "block": "busy"}
        return busy, dict(busy)
    on_block = block or on_block
    if state in ("on", "unreachable"):
        on = {"available": False, "block": "already_on"}
    elif state in ("starting", "stopping"):
        on = {"available": False, "block": "busy"}
    elif state == "stop_failed":
        on = {"available": False, "block": None}
    else:
        on = {"available": on_block is None, "block": on_block}
    if state == "off":
        off = {"available": False, "block": "already_off"}
    else:
        off = {"available": block is None, "block": block}
    return on, off


def refuse_if_busy(spec: ToggleSpec, now: datetime) -> None:
    # Same order as the graph's, so all answer the same 409 busy.
    if graph_toggle._update_running():
        raise graph_toggle.Busy()
    if in_flight(now, exclude=spec.name):
        raise graph_toggle.Busy()
    if in_flight_now(read_record(spec), now):
        raise graph_toggle.Busy()


def with_part(content: str, spec: ToggleSpec, url_key: str, url: str) -> str:
    """``.env`` content with the part's profile and address set."""
    profiles = host_env.list_with(host_env.get_value(content, "COMPOSE_PROFILES"), spec.profile)
    content = host_env.set_key(content, "COMPOSE_PROFILES", profiles)
    return host_env.set_key(content, url_key, url)


def without_part(content: str, spec: ToggleSpec, url_key: str) -> str:
    """``.env`` content without the part's profile and address."""
    current = host_env.get_value(content, "COMPOSE_PROFILES")
    if current is not None:
        profiles = host_env.list_without(current, spec.profile)
        content = host_env.set_key(content, "COMPOSE_PROFILES", profiles)
    if host_env.get_value(content, url_key) is not None:
        content = host_env.remove_key(content, url_key)
    return content


def edit_env(label: str, apply: Callable[[str], str]) -> None:
    """Change ``.env``, or raise ``Blocked("env_unwritable")`` with nothing written."""
    try:
        host_env.update(apply)
    except host_env.EnvUnwritable as exc:
        raise graph_toggle.Blocked("env_unwritable") from exc
    except ValueError as exc:
        _log.warning(
            "%s toggle: .env has a value Lumogis will not rewrite (an unclosed quote?); "
            "nothing written",
            label,
        )
        raise graph_toggle.Blocked("env_unwritable") from exc


def _reset_caches_for_tests() -> None:
    _service_cache.clear()
