# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The marker rule's shared case table through Core's ``_evaluate`` (LUM-1058).

``tests/unit/fixtures/marker_rule_cases.json`` also runs through the backup
container's copy of the rule (``scripts/backup/lib/marks.sh``, see
``tests/unit/test_backup_marks.sh``). A branch changed in one copy and not the other
fails one side; a branch with no case here fails the coverage test below.
``looks_lost`` is not mirrored: it needs ``file_index`` rows the backup cannot read.
"""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path

import pytest

from services import data_folders as df

CASES_FILE = Path(__file__).resolve().parents[2] / "tests/unit/fixtures/marker_rule_cases.json"
CASES = json.loads(CASES_FILE.read_text(encoding="utf-8"))


def test_case_ids_are_unique():
    ids = [c["id"] for c in CASES]
    assert len(ids) == len(set(ids))
    assert len(CASES) >= 10


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_evaluate_when_case_from_shared_table_then_expected_status(case, tmp_path, monkeypatch):
    monkeypatch.setattr(df, "sample_existing", lambda folder, limit=0: (0, 0))
    folder_path = tmp_path / case["folder_id"]
    folder_path.mkdir()
    folder = df.DataFolder(case["folder_id"], case["folder_id"], folder_path, "")

    marker = case["marker"]
    if marker == "damaged":
        (folder_path / df.MARKER_NAME).write_text("{not json", encoding="utf-8")
    elif isinstance(marker, dict):
        (folder_path / df.MARKER_NAME).write_text(
            df._marker_text(marker["folder"], marker["mark_id"]), encoding="utf-8"
        )
    else:
        assert marker == "absent"
    if case["snapshots"]:
        snap = folder_path / "snapshots" / "20261201-030000"
        snap.mkdir(parents=True)
        (snap / "manifest.json").write_text("{}", encoding="utf-8")

    mark = None
    if case["mark"] is not None:
        mark = {"mark_id": case["mark"]["mark_id"], "path": str(folder_path)}

    plan = df._evaluate(folder, mark, reset=False)
    status = "ok" if plan.result.status == "marked_now" else plan.result.status
    assert status == case["expect"]


def test_every_refusing_branch_of_evaluate_has_a_case():
    """Tripwire: five ``return refuse(`` lines; ``looks_lost`` is the one not mirrored."""
    src = inspect.getsource(df._evaluate)
    refusals = re.findall(r'return refuse\("(\w+)"', src)
    assert len(refusals) == 5, refusals  # damaged, foreign, missing, foreign, looks_lost
    mirrored = set(refusals) - {"looks_lost"}
    assert mirrored == {"damaged", "foreign", "missing"}
    expected = {c["expect"] for c in CASES}
    for status in mirrored:
        assert status in expected, f"no case for the {status} branch"
