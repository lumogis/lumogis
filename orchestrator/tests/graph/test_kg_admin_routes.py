# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Tests for the knowledge graph admin routes Lumogis Web calls (LUM-960).

Covers the root admin routes that Settings → Knowledge graph and Settings →
Names Lumogis won't learn call with Bearer:

  - GET /kg/job-status: shape, nulls, partial failure
  - POST /kg/trigger-weekly: 202 when clear, 409 while a dedup job runs
  - GET/POST /kg/stop-entities: the household stop list
  - the legacy graph page and its viz settings are gone
  - a non-finite float setting is refused

The review queue is covered by test_review_queue.py and the settings routes
by test_kg_settings.py.
"""

import unittest
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_meta_store(
    *,
    settings_rows: list[dict] | None = None,
    dedup_finished_row: dict | None = None,
    dedup_finished_rows: list[dict] | None = None,
    dedup_running_row: dict | None = None,
    raise_on: str | None = None,
):
    """Return a MagicMock MetadataStore with configurable responses.

    The dedup summary is one ``DISTINCT ON (user_id)`` read through ``fetch_all``
    (a row per member); ``dedup_finished_row`` is one member's row.
    """
    ms = MagicMock()
    finished_rows = list(dedup_finished_rows or [])
    if dedup_finished_row is not None:
        finished_rows.append({"user_id": "default", **dedup_finished_row})

    def _fetch_one(sql, *args, **kwargs):
        sql_lower = sql.lower()
        if raise_on and raise_on in sql_lower:
            raise Exception("simulated DB failure")
        if "_job_last_reconciliation" in sql:
            return next(
                (r for r in (settings_rows or []) if r.get("key") == "_job_last_reconciliation"),
                None,
            )
        if "_job_last_weekly" in sql:
            return next(
                (r for r in (settings_rows or []) if r.get("key") == "_job_last_weekly"),
                None,
            )
        if "finished_at is null" in sql_lower:
            return dedup_running_row
        return None

    def _fetch_all(sql, *args, **kwargs):
        if raise_on and raise_on in sql.lower():
            raise Exception("simulated DB failure")
        if "distinct on (user_id)" in sql.lower():
            return finished_rows
        return []

    ms.fetch_one.side_effect = _fetch_one
    ms.fetch_all.side_effect = _fetch_all
    ms.execute.return_value = None
    return ms


# ---------------------------------------------------------------------------
# 2. GET /kg/job-status — correct shape
# ---------------------------------------------------------------------------


class TestKgJobStatusShape(unittest.TestCase):
    def _call(self, meta_store):
        from routes.admin import kg_job_status

        with patch("config.get_metadata_store", return_value=meta_store):
            return kg_job_status()

    def test_all_three_job_fields_present(self):
        ms = _make_meta_store()
        result = self._call(ms)
        self.assertIn("reconciliation", result)
        self.assertIn("weekly_quality", result)
        self.assertIn("deduplication", result)
        # reconciliation sub-keys
        self.assertIn("last_run", result["reconciliation"])
        # weekly_quality sub-keys
        self.assertIn("last_run", result["weekly_quality"])
        # deduplication sub-keys
        self.assertIn("last_run", result["deduplication"])
        self.assertIn("running", result["deduplication"])
        self.assertIn("last_auto_merged", result["deduplication"])
        self.assertIn("last_queued_for_review", result["deduplication"])
        self.assertIn("last_candidate_count", result["deduplication"])


# ---------------------------------------------------------------------------
# 3. GET /kg/job-status — graceful nulls when no data
# ---------------------------------------------------------------------------


class TestKgJobStatusNulls(unittest.TestCase):
    def _call(self, meta_store):
        from routes.admin import kg_job_status

        with patch("config.get_metadata_store", return_value=meta_store):
            return kg_job_status()

    def test_all_nulls_when_no_rows(self):
        ms = _make_meta_store()
        result = self._call(ms)
        self.assertIsNone(result["reconciliation"]["last_run"])
        self.assertIsNone(result["weekly_quality"]["last_run"])
        self.assertIsNone(result["deduplication"]["last_run"])
        self.assertFalse(result["deduplication"]["running"])
        self.assertIsNone(result["deduplication"]["last_auto_merged"])

    def test_timestamps_populated_when_rows_exist(self):
        import datetime

        ts = "2026-04-15T02:00:00+00:00"
        ms = _make_meta_store(
            settings_rows=[
                {"key": "_job_last_reconciliation", "value": ts},
                {"key": "_job_last_weekly", "value": ts},
            ],
            dedup_finished_row={
                "finished_at": datetime.datetime(2026, 4, 14, 2, 0, 0),
                "auto_merged": 5,
                "queued_for_review": 2,
                "candidate_count": 12,
            },
        )
        result = self._call(ms)
        self.assertEqual(result["reconciliation"]["last_run"], ts)
        self.assertEqual(result["weekly_quality"]["last_run"], ts)
        self.assertIsNotNone(result["deduplication"]["last_run"])
        self.assertEqual(result["deduplication"]["last_auto_merged"], 5)
        self.assertEqual(result["deduplication"]["last_queued_for_review"], 2)
        self.assertEqual(result["deduplication"]["last_candidate_count"], 12)

    def test_dedup_summary_sums_each_members_latest_run(self):
        import datetime

        t = datetime.datetime(2026, 4, 14, 2, 0, 0)
        ms = _make_meta_store(
            dedup_finished_rows=[
                {
                    "user_id": "alice",
                    "finished_at": t,
                    "auto_merged": 1,
                    "queued_for_review": 2,
                    "candidate_count": 5,
                },
                {
                    "user_id": "bob",
                    "finished_at": t + datetime.timedelta(hours=1),
                    "auto_merged": 0,
                    "queued_for_review": 3,
                    "candidate_count": 4,
                },
            ]
        )
        dedup = self._call(ms)["deduplication"]
        self.assertEqual(dedup["last_run"], (t + datetime.timedelta(hours=1)).isoformat())
        self.assertEqual(dedup["last_auto_merged"], 1)
        self.assertEqual(dedup["last_queued_for_review"], 5)
        self.assertEqual(dedup["last_candidate_count"], 9)

    def test_running_true_when_in_progress_row_exists(self):
        ms = _make_meta_store(
            dedup_running_row={"run_id": "abc123"},
        )
        result = self._call(ms)
        self.assertTrue(result["deduplication"]["running"])


# ---------------------------------------------------------------------------
# 4. GET /kg/job-status — partial data when one query fails
# ---------------------------------------------------------------------------


class TestKgJobStatusPartial(unittest.TestCase):
    def test_dedup_failure_still_returns_timestamp_data(self):
        """If the deduplication_runs query fails, reconciliation/weekly still returned."""
        ts = "2026-04-15T02:00:00+00:00"

        ms = MagicMock()

        def _fetch_one(sql, *args, **kwargs):
            sql_lower = sql.lower()
            if "_job_last_reconciliation" in sql:
                return {"value": ts}
            if "_job_last_weekly" in sql:
                return {"value": ts}
            if "deduplication_runs" in sql_lower:
                raise Exception("dedup table unavailable")
            return None

        def _fetch_all(sql, *args, **kwargs):
            if "deduplication_runs" in sql.lower():
                raise Exception("dedup table unavailable")
            return []

        ms.fetch_one.side_effect = _fetch_one
        ms.fetch_all.side_effect = _fetch_all

        from routes.admin import kg_job_status

        with patch("config.get_metadata_store", return_value=ms):
            result = kg_job_status()

        # timestamps returned
        self.assertEqual(result["reconciliation"]["last_run"], ts)
        self.assertEqual(result["weekly_quality"]["last_run"], ts)
        # dedup gracefully null
        self.assertIsNone(result["deduplication"]["last_run"])
        self.assertFalse(result["deduplication"]["running"])


# ---------------------------------------------------------------------------
# 5. POST /kg/trigger-weekly — 202 when no dedup job running
# ---------------------------------------------------------------------------


class TestKgTriggerWeekly202(unittest.TestCase):
    def test_returns_202_response_dict_when_clear(self):
        ms = _make_meta_store(dedup_running_row=None)

        from fastapi import BackgroundTasks
        from routes.admin import kg_trigger_weekly

        bg = BackgroundTasks()
        with patch("config.get_metadata_store", return_value=ms):
            # The endpoint has status_code=202 on the decorator; the dict is the body.
            result = kg_trigger_weekly(bg, MagicMock())

        self.assertEqual(result["status"], "started")

    def test_background_task_is_added(self):
        ms = _make_meta_store(dedup_running_row=None)

        from fastapi import BackgroundTasks
        from routes.admin import kg_trigger_weekly

        bg = BackgroundTasks()
        with patch("config.get_metadata_store", return_value=ms):
            kg_trigger_weekly(bg, MagicMock())

        self.assertEqual(len(bg.tasks), 1)


# ---------------------------------------------------------------------------
# 6. POST /kg/trigger-weekly — 409 when dedup job is already running
# ---------------------------------------------------------------------------


class TestKgTriggerWeekly409(unittest.TestCase):
    def test_returns_409_when_dedup_running(self):
        ms = _make_meta_store(dedup_running_row={"run_id": "running-job-id"})

        from fastapi import BackgroundTasks
        from fastapi import HTTPException
        from routes.admin import kg_trigger_weekly

        bg = BackgroundTasks()
        with patch("config.get_metadata_store", return_value=ms):
            with self.assertRaises(HTTPException) as ctx:
                kg_trigger_weekly(bg, MagicMock())

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIn("deduplication", ctx.exception.detail.lower())

    def test_the_guard_is_household_wide_with_a_stale_window(self):
        ms = _make_meta_store(dedup_running_row=None)

        from fastapi import BackgroundTasks
        from routes.admin import kg_trigger_weekly

        with patch("config.get_metadata_store", return_value=ms):
            kg_trigger_weekly(BackgroundTasks(), MagicMock())

        sql, params = ms.fetch_one.call_args.args
        self.assertIn("finished_at IS NULL", sql)
        self.assertNotIn("'default'", sql)
        self.assertNotIn("user_id", sql)
        self.assertEqual(params, (6,))

    def test_no_background_task_added_on_409(self):
        ms = _make_meta_store(dedup_running_row={"run_id": "running-job-id"})

        from fastapi import BackgroundTasks
        from routes.admin import kg_trigger_weekly

        bg = BackgroundTasks()
        with patch("config.get_metadata_store", return_value=ms):
            try:
                kg_trigger_weekly(bg, MagicMock())
            except Exception:
                pass

        self.assertEqual(len(bg.tasks), 0)


# ---------------------------------------------------------------------------
# 7. POST /kg/trigger-weekly with the separate graph service (GRAPH_MODE=service)
# ---------------------------------------------------------------------------

_ADMIN_TOKEN = "graph-admin-secret"
_UNAVAILABLE = {
    "code": "graph_unavailable",
    "message": "The knowledge graph isn't answering. Check that it is running and try again.",
}


def _trigger(mode="service", answer=202, user_token="Bearer anna-token"):
    """POST the route; ``answer`` is the graph service's status or a raised error.

    Returns ``(response, posted, core_job)``.
    """
    import httpx
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routes.admin import router

    app = FastAPI()
    app.include_router(router)

    def _post(url, **kwargs):
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, request=httpx.Request("POST", url))

    with (
        patch("config.get_graph_mode", return_value=mode),
        patch("config.get_kg_service_url", return_value="http://lumogis-graph:8001"),
        patch("config.get_metadata_store", return_value=_make_meta_store()),
        patch("routes.admin.httpx.post", side_effect=_post) as posted,
        patch("services.edge_quality.run_weekly_quality_job") as core_job,
    ):
        resp = TestClient(app).post("/kg/trigger-weekly", headers={"Authorization": user_token})
    return resp, posted, core_job


@pytest.mark.parametrize("admin_token", [_ADMIN_TOKEN, ""])
def test_service_mode_asks_the_graph_service_and_core_starts_nothing(monkeypatch, admin_token):
    monkeypatch.setenv("GRAPH_ADMIN_TOKEN", admin_token)

    resp, posted, core_job = _trigger()

    assert resp.status_code == 202
    assert resp.json() == {
        "status": "started",
        "message": "Weekly KG quality job started in background.",
    }
    headers = {"Authorization": "Bearer anna-token"}
    if admin_token:
        headers["X-Graph-Admin-Token"] = admin_token
    posted.assert_called_once_with(
        "http://lumogis-graph:8001/kg/trigger-weekly",
        headers=headers,
        timeout=10.0,
        follow_redirects=False,
    )
    core_job.assert_not_called()


@pytest.mark.parametrize("mode", ["disabled", "inprocess"])
def test_other_modes_run_in_core_and_send_nothing(mode):
    resp, posted, core_job = _trigger(mode)

    assert resp.status_code == 202
    posted.assert_not_called()
    core_job.assert_called_once_with()


def test_service_mode_passes_on_already_running():
    resp, _, core_job = _trigger(answer=409)

    assert resp.status_code == 409
    assert "already running" in resp.json()["detail"]
    core_job.assert_not_called()


def _httpx_errors():
    import httpx

    return [
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("refused"),
        httpx.InvalidURL("bad address"),
        # httpx names the offending header value in this one.
        httpx.LocalProtocolError(f"Illegal header value b'{_ADMIN_TOKEN}'"),
    ]


@pytest.mark.parametrize("answer", [200, 302, 403, 500, *_httpx_errors()], ids=repr)
def test_service_mode_says_when_the_graph_service_did_not_start_it(monkeypatch, caplog, answer):
    monkeypatch.setenv("GRAPH_ADMIN_TOKEN", _ADMIN_TOKEN)

    resp, _, core_job = _trigger(answer=answer)

    assert resp.status_code == 503
    assert resp.json()["detail"] == _UNAVAILABLE
    core_job.assert_not_called()
    assert "did not start" in caplog.text
    assert _ADMIN_TOKEN not in caplog.text and "anna-token" not in caplog.text


def test_a_member_cannot_start_the_check():
    member = MagicMock(is_authenticated=True, role="user", user_id="ben")
    with (
        patch("authz.auth_enabled", return_value=True),
        patch("authz.get_user", return_value=member),
    ):
        resp, posted, core_job = _trigger()

    assert resp.status_code == 403
    posted.assert_not_called()
    core_job.assert_not_called()


# ---------------------------------------------------------------------------
# Pass 4 — Stop entity list endpoints
# ---------------------------------------------------------------------------
#
# Pass 4 Settings tab API:
#   GET /kg/settings, POST /kg/settings, DELETE /kg/settings/{key}
#   are fully covered by: orchestrator/tests/test_kg_settings.py
#
#   GET /kg/stop-entities, POST /kg/stop-entities — covered below.


class TestStopEntitiesGet(unittest.TestCase):
    """GET /kg/stop-entities"""

    def _call(self, path_exists=True, file_content=None, read_raises=None):
        from unittest.mock import patch

        from routes.admin import kg_stop_entities_get

        fake_path = "/fake/stop_entities.txt"
        with patch("config.get_stop_entities_path", return_value=fake_path):
            if not path_exists:
                with patch("routes.admin._read_stop_entity_file", side_effect=FileNotFoundError()):
                    return kg_stop_entities_get()
            elif read_raises:
                with patch("routes.admin._read_stop_entity_file", side_effect=read_raises):
                    return kg_stop_entities_get()
            else:
                lines = file_content or []
                with patch("routes.admin._read_stop_entity_file", return_value=lines):
                    return kg_stop_entities_get()

    def test_correct_shape(self):
        result = self._call(file_content=["the meeting", "this project", "a call"])
        self.assertIn("phrases", result)
        self.assertIn("count", result)
        self.assertIn("source_path", result)
        self.assertEqual(result["count"], 3)
        self.assertEqual(len(result["phrases"]), 3)

    def test_phrases_sorted_alphabetically(self):
        result = self._call(file_content=["zebra", "apple", "mango"])
        self.assertEqual(result["phrases"], ["apple", "mango", "zebra"])

    def test_empty_list_when_file_missing(self):
        result = self._call(path_exists=False)
        self.assertEqual(result["phrases"], [])
        self.assertEqual(result["count"], 0)

    def test_500_when_file_unreadable(self):
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as ctx:
            self._call(read_raises=OSError("permission denied"))
        self.assertEqual(ctx.exception.status_code, 500)


class TestStopEntitiesPost(unittest.TestCase):
    """POST /kg/stop-entities"""

    def _add(self, phrase, existing=None):
        return self._call("add", phrase, existing or [])

    def _remove(self, phrase, existing=None):
        return self._call("remove", phrase, existing or ["the meeting", "this project"])

    def _call(self, action, phrase, existing_lines):
        from fastapi import HTTPException
        from routes.admin import StopEntityRequest
        from routes.admin import kg_stop_entities_post

        fake_path = "/fake/stop_entities.txt"
        body = StopEntityRequest(action=action, phrase=phrase)

        with (
            patch("config.get_stop_entities_path", return_value=fake_path),
            patch("routes.admin._read_stop_entity_file", return_value=list(existing_lines)),
            patch("routes.admin._write_stop_entity_file_atomic") as mock_write,
            patch("config.invalidate_settings_cache"),
        ):
            try:
                result = kg_stop_entities_post(body)
                return result, mock_write
            except HTTPException:
                raise

    def test_add_success_returns_new_count(self):
        result, mock_write = self._add("new phrase", existing=["the meeting"])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["count"], 2)
        mock_write.assert_called_once()

    def test_add_duplicate_returns_400(self):
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as ctx:
            self._add("the meeting", existing=["the meeting", "this project"])
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("already in list", ctx.exception.detail)

    def test_remove_success_returns_new_count(self):
        result, mock_write = self._remove("the meeting")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["count"], 1)
        mock_write.assert_called_once()

    def test_remove_not_found_returns_400(self):
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as ctx:
            self._remove("nonexistent phrase")
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("not found", ctx.exception.detail)

    def test_invalid_action_returns_400(self):
        from fastapi import HTTPException
        from routes.admin import StopEntityRequest
        from routes.admin import kg_stop_entities_post

        body = StopEntityRequest(action="delete", phrase="something")
        fake_path = "/fake/stop_entities.txt"
        with patch("config.get_stop_entities_path", return_value=fake_path):
            with self.assertRaises(HTTPException) as ctx:
                kg_stop_entities_post(body)
        self.assertEqual(ctx.exception.status_code, 400)

    def test_phrase_too_long_returns_400(self):
        from fastapi import HTTPException
        from routes.admin import StopEntityRequest
        from routes.admin import kg_stop_entities_post

        body = StopEntityRequest(action="add", phrase="x" * 201)
        fake_path = "/fake/stop_entities.txt"
        with patch("config.get_stop_entities_path", return_value=fake_path):
            with self.assertRaises(HTTPException) as ctx:
                kg_stop_entities_post(body)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("200", ctx.exception.detail)

    def test_write_is_atomic(self):
        """Verify _write_stop_entity_file_atomic uses a temp file then os.replace."""
        import os as _os
        import tempfile as _tempfile

        fake_dir = "/tmp/lumogis_test_stop_entities"
        _os.makedirs(fake_dir, exist_ok=True)
        target = _os.path.join(fake_dir, "stop_entities.txt")

        from routes.admin import _write_stop_entity_file_atomic

        # Patch tempfile.mkstemp and os.replace to verify the atomic pattern
        written_files = []

        original_mkstemp = _tempfile.mkstemp
        original_replace = _os.replace

        def fake_mkstemp(dir, prefix, suffix):
            fd, tmp = original_mkstemp(dir=dir, prefix=prefix, suffix=suffix)
            written_files.append(("mkstemp", tmp))
            return fd, tmp

        def fake_replace(src, dst):
            written_files.append(("replace", src, dst))
            original_replace(src, dst)

        with (
            patch("tempfile.mkstemp", side_effect=fake_mkstemp),
            patch("os.replace", side_effect=fake_replace),
        ):
            _write_stop_entity_file_atomic(target, ["phrase one", "phrase two"])

        # mkstemp was called first, then os.replace
        ops = [w[0] for w in written_files]
        self.assertIn("mkstemp", ops)
        self.assertIn("replace", ops)
        mkstemp_idx = ops.index("mkstemp")
        replace_idx = ops.index("replace")
        self.assertLess(mkstemp_idx, replace_idx, "mkstemp must precede os.replace")

        # Destination must be the target path
        replace_op = next(w for w in written_files if w[0] == "replace")
        self.assertEqual(replace_op[2], target)

        # Cleanup
        try:
            _os.unlink(target)
            _os.rmdir(fake_dir)
        except OSError:
            pass


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# LUM-960 — retired routes, viz settings, non-finite floats
# ---------------------------------------------------------------------------


@pytest.fixture
def app_client():
    import main
    from fastapi.testclient import TestClient

    with TestClient(main.app) as c:
        yield c


_RETIRED_PATHS = (
    "/graph/mgm",
    "/graph/assets/{name}",
    "/api/v1/kg/entities/{entity_id}/related",
)


def test_legacy_graph_page_routes_are_gone(app_client):
    import main
    from tests._route_walk import _iter_api_routes

    assert app_client.get("/graph/mgm").status_code == 404
    assert app_client.get("/graph/assets/alpine-3.14.8.min.js").status_code == 404
    related = "/api/v1/kg/entities/00000000-0000-4000-8000-000000000000/related"
    assert app_client.get(related).status_code == 404
    # /graph/health stays (the dashboard uses it).
    assert app_client.get("/graph/health").status_code != 404

    # /graph/assets/{name} was include_in_schema=False, so only the route table
    # (or an HTTP probe) can see it.
    paths = {r.path for r in _iter_api_routes(main.app)}
    assert "/graph/health" in paths  # the walker lists routes at all
    for retired in _RETIRED_PATHS:
        assert retired not in paths, retired


def test_viz_settings_are_not_known_keys(app_client):
    resp = app_client.post(
        "/kg/settings",
        json={"settings": [{"key": "graph_viz_max_nodes", "value": "10"}]},
    )
    assert resp.status_code == 400
    assert "unknown" in str(resp.json()["detail"]).lower()

    listed = app_client.get("/kg/settings")
    assert listed.status_code == 200
    keys = {row["key"] for row in listed.json()["settings"]}
    assert not {k for k in keys if k.startswith("graph_viz_")}


@pytest.mark.parametrize("raw", ["nan", "inf", "-inf"])
def test_non_finite_float_setting_rejected(raw):
    from fastapi import HTTPException
    from routes.admin import _cast_setting_value

    with pytest.raises(HTTPException) as ctx:
        _cast_setting_value("entity_quality_lower", raw)
    assert ctx.value.status_code == 400
    assert _cast_setting_value("entity_quality_lower", "0.4") == 0.4
