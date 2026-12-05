# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Runs the Data check one at a time under a Postgres advisory lock (LUM-970 Pass 2).

``start_run`` takes the lock on the calling thread (a request thread, or the
APScheduler worker for the nightly job) and hands the run to a single-worker
executor, which releases it in ``finally``. The lock lives on the handle's own
connection, used by one thread at a time. A database error taking the lock is
raised, never read as "busy": a Postgres outage must not look like a running check.
"""

from __future__ import annotations

import contextlib
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable
from typing import Iterator

from services.consolidation_lock import ConsolidationLockHandle
from services.consolidation_lock import try_acquire_session_lock
from services.integrity import KINDS
from services.integrity import checks
from services.integrity import store

import config
from services import data_folders

_log = logging.getLogger(__name__)

# Advisory lock salts in use elsewhere: 8421358 (consolidation), 8421570 (share_lock),
# 8420607 (triage_reminders). This one is reserved for the Data check.
INTEGRITY_ADVISORY_KEY1 = 8420970
INTEGRITY_ADVISORY_KEY2 = 1

_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="integrity")


class IntegrityCheckRunning(Exception):
    """Another check or action holds the Data check lock."""


def _acquire() -> ConsolidationLockHandle:
    handle = try_acquire_session_lock(
        INTEGRITY_ADVISORY_KEY1, INTEGRITY_ADVISORY_KEY2, raise_on_error=True
    )
    if handle is None:
        raise IntegrityCheckRunning()
    return handle


@contextlib.contextmanager
def action_lock() -> Iterator[None]:
    """The same lock for the length of one admin action, so actions and runs never interleave."""
    handle = _acquire()
    try:
        yield
    finally:
        handle.__exit__(None, None, None)


def start_run(
    mode: str,
    trigger: str,
    finding_ids: list[int] | None = None,
    *,
    with_checksum: bool = False,
    started_by: str | None = None,
) -> int:
    """Take the lock, create the run row and submit the run. Returns the run id."""
    handle = _acquire()
    run_id: int | None = None
    try:
        run_id = store.create_run(mode, trigger, started_by)
        _EXECUTOR.submit(_execute, run_id, handle, mode, trigger, finding_ids, with_checksum)
    except BaseException as exc:
        handle.__exit__(None, None, None)
        if run_id is not None:
            # The run row exists but nothing will run it: do not leave it "running".
            try:
                store.finish_run(
                    run_id,
                    "failed",
                    {"kinds": {}, "stats": {}},
                    f"{exc.__class__.__name__}: not started",
                )
            except Exception:  # noqa: BLE001 - recover_interrupted_runs covers it at boot
                _log.exception("integrity: could not mark run %s failed", run_id)
        raise
    assert run_id is not None
    return run_id


def run_scheduled() -> None:
    """The nightly job body: one full run, with the checksum pass."""
    try:
        start_run("full", "schedule", with_checksum=True)
    except IntegrityCheckRunning:
        _log.info("integrity: nightly check skipped, another check or action is running")
    except Exception as exc:  # noqa: BLE001 - a skipped night must not break the scheduler
        _log.warning("integrity: nightly check could not start (%s)", exc.__class__.__name__)


def _execute(
    run_id: int,
    handle: ConsolidationLockHandle,
    mode: str,
    trigger: str,
    finding_ids: list[int] | None,
    with_checksum: bool,
) -> None:
    started = time.monotonic()
    stats = checks.RunStats()
    status, error = "done", None
    try:
        if mode == "recheck":
            _recheck(run_id, finding_ids or [])
        else:
            failed = _full(run_id, stats, with_checksum)
            if failed:
                status, error = "failed", "; ".join(failed)
        # Retention only deletes old resolved findings and old runs, so it runs every
        # night, also when a producer failed (e.g. Qdrant down for weeks).
        if trigger == "schedule":
            try:
                store.prune_old()
            except Exception:  # noqa: BLE001 - retention is housekeeping
                _log.exception("integrity: retention prune failed")
    except Exception as exc:  # noqa: BLE001
        _log.exception("integrity: run %s failed", run_id)
        status, error = "failed", f"{exc.__class__.__name__}: {str(exc)[:200]}"
    finally:
        try:
            stats.duration_ms = int((time.monotonic() - started) * 1000)
            try:
                kinds = store.open_counts()
            except Exception:  # noqa: BLE001
                kinds = {}
            store.finish_run(run_id, status, {"kinds": kinds, "stats": stats.as_dict()}, error)
        except Exception:  # noqa: BLE001
            _log.exception("integrity: could not record the end of run %s", run_id)
        finally:
            handle.__exit__(None, None, None)


def _full(run_id: int, stats: checks.RunStats, with_checksum: bool) -> list[str]:
    """Every producer. A producer that raises contributes no kinds to ``resolve_unseen``."""
    completed: list[str] = []
    failures: list[str] = []

    def run_producer(name: str, kinds: tuple[str, ...], produce: Callable[[], list]) -> None:
        try:
            store.upsert_findings(run_id, produce())
            completed.extend(kinds)
        except Exception as exc:  # noqa: BLE001
            _log.exception("integrity: producer %s failed", name)
            failures.append(f"{name}: {exc.__class__.__name__}")

    run_producer("files", ("file_untracked",), lambda: list(checks.iter_file_untracked(stats)))
    if data_folders.folders_ok():
        run_producer("missing", ("file_missing",), lambda: list(checks.iter_file_missing(stats)))
    else:
        # A folder may be unmounted: every file would look gone. Leave the findings as
        # they are (not resolved either) until the folders are back.
        _log.warning("integrity: a data folder is not in place; missing-file check skipped")
    if checks.vectors_available():
        run_producer(
            "vectors",
            ("document_no_vectors", "vectors_orphaned"),
            lambda: list(checks.iter_vector_findings(stats)),
        )
    else:
        stats.vectors_skipped = 1
        _log.warning("integrity: the vector store has no iter_points; vector checks skipped")
    store.resolve_unseen(run_id, completed, keep_missing_like=stats.skipped_library_likes)

    budget = config.get_integrity_checksum_budget_seconds()
    if with_checksum and budget > 0:
        try:
            result = checks.checksum_pass(budget, store.get_checksum_cursor(), stats)
            store.upsert_findings(run_id, result.drafts)
            store.resolve_refs("checksum_mismatch", result.checked_ok_refs, run_id)
            store.set_checksum_cursor(result.cursor)
        except Exception as exc:  # noqa: BLE001
            _log.exception("integrity: checksum pass failed")
            failures.append(f"checksum: {exc.__class__.__name__}")
    return failures


def _recheck(run_id: int, finding_ids: list[int]) -> None:
    findings = [f for f in store.get_findings(finding_ids) if f.get("resolved_at") is None]
    holds = checks.recheck_many(findings)
    store.touch_seen([f["id"] for f in findings if holds.get(f["id"], True)], run_id)
    store.resolve_ids([f["id"] for f in findings if not holds.get(f["id"], True)], run_id)


__all__ = [
    "INTEGRITY_ADVISORY_KEY1",
    "INTEGRITY_ADVISORY_KEY2",
    "IntegrityCheckRunning",
    "KINDS",
    "action_lock",
    "run_scheduled",
    "start_run",
]
