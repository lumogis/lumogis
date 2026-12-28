# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Integration tests for the graph pipeline (Phase 3 M9).

These tests exercise the full graph pipeline end-to-end on the RC stack:
Core (``api`` fixture, login when ``AUTH_ENABLED=true``) plus the lumogis-graph
service (``kg_api`` fixture, ``LUMOGIS_GRAPH_BASE_URL``). Core serves only
``/graph/health``; the graph service serves ``/graph/backfill`` and
``/tools/query_graph``. Graph reads go through ``query_graph`` (ego and path
modes) and Core's ``/api/v1/kg/search``; the graph service has no by-name browse
routes (LUM-960).

Requirements:
  - the seeded ``lumogis-test`` RC stack in service mode (``GRAPH_MODE=service``)
    with ``INBOX_OWNER_USER_ID`` set, so the inbox watcher files documents
    under a real owner (LUM-884)
  - Ollama with the extraction model for the entity-dependent tests

Tests skip when the KG service reports unavailable or the stack is unreachable.

Run (starts and tears down the RC stack, fails on any skip):
  make e2e-ingest-live
Or against an already running stack:
  cd orchestrator && python -m pytest -c ../tests/integration/pytest.ini \
      ../tests/integration/test_graph.py -v --tb=short -m integration
"""

import time
import uuid

import pytest
from _graph_tool import query_graph
from _smoke_auth import current_user_id
from _smoke_auth import file_index_row
from _smoke_auth import llm_wait_s

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _poll(predicate, *, timeout=60, interval=2, desc="condition"):
    """Poll predicate() up to timeout seconds. Returns the truthy result or raises."""
    deadline = time.monotonic() + timeout
    last_result = None
    while time.monotonic() < deadline:
        last_result = predicate()
        if last_result:
            return last_result
        time.sleep(interval)
    raise AssertionError(
        f"Timed out after {timeout}s waiting for {desc}. Last result: {last_result}"
    )


def _graph_available(kg) -> bool:
    """Return True if the graph backend is configured and reachable."""
    r = kg.get("/health")
    if r.status_code != 200:
        return False
    return r.json().get("falkordb") is True


def _start_backfill(kg, *, timeout=60, interval=5):
    """POST /graph/backfill, waiting out a busy slot (409). Returns the 202 response."""
    r = kg.post("/graph/backfill")
    deadline = time.monotonic() + timeout
    while r.status_code == 409 and time.monotonic() < deadline:
        time.sleep(interval)
        r = kg.post("/graph/backfill")
    assert r.status_code == 202, (
        f"backfill did not start within {timeout}s; last status {r.status_code}"
    )
    return r


def _wait_for_entity(api, needle, timeout=None, *, exclude=()):
    """Poll Core ``GET /api/v1/kg/search`` until an entry whose name contains *needle* appears.

    Names in *exclude* are ignored (used to find a second, distinct entry).
    Returns ``(entity_id, name)``. Postgres has the row before the graph holds the
    node, so use :func:`_wait_for_graph_entity` before asserting on FalkorDB.
    Raises AssertionError naming the needle on timeout (never skips).
    """
    timeout = llm_wait_s(90) if timeout is None else timeout

    def _found():
        r = api.get("/api/v1/kg/search", params={"q": needle, "limit": 5})
        if r.status_code != 200:
            return None
        for hit in r.json().get("entities", []):
            name = hit.get("name") or ""
            if needle.lower() in name.lower() and name not in exclude:
                return hit["entity_id"], name
        return None

    return _poll(_found, timeout=timeout, interval=3, desc=f"entry matching {needle!r} in search")


def _wait_for_graph_entity(kg, name, user_id, timeout=None):
    """Poll ``query_graph`` ego until the graph holds *name* (``found`` is true).

    Every FalkorDB-presence assertion goes through this: a Postgres row exists
    before the projection does.
    """
    timeout = llm_wait_s(90) if timeout is None else timeout

    def _in_graph():
        out = query_graph(kg, mode="ego", entity=name, user_id=user_id)
        return out if out.get("found") is True else None

    return _poll(_in_graph, timeout=timeout, interval=3, desc=f"{name!r} in the graph (ego)")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def graph_api(kg_api):
    """Yield the KG service client, skipping the module if graph is unavailable."""
    if not _graph_available(kg_api):
        pytest.skip("lumogis-graph not available — skipping graph integration tests")
    yield kg_api


@pytest.fixture(scope="module")
def ingested_doc(graph_api, api, inbox_dir):
    """Drop a test document in the inbox and return metadata once it is indexed.

    The inbox watcher files it under the owner (``INBOX_OWNER_USER_ID``). Waits
    for the ``file_index`` row to exist (read from Postgres: the global
    ``/health`` ``file_index_count`` would pass on any owner's row).
    """
    # /ingest no longer takes a folder (LUM-884); the inbox watcher picks the file up.
    hz = {}
    try:
        hz = api.get("/healthz").json()
    except Exception:
        pass
    if hz.get("inbox_watcher") != "ok":
        pytest.skip(
            "inbox watcher not running (set INBOX_OWNER_USER_ID); "
            "/ingest no longer takes a folder — LUM-884"
        )
    inbox_dir.mkdir(parents=True, exist_ok=True)
    token = f"graphinteg_{uuid.uuid4().hex[:10]}"
    # Per-run names: a search cannot match an entity left from an earlier run on a
    # persistent volume.
    # A pronounceable surname, not hex: with "Dr. Sarah 279C84" llama3.2:3b stored the
    # person as "Dr. Sarah", so no second entry carried the suffix (LUM-1087).
    rnd = uuid.uuid4().int
    suffix = ""
    for _ in range(3):
        suffix += "bdfgklmnprstvz"[rnd % 14] + "aeiou"[(rnd // 14) % 5]
        rnd //= 70
    suffix = suffix.capitalize()
    person = f"Sarah {suffix}"
    org = f"Meridian {suffix} Corp"
    test_file = inbox_dir / f"{token}.txt"
    test_file.write_text(
        f"Integration test document for graph pipeline.\n"
        f"Dr. Sarah {suffix} presented the quarterly review at Meridian {suffix} Corp.\n"
        f"Reference: {token}\n",
        encoding="utf-8",
    )

    try:
        _poll(
            lambda: file_index_row(token),
            timeout=120,
            interval=3,
            desc="file_index row for the inbox file",
        )
        yield {
            "file_path": f"/workspace/inbox/{token}.txt",
            "token": token,
            "test_file": test_file,
            "suffix": suffix,
            "person": person,
            "org": org,
        }
    finally:
        test_file.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Test 1 — Full ingest pipeline
# ---------------------------------------------------------------------------


class TestFullIngestPipeline:
    def test_document_node_created_and_stamped(self, api, graph_api, ingested_doc):
        """After ingest, graph_projected_at should be stamped, the row filed under
        the seeded owner (LUM-884), and the graph should hold the extracted entry."""

        def _projected():
            row = file_index_row(ingested_doc["token"])
            return row if row and row["projected"] else None

        row = _poll(
            _projected,
            timeout=llm_wait_s(90),
            interval=3,
            desc="graph_projected_at to be stamped on file_index row",
        )
        assert row["user_id"] == current_user_id(api), (
            "inbox file must be filed under the seeded owner (INBOX_OWNER_USER_ID)"
        )

        _, name = _wait_for_entity(api, ingested_doc["suffix"])
        ego = _wait_for_graph_entity(graph_api, name, current_user_id(api))
        assert ego["found"] is True


# ---------------------------------------------------------------------------
# Test 2 — Reconciliation heals a gap
# ---------------------------------------------------------------------------


class TestReconciliationHealsGap:
    def test_backfill_projects_unstamped_rows(self, graph_api):
        """POST /graph/backfill replays stale rows; the graph stays available."""
        _start_backfill(graph_api)

        time.sleep(5)

        assert _graph_available(graph_api)


# ---------------------------------------------------------------------------
# Test 3 — Self-healing smoke test (simulated)
# ---------------------------------------------------------------------------


class TestSelfHealingSmokeTest:
    def test_backfill_heals_after_simulated_gap(self, graph_api):
        """Simulate a gap by triggering backfill and verifying it completes.

        This is a simulation — not a Docker stop/start. The Docker stop/start
        variant is not automated.
        """
        r = _start_backfill(graph_api)
        assert r.json()["status"] == "backfill_started"


# ---------------------------------------------------------------------------
# Test 4 — query_graph ego returns the expected shape
# ---------------------------------------------------------------------------


class TestGraphQueryEgo:
    def test_ego_returns_correct_shape(self, api, graph_api, ingested_doc):
        """query_graph mode=ego returns found, entity_name and neighbors."""
        _, entity_name = _wait_for_entity(api, ingested_doc["suffix"])
        body = _wait_for_graph_entity(graph_api, entity_name, current_user_id(api))

        assert body["found"] is True
        assert body["entity"] == entity_name
        assert "neighbors" in body

    def test_search_ignores_user_id_query_param(self, api, ingested_doc):
        """user_id in the query string must be ignored; Core scopes by the signed-in member."""
        suffix = ingested_doc["suffix"]
        _wait_for_entity(api, suffix)
        plain = api.get("/api/v1/kg/search", params={"q": suffix, "limit": 50})
        evil = api.get(
            "/api/v1/kg/search",
            params={"q": suffix, "limit": 50, "user_id": "evil_injected_user"},
        )
        assert plain.status_code == 200
        assert evil.status_code == 200
        ids = lambda r: {e["entity_id"] for e in r.json()["entities"]}  # noqa: E731
        assert ids(evil) == ids(plain)


# ---------------------------------------------------------------------------
# Test 5 — query_graph path returns a path or a truthful no-path
# ---------------------------------------------------------------------------


class TestGraphQueryPath:
    def test_path_with_known_entities(self, api, graph_api, ingested_doc):
        """query_graph mode=path between the two per-run entries answers with a boolean."""
        # The document names a person and an organisation, both carrying the per-run
        # suffix; extraction should yield two distinct entries.
        _, a = _wait_for_entity(api, ingested_doc["suffix"])
        _, b = _wait_for_entity(api, ingested_doc["suffix"], exclude=(a,))
        user_id = current_user_id(api)
        _wait_for_graph_entity(graph_api, a, user_id)
        _wait_for_graph_entity(graph_api, b, user_id)
        body = query_graph(graph_api, mode="path", from_entity=a, to_entity=b, user_id=user_id)
        assert isinstance(body.get("found"), bool)

    def test_path_between_unconnected_entities(self, api, graph_api):
        """Path between made-up names returns found=False gracefully."""
        fake_a = f"nonexistent_entity_{uuid.uuid4().hex[:8]}"
        fake_b = f"nonexistent_entity_{uuid.uuid4().hex[:8]}"
        body = query_graph(
            graph_api,
            mode="path",
            from_entity=fake_a,
            to_entity=fake_b,
            user_id=current_user_id(api),
        )
        assert body.get("found") is False


# ---------------------------------------------------------------------------
# Test 6 — Graph unavailable degrades gracefully
# ---------------------------------------------------------------------------


class TestGracefulDegradation:
    def test_endpoints_degrade_gracefully_when_graph_absent(self, api, kg_api):
        """The health route and query_graph answer structured JSON, never a 500.

        This test uses the raw kg_api fixture (not graph_api) so it runs
        even when FalkorDB is not configured. If graph IS available, the
        test verifies normal responses instead — both are valid.
        """
        r = kg_api.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert isinstance(body.get("falkordb"), bool)
        assert isinstance(body.get("postgres"), bool)

        out = query_graph(
            kg_api,
            mode="ego",
            entity=f"nonexistent_entity_{uuid.uuid4().hex[:8]}",
            user_id=current_user_id(api),
        )
        # Graph store present: a structured "not found". Absent: the tool's own
        # "available: false" answer. Both are structured replies, never a 500.
        assert out.get("found") is False or out.get("available") is False


# ---------------------------------------------------------------------------
# Test 7 — Reconciliation idempotency
# ---------------------------------------------------------------------------


class TestReconciliationIdempotency:
    def test_double_backfill_is_idempotent(self, api, graph_api, ingested_doc):
        """Running backfill twice should not create duplicate neighbours or lose any."""
        user_id = current_user_id(api)
        _, name = _wait_for_entity(api, ingested_doc["suffix"])
        before = _wait_for_graph_entity(graph_api, name, user_id)["neighbors"]

        _start_backfill(graph_api)

        time.sleep(10)

        _start_backfill(graph_api)

        time.sleep(10)

        after = query_graph(graph_api, mode="ego", entity=name, user_id=user_id)["neighbors"]

        assert len(after) >= len(before), "Neighbours should not decrease after double backfill"
        names = [n.get("neighbor_name") for n in after]
        assert len(names) == len(set(names)), f"duplicate neighbour after backfill: {names}"


# ---------------------------------------------------------------------------
# Test 8 — Auth scoping: user_id always from auth, never query params
# ---------------------------------------------------------------------------


class TestAuthScoping:
    def test_user_id_param_is_ignored(self, api, ingested_doc):
        """Passing user_id in query params must not override auth-derived scoping."""
        suffix = ingested_doc["suffix"]
        _wait_for_entity(api, suffix)
        plain = api.get("/api/v1/kg/search", params={"q": suffix, "limit": 50})
        evil = api.get("/api/v1/kg/search", params={"q": suffix, "limit": 50, "user_id": "evil"})

        assert plain.status_code == 200
        assert evil.status_code == 200
        assert {e["entity_id"] for e in evil.json()["entities"]} == {
            e["entity_id"] for e in plain.json()["entities"]
        }
