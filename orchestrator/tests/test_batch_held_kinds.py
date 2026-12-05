# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Held batch kinds (LUM-1009): a kind whose ``ready`` check says "not now" is not claimed.

The SQL itself is proven against live Postgres in
``tests/integration/test_batch_queue_held_kinds_live.py``; here the fake store records the
bound parameters and applies the held list the way the predicate does.
"""

from __future__ import annotations

import logging

import pytest
from pydantic import BaseModel
from tests.test_batch_queue import _FakeBatchQueueStore

import config as _config
from services import batch_queue
from services import ingest_progress
from services import ollama_model_install


class P(BaseModel):
    pass


@pytest.fixture(autouse=True)
def _isolated_handlers():
    saved = dict(batch_queue._handlers)
    batch_queue._handlers.clear()
    yield
    batch_queue._handlers.clear()
    batch_queue._handlers.update(saved)


@pytest.fixture
def _fake_batch_store(monkeypatch):
    store = _FakeBatchQueueStore()
    monkeypatch.setitem(_config._instances, "metadata_store", store)
    return store


def _register(kind: str, ready=None):
    @batch_queue.register_batch_handler(kind, P, ready=ready)
    def _h(*, user_id: str, payload: P, job_id: int) -> None:
        pass

    return _h


def test_register_ready_optional():
    _register("plain")
    assert batch_queue._handlers["plain"].ready is None
    with pytest.raises(ValueError):
        _register("plain")  # duplicate still raises


def test_held_kinds_lists_not_ready():
    _register("k1", ready=lambda: False)
    _register("k2", ready=lambda: True)
    _register("k3")
    assert batch_queue.held_kinds() == ["k1"]
    assert batch_queue.kind_is_held("k1") is True
    assert batch_queue.kind_is_held("k2") is False
    assert batch_queue.kind_is_held("k3") is False
    assert batch_queue.kind_is_held("ghost") is False


def test_ready_check_exception_counts_as_ready(caplog):
    batch_queue._ready_error_logged.discard("broken")

    def boom():
        raise RuntimeError("no")

    _register("broken", ready=boom)
    with caplog.at_level(logging.ERROR):
        assert batch_queue.held_kinds() == []
        assert batch_queue.held_kinds() == []
    assert len([r for r in caplog.records if "readiness check" in r.getMessage()]) == 1


def test_claim_passes_held_list(_fake_batch_store, monkeypatch):
    seen = []
    real = _fake_batch_store.fetch_one

    def spy(query, params=None):
        if "next_eligible" in query.lower():
            seen.append(params[0])
        return real(query, params)

    monkeypatch.setattr(_fake_batch_store, "fetch_one", spy)
    _register("held", ready=lambda: False)
    _register("free")
    held_id = batch_queue.enqueue(user_id="u", kind="held", payload={})
    free_id = batch_queue.enqueue(user_id="u", kind="free", payload={})
    job = batch_queue.claim_next("w")
    assert job is not None and job.id == free_id
    assert seen == [["held"]]
    # the held job is untouched: pending, no attempt spent, no error written
    row = _fake_batch_store.rows[held_id]
    assert (row["status"], row["attempt"], row["error"]) == ("pending", 0, None)
    assert batch_queue.claim_next("w") is None


def test_claim_passes_empty_list_when_nothing_held(_fake_batch_store, monkeypatch):
    seen = []
    real = _fake_batch_store.fetch_one
    monkeypatch.setattr(
        _fake_batch_store,
        "fetch_one",
        lambda q, p=None: (
            (seen.append(p[0]) if "next_eligible" in q.lower() else None) or real(q, p)
        ),
    )
    _register("free")
    batch_queue.claim_next("w")
    assert seen == [[]]


def test_six_kinds_registered_with_install_check():
    # The autouse fixture emptied the registry; reloading each handler module re-runs its
    # decorator, so this reads the registrations the code really makes.
    import importlib

    modules = [
        "ingest_upload",
        "ingest_watch_file",
        "ingest_folder",
        "entities_extract",
        "session_end",
        "chat_summary",
        "share_document",
        "email_unsubscribe_batch",
    ]
    importlib.import_module("services.batch_handlers")  # a first import registers them all
    if not batch_queue._handlers:  # already imported by an earlier test: run each decorator again
        for mod in modules:
            importlib.reload(importlib.import_module(f"services.batch_handlers.{mod}"))
    handlers = batch_queue._handlers
    for kind in (
        "ingest_upload",
        "ingest_watch_file",
        "ingest_folder",
        "entities_extract",
        "session_end",
        "chat_summary",
    ):
        assert handlers[kind].ready is ollama_model_install.jobs_may_run, kind
    # these need no model, so they are never held
    for kind in ("share_document", "unshare_document"):
        assert handlers[kind].ready is None, kind
    unsubscribe = [k for k in handlers if "unsubscribe" in k and k != "unshare_document"]
    assert unsubscribe, "the unsubscribe batch kind is not registered"
    for kind in unsubscribe:
        assert handlers[kind].ready is None, kind


def _row(**kw):
    base = {
        "id": 7,
        "kind": "ingest_upload",
        "status": "pending",
        "payload": {"file_id": "f"},
        "progress_message": None,
        "progress_stage": None,
    }
    base.update(kw)
    return base


def test_progress_text_while_held():
    _register("ingest_upload", ready=lambda: False)
    body = ingest_progress.job_row_to_progress_response(_row())
    assert body["status_message"] == ingest_progress.WAITING_FOR_MODEL_MESSAGE
    assert body["status_message"] == "Waiting for the AI model to finish downloading"
    # a message already on the row wins; a running row is unchanged
    assert (
        ingest_progress.job_row_to_progress_response(_row(progress_message="Reading"))[
            "status_message"
        ]
        == "Reading"
    )
    assert (
        ingest_progress.job_row_to_progress_response(_row(status="running"))["status_message"]
        is None
    )


def test_progress_text_not_held():
    _register("ingest_upload", ready=lambda: True)
    assert ingest_progress.job_row_to_progress_response(_row())["status_message"] is None


def test_handlers_unchanged_when_ready(_fake_batch_store):
    seen = []

    class Q(BaseModel):
        n: int = 0

    @batch_queue.register_batch_handler("rec", Q, ready=lambda: True)
    def _h(*, user_id: str, payload: Q, job_id: int) -> None:
        seen.append(payload.n)

    batch_queue.enqueue(user_id="bob", kind="rec", payload={"n": 3})
    assert batch_queue._run_one_tick("w") is True
    assert seen == [3]
    assert _fake_batch_store.rows[1]["status"] == "done"
