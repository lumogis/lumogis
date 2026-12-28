# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1083: ENTITY_UNSHARED is fired after every shared-entity row delete has committed.

Hermetic: a fake metadata store records statement order, ``hooks.fire_background`` is a
recorder, ``config.get_graph_mode`` is monkeypatched. The fire sites covered are
``projection.unproject_entity`` (one ref), the document retraction loop (batched per
owner, flushed in ``finally``) and ``document_purge`` (refs read in the transaction,
fired after it). The ``service``-mode round trip runs the real fire → dispatcher
callback → envelope → payload model → graph handler chain.
"""

from __future__ import annotations

import contextlib
import json
import threading

import hooks
import httpx
import pytest
from events import Event
from models.webhook import _PAYLOAD_BY_EVENT
from models.webhook import EntityUnsharedPayload
from models.webhook import WebhookEnvelope
from models.webhook import WebhookEvent

import config
from services import document_entity_cascade as cascade
from services import document_purge
from services import graph_webhook_dispatcher as dispatcher
from services import projection


class _Store:
    """Metadata store: records statement order in ``events`` and answers the unshare DELETE."""

    def __init__(self, events: list, *, deleted=None, in_txn: bool | None = None, shared_rows=()):
        self.events = events
        self.deleted = deleted
        self.in_txn = in_txn
        self.shared_rows = list(shared_rows)
        self.statements: list[tuple[str, tuple | None]] = []

    def in_transaction(self):
        return self.in_txn

    def fetch_one(self, sql, params=None):
        self.events.append("delete")
        return self.deleted

    def fetch_all(self, sql, params=None):
        self.statements.append((sql, params))
        self.events.append("select_shared")
        return list(self.shared_rows)

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        self.events.append("execute:" + sql.split()[0].lower() + ":" + sql.split()[2].lower())

    @contextlib.contextmanager
    def transaction(self):
        self.events.append("txn_enter")
        yield
        self.events.append("txn_exit")


@pytest.fixture
def world(monkeypatch):
    w = type("W", (), {})()
    w.events = []
    w.fired = []
    w.mode = "service"
    monkeypatch.setattr(config, "get_graph_mode", lambda: w.mode)
    monkeypatch.setattr(projection, "_qdrant_delete_safe", lambda *a, **k: None)

    def _fire(event, **kw):
        w.events.append("fire")
        w.fired.append((event, kw))

    monkeypatch.setattr(hooks, "fire_background", _fire)

    def _store(**kw):
        ms = _Store(w.events, **kw)
        monkeypatch.setattr(config, "get_metadata_store", lambda: ms)
        return ms

    w.store = _store
    return w


# ── projection.unproject_entity ──────────────────────────────────────────────


def test_unproject_entity_fires_one_ref_after_delete(world):
    world.store(deleted={"entity_id": "p1", "user_id": "alice"})
    assert projection.unproject_entity("s1") == 1
    assert world.events == ["delete", "fire"]
    ((event, kw),) = world.fired
    assert event == Event.ENTITY_UNSHARED
    assert kw["user_id"] == "alice" and kw["target_scope"] == "shared"
    # dict equality: the fired ref carries ids only, no `user_id` key
    assert kw["refs"] == [{"src_entity_id": "s1", "proj_entity_id": "p1"}]


def test_unproject_entity_no_row_fires_nothing(world):
    world.store(deleted=None)
    assert projection.unproject_entity("s1") == 0
    assert world.fired == []


def test_unproject_entity_graph_disabled_fires_nothing(world):
    world.mode = "disabled"
    world.store(deleted={"entity_id": "p1", "user_id": "alice"})
    assert projection.unproject_entity("s1") == 1
    assert world.fired == []


def test_fire_failure_does_not_fail_unshare(world, monkeypatch):
    world.store(deleted={"entity_id": "p1", "user_id": "alice"})

    def _boom(event, **kw):
        raise RuntimeError("executor gone")

    monkeypatch.setattr(hooks, "fire_background", _boom)
    assert projection.unproject_entity("s1") == 1


def test_unproject_entity_refuses_inside_a_transaction(world, monkeypatch):
    ms = world.store(deleted={"entity_id": "p1", "user_id": "alice"}, in_txn=True)
    with pytest.raises(RuntimeError, match="outside an open transaction"):
        projection.unproject_entity("s1")
    with pytest.raises(RuntimeError):
        projection.unproject_entity_ref("s1")
    assert world.events == [] and world.fired == [] and ms.statements == []

    # a store without in_transaction (every test fake) behaves as before
    class _Plain:
        def fetch_one(self, sql, params=None):
            return {"entity_id": "p1", "user_id": "alice"}

    plain = _Plain()
    monkeypatch.setattr(config, "get_metadata_store", lambda: plain)
    assert projection.unproject_entity_ref("s1")["proj_entity_id"] == "p1"


def test_postgres_store_in_transaction_reflects_the_open_connection():
    from adapters.postgres_store import PostgresStore

    store = PostgresStore.__new__(PostgresStore)
    store._local = threading.local()
    assert store.in_transaction() is False
    store._local.conn = object()
    assert store.in_transaction() is True


# ── the document retraction loop ─────────────────────────────────────────────


def _patch_refs(monkeypatch, world, owners=None, *, fail_at=None):
    count = {"n": 0}

    def _ref(src, scope):
        count["n"] += 1
        world.events.append(("unproject", count["n"]))
        if fail_at is not None and count["n"] == fail_at:
            raise _Abort()
        owner = (owners or {}).get(src, "alice")
        return {"src_entity_id": src, "proj_entity_id": "p-" + src, "user_id": owner}

    monkeypatch.setattr(projection, "unproject_entity_ref", _ref)


class _Abort(BaseException):
    """Not an ``Exception``: escapes the per-entry WARNING-and-continue."""


def test_retraction_plan_fires_one_batched_event(world, monkeypatch):
    world.store()
    _patch_refs(monkeypatch, world)
    got = cascade._apply_entity_retraction_plan(
        file_path="/d.pdf",
        owner_user_id="alice",
        retract_ids=["a", "b", "c"],
        downgrade_ids=[],
        log_prefix="t",
    )
    assert got == 3
    ((_, kw),) = world.fired
    assert [r["src_entity_id"] for r in kw["refs"]] == ["a", "b", "c"]


def test_retraction_plan_fires_each_200_inside_the_loop(world, monkeypatch):
    world.store()
    _patch_refs(monkeypatch, world)
    ids = [f"e{i}" for i in range(450)]
    cascade._apply_entity_retraction_plan(
        file_path="/d.pdf", owner_user_id="alice", retract_ids=ids, downgrade_ids=[], log_prefix="t"
    )
    assert [len(kw["refs"]) for _, kw in world.fired] == [200, 200, 50]
    first_fire = world.events.index("fire")
    unproject_201 = world.events.index(("unproject", 201))
    assert first_fire < unproject_201, "the first batch must fire before the 201st delete"


def test_retraction_plan_groups_refs_by_owner(world, monkeypatch):
    world.store()
    _patch_refs(monkeypatch, world, owners={"b": "bob"})
    cascade._apply_entity_retraction_plan(
        file_path="/d.pdf",
        owner_user_id="alice",
        retract_ids=["a", "b"],
        downgrade_ids=[],
        log_prefix="t",
    )
    assert sorted((kw["user_id"], len(kw["refs"])) for _, kw in world.fired) == [
        ("alice", 1),
        ("bob", 1),
    ]


def test_retraction_plan_flushes_refs_on_abnormal_exit(world, monkeypatch):
    world.store()
    _patch_refs(monkeypatch, world, fail_at=3)
    with pytest.raises(_Abort):
        cascade._apply_entity_retraction_plan(
            file_path="/d.pdf",
            owner_user_id="alice",
            retract_ids=["a", "b", "c", "d"],
            downgrade_ids=[],
            log_prefix="t",
        )
    ((_, kw),) = world.fired
    assert [r["src_entity_id"] for r in kw["refs"]] == ["a", "b"]


# ── document_purge ───────────────────────────────────────────────────────────


@pytest.fixture
def purge(world, monkeypatch):
    """Drive ``_purge_document_locked`` with the planner and orphan finder stubbed."""
    from services import chat_attachments
    from services import entities as entity_service

    p = type("P", (), {})()
    p.retract = []
    p.orphans = []
    p.fail = False

    monkeypatch.setattr(
        cascade, "plan_document_entity_retraction", lambda ms, fp, uid: (list(p.retract), [])
    )
    monkeypatch.setattr(entity_service, "orphan_entry_ids", lambda ms, **kw: list(p.orphans))
    monkeypatch.setattr(chat_attachments, "on_document_purged", lambda *a, **k: None)
    monkeypatch.setattr(document_purge, "_mark_external_ledger_purged", lambda *a, **k: None)
    monkeypatch.setattr(document_purge, "_tombstone_insert", lambda *a, **k: None)
    monkeypatch.setattr(
        document_purge, "_run_store_arms", lambda ms, uid, did, fp, cc, result, **kw: result
    )

    def _run(ms):
        result = document_purge.PurgeResult()
        return document_purge._purge_document_locked(
            ms=ms,
            user_id="alice",
            document_id=7,
            file_path="/d.pdf",
            chunk_count=1,
            result=result,
            keep_file=False,
        )

    p.run = _run
    return p


_SHARED = [
    {"proj_entity_id": "p-s1", "src_entity_id": "s1", "user_id": "alice"},
    {"proj_entity_id": "p-o1", "src_entity_id": "o1", "user_id": "alice"},
]


def test_purge_fires_after_commit_with_orphan_refs(world, purge):
    purge.retract, purge.orphans = ["s1"], ["o1"]
    ms = world.store(shared_rows=_SHARED)
    purge.run(ms)
    assert world.events.index("txn_exit") < world.events.index("fire")
    ((_, kw),) = world.fired
    assert kw["user_id"] == "alice" and kw["target_scope"] == "shared"
    assert {r["src_entity_id"] for r in kw["refs"]} == {"s1", "o1"}
    assert all(set(r) == {"src_entity_id", "proj_entity_id"} for r in kw["refs"])


def test_purge_reads_refs_for_orphans_outside_the_retract_set(world, purge):
    """An orphan whose shared row has share_origin NULL is not in the planner's retract set,
    yet the orphan delete cascades its shared row: its ref must be read first."""
    purge.retract, purge.orphans = ["s1"], ["o1"]
    ms = world.store(shared_rows=_SHARED)
    purge.run(ms)
    select_sql, select_params = next(
        (s, p) for s, p in ms.statements if "FROM entities WHERE scope = 'shared'" in s
    )
    assert set(select_params[0]) == {"s1", "o1"}
    sqls = [sql for sql, _ in ms.statements]
    select_at = next(i for i, q in enumerate(sqls) if "FROM entities WHERE scope = 'shared'" in q)
    relations_at = next(
        i for i, q in enumerate(sqls) if q.startswith("DELETE FROM entity_relations")
    )
    orphan_at = next(
        i for i, q in enumerate(sqls) if q.startswith("DELETE FROM entities WHERE entity_id")
    )
    assert select_at < relations_at and select_at < orphan_at
    assert any(r["src_entity_id"] == "o1" for _, kw in world.fired for r in kw["refs"])


def test_purge_postgres_failure_fires_nothing(world, purge, monkeypatch):
    purge.retract = ["s1"]
    ms = world.store(shared_rows=_SHARED)

    def _boom(*a, **k):
        raise RuntimeError("pg down")

    monkeypatch.setattr(document_purge, "_tombstone_insert", _boom)
    result = purge.run(ms)
    assert result.errors and world.fired == []


# ── in-process registration ──────────────────────────────────────────────────


def test_inprocess_registers_entity_unshared(monkeypatch):
    import plugins.graph as plugin

    registered: list[tuple] = []
    monkeypatch.setattr(hooks, "register", lambda event, fn: registered.append((event, fn)))
    plugin._register_hook_handlers()

    from graph.writer import on_entity_unshared

    assert (Event.ENTITY_UNSHARED, on_entity_unshared) in registered
    # remove-only: the share handler stays service-only (ADR 158, LUM-603)
    assert all(getattr(fn, "__name__", "") != "on_document_shared" for _, fn in registered)


# ── service-mode round trip ──────────────────────────────────────────────────


def test_entity_unshared_service_mode_round_trip(world, monkeypatch):
    """fire kwargs → dispatcher callback → JSON envelope → payload model → real handler.

    Fired with ``target_scope="system"`` so a renamed or dropped field cannot pass by
    falling back to the default."""
    import inspect

    import plugins.graph  # noqa: F401  (puts services/lumogis-graph on sys.path)
    from graph import writer

    cascade.fire_entity_unshared(
        user_id="alice",
        target_scope="system",
        refs=[{"src_entity_id": "s1", "proj_entity_id": "p1", "user_id": "alice"}],
    )
    ((event, kw),) = world.fired
    assert event == Event.ENTITY_UNSHARED and kw["target_scope"] == "system"
    assert inspect.signature(writer.on_entity_unshared).bind(**kw).arguments.get("_kw", {}) == {}

    sent: list[dict] = []

    class _Client:
        def post(self, url, json=None, headers=None):
            sent.append(json)
            return httpx.Response(202)

    monkeypatch.setattr(dispatcher, "_get_client", lambda: _Client())
    monkeypatch.setattr(config, "get_kg_service_url", lambda: "http://kg.test")
    dispatcher.make_callback(WebhookEvent.ENTITY_UNSHARED, EntityUnsharedPayload)(**kw)

    body = json.loads(json.dumps(sent[0]))
    envelope = WebhookEnvelope.model_validate(body)
    assert envelope.event == WebhookEvent.ENTITY_UNSHARED
    payload = _PAYLOAD_BY_EVENT[envelope.event].model_validate(envelope.payload)
    dumped = payload.model_dump()
    inspect.signature(writer.on_entity_unshared).bind(**dumped)

    seen: list[dict] = []
    monkeypatch.setattr(config, "get_graph_store", lambda: object())
    monkeypatch.setattr(
        writer,
        "teardown_shared_entity_node",
        lambda **k: seen.append(k) or "removed",
    )
    writer.on_entity_unshared(**dumped)
    assert [(k["user_id"], k["target_scope"], k["proj_entity_id"]) for k in seen] == [
        ("alice", "system", "p1")
    ]
