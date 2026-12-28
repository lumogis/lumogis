# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``services/compose_toggle.py`` — the generic record and run (LUM-56)."""

from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from datetime import timezone

import httpx
import pytest
from tests.test_graph_toggle import FakeResponse
from tests.test_graph_toggle import FakeSettingsStore

import config
from services import compose_toggle
from services import graph_toggle
from services import web_search_toggle

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
SPEC = web_search_toggle.SPEC


@pytest.fixture(autouse=True)
def _core_started_before_now(monkeypatch):
    # CORE_STARTED_AT is the real import time; with the fixed NOW above, every
    # "in flight" check failed once the clock passed NOW (2026-12-18 12:00 UTC).
    # Tests that need Core recreated after a start set it again themselves.
    monkeypatch.setattr(graph_toggle, "CORE_STARTED_AT", NOW - timedelta(days=1))


@pytest.fixture
def store(monkeypatch):
    s = FakeSettingsStore()
    monkeypatch.setitem(config._instances, "metadata_store", s)
    return s


def test_record_round_trip_per_prefix(store):
    compose_toggle.begin_then(SPEC, "start", NOW, lambda: None)
    rec = compose_toggle.read_record(SPEC)
    assert rec.op == "start" and rec.started_at == NOW and not rec.failed()
    assert set(store.data) == set(SPEC.keys)
    # the graph's keys are independent
    assert graph_toggle.read_record().op is None


def test_begin_then_undoes_the_record_when_env_write_fails(store):
    compose_toggle.begin_then(SPEC, "start", NOW, lambda: None)
    before = dict(store.data)

    def boom():
        raise graph_toggle.Blocked("env_unwritable")

    with pytest.raises(graph_toggle.Blocked):
        compose_toggle.begin_then(SPEC, "stop", NOW + timedelta(minutes=1), boom)
    assert store.data == before


def test_in_window_and_failed(store):
    compose_toggle.begin_then(SPEC, "start", NOW, lambda: None)
    rec = compose_toggle.read_record(SPEC)
    assert rec.in_window(NOW + timedelta(minutes=34))
    assert not rec.in_window(NOW + timedelta(minutes=36))
    compose_toggle.record_failure(SPEC, "busy", NOW + timedelta(minutes=1))
    rec = compose_toggle.read_record(SPEC)
    assert rec.failed() and rec.failed_code == "busy" and not rec.in_window(NOW)


def test_in_flight_sees_graph_and_web_search_through_known_parts(store):
    assert compose_toggle.in_flight(NOW) == []
    store.data["graph_toggle_op"] = "start"
    store.data["graph_toggle_started_at"] = NOW.isoformat()
    assert compose_toggle.in_flight(NOW) == ["graph"]
    assert compose_toggle.in_flight(NOW, exclude="graph") == []
    compose_toggle.begin_then(SPEC, "start", NOW, lambda: None)
    assert compose_toggle.in_flight(NOW, exclude="graph") == ["web_search"]
    assert compose_toggle.in_flight(NOW, exclude="web_search") == ["graph"]


def test_unknown_part_cannot_build_a_spec():
    with pytest.raises(ValueError):
        compose_toggle.ToggleSpec(
            name="mystery",
            settings_prefix="mystery_toggle",
            start_path="/x/start",
            stop_path="/x/stop",
            start_window=timedelta(minutes=1),
            stop_window=timedelta(minutes=1),
            service="x",
            profile="x",
            audit_on="a",
            audit_off="b",
            failed_codes=(),
        )


def _run(monkeypatch, store, outcome):
    calls = []

    def post(path, *, json=None, timeout):
        calls.append(path)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(compose_toggle.stack_control, "post", post)
    compose_toggle.begin_then(SPEC, "start", NOW, lambda: None)
    compose_toggle.run(SPEC, "start", now=lambda: NOW + timedelta(seconds=5), _sleep=lambda s: None)
    return calls, compose_toggle.read_record(SPEC)


def test_run_posts_the_fixed_path_and_ok_records_nothing(store, monkeypatch):
    calls, rec = _run(monkeypatch, store, FakeResponse(200, {"ok": True}))
    assert calls == ["/websearch/start"] and rec.failed_at is None


def test_run_maps_busy_to_failure_code_busy(store, monkeypatch):
    _, rec = _run(monkeypatch, store, FakeResponse(200, {"ok": False, "code": "busy"}))
    assert rec.failed() and rec.failed_code == "busy"


def test_run_unknown_code_and_bad_status_are_compose_failed(store, monkeypatch):
    _, rec = _run(monkeypatch, store, FakeResponse(200, {"ok": False, "code": "novel"}))
    assert rec.failed_code == "compose_failed"
    _, rec = _run(monkeypatch, store, FakeResponse(500, None))
    assert rec.failed_code == "compose_failed"


def test_run_connection_that_ends_after_send_records_nothing(store, monkeypatch):
    _, rec = _run(monkeypatch, store, httpx.ReadError("reset"))
    assert rec.failed_at is None


def test_run_unreachable_after_retry_budget(store, monkeypatch):
    _, rec = _run(monkeypatch, store, httpx.ConnectError("refused"))
    assert rec.failed_code == "unreachable"


def test_release_has_service(tmp_path):
    compose_toggle._reset_caches_for_tests()
    yes = tmp_path / "a.yml"
    yes.write_text("services:\n  searxng:\n    profiles: [websearch]\n    image: x\n")
    no = tmp_path / "b.yml"
    no.write_text("services:\n  searxng:\n    image: x\n")
    assert compose_toggle.release_has_service("searxng", "websearch", yes) is True
    assert compose_toggle.release_has_service("searxng", "websearch", no) is False
    assert compose_toggle.release_has_service("searxng", "websearch", tmp_path / "none") is False
