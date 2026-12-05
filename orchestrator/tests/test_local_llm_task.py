# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1041: ``submit_bounded`` — the shared on-demand LLM cap and its follow-up sub-cap.

Each test swaps in fresh semaphores so a permit held by another module's lingering
completion cannot make these order-dependent. Blocking work waits on an ``Event`` the
test sets in a ``finally``, so no worker outlives the test.
"""

from __future__ import annotations

import concurrent.futures
import threading
from types import SimpleNamespace

import pytest

import config
from services import local_llm_task


@pytest.fixture(autouse=True)
def _fresh_slots(monkeypatch):
    monkeypatch.setattr(
        local_llm_task,
        "_LLM_TASK_SLOTS",
        threading.BoundedSemaphore(local_llm_task._MAX_CONCURRENT_LLM_TASKS),
    )
    monkeypatch.setattr(
        local_llm_task,
        "_OPPORTUNISTIC_SLOTS",
        threading.BoundedSemaphore(local_llm_task._MAX_OPPORTUNISTIC_TASKS),
    )


def _free(sem: threading.BoundedSemaphore) -> int:
    n = 0
    while sem.acquire(blocking=False):
        n += 1
    for _ in range(n):
        sem.release()
    return n


def _all_free() -> bool:
    return (
        _free(local_llm_task._LLM_TASK_SLOTS) == local_llm_task._MAX_CONCURRENT_LLM_TASKS
        and _free(local_llm_task._OPPORTUNISTIC_SLOTS) == local_llm_task._MAX_OPPORTUNISTIC_TASKS
    )


def test_submit_bounded_releases_permits_when_fn_ends():
    gate = threading.Event()
    try:
        future = local_llm_task.submit_bounded(lambda: gate.wait(5) and "done", opportunistic=True)
        assert future is not None
        assert _free(local_llm_task._LLM_TASK_SLOTS) == 2
        assert _free(local_llm_task._OPPORTUNISTIC_SLOTS) == 1
    finally:
        gate.set()
    assert future.result(timeout=5) == "done"
    assert _all_free()


def test_submit_bounded_releases_when_fn_raises():
    def _boom():
        raise RuntimeError("provider down")

    future = local_llm_task.submit_bounded(_boom, opportunistic=True)
    assert future is not None
    with pytest.raises(RuntimeError):
        future.result(timeout=5)
    assert _all_free()


def test_submit_bounded_none_when_shared_cap_full():
    held = 0
    while local_llm_task._LLM_TASK_SLOTS.acquire(blocking=False):
        held += 1
    try:
        assert local_llm_task.submit_bounded(lambda: "x") is None
        assert local_llm_task.submit_bounded(lambda: "x", opportunistic=True) is None
        # The refused opportunistic call gave its sub-cap permit back.
        assert _free(local_llm_task._OPPORTUNISTIC_SLOTS) == 2
    finally:
        for _ in range(held):
            local_llm_task._LLM_TASK_SLOTS.release()


def test_opportunistic_capped_at_two_and_leaves_one_for_requested_work(monkeypatch):
    gate = threading.Event()
    futures = []
    try:
        for _ in range(2):
            f = local_llm_task.submit_bounded(lambda: gate.wait(5), opportunistic=True)
            assert f is not None
            futures.append(f)
        # A third opportunistic task is refused although the shared cap has a permit left.
        assert local_llm_task.submit_bounded(lambda: "x", opportunistic=True) is None

        # Requested work (a reply draft or a compose refine) still runs.
        class _LLM:
            def chat(self, **kwargs):
                return SimpleNamespace(text=" refined ", stop_reason="stop")

        monkeypatch.setattr(config, "get_llm_provider", lambda *a, **k: _LLM())
        out = local_llm_task.run_bounded_completion(
            "llama",
            system="s",
            prompt="p",
            user_id="u1",
            max_tokens=10,
            deadline_seconds=5,
        )
        assert out == "refined"
    finally:
        gate.set()
    for f in futures:
        f.result(timeout=5)
    assert _all_free()


def test_submit_failure_releases_permits(monkeypatch):
    def _refuse(self, fn, *args, **kwargs):
        raise RuntimeError("cannot schedule new futures after interpreter shutdown")

    monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "submit", _refuse)
    with pytest.raises(RuntimeError):
        local_llm_task.submit_bounded(lambda: "x", opportunistic=True)
    assert _all_free()
