# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Unit tests for `routes/graph_admin_routes.py`.

Contract under test (a focused subset — the routes are ports of Core's
`/kg/*` endpoints which already have full coverage in
`orchestrator/tests/test_kg_settings.py` and `test_kg_admin_routes.py`):

  * GET /kg/settings returns all known knobs with default values when
    Postgres is empty.
  * POST /kg/settings is open when GRAPH_ADMIN_TOKEN is unset (dev default)
    and 403 with bad token when set.
  * GET /kg/job-status returns nulls when the metadata store is empty.
  * POST /kg/trigger-weekly returns 202 when no dedup job is running.
  * POST /kg/trigger-weekly returns 409 when a dedup job is already running.
  * GET/POST /kg/stop-entities return 410 — the list is managed by Core (LUM-952).
  * POST /kg/orphan-gc and /kg/recount-cooccurrence: dry run by default, token
    required for a destructive run, 503 without a graph store (LUM-952).
"""

from __future__ import annotations

from datetime import datetime
from datetime import timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient


def _client_with_admin() -> TestClient:
    from routes.graph_admin_routes import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


# ---------------------------------------------------------------------------
# /kg/settings
# ---------------------------------------------------------------------------


def test_kg_settings_get_returns_all_settings():
    """Empty Postgres → every known knob present, source='default'."""
    r = _client_with_admin().get("/kg/settings")
    assert r.status_code == 200
    body = r.json()
    assert "settings" in body
    keys = {s["key"] for s in body["settings"]}
    assert "entity_quality_lower" in keys
    assert "graph_edge_quality_threshold" in keys
    assert "decay_half_life_relates_to" in keys
    for s in body["settings"]:
        assert s["source"] in {"default", "db"}


def test_kg_settings_post_open_when_admin_token_unset(monkeypatch):
    """GRAPH_ADMIN_TOKEN unset → write endpoints accept any caller (dev default)."""
    monkeypatch.delenv("GRAPH_ADMIN_TOKEN", raising=False)
    r = _client_with_admin().post(
        "/kg/settings",
        json={"settings": [{"key": "entity_quality_lower", "value": "0.42"}]},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert "entity_quality_lower" in r.json()["updated"]


def test_kg_settings_post_rejects_wrong_and_non_ascii_admin_token(monkeypatch):
    monkeypatch.setenv("GRAPH_ADMIN_TOKEN", "admin-token")
    for token in (b"wrong-token", "\xe9t\xe9".encode("latin-1")):
        r = _client_with_admin().post(
            "/kg/settings",
            headers={"X-Graph-Admin-Token": token},
            json={"settings": [{"key": "entity_quality_lower", "value": "0.42"}]},
        )
        assert r.status_code == 403, token


def test_kg_settings_post_requires_admin_token_when_set(monkeypatch):
    monkeypatch.setenv("GRAPH_ADMIN_TOKEN", "admin-token")

    r1 = _client_with_admin().post(
        "/kg/settings",
        json={"settings": [{"key": "entity_quality_lower", "value": "0.42"}]},
    )
    assert r1.status_code == 403

    r2 = _client_with_admin().post(
        "/kg/settings",
        headers={"X-Graph-Admin-Token": "admin-token"},
        json={"settings": [{"key": "entity_quality_lower", "value": "0.42"}]},
    )
    assert r2.status_code == 200


def test_kg_settings_post_rejects_unknown_key(monkeypatch):
    monkeypatch.delenv("GRAPH_ADMIN_TOKEN", raising=False)
    r = _client_with_admin().post(
        "/kg/settings",
        json={"settings": [{"key": "totally_made_up_key", "value": "1"}]},
    )
    assert r.status_code == 400
    assert "unknown key" in r.json()["detail"]


def test_kg_viz_settings_are_not_known_keys(monkeypatch):
    """The graph view caps went with the view routes (LUM-960)."""
    monkeypatch.delenv("GRAPH_ADMIN_TOKEN", raising=False)
    client = _client_with_admin()
    keys = {s["key"] for s in client.get("/kg/settings").json()["settings"]}
    assert not {k for k in keys if k.startswith("graph_viz_")}
    for key in ("graph_viz_max_nodes", "graph_viz_max_edges"):
        r = client.post("/kg/settings", json={"settings": [{"key": key, "value": "5"}]})
        assert r.status_code == 400
        assert "unknown key" in r.json()["detail"]


# ---------------------------------------------------------------------------
# /kg/job-status
# ---------------------------------------------------------------------------


def test_kg_job_status_returns_nulls_when_empty():
    """Empty MetadataStore → all fields default to None / sane zeros."""
    r = _client_with_admin().get("/kg/job-status")
    assert r.status_code == 200
    body = r.json()
    assert body["reconciliation"]["last_run"] is None
    assert body["weekly_quality"]["last_run"] is None
    assert body["deduplication"]["last_run"] is None
    assert body["deduplication"]["running"] is False
    assert body["deduplication"]["last_failed"] is False


def test_kg_job_status_sums_each_members_latest_dedup_run(mock_metadata_store):
    """The finished-run read is one household-wide DISTINCT ON read (LUM-985)."""
    import datetime

    t = datetime.datetime(2026, 12, 14, 4, 0, 0)
    # fetch_one is consumed in route order: reconciliation, weekly, then the guard.
    mock_metadata_store._seed_fetch_all(
        [
            {
                "user_id": "alice",
                "finished_at": t,
                "auto_merged": 1,
                "queued_for_review": 2,
                "candidate_count": 5,
            },
            {
                "user_id": "bob",
                "finished_at": t,
                "auto_merged": 0,
                "queued_for_review": 3,
                "candidate_count": 4,
            },
        ]
    )
    body = _client_with_admin().get("/kg/job-status").json()["deduplication"]
    assert body["last_auto_merged"] == 1
    assert body["last_queued_for_review"] == 5
    assert body["last_candidate_count"] == 9
    assert body["last_run"] == t.isoformat()


def test_kg_job_status_says_when_a_run_failed(mock_metadata_store):
    mock_metadata_store.fetch_all = lambda sql, params=None: (
        [
            {
                "user_id": "alice",
                "finished_at": datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc),
                "auto_merged": None,
                "queued_for_review": None,
                "candidate_count": None,
                "error_message": "boom",
            }
        ]
        if "deduplication_runs" in sql
        else []
    )

    body = _client_with_admin().get("/kg/job-status").json()["deduplication"]

    assert body["last_failed"] is True


# ---------------------------------------------------------------------------
# /kg/trigger-weekly
# ---------------------------------------------------------------------------


def test_kg_trigger_weekly_returns_202_when_no_dedup_running(monkeypatch):
    """Empty fetch_one for in-progress check → 202 + status='started'."""
    monkeypatch.delenv("GRAPH_ADMIN_TOKEN", raising=False)
    r = _client_with_admin().post("/kg/trigger-weekly")
    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "started"


def test_kg_trigger_weekly_returns_409_when_dedup_already_running(mock_metadata_store, monkeypatch):
    """If `deduplication_runs` has an unfinished row → 409 with operator-friendly detail."""
    monkeypatch.delenv("GRAPH_ADMIN_TOKEN", raising=False)
    mock_metadata_store._seed_fetch_one({"run_id": "in-flight-uuid"})

    r = _client_with_admin().post("/kg/trigger-weekly")
    assert r.status_code == 409
    assert "already running" in r.json()["detail"]


def test_kg_trigger_weekly_guard_is_household_wide(mock_metadata_store, monkeypatch):
    monkeypatch.delenv("GRAPH_ADMIN_TOKEN", raising=False)
    _client_with_admin().post("/kg/trigger-weekly")

    guard = [
        (sql, params)
        for sql, params in mock_metadata_store.fetched
        if "deduplication_runs" in sql and "finished_at IS NULL" in sql
    ]
    assert guard, "the trigger never asked whether a run is in progress"
    sql, params = guard[0]
    assert "'default'" not in sql and "user_id" not in sql
    assert params == (6,)


def test_kg_trigger_weekly_requires_admin_token_when_set(monkeypatch):
    monkeypatch.setenv("GRAPH_ADMIN_TOKEN", "admin-token")
    r = _client_with_admin().post("/kg/trigger-weekly")
    assert r.status_code == 403


# ---------------------------------------------------------------------------
# /kg/stop-entities — managed by Core (LUM-952)
# ---------------------------------------------------------------------------


def test_stop_entities_get_is_gone_with_core_pointer():
    r = _client_with_admin().get("/kg/stop-entities")
    assert r.status_code == 410
    assert "Names Lumogis won't learn" in r.json()["detail"] and "Core" in r.json()["detail"]


def test_stop_entities_post_is_gone(monkeypatch):
    monkeypatch.delenv("GRAPH_ADMIN_TOKEN", raising=False)
    r = _client_with_admin().post("/kg/stop-entities", json={"action": "add", "phrase": "x"})
    assert r.status_code == 410


def test_stop_entities_post_still_requires_token_when_set(monkeypatch):
    monkeypatch.setenv("GRAPH_ADMIN_TOKEN", "secret")
    r = _client_with_admin().post("/kg/stop-entities", json={})
    assert r.status_code == 403


def test_graph_service_has_no_stop_list_code():
    """The graph service never filters entities; Core owns the only list."""
    import importlib.util

    import config

    assert importlib.util.find_spec("quality.entity_quality") is None
    for name in ("get_stop_entities_path", "get_stop_entity_set", "_resolve_config_file"):
        assert not hasattr(config, name), name


# ---------------------------------------------------------------------------
# POST /kg/orphan-gc and /kg/recount-cooccurrence (LUM-952)
# ---------------------------------------------------------------------------


def _spy(monkeypatch, name):
    from graph import reconcile

    import config

    calls: list[dict] = []

    def fake(*args, **kwargs):
        calls.append(kwargs)
        return {"orphans_found": 0, "deleted_ok": 0, "refused": False, "edges_changed": 0}

    monkeypatch.setattr(reconcile, name, fake)
    monkeypatch.setattr(config, "get_graph_store", lambda bank=None: object())
    return calls


def test_orphan_gc_route_defaults_to_dry_run(monkeypatch):
    monkeypatch.delenv("GRAPH_ADMIN_TOKEN", raising=False)
    calls = _spy(monkeypatch, "garbage_collect_orphan_nodes")
    r = _client_with_admin().post("/kg/orphan-gc", json={})
    assert r.status_code == 200
    assert calls == [{"limit": None, "dry_run": True, "force": False}]


def test_recount_route_defaults_to_dry_run(monkeypatch):
    monkeypatch.delenv("GRAPH_ADMIN_TOKEN", raising=False)
    calls = _spy(monkeypatch, "recount_cooccurrence")
    r = _client_with_admin().post("/kg/recount-cooccurrence", json={})
    assert r.status_code == 200
    assert calls == [{"user_id": None, "dry_run": True}]


def test_destructive_routes_refuse_without_configured_token(monkeypatch):
    monkeypatch.delenv("GRAPH_ADMIN_TOKEN", raising=False)
    for route, fn in (
        ("/kg/orphan-gc", "garbage_collect_orphan_nodes"),
        ("/kg/recount-cooccurrence", "recount_cooccurrence"),
    ):
        calls = _spy(monkeypatch, fn)
        r = _client_with_admin().post(route, json={"dry_run": False})
        assert r.status_code == 403 and "GRAPH_ADMIN_TOKEN" in r.json()["detail"]
        assert calls == []


def test_destructive_run_allowed_with_token(monkeypatch):
    monkeypatch.setenv("GRAPH_ADMIN_TOKEN", "secret")
    calls = _spy(monkeypatch, "garbage_collect_orphan_nodes")
    monkeypatch.setattr("graph.legacy_owner.adopt_default_nodes", lambda: True)
    r = _client_with_admin().post(
        "/kg/orphan-gc",
        json={"dry_run": False, "force": True, "limit": 10},
        headers={"X-Graph-Admin-Token": "secret"},
    )
    assert r.status_code == 200
    assert calls == [{"limit": 10, "dry_run": False, "force": True}]


def test_orphan_gc_deletes_nothing_while_old_data_is_moving(monkeypatch):
    """LUM-31: a node ahead of its row looks like an orphan, also to ``force``."""
    monkeypatch.setenv("GRAPH_ADMIN_TOKEN", "secret")
    calls = _spy(monkeypatch, "garbage_collect_orphan_nodes")
    monkeypatch.setattr("graph.legacy_owner.adopt_default_nodes", lambda: False)
    r = _client_with_admin().post(
        "/kg/orphan-gc",
        json={"dry_run": False, "force": True},
        headers={"X-Graph-Admin-Token": "secret"},
    )
    assert r.status_code == 409 and calls == []


def test_recount_writes_nothing_while_old_data_is_moving(monkeypatch):
    """LUM-1178: links under ``default`` must not be judged by a half-moved database."""
    monkeypatch.setenv("GRAPH_ADMIN_TOKEN", "secret")
    calls = _spy(monkeypatch, "recount_cooccurrence")
    monkeypatch.setattr("graph.legacy_owner.adopt_default_nodes", lambda: False)
    auth = {"X-Graph-Admin-Token": "secret"}
    client = _client_with_admin()
    r = client.post("/kg/recount-cooccurrence", json={"dry_run": False}, headers=auth)
    assert r.status_code == 409 and calls == []
    # A preview changes nothing, so it does not wait.
    assert client.post("/kg/recount-cooccurrence", json={}, headers=auth).status_code == 200


def test_orphan_gc_route_requires_token_when_configured(monkeypatch):
    monkeypatch.setenv("GRAPH_ADMIN_TOKEN", "secret")
    calls = _spy(monkeypatch, "garbage_collect_orphan_nodes")
    r = _client_with_admin().post("/kg/orphan-gc", json={})
    assert r.status_code == 403 and calls == []


def test_orphan_gc_route_rejects_bad_body(monkeypatch):
    monkeypatch.delenv("GRAPH_ADMIN_TOKEN", raising=False)
    _spy(monkeypatch, "garbage_collect_orphan_nodes")
    r = _client_with_admin().post("/kg/orphan-gc", json={"limit": 0})
    assert r.status_code == 422


def test_routes_return_503_without_graph_store(monkeypatch):
    import config

    monkeypatch.delenv("GRAPH_ADMIN_TOKEN", raising=False)
    monkeypatch.setattr(config, "get_graph_store", lambda bank=None: None)
    for route in ("/kg/orphan-gc", "/kg/recount-cooccurrence"):
        assert _client_with_admin().post(route, json={}).status_code == 503


def _spy_repair(monkeypatch, **result):
    from graph import merge_repair

    calls = _spy(monkeypatch, "recount_cooccurrence")  # also provides a graph store

    def fake(**kwargs):
        calls.append(kwargs)
        return {"refused": False, **result}

    monkeypatch.setattr(merge_repair, "repair_merge_links", fake)
    return calls


def test_repair_merge_links_previews_by_default_and_ignores_a_plan_then(monkeypatch):
    monkeypatch.delenv("GRAPH_ADMIN_TOKEN", raising=False)
    calls = _spy_repair(monkeypatch)
    client = _client_with_admin()
    assert client.post("/kg/repair-merge-links", json={"plan": "abc"}).status_code == 200
    assert calls == [{"plan": None, "max_items": 100}]


def test_repair_merge_links_applies_only_with_token_and_plan(monkeypatch):
    monkeypatch.delenv("GRAPH_ADMIN_TOKEN", raising=False)
    calls = _spy_repair(monkeypatch)
    client = _client_with_admin()
    apply = {"dry_run": False, "plan": "abc"}
    assert client.post("/kg/repair-merge-links", json=apply).status_code == 403

    monkeypatch.setenv("GRAPH_ADMIN_TOKEN", "secret")
    auth = {"X-Graph-Admin-Token": "secret"}
    no_plan = client.post("/kg/repair-merge-links", json={"dry_run": False}, headers=auth)
    assert no_plan.status_code == 422 and calls == []
    assert client.post("/kg/repair-merge-links", json=apply, headers=auth).status_code == 200
    assert calls == [{"plan": "abc", "max_items": 100}]


def test_repair_merge_links_answers_409_when_the_links_changed(monkeypatch):
    monkeypatch.setenv("GRAPH_ADMIN_TOKEN", "secret")
    _spy_repair(monkeypatch, refused=True)
    r = _client_with_admin().post(
        "/kg/repair-merge-links",
        json={"dry_run": False, "plan": "old"},
        headers={"X-Graph-Admin-Token": "secret"},
    )
    assert r.status_code == 409
