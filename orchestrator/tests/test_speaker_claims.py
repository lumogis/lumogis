# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The speaker claim parser: a bad claim is "not sure", never an error (LUM-907).

VERIFY-PLAN: moved from ``tests/integration/test_speaker_store_live.py``: it needs no
backend, and ``make check-integration-hermeticity`` refuses backend-free tests there.
"""

from __future__ import annotations


def test_claims_parse_never_raises_and_keeps_only_good_ones():
    from services.speaker import claims

    assert claims.parse(None) is None and claims.parse("x") is None and claims.parse([1]) is None
    assert claims.parse({"score": 5}) is None  # out of range → "not sure"
    assert claims.parse({"ha_person": "anna"}) is None  # not person.*
    assert claims.parse({"speaker": "x" * 5000}) is None
    ok = claims.parse({"source": "voxprint", "speaker": "anna", "score": 0.91, "extra": 1})
    assert ok is not None and ok.speaker == "anna" and ok.score == 0.91
