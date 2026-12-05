# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Embedding retry tick, activation lock and lifespan order (LUM-1009)."""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import main
import pytest
import services.embedding_readiness as er
import services.ingest as ingest
import services.ollama_model_install as install

_MAIN = Path(main.__file__).read_text(encoding="utf-8")


@pytest.fixture
def scan(monkeypatch):
    calls = []
    monkeypatch.setattr(ingest, "enqueue_initial_ingest_scan", lambda: calls.append(1) or True)
    monkeypatch.setattr(main, "_library_index_deferred", lambda: False)
    monkeypatch.setattr(er, "try_activate_embedding", lambda app_state: True)
    return calls


def _scheduler():
    removed = []
    return SimpleNamespace(remove_job=lambda job_id: removed.append(job_id), removed=removed)


def test_retry_tick_waits_while_install_in_progress(scan, monkeypatch):
    monkeypatch.setattr(install, "in_progress", lambda: True)
    sched = _scheduler()
    main._embedding_readiness_retry_tick(SimpleNamespace(state=SimpleNamespace()), sched)
    assert scan == []
    assert sched.removed == []  # the job stays registered


def test_retry_tick_scans_once_when_install_done(scan, monkeypatch):
    monkeypatch.setattr(install, "in_progress", lambda: False)
    sched = _scheduler()
    main._embedding_readiness_retry_tick(SimpleNamespace(state=SimpleNamespace()), sched)
    assert scan == [1]
    assert sched.removed == ["embedding_readiness_retry"]


def test_retry_tick_does_nothing_until_embedder_active(scan, monkeypatch):
    monkeypatch.setattr(er, "try_activate_embedding", lambda app_state: False)
    monkeypatch.setattr(install, "in_progress", lambda: False)
    sched = _scheduler()
    main._embedding_readiness_retry_tick(SimpleNamespace(state=SimpleNamespace()), sched)
    assert scan == [] and sched.removed == []


def test_try_activate_embedding_serialised(monkeypatch):
    active = {"now": 0, "max": 0}
    lock = threading.Lock()

    class SlowStore:
        def create_collection(self, name, dim):
            with lock:
                active["now"] += 1
                active["max"] = max(active["max"], active["now"])
            time.sleep(0.02)
            with lock:
                active["now"] -= 1

        def ensure_payload_index(self, *a, **k):
            pass

    embedder = SimpleNamespace(ping=lambda: True, vector_size=4)
    monkeypatch.setattr(er.config, "get_embedder", lambda: embedder)
    monkeypatch.setattr(er.config, "get_vector_store", lambda: SlowStore())
    states = [SimpleNamespace(), SimpleNamespace()]  # two callers, two app states
    threads = [threading.Thread(target=er.try_activate_embedding, args=(s,)) for s in states]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert active["max"] == 1, "two activations overlapped inside create_collection"


def test_lifespan_primes_before_scheduler_and_abandons_on_failed_start():
    prime = _MAIN.index("ollama_model_install.prime()")
    scheduler_start = _MAIN.index("scheduler.start()")
    assert prime < scheduler_start
    start = _MAIN.index("ollama_model_install.start(scheduler, app.state)")
    block = _MAIN[start : start + 300]
    assert re.search(r"except Exception:.*ollama_model_install\.abandon\(\)", block, re.S)
