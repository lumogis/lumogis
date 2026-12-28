# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Download the Ollama models Lumogis needs after Core starts, and report progress (LUM-1009).

Before LUM-1009 the container entrypoint pulled the embedding and chat models before
uvicorn bound, so a first ``docker compose up -d`` sat for minutes with nothing to open.
Core now binds at once and downloads the models here, in the background. The public
``GET /api/v1/setup/status`` carries the progress (``models`` block), so the first page can
say what is downloading, how big it is, how far it has got and roughly how long is left.

Pattern: ADR 277 / ``stt_model_readiness.py`` — module state under one lock, a daemon worker
thread, a retry job with backoff.

Design rules:

* **One process only.** State is module-level because Core refuses to boot with more than
  one worker (LUM-832). If that is ever lifted, move the state to Postgres (revisit
  condition of the LUM-1009 ADR).
* Every read and write of module state takes ``_lock``; **no HTTP call runs under it**. The
  worker calls Ollama unlocked, then publishes the result under the lock. The last publish
  of a cycle also clears ``_worker``, so a ``kick()`` right after is never lost.
* Models download one after another, **search model first**, so search and ingest work early.
* ``bytes_total`` of a model is the sum over its layers. Ollama announces each layer when it
  starts (the weights first), so the total can grow by a few KB while the small layers begin;
  ``bytes_done`` and the total never shrink.
* **Time left** is the byte rate over the last 30 s of samples, cleared whenever the
  downloading model changes (the search model's rate says nothing about the chat model's).
  It is ``None`` for the first 10 s of each download, at rate 0, or while a model that is not
  ready has no known size.
* ``public_status()`` never returns a model name, digest or error text. A custom
  ``OLLAMA_EXTRA_MODELS`` is household configuration; the Ollama error line stays in the
  operator log and reaches the page only as ``reason`` (``disk_full`` / ``other``).
* **Held jobs.** While the download runs, the batch kinds that call a local model are not
  claimed (``jobs_may_run()``, wired through ``register_batch_handler(..., ready=)``): the
  job stays ``pending`` with no attempt spent. After a failure they stay held for up to
  ``INSTALL_HOLD_AFTER_FAILURE_SECONDS`` from the first failure of the streak (the retry
  re-kicks several times inside it), then run as before LUM-1009. With Ollama unreachable
  (``waiting_for_ollama``) they stay held: those jobs would fail anyway.
  A document read after the window without the chat model has no entities; the household
  can re-ingest it from the Library once the model is present. Automatic re-extraction is
  recorded as Later in LUM-1009.
* The admin "Ollama models" card does not show this download yet (Later in LUM-1009); the
  shell banner already shows it. ``ollama_pull_jobs.assert_no_running_job`` refuses a second
  pull while this one runs.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import Literal

import httpx
import ollama_client
from models.setup import ModelDownloadItem
from models.setup import ModelDownloadStatus

import config
from services import standard_model

_log = logging.getLogger(__name__)

Role = Literal["search", "chat"]
ItemState = Literal["waiting", "checking", "downloading", "ready", "failed"]
OverallState = Literal["idle", "checking", "waiting_for_ollama", "downloading", "ready", "failed"]

INSTALL_HOLD_AFTER_FAILURE_SECONDS = 7200
STALL_SECONDS = 300  # no change in downloaded bytes for this long → abort the stream
_BACKOFF_BASE_SEC = 30
_BACKOFF_CAP_SEC = 900
_STALL_MIN_BACKOFF_SEC = 60
_RETRY_INTERVAL_SEC = 30
_SAMPLE_EVERY_SEC = 0.5
_RATE_WINDOW_SEC = 30.0
_MIN_DOWNLOAD_SEC_FOR_ESTIMATE = 10.0
_IN_PROGRESS = ("checking", "waiting_for_ollama", "downloading")


@dataclass
class _Item:
    role: Role
    name: str
    state: ItemState = "waiting"
    # digest → (completed, total); a model's size is the sum over its layers.
    layers: dict[str, tuple[int, int | None]] = field(default_factory=dict)
    reason: Literal["disk_full", "other"] | None = None

    def bytes_done(self) -> int:
        return sum(done for done, _ in self.layers.values())

    def bytes_total(self) -> int | None:
        totals = [total for _, total in self.layers.values() if total is not None]
        return sum(totals) if totals else None


class _Stalled(Exception):
    """The pull stream made no byte progress for ``STALL_SECONDS``."""


