# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Code-structure ingest orchestration (LUM-301).

Walks configured repo roots → parse → map → project into the bank graph, then
sweeps prior-run rows. Driven by ``POST /codegraph/reindex`` and an optional
APScheduler job. Off by default (requires the KG configured **and**
``LUMOGIS_CODEGRAPH_ENABLED=true``).
"""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from datetime import datetime
from datetime import timezone

from graph import writer

import config
from codegraph.mapper import map_module
from codegraph.models import CodegraphLimitExceeded
from codegraph.models import IngestReport
from codegraph.models import to_posix_rel
from codegraph.parser import CodeParser
from codegraph.parser import lang_for_path

_log = logging.getLogger(__name__)

# P2-4: code-structure ingest is a service-scoped, single-tenant operation in v1 —
# the configured roots are an instance setting, not per-user. Every node/edge is
# stamped with this constant so MERGE/sweep stay internally consistent. If roots
# ever become per-user, thread a real user_id from the admin context (tracked as a
# known limitation in the LUM-301 plan; multi-user isolation is inert until then).
_DEFAULT_USER_ID = "default"

# Serialize whole runs (walk, parse, project, sweep) across HTTP reindex and the
# APScheduler job. Without this, overlapping runs can delete a newer generation:
# run A projects run_id=RA, run B projects RB, then A's sweep deletes nodes where
# ingest_run_id<>RA. The walk is inside too (LUM-536): the full sweep trusts it as
# the list of files that exist, so an older walk must never sweep after a newer
# one. It also keeps two parsed trees from being in memory at once.
_INGEST_LOCK = threading.Lock()


def _new_run_id() -> str:
    return f"{datetime.now(timezone.utc).isoformat()}|{uuid.uuid4().hex[:8]}"


def _within(path: str, root: str) -> bool:
    root = root.rstrip(os.sep)
    return path == root or path.startswith(root + os.sep)


def _lang_enabled(path: str, enabled: set[str]) -> bool:
    tok = lang_for_path(path)
    if tok is None:
        return False
    norm = "python" if tok == "python" else "typescript"
    return norm in enabled


def _iter_files(root_abs: str, enabled_langs: set[str], ignore_dirs: set[str], on_error=None):
    for dirpath, dirnames, filenames in os.walk(root_abs, onerror=on_error):
        dirnames[:] = [d for d in dirnames if d not in ignore_dirs]
        for name in filenames:
            full = os.path.join(dirpath, name)
            if _lang_enabled(full, enabled_langs):
                yield full


def _covers_configured_roots(roots: list[str]) -> bool:
    configured = {os.path.realpath(r) for r in config.get_codegraph_roots()}
    return bool(configured) and configured <= {os.path.realpath(r) for r in roots}


def ingest_roots(
    roots: list[str] | None = None,
    bank: str | None = None,
    *,
    user_id: str = _DEFAULT_USER_ID,
    gs=None,
) -> IngestReport:
    """Parse the configured roots and project code structure into the bank graph.

    A run over every configured root also sweeps the rows of files that no longer
    exist. Any doubt about the walk (a root missing or without a single source
    file, as with a lost mount, or an unreadable folder) falls back to sweeping
    only the files seen.

    Raises ``RuntimeError`` if the graph store is unavailable (the route maps
    that to 503) and ``CodegraphLimitExceeded`` when the run is over a total
    ceiling, before any graph write (422). Per-file parse/read errors are skipped
    and recorded, never fatal.
    """
    with _INGEST_LOCK:
        return _ingest_locked(roots, bank, user_id=user_id, gs=gs)


def _ingest_locked(roots, bank, *, user_id: str, gs) -> IngestReport:
    start = time.monotonic()
    roots = roots if roots is not None else config.get_codegraph_roots()
    bank = bank or config.get_codegraph_bank()
    enabled_langs = set(config.get_codegraph_langs())
    ignore_dirs = set(config.get_codegraph_ignore_dirs())
    max_file_kb = config.get_codegraph_max_file_kb()
    max_files = config.get_codegraph_max_files()
    max_nodes = config.get_codegraph_max_nodes()
    max_edges = config.get_codegraph_max_edges()
    run_id = _new_run_id()
    report = IngestReport(roots=list(roots), ingest_run_id=run_id)

    gs = gs or config.get_graph_store(bank)
    if gs is None:
        raise RuntimeError("graph store unavailable")

    parser = CodeParser()
    # Keyed by id so report counts, limits and graph writes are all deduped: a
    # Library imported by N files yields one node; an identical edge once.
    components: dict = {}
    edges: dict = {}
    swept_files: list[str] = []
    keep_files: list[str] = []  # exist but not indexed this run: keep their rows
    files_found = 0
    full_sweep = _covers_configured_roots(roots)
    walk_errors: list[OSError] = []

    for root in roots:
        root_abs = os.path.realpath(root)
        if not os.path.isdir(root_abs):
            report.skipped.append(root)
            full_sweep = False
            continue
        found_before = files_found
        for path in _iter_files(root_abs, enabled_langs, ignore_dirs, walk_errors.append):
            files_found += 1
            if files_found > max_files:
                raise CodegraphLimitExceeded(
                    "source files", max_files, "LUMOGIS_CODEGRAPH_MAX_FILES"
                )
            real = os.path.realpath(path)
            if not _within(real, root_abs):  # symlink / traversal escape
                report.skipped.append(path)
                continue
            file_rel = to_posix_rel(real, root_abs)
            try:
                if os.path.getsize(real) / 1024.0 > max_file_kb:
                    # Reported; rows from when it was smaller stay (out of date).
                    report.oversize_skipped.append(real)
                    keep_files.append(file_rel)
                    continue
                with open(real, "rb") as fh:
                    src = fh.read()
                parsed = parser.parse_file(src, file_rel)
            except Exception:
                report.skipped.append(path)
                keep_files.append(file_rel)
                continue
            res = map_module(parsed, bank=bank)
            components.update((c.lumogis_id, c) for c in res.components)
            edges.update((e.evidence_id, e) for e in res.edges)
            if len(components) > max_nodes:
                raise CodegraphLimitExceeded("nodes", max_nodes, "LUMOGIS_CODEGRAPH_MAX_NODES")
            if len(edges) > max_edges:
                raise CodegraphLimitExceeded("edges", max_edges, "LUMOGIS_CODEGRAPH_MAX_EDGES")
            report.unresolved_calls += res.unresolved_calls
            report.files_parsed += 1
            swept_files.append(file_rel)

        if files_found == found_before:
            full_sweep = False

    if walk_errors:
        report.skipped.extend(str(e.filename) for e in walk_errors)
        full_sweep = False

    try:
        n_nodes, n_edges = writer.project_code_structure(
            gs,
            components=components.values(),
            edges=edges.values(),
            bank=bank,
            user_id=user_id,
            ingest_run_id=run_id,
        )
        report.components = n_nodes
        report.edges = n_edges
        if full_sweep:
            report.full_sweep = writer.sweep_code_structure_run(
                gs, user_id=user_id, bank=bank, keep_files=keep_files, ingest_run_id=run_id
            )
        else:
            writer.sweep_code_structure(
                gs, user_id=user_id, files=swept_files, ingest_run_id=run_id
            )
    except Exception:
        # Write-new-then-sweep-old: a mid-projection failure leaves the prior
        # complete generation intact; the next run reconciles.
        _log.warning("codegraph_ingest_partial run=%s files=%d", run_id, report.files_parsed)
        raise

    report.duration_ms = int((time.monotonic() - start) * 1000)
    _log.info(
        "codegraph ingest run=%s files=%d nodes=%d edges=%d unresolved=%d full_sweep=%s",
        run_id,
        report.files_parsed,
        report.components,
        report.edges,
        report.unresolved_calls,
        report.full_sweep,
    )
    return report


def register_codegraph_jobs(scheduler) -> None:
    """Register the periodic re-index job when enabled and interval > 0."""
    if not config.get_codegraph_enabled():
        return
    interval = config.get_codegraph_interval_min()
    if interval <= 0:
        _log.info("codegraph: enabled, interval=0 → manual /codegraph/reindex only")
        return

    def _job():
        try:
            ingest_roots()
        except CodegraphLimitExceeded as exc:
            _log.warning("codegraph_limit_exceeded (scheduled run): %s", exc)
        except Exception:
            _log.warning("codegraph_ingest_unavailable (scheduled run skipped)")

    scheduler.add_job(
        _job,
        "interval",
        minutes=interval,
        id="codegraph_reindex",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    _log.info("codegraph: scheduled re-index every %d min", interval)
