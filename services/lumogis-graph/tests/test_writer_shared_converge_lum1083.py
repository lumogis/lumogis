# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1083: one converge step for a shared entity node.

Hermetic. A fake metadata store answers the shared-row read from a dict keyed on
``(entity_id, user_id, scope)`` and records ``execute`` calls; the two graph-projection
functions are recorders. Covers ``converge_shared_entity_node`` /
``teardown_shared_entity_node`` (the writer and the remove-only form), the two handlers,
``delete_shared_entity_node``, the ``expect_name`` stamp guard, the shared-only orphan GC
and the hourly sweep wiring.
"""

from __future__ import annotations

import logging
import threading

import projection
import pytest
from graph import reconcile
from graph import writer

import config

USER = "alice"
PROJ = "proj-1"


class _MS:
    """Shared-row store. ``rows`` -> ``{(entity_id, user_id, scope): row}``.

    ``reads`` scripts the answer of each successive row read (a dict, ``None`` or an
    exception) and falls back to ``rows`` afterwards; ``live`` answers the GC's
    ``fetch_all``.
    """

    def __init__(self, rows=None, *, reads=None, live=(), any_row=True, fail_execute=False):
        self.rows = rows if rows is not None else {}
        self.reads = list(reads) if reads is not None else None
        self.live = list(live)
        self.any_row = any_row
        self.fail_execute = fail_execute
        self.fetch_one_calls: list[tuple[str, tuple]] = []
        self.fetch_all_calls: list[str] = []
        self.executed: list[tuple[str, tuple]] = []

    def fetch_one(self, sql, params=None):
        self.fetch_one_calls.append((sql, params))
        if "EXISTS" in sql:
            return {"any_row": self.any_row}
        if "entity_deletions" in sql:
            return None
        if self.reads:
            nxt = self.reads.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return self.rows.get(tuple(params))

    def fetch_all(self, sql, params=None):
        self.fetch_all_calls.append(sql)
        if "FROM entity_merges" in sql:
            return []
        return [{"user_id": u, "entity_id": e} for u, e in self.live]

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        if self.fail_execute:
            raise RuntimeError("stamp failed")


def _row(name="Dr. Meier", kind="PERSON", src="src-2"):
    return {"name": name, "entity_type": kind, "published_from": src}


def _key(proj=PROJ, user=USER, scope="shared"):
    return (proj, user, scope)


@pytest.fixture
def recorders(monkeypatch):
    rec = type("Rec", (), {})()
    rec.projects = []
    rec.deletes = []
    rec.project_result = True
    rec.delete_result = 1

    def _project(**kw):
        rec.projects.append(kw)
        return rec.project_result

    def _delete(*, proj_entity_id, user_id, target_scope="shared"):
        rec.deletes.append((proj_entity_id, user_id, target_scope))
        return rec.delete_result

    monkeypatch.setattr(projection, "project_entity_into_graph", _project)
    monkeypatch.setattr(projection, "delete_shared_entity_node", _delete)
    return rec


def _converge(ms, **kw):
    return writer.converge_shared_entity_node(user_id=USER, proj_entity_id=PROJ, ms=ms, **kw)


def _teardown(ms, **kw):
    return writer.teardown_shared_entity_node(user_id=USER, proj_entity_id=PROJ, ms=ms, **kw)


# ── converge_shared_entity_node ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("delete_result", "expected"), [(1, "removed"), (0, "absent"), (None, "failed")]
)
def test_converge_no_row_deletes_and_writes_nothing(recorders, delete_result, expected):
    recorders.delete_result = delete_result
    ms = _MS()
    assert _converge(ms) == expected
    assert recorders.deletes == [(PROJ, USER, "shared")]
    assert recorders.projects == []
    assert ms.executed == []


def test_converge_row_writes_row_name_and_kind_not_payload(recorders):
    ms = _MS({_key(): _row("Dr. Meier", "PERSON", "src-2")})
    assert _converge(ms) == "written"
    (call,) = recorders.projects
    assert (call["name"], call["entity_type"], call["src_entity_id"]) == (
        "Dr. Meier",
        "PERSON",
        "src-2",
    )
    (sql, params) = ms.executed[0]
    assert "entity_type IS NOT DISTINCT FROM" in sql and "name IS NOT DISTINCT FROM" in sql
    # VERIFY-PLAN: the stamp is also guarded on the written source (a merge re-point
    # after the re-check must leave the row stale)
    assert sql.endswith("AND published_from::text IS NOT DISTINCT FROM %s")
    assert params == (PROJ, USER, "PERSON", "Dr. Meier", "src-2")


def test_converge_row_gone_between_write_and_recheck_deletes(recorders):
    ms = _MS(reads=[_row(), None])
    assert _converge(ms) == "removed"
    assert len(recorders.projects) == 1
    assert recorders.deletes == [(PROJ, USER, "shared")]
    assert ms.executed == []  # no stamp


def test_converge_first_read_failure_writes_and_deletes_nothing(recorders):
    ms = _MS(reads=[RuntimeError("pg down")])
    assert _converge(ms) == "failed"
    assert recorders.projects == [] and recorders.deletes == [] and ms.executed == []


def test_converge_recheck_failure_deletes_written_node_and_clears_stamp(recorders):
    ms = _MS(reads=[_row(), RuntimeError("pg blip")])
    assert _converge(ms) == "failed"
    assert recorders.deletes == [(PROJ, USER, "shared")]
    assert any("graph_projected_at = NULL" in sql for sql, _ in ms.executed)


def test_converge_projection_failure_leaves_row_unstamped(recorders):
    recorders.project_result = False
    ms = _MS({_key(): _row()})
    assert _converge(ms) == "failed"
    assert recorders.deletes == [] and ms.executed == []
    # the re-check read WAS made: a False can follow a successful node MERGE
    assert len([c for c in ms.fetch_one_calls if "FROM entities" in c[0]]) == 2


def test_converge_projection_failure_with_row_gone_deletes(recorders):
    recorders.project_result = False
    ms = _MS(reads=[_row(), None])
    assert _converge(ms) == "removed"
    assert recorders.deletes == [(PROJ, USER, "shared")]


def test_converge_source_repointed_during_write_leaves_row_stale(recorders):
    ms = _MS(reads=[_row(src="loser"), _row(src="winner")])
    assert _converge(ms) == "failed"
    assert ms.executed == [] and recorders.deletes == []  # no stamp: reconcile re-writes it


def test_teardown_keeps_node_when_row_present(recorders):
    ms = _MS({_key(): _row()})
    assert _teardown(ms) == "kept"
    assert recorders.projects == [] and recorders.deletes == [] and ms.executed == []
    # converge itself never reports "kept"
    assert _converge(ms) == "written"


def test_teardown_with_no_row_removes_the_node(recorders):
    assert _teardown(_MS()) == "removed"
    assert recorders.deletes == [(PROJ, USER, "shared")]


def test_handlers_and_gc_never_call_the_writer_entry_point(monkeypatch, recorders):
    def _boom(**kw):
        raise AssertionError("the remove-only paths must not reach the writer")

    monkeypatch.setattr(writer, "converge_shared_entity_node", _boom)
    torn: list[tuple[str, str]] = []

    def _teardown_rec(*, user_id, proj_entity_id, target_scope="shared", ms=None):
        torn.append((user_id, proj_entity_id))
        return "removed"

    monkeypatch.setattr(writer, "teardown_shared_entity_node", _teardown_rec)
    ms = _MS(live=[("keeper", "k0")])
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)
    gs = _GS([_scan("a", "s1", scope="shared")])
    monkeypatch.setattr(config, "get_graph_store", lambda: gs)

    writer.on_entity_unshared(
        user_id=USER, refs=[{"src_entity_id": "e1", "proj_entity_id": "p1"}] * 2
    )
    reconcile.garbage_collect_orphan_nodes(shared_only=True)
    reconcile.garbage_collect_orphan_nodes()

    assert torn.count((USER, "p1")) == 2
    assert torn.count(("a", "s1")) == 2


# ── the per-entity lock ──────────────────────────────────────────────────────


def test_converge_runs_under_the_projection_lock(monkeypatch, recorders):
    events: list[str] = []

    class _Lock:
        def __enter__(self):
            events.append("enter")

        def __exit__(self, *a):
            events.append("exit")

    seen = {}

    def _lock(user, proj):
        seen["key"] = (user, proj)
        return _Lock()

    monkeypatch.setattr(writer, "_entity_projection_lock", _lock)
    monkeypatch.setattr(
        projection,
        "project_entity_into_graph",
        lambda **kw: events.append("project") or True,
    )
    _converge(_MS({_key(): _row()}))
    assert seen["key"] == (USER, PROJ)
    assert events == ["enter", "project", "exit"]


def _exit_cases(recorders):
    """name -> (writer?, ms, project_result, delete_result)"""
    return {
        "written": (True, _MS({_key(): _row()}), True, 1),
        "no_row_removed": (True, _MS(), True, 1),
        "no_row_absent": (True, _MS(), True, 0),
        "no_row_delete_none": (True, _MS(), True, None),
        "teardown_kept": (False, _MS({_key(): _row()}), True, 1),
        "row_gone_after_write": (True, _MS(reads=[_row(), None]), True, 1),
        "first_read_raises": (True, _MS(reads=[RuntimeError("x")]), True, 1),
        "recheck_raises": (True, _MS(reads=[_row(), RuntimeError("x")]), True, 1),
        "project_false_row_present": (True, _MS({_key(): _row()}), False, 1),
        "project_false_row_gone": (True, _MS(reads=[_row(), None]), False, 1),
    }


@pytest.mark.parametrize(
    "case",
    [
        "written",
        "no_row_removed",
        "no_row_absent",
        "no_row_delete_none",
        "teardown_kept",
        "row_gone_after_write",
        "first_read_raises",
        "recheck_raises",
        "project_false_row_present",
        "project_false_row_gone",
    ],
)
def test_converge_with_the_real_lock_does_not_self_deadlock(recorders, case):
    is_writer, ms, project_result, delete_result = _exit_cases(recorders)[case]
    recorders.project_result = project_result
    recorders.delete_result = delete_result
    fn = _converge if is_writer else _teardown
    out: list[str] = []
    t = threading.Thread(target=lambda: out.append(fn(ms)), daemon=True)
    t.start()
    t.join(timeout=5)
    assert not t.is_alive(), f"{case}: converge re-entered its own non-reentrant lock"
    assert out and out[0] in ("written", "kept", "removed", "absent", "failed")


# ── handlers ────────────────────────────────────────────────────────────────


def test_on_entity_unshared_converges_each_ref_and_skips_bad_refs(monkeypatch, recorders):
    monkeypatch.setattr(config, "get_graph_store", lambda: object())
    monkeypatch.setattr(config, "get_metadata_store", lambda: _MS())
    seen: list[str] = []

    def _teardown_rec(*, user_id, proj_entity_id, target_scope="shared", ms=None):
        seen.append(proj_entity_id)
        if proj_entity_id == "s1":
            raise RuntimeError("boom")
        return "removed"

    monkeypatch.setattr(writer, "teardown_shared_entity_node", _teardown_rec)
    writer.on_entity_unshared(
        user_id=USER,
        refs=[
            {"src_entity_id": "e1", "proj_entity_id": "s1"},
            {"src_entity_id": "e2"},
            {"src_entity_id": "e3", "proj_entity_id": "s3"},
        ],
    )
    assert seen == ["s1", "s3"]


def test_on_entity_unshared_after_reshare_keeps_node(monkeypatch, recorders):
    ms = _MS({_key("s1"): _row()})
    monkeypatch.setattr(config, "get_graph_store", lambda: object())
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)
    writer.on_entity_unshared(user_id=USER, refs=[{"src_entity_id": "e1", "proj_entity_id": "s1"}])
    assert recorders.projects == [] and recorders.deletes == [] and ms.executed == []


def test_on_entity_unshared_noop_without_graph_store(monkeypatch, recorders):
    monkeypatch.setattr(config, "get_graph_store", lambda: None)
    writer.on_entity_unshared(user_id=USER, refs=[{"src_entity_id": "e1", "proj_entity_id": "s1"}])
    assert recorders.deletes == []


def test_on_document_shared_ignores_payload_name(monkeypatch, recorders):
    ms = _MS({_key("s1"): _row("New", "ORG", "e1")})
    monkeypatch.setattr(config, "get_graph_store", lambda: object())
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)
    writer.on_document_shared(
        file_path="/d.pdf",
        user_id=USER,
        entities=[
            {"src_entity_id": "e1", "proj_entity_id": "s1", "name": "Old", "entity_type": "PERSON"}
        ],
    )
    assert [(c["name"], c["entity_type"]) for c in recorders.projects] == [("New", "ORG")]


def test_on_document_shared_after_unshare_writes_nothing(monkeypatch, recorders):
    ms = _MS()
    monkeypatch.setattr(config, "get_graph_store", lambda: object())
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)
    writer.on_document_shared(
        file_path="/d.pdf",
        user_id=USER,
        entities=[{"src_entity_id": "e1", "proj_entity_id": "s1"}],
    )
    assert recorders.projects == [] and ms.executed == []
    assert recorders.deletes == [("s1", USER, "shared")]


def test_on_document_shared_keeps_tombstone_skip(monkeypatch, recorders):
    class _Tomb(_MS):
        def fetch_one(self, sql, params=None):
            if "entity_deletions" in sql:
                return {"x": 1}
            return super().fetch_one(sql, params)

    ms = _Tomb({_key("s1"): _row()})
    monkeypatch.setattr(config, "get_graph_store", lambda: object())
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)
    writer.on_document_shared(
        file_path="/d.pdf",
        user_id=USER,
        entities=[{"src_entity_id": "e1", "proj_entity_id": "s1"}],
    )
    assert recorders.projects == [] and recorders.deletes == []


# ── stamp guard ──────────────────────────────────────────────────────────────


def test_stamp_expect_name_guard_sql():
    ms = _MS()
    writer._stamp_graph_projected_at(
        "entities", "entity_id", "p", "u", ms=ms, expect_entity_type="PERSON", expect_name="A"
    )
    sql, params = ms.executed[-1]
    assert sql.endswith("AND entity_type IS NOT DISTINCT FROM %s AND name IS NOT DISTINCT FROM %s")
    assert params == ("p", "u", "PERSON", "A")

    writer._stamp_graph_projected_at(
        "entities",
        "entity_id",
        "p",
        "u",
        ms=ms,
        expect_entity_type="PERSON",
        expect_version=3,
        expect_name="A",
    )
    sql, params = ms.executed[-1]
    assert sql.endswith(
        "AND entity_type IS NOT DISTINCT FROM %s AND version = %s AND name IS NOT DISTINCT FROM %s"
    )
    assert params == ("p", "u", "PERSON", 3, "A")

    # expect_version alone now adds its own clause
    writer._stamp_graph_projected_at("entities", "entity_id", "p", "u", ms=ms, expect_version=3)
    sql, params = ms.executed[-1]
    assert sql.endswith("AND version = %s") and params == ("p", "u", 3)

    # the existing project_entity call shape is unchanged
    writer._stamp_graph_projected_at(
        "entities", "entity_id", "p", "u", ms=ms, expect_entity_type="PERSON", expect_version=3
    )
    sql, _ = ms.executed[-1]
    assert sql.endswith("AND entity_type IS NOT DISTINCT FROM %s AND version = %s")

    # VERIFY-PLAN: the source guard comes last
    writer._stamp_graph_projected_at(
        "entities",
        "entity_id",
        "p",
        "u",
        ms=ms,
        expect_entity_type="PERSON",
        expect_name="A",
        expect_published_from="src",
    )
    sql, params = ms.executed[-1]
    assert sql.endswith(
        "AND name IS NOT DISTINCT FROM %s AND published_from::text IS NOT DISTINCT FROM %s"
    )
    assert params == ("p", "u", "PERSON", "A", "src")


# ── delete_shared_entity_node ───────────────────────────────────────────────


class _CypherGS:
    def __init__(self, rows=None, *, fail=False):
        self.rows = rows if rows is not None else [{"deleted": 1}]
        self.fail = fail
        self.queries: list[tuple[str, dict]] = []

    def query(self, cypher, params=None):
        self.queries.append((cypher, params or {}))
        if self.fail:
            raise RuntimeError("falkordb down")
        return list(self.rows)


def test_delete_shared_entity_node_filters_user_and_scope(monkeypatch):
    gs = _CypherGS([{"deleted": 2}])
    monkeypatch.setattr(config, "get_graph_store", lambda: gs)
    real = projection.delete_shared_entity_node
    # `recorders` is not requested here, so the real function is in place
    n = real(proj_entity_id="p", user_id="u", target_scope="shared")
    assert n == 2
    cypher, params = gs.queries[0]
    assert "n.user_id = $uid" in cypher and "n.scope = $scope" in cypher
    assert "DETACH DELETE" in cypher
    assert params == {"pid": "p", "uid": "u", "scope": "shared"}

    with pytest.raises(ValueError):
        real(proj_entity_id="p", user_id="u", target_scope="personal")

    monkeypatch.setattr(config, "get_graph_store", lambda: _CypherGS(fail=True))
    assert real(proj_entity_id="p", user_id="u") is None
    monkeypatch.setattr(config, "get_graph_store", lambda: None)
    assert real(proj_entity_id="p", user_id="u") is None
    monkeypatch.setattr(config, "get_graph_store", lambda: _CypherGS([]))
    assert real(proj_entity_id="p", user_id="u") == 0


# ── orphan GC ────────────────────────────────────────────────────────────────


def _scan(uid, lid, *, scope=None, label="Entity", nid=None):
    row = {
        "nid": nid if nid is not None else hash((uid, lid)) & 0xFFFF,
        "uid": uid,
        "lid": lid,
        "labels": [label],
    }
    if scope is not None:
        row["scope"] = scope
    return row


class _GS:
    """Graph store: the GC scan answers ``scan_rows``; the id-based delete reports its size."""

    def __init__(self, scan_rows):
        self.scan_rows = scan_rows
        self.queries: list[tuple[str, dict]] = []

    def query(self, cypher, params=None):
        self.queries.append((cypher, params or {}))
        if "DETACH DELETE n RETURN count" in cypher:
            return [{"deleted": len((params or {}).get("rows", []))}]
        if "RETURN id(e) AS nid" in cypher:
            # A paged scan (graph/paging.py): the position serves as the id.
            paged = [{**row, "page_id": i} for i, row in enumerate(self.scan_rows)]
            return paged[params["after"] + 1 :][: params["n"]]
        return []

    def deletes(self):
        return [r for c, p in self.queries if "UNWIND $rows" in c for r in p["rows"]]


def _gc(monkeypatch, scan_rows, *, live=(), ms=None, **kw):
    ms = ms or _MS(live=live)
    gs = _GS(scan_rows)
    monkeypatch.setattr(config, "get_metadata_store", lambda: ms)
    monkeypatch.setattr(config, "get_graph_store", lambda: gs)
    return reconcile.garbage_collect_orphan_nodes(**kw), gs, ms


def _record_teardown(monkeypatch, outcome="removed"):
    calls: list[dict] = []

    def _t(*, user_id, proj_entity_id, target_scope="shared", ms=None):
        calls.append({"uid": user_id, "lid": proj_entity_id, "scope": target_scope})
        return outcome

    monkeypatch.setattr(writer, "teardown_shared_entity_node", _t)
    return calls


KEEP = [("keeper", "k0")]


def test_gc_shared_only_scans_entity_label_and_skips_personal(monkeypatch):
    calls = _record_teardown(monkeypatch)
    rows = [_scan("a", "s1", scope="shared"), _scan("a", "p1", label="Person")]
    res, gs, ms = _gc(monkeypatch, rows, live=KEEP, shared_only=True)

    scan = next(c for c, _ in gs.queries if "RETURN id(e) AS nid" in c)
    assert scan.startswith("MATCH (e:Entity)")
    assert (
        "RETURN id(e) AS nid, e.user_id AS uid" in scan
        and "e.scope AS scope, id(e) AS page_id ORDER BY id(e)" in scan
    )
    assert calls == [{"uid": "a", "lid": "s1", "scope": "shared"}]
    assert gs.deletes() == []  # no id-based delete, personal node untouched
    assert res["shared_only"] is True and res["deleted_ok"] == 1
    assert "scope IN ('shared','system')" in ms.fetch_all_calls[0]


def test_gc_keeps_a_shared_node_reshared_after_the_scan(monkeypatch, recorders):
    # the real teardown: the live read lacks s1, but the row exists when re-read
    for kw in ({"shared_only": True}, {}):
        ms = _MS({_key("s1", "a"): _row()}, live=KEEP)
        res, gs, _ = _gc(monkeypatch, [_scan("a", "s1", scope="shared")], ms=ms, **kw)
        assert res["shared_kept"] == 1 and res["deleted_ok"] == 0
        assert recorders.deletes == [] and gs.deletes() == []


def test_gc_full_pass_routes_each_orphan_group(monkeypatch):
    calls = _record_teardown(monkeypatch)
    rows = [
        _scan("a", "s1", scope="shared"),
        _scan("a", "legacy"),  # scope-less :Entity
        _scan("a", "p1", label="Person"),
    ]
    res, gs, _ = _gc(monkeypatch, rows, live=KEEP)
    assert [c["lid"] for c in calls] == ["s1"]
    assert sorted(r["lid"] for r in gs.deletes()) == ["legacy", "p1"]
    assert res["deleted_ok"] == 3

    # limit counts orphans acted on, in group order; a kept node consumes one
    calls.clear()
    _record_teardown(monkeypatch, outcome="kept")
    res, gs, _ = _gc(monkeypatch, rows, live=KEEP, limit=1)
    assert gs.deletes() == [] and res["shared_kept"] == 1 and res["deleted_ok"] == 0


def test_gc_shared_only_skips_scope_less_entity_nodes(monkeypatch):
    calls = _record_teardown(monkeypatch)
    res, gs, _ = _gc(monkeypatch, [_scan("a", "legacy")], live=KEEP, shared_only=True)
    assert calls == [] and gs.deletes() == []
    assert res["orphans_found"] == 1 and res["deleted_ok"] == 0


def test_gc_empty_live_set_guard(monkeypatch):
    _record_teardown(monkeypatch)
    rows = [_scan("a", "s1", scope="shared")]

    # full pass: empty read + non-empty graph -> refused, unscoped read
    res, gs, ms = _gc(monkeypatch, rows, live=())
    assert res["refused"] is True and gs.deletes() == []
    assert "scope" not in ms.fetch_all_calls[0]

    # shared-only: empty shared read, but the table has rows -> not refused
    calls = _record_teardown(monkeypatch)
    res, _, ms = _gc(monkeypatch, rows, ms=_MS(live=(), any_row=True), shared_only=True)
    assert res["refused"] is False and calls and res["deleted_ok"] == 1

    # shared-only: empty shared read and an empty table -> refused
    calls = _record_teardown(monkeypatch)
    res, _, _ = _gc(monkeypatch, rows, ms=_MS(live=(), any_row=False), shared_only=True)
    assert res["refused"] is True and calls == []

    # shared-only: a non-empty shared read runs no EXISTS
    _record_teardown(monkeypatch)
    _, _, ms = _gc(monkeypatch, rows, live=KEEP, shared_only=True)
    assert not any("EXISTS" in sql for sql, _ in ms.fetch_one_calls)


# ── wiring ───────────────────────────────────────────────────────────────────


def test_webhook_resolves_entity_unshared_handler():
    from models.webhook import WebhookEvent
    from routes.webhook import _resolve_handler

    assert _resolve_handler(WebhookEvent.ENTITY_UNSHARED) is writer.on_entity_unshared


class _Sched:
    def __init__(self):
        self.jobs: list[dict] = []

    def add_job(self, func, trigger=None, **kw):
        self.jobs.append({"func": func, "trigger": trigger, **kw})


def test_shared_orphan_sweep_job_registered_when_scheduler_runs(monkeypatch):
    from datetime import datetime
    from datetime import timezone

    import graph

    sched = _Sched()
    reconcile.register_shared_orphan_sweep(sched)
    (job,) = sched.jobs
    assert job["func"] is reconcile.run_shared_orphan_sweep
    assert job["trigger"] == "interval" and job["hours"] == 1
    assert job["id"] == "graph_shared_orphan_sweep" and job["misfire_grace_time"] is None
    ahead = (job["next_run_time"] - datetime.now(timezone.utc)).total_seconds()
    assert 50 < ahead <= 61

    monkeypatch.setenv("KG_SCHEDULER_ENABLED", "true")
    monkeypatch.setenv("GRAPH_MODE", "service")
    sched = _Sched()
    graph.register_scheduled_jobs(sched)
    assert "graph_shared_orphan_sweep" in {j.get("id") for j in sched.jobs}

    # a failing sweep registration does not stop the daily job
    monkeypatch.setattr(
        reconcile, "register_shared_orphan_sweep", lambda s: (_ for _ in ()).throw(RuntimeError())
    )
    sched = _Sched()
    graph.register_scheduled_jobs(sched)
    assert "graph_reconciliation" in {j.get("id") for j in sched.jobs}

    # not added when the scheduler must not run
    monkeypatch.setenv("KG_SCHEDULER_ENABLED", "false")
    sched = _Sched()
    graph.register_scheduled_jobs(sched)
    assert sched.jobs == []


def test_shared_orphan_sweep_logs_warning_only_on_removal(monkeypatch, caplog):
    def _patched(result):
        monkeypatch.setattr(reconcile, "garbage_collect_orphan_nodes", lambda **kw: result)

    # LUM-969: the item cleanup runs after the shared pass and has its own tests.
    monkeypatch.setattr("graph.evidence_cleanup.sweep_gone_items", lambda: 0)
    with caplog.at_level(logging.INFO, logger=reconcile._log.name):
        _patched({"deleted_ok": 1, "shared_kept": 0, "deleted_failed": 0})
        reconcile.run_shared_orphan_sweep()
        assert [r.levelno for r in caplog.records] == [logging.WARNING]

        caplog.clear()
        _patched({"deleted_ok": 0, "shared_kept": 1, "deleted_failed": 0})
        reconcile.run_shared_orphan_sweep()
        assert [r.levelno for r in caplog.records] == [logging.INFO]

        caplog.clear()
        _patched({"deleted_ok": 0, "shared_kept": 0, "deleted_failed": 0})
        reconcile.run_shared_orphan_sweep()
        assert caplog.records == []

        def _raise(**kw):
            raise RuntimeError("down")

        monkeypatch.setattr(reconcile, "garbage_collect_orphan_nodes", _raise)
        reconcile.run_shared_orphan_sweep()  # returns normally