_lock = threading.Lock()
_state: OverallState = "idle"
_items: list[_Item] = []
_worker: threading.Thread | None = None
_failures = 0
_next_attempt_at = 0.0  # time.monotonic()
_failed_since: float | None = None  # start of the current failure streak
_samples: deque[tuple[float, int]] = deque()
_item_started_at = 0.0
_app_state: Any = None
_last_logged: tuple[str, str, str] | None = None
_hold_release_logged = False
_warmed_up = False


def _reset_for_tests() -> None:
    """Return to the never-started state (tests only)."""
    global _state, _worker, _failures, _next_attempt_at, _failed_since, _item_started_at
    global _app_state, _last_logged, _hold_release_logged, _warmed_up
    with _lock:
        _state = "idle"
        _items.clear()
        _worker = None
        _failures = 0
        _next_attempt_at = 0.0
        _failed_since = None
        _samples.clear()
        _item_started_at = 0.0
        _app_state = None
        _last_logged = None
        _hold_release_logged = False
        _warmed_up = False


def applicable() -> bool:
    """False under ``OLLAMA_SKIP_WAIT=true``: those stacks start without Ollama models."""
    return not config.ollama_skip_wait()


def prime() -> None:
    """Boot priming: from here until the first cycle finishes, model-dependent jobs are held.

    Called before the scheduler starts, so a job left pending by a restart mid-download
    is not claimed in the window between the batch tick and :func:`start`. No I/O, no job.
    """
    global _state
    if not applicable():
        return
    with _lock:
        if _state == "idle":
            _state = "checking"


def abandon() -> None:
    """``start()`` failed: go back to ``idle`` so nothing is held or shown forever."""
    global _state
    with _lock:
        _state = "idle"
        _items.clear()
        _samples.clear()
    _log.warning("event=ollama_model_install state=idle detail=start_failed")


def in_progress() -> bool:
    """True while the start-up download is checking, waiting for Ollama or downloading."""
    if not applicable():
        return False
    with _lock:
        return _state in _IN_PROGRESS


def jobs_may_run() -> bool:
    """May the model-dependent batch kinds be claimed? Lock-only: runs on every claim."""
    global _hold_release_logged
    if not applicable():
        return True
    with _lock:
        release = False
        if _failed_since is not None and (
            time.monotonic() - _failed_since >= INSTALL_HOLD_AFTER_FAILURE_SECONDS
        ):
            # Past the window, whatever the retry is doing right now: a pull that keeps
            # failing must not hold the queue again every cycle.
            release = not _hold_release_logged
            _hold_release_logged = True
        elif _state in _IN_PROGRESS or _state == "failed":
            return False
    if release:
        _log.info(
            "event=ollama_model_install hold=released detail=failed_for_over_%ds",
            INSTALL_HOLD_AFTER_FAILURE_SECONDS,
        )
    return True


# ── Public status ────────────────────────────────────────────────────────────


def _seconds_left_locked() -> int | None:
    current = next((i for i in _items if i.state == "downloading"), None)
    if current is None:
        return None
    now = time.monotonic()
    if len(_samples) < 2 or now - _item_started_at < _MIN_DOWNLOAD_SEC_FOR_ESTIMATE:
        return None
    if now - _samples[-1][0] > _RATE_WINDOW_SEC:
        return None  # no recent bytes: the old rate is not an estimate
    t0, b0 = _samples[0]
    t1, b1 = _samples[-1]
    if t1 <= t0:
        return None
    rate = (b1 - b0) / (t1 - t0)
    if rate <= 0:
        return None
    remaining = 0
    for item in _items:
        if item.state == "ready":
            continue
        total = item.bytes_total()
        if total is None:
            return None
        remaining += max(total - item.bytes_done(), 0)
    return math.ceil(remaining / rate)


def _public_item(item: _Item) -> ModelDownloadItem:
    # A model that was already present ran no pull, so it has no layers and no bytes.
    done = item.bytes_done() if item.layers else None
    total = item.bytes_total()
    return ModelDownloadItem(role=item.role, state=item.state, bytes_done=done, bytes_total=total)


def public_status() -> ModelDownloadStatus | None:
    """Progress for ``GET /api/v1/setup/status``; ``None`` when the service does not apply
    or has not started. Roles, bytes and a time only — never a name or an error text."""
    if not applicable():
        return None
    with _lock:
        if _state == "idle":
            return None
        state: str = _state
        if any(i.state == "downloading" for i in _items):
            state = "downloading"
        reason: Literal["disk_full", "other"] | None = None
        if state == "failed":
            reasons = {i.reason for i in _items if i.state == "failed"}
            reason = "disk_full" if "disk_full" in reasons else "other"
        return ModelDownloadStatus(
            state=state,  # type: ignore[arg-type]
            items=[_public_item(i) for i in _items],
            seconds_left=_seconds_left_locked() if state == "downloading" else None,
            reason=reason,
        )


