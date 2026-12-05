# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Live Data check against a running stack (LUM-970 Pass 2).

The producers' rules are proved against a real Postgres in
``orchestrator/tests/integration/test_integrity_postgres.py``; this checks the
deployed wiring: the migration is applied, the admin routes answer, and a full run
completes through the real Postgres advisory lock, Qdrant and the workspace mount.
Read-only: it starts runs but never applies an action.
"""

from __future__ import annotations

import time

import pytest

pytestmark = pytest.mark.integration

_KINDS = {
    "file_untracked",
    "file_missing",
    "document_no_vectors",
    "vectors_orphaned",
    "checksum_mismatch",
}


def _summary(api) -> dict:
    r = api.get("/api/v1/admin/integrity")
    assert r.status_code == 200, r.text
    return r.json()


def test_summary_lists_every_kind_and_the_schedule(api) -> None:
    body = _summary(api)
    assert set(body["open_counts"]) == _KINDS
    assert len(body["schedule"].split()) == 5


def test_full_run_completes_and_a_second_start_is_refused_while_it_runs(api) -> None:
    r = api.post("/api/v1/admin/integrity/runs", json={"mode": "full"})
    if r.status_code == 409:  # the nightly run happens to be on: wait for it
        time.sleep(5)
        r = api.post("/api/v1/admin/integrity/runs", json={"mode": "full"})
    assert r.status_code == 202, r.text
    run_id = r.json()["run_id"]
    second = api.post("/api/v1/admin/integrity/runs", json={"mode": "full"})
    # A small stack finishes a full run in milliseconds, so the second start can
    # legitimately win the race. Each outcome is checked for what it must mean
    # (LUM-1026): a refusal names the running check; an acceptance is a new run,
    # possible only because the first one had already finished.
    if second.status_code == 409:
        assert second.json() == {"error": "integrity_check_running"}, second.text
        run_ids = [run_id]
    else:
        assert second.status_code == 202, second.text
        assert second.json()["run_id"] > run_id
        run_ids = [run_id, second.json()["run_id"]]
    deadline = time.time() + 300
    while time.time() < deadline:
        last = _summary(api)["last_run"]
        if last and last["status"] != "running" and last["id"] >= run_ids[-1]:
            break
        time.sleep(2)
    else:  # pragma: no cover
        pytest.fail("the data check did not finish in five minutes")
    assert last["status"] == "done", last
    assert last["error"] is None, last
    assert last["finished_at"], last
    assert set(last["counts"]["kinds"]) == _KINDS
    assert all(isinstance(n, int) and n >= 0 for n in last["counts"]["kinds"].values())


def test_findings_list_pages_and_validates(api) -> None:
    r = api.get("/api/v1/admin/integrity/findings", params={"limit": 5})
    assert r.status_code == 200 and len(r.json()["findings"]) <= 5
    assert api.get("/api/v1/admin/integrity/findings", params={"kind": "bogus"}).status_code == 422
