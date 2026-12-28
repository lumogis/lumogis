# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The re-score script judges a logged row as the decision itself would (LUM-1111)."""

from __future__ import annotations

import pytest
from scripts.speaker_identity_rescore import Thresholds
from scripts.speaker_identity_rescore import passes
from scripts.speaker_identity_rescore import tally

ROW = {
    "reason": "identified", "score": 0.78, "runner_up": 0.41, "speech_seconds": 2.6,
    "phone_area_match": True, "phone_distance_m": 1.8, "test_run": False, "review": "me",
}  # fmt: skip


@pytest.mark.parametrize(
    ("change", "ok"),
    [
        ({}, True),
        ({"score": 0.6, "runner_up": 0.5}, True),
        ({"score": 0.59}, False),
        ({"runner_up": 0.69}, False),
        ({"runner_up": None}, True),
        ({"speech_seconds": 1.9}, False),
        ({"phone_area_match": False}, False),
        ({"phone_area_match": None}, False),
        ({"phone_distance_m": 4.1}, False),
        ({"phone_distance_m": None}, False),
    ],
)
def test_the_shipped_thresholds(change, ok):
    assert passes({**ROW, **change}, Thresholds()) is ok


def test_counts_by_verdict_without_earlier_failures_and_recordings():
    rows = [
        ROW,
        {**ROW, "review": "not_me", "score": 0.62},
        {**ROW, "review": None},
        {**ROW, "reason": "voiceprint_changed"},
        {**ROW, "test_run": True},
    ]
    assert tally(rows, Thresholds()) == {"me": 1, "not_me": 1, "unreviewed": 1}
    assert tally(rows, Thresholds(score=0.7)) == {"me": 1, "unreviewed": 1}