# ── The worker ───────────────────────────────────────────────────────────────


def _log_item(item: _Item, state: str) -> None:
    """One line per state change, never per progress tick. Caller holds ``_lock``."""
    global _last_logged
    key = (item.role, item.name, state)
    if key == _last_logged:
        return
    _last_logged = key
    msg = "event=ollama_model_install state=%s role=%s model=%s"
    if state == "failed":
        _log.warning(msg, state, item.role, item.name)
    else:
        _log.info(msg, state, item.role, item.name)


def _sync_items_locked(models: list[tuple[Role, str]]) -> None:
    if [(i.role, i.name) for i in _items] != models:
        _items[:] = [_Item(role=role, name=name) for role, name in models]
    for item in _items:
        if item.state != "ready":
            item.state = "waiting"
            item.reason = None


def _set_item(item: _Item, state: ItemState) -> None:
    with _lock:
        item.state = state
        _log_item(item, state)


def _set_downloading(item: _Item) -> None:
    global _state, _item_started_at
    with _lock:
        item.state = "downloading"
        item.layers.clear()
        item.reason = None
        _state = "downloading"
        _samples.clear()  # one model's rate says nothing about the next one's
        _item_started_at = time.monotonic()
        _log_item(item, "downloading")


def _record_progress(item: _Item, event: ollama_client.PullProgressEvent, now: float) -> int:
    """Fold one pull event into the item; returns its downloaded bytes."""
    digest = event.get("digest")
    with _lock:
        if digest:
            prev_done, prev_total = item.layers.get(digest, (0, None))
            done = event.get("completed")
            total = event.get("total")
            # Bytes never run backwards, and a layer's total only grows.
            new_done = max(prev_done, done) if done is not None else prev_done
            new_total = prev_total
            if total is not None:
                new_total = total if prev_total is None else max(prev_total, total)
            item.layers[digest] = (new_done, new_total)
        current = item.bytes_done()
        if not _samples or now - _samples[-1][0] >= _SAMPLE_EVERY_SEC:
            _samples.append((now, current))
            while _samples and now - _samples[0][0] > _RATE_WINDOW_SEC:
                _samples.popleft()
        return current


def _install_one(item: _Item) -> Literal["ready", "failed", "unreachable"]:
    """Make sure one model exists. Makes the HTTP calls; holds no lock while doing so."""
    _set_item(item, "checking")
    try:
        present = ollama_client.model_present(item.name)
    except (httpx.TransportError, ollama_client.OllamaUnavailable) as exc:
        _log.warning(
            "event=ollama_model_install detail=ollama_unreachable role=%s model=%s error=%s",
            item.role,
            item.name,
            type(exc).__name__,
        )
        return "unreachable"
    if present:
        _set_item(item, "ready")
        return "ready"

    _set_downloading(item)
    reason: Literal["disk_full", "other"] = "other"
    try:
        last_sum = -1
        last_change = time.monotonic()
        for event in ollama_client.iter_pull_progress(item.name, read_timeout=STALL_SECONDS):
            now = time.monotonic()
            current = _record_progress(item, event, now)
            if current != last_sum:
                last_sum = current
                last_change = now
            elif now - last_change >= STALL_SECONDS:
                raise _Stalled()
        if not ollama_client.model_present(item.name):
            raise RuntimeError("pull finished but model absent")
    except _Stalled:
        _log.warning(
            "event=ollama_model_install detail=stalled role=%s model=%s", item.role, item.name
        )
    except Exception as exc:  # noqa: BLE001 — every failure is recorded, then retried
        text = str(exc)
        if "no space left on device" in text.lower():
            reason = "disk_full"
        _log.warning(
            "event=ollama_model_install detail=pull_failed role=%s model=%s reason=%s error=%s",
            item.role,
            item.name,
            reason,
            text[:300],
        )
    else:
        with _lock:
            item.state = "ready"
            total = item.bytes_total()
            if total is not None:  # a finished model reports done == total
                item.layers = {"_": (total, total)}
            _log_item(item, "ready")
        try:
            from services.ollama_pull_jobs import finalize_ollama_pull

            finalize_ollama_pull(item.name, _app_state)
        except Exception:
            # The model is present, so the item stays ready; the embedding retry job
            # keeps trying to activate Qdrant on its own.
            _log.exception("ollama model install: finalising %s failed", item.role)
        return "ready"
    with _lock:
        item.state = "failed"
        item.reason = reason
        _log_item(item, "failed")
    return "failed"


