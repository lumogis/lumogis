# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""An action is reversed at most once, also by concurrent requests (LUM-914, AI-004)."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from actions.reversibility import attempt_reverse
from models.actions import ActionResult

import config

_TOKEN = "tok-1"
_USER = "u1"


class _AuditStore:
    """One audit row, with the conditional UPDATE applied atomically as Postgres does."""

    def __init__(self) -> None:
        self.reversed_at = None
        self.claims = 0
        self.claim_error: Exception | None = None
        self._lock = threading.Lock()

    def fetch_one(self, query, params=None):
        if query.startswith("SELECT"):
            return {
                "id": 1,
                "action_name": "imap_move",
                "connector": "imap",
                "reverse_action": {"action_name": "undo_move", "input": {"op": "move"}},
                "reversed_at": self.reversed_at,
            }
        assert "reversed_at IS NULL" in query and "RETURNING" in query
        assert params == (_TOKEN, _USER)
        if self.claim_error:
            raise self.claim_error
        with self._lock:
            if self.reversed_at is not None:
                return None
            self.claims += 1
            self.reversed_at = f"claim-{self.claims}"
            return {"reversed_at": self.reversed_at}

    def execute(self, query, params=None):
        assert "SET reversed_at = NULL" in query
        token, user, claimed_at = params
        assert (token, user) == (_TOKEN, _USER)
        with self._lock:
            if self.reversed_at == claimed_at:
                self.reversed_at = None


@pytest.fixture
def store(monkeypatch):
    s = _AuditStore()
    monkeypatch.setitem(config._instances, "metadata_store", s)
    return s


def _patch_execute(monkeypatch, fn):
    monkeypatch.setattr("actions.executor.execute", fn)


def test_concurrent_reversals_run_the_reverse_action_once(store, monkeypatch):
    both_have_read = threading.Barrier(2, timeout=10)
    read = store.fetch_one

    def _fetch_one(query, params=None):
        row = read(query, params)
        if query.startswith("SELECT"):
            both_have_read.wait()  # both requests now hold "not reversed yet"
        return row

    store.fetch_one = _fetch_one
    runs = []

    def _execute(name, inp, *, user_id, approved):
        runs.append(name)
        return ActionResult(success=True, output="undone")

    _patch_execute(monkeypatch, _execute)
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(attempt_reverse, _TOKEN, user_id=_USER) for _ in range(2)]
        results = [f.result(timeout=20) for f in futures]

    assert runs == ["undo_move"]
    assert sorted(r.success for r in results) == [False, True]
    assert [r.code for r in results if not r.success] == ["already_reversed"]
    assert store.reversed_at is not None


def test_a_failed_reversal_can_be_tried_again(store, monkeypatch):
    outcomes = iter([ActionResult(success=False, output="", error="mail server down")])
    _patch_execute(
        monkeypatch, lambda *a, **k: next(outcomes, ActionResult(success=True, output="undone"))
    )
    first = attempt_reverse(_TOKEN, user_id=_USER)
    assert (first.success, first.error) == (False, "mail server down")
    assert store.reversed_at is None
    assert attempt_reverse(_TOKEN, user_id=_USER).success


def test_an_unexpected_error_releases_the_claim(store, monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("bug")

    _patch_execute(monkeypatch, _boom)
    with pytest.raises(RuntimeError):
        attempt_reverse(_TOKEN, user_id=_USER)
    assert store.reversed_at is None


def test_no_claim_means_no_reversal(store, monkeypatch):
    store.claim_error = OSError("database gone")
    _patch_execute(monkeypatch, lambda *a, **k: pytest.fail("ran without a claim"))
    result = attempt_reverse(_TOKEN, user_id=_USER)
    assert not result.success and "claim failed" in result.error