def _finish(outcome: Literal["ready", "failed", "waiting_for_ollama"]) -> None:
    """Publish the end of a cycle and clear the worker in one critical section."""
    global _state, _worker, _failures, _next_attempt_at, _failed_since, _hold_release_logged
    with _lock:
        if outcome == "ready":
            _state = "ready"
            _failures = 0
            _next_attempt_at = 0.0
            _failed_since = None
            _hold_release_logged = False
        else:
            changed = _state != outcome
            _state = outcome
            _failures += 1
            delay = float(min(_BACKOFF_BASE_SEC * 2 ** max(_failures - 1, 0), _BACKOFF_CAP_SEC))
            if outcome == "failed":
                delay = max(delay, float(_STALL_MIN_BACKOFF_SEC))
                if _failed_since is None:
                    _failed_since = time.monotonic()
            _next_attempt_at = time.monotonic() + delay
            if changed:
                _log.warning(
                    "event=ollama_model_install state=%s retry_in=%ds", outcome, int(delay)
                )
        _worker = None


def _run_cycle() -> None:
    """One pass over the configured models, search first. A failed model does not stop
    the pass: the next one is still tried. Retries re-run only models that are not ready.

    A choice loaded during a download can change the list, so the pass goes round again
    until the list is the one it has just processed."""
    standard_model.ensure_loaded()
    models = config.get_ollama_startup_models()
    while True:
        with _lock:
            _sync_items_locked(models)
            todo = [i for i in _items if i.state != "ready"]
        failed = False
        for item in todo:
            outcome = _install_one(item)
            if outcome == "unreachable":
                _finish("waiting_for_ollama")
                return
            if outcome == "failed":
                failed = True
        latest = config.get_ollama_startup_models()
        if latest == models:
            break
        models = latest
    _finish("failed" if failed else "ready")


def _warm_up_once() -> None:
    """Load the bigger standard model once after a start, when it is ready.

    Its first answer after Ollama starts can take over a minute and a half, and a Home
    Assistant speaker gives up after 25 seconds. Nothing waits for this, and a failure only
    means that the first question is slow.
    """
    global _warmed_up
    if standard_model.current() != standard_model.GEMMA:
        return
    with _lock:
        if _warmed_up or _state != "ready":
            return
        _warmed_up = True
    started = time.monotonic()
    try:
        ollama_client.warm_up(config.get_model_config(standard_model.GEMMA)["model"])
    except Exception as exc:  # noqa: BLE001 - a slow first question, nothing worse
        _log.warning("event=standard_model_warm_up state=failed detail=%s", type(exc).__name__)
        return
    _log.info("event=standard_model_warm_up state=done seconds=%d", int(time.monotonic() - started))


def _worker_main() -> None:
    global _worker
    try:
        _run_cycle()
        _warm_up_once()
    except Exception:
        _log.exception("event=ollama_model_install_worker_error")
        _finish("failed")
    finally:
        with _lock:
            if _worker is threading.current_thread():
                _worker = None


def kick(*, force: bool = False) -> bool:
    """Start a background pass unless one is running or it is not time. Non-blocking."""
    global _worker
    if not applicable():
        return False
    with _lock:
        if _worker is not None:
            return False
        if _state == "idle":
            return False
        if _state == "ready" and not force:
            return False
        if not force and time.monotonic() < _next_attempt_at:
            return False
        thread = threading.Thread(target=_worker_main, name="ollama-model-install", daemon=True)
        _worker = thread
    try:
        thread.start()
    except Exception:
        with _lock:
            if _worker is thread:
                _worker = None
        _log.exception("event=ollama_model_install_thread_start_failed")
        return False
    return True


def _retry_tick() -> None:
    # A choice that could not be loaded at boot may name a model a finished pass skipped.
    kick(force=applicable() and standard_model.ensure_loaded())


def start(scheduler: Any, app_state: Any) -> None:
    """Start-up hook: register the retry job, then begin the first pass.

    The state moves to ``checking`` only after the job is registered, so a failure here
    (the caller then runs :func:`abandon`) never leaves uploads held for nothing.
    """
    global _state, _app_state
    if not applicable():
        return
    if scheduler:
        scheduler.add_job(
            _retry_tick,
            trigger="interval",
            seconds=_RETRY_INTERVAL_SEC,
            id="ollama_model_install_retry",
            name="Ollama model install retry",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=30,
        )
    with _lock:
        _app_state = app_state
        if _state == "idle":
            _state = "checking"
    kick(force=True)
