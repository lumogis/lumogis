# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A test's background "last seen" update ends while its stand-ins are in place (LUM-1148)."""

import time
import uuid

import auth
import pytest

import config


@pytest.fixture
def stores_seen_by_the_touch(mock_metadata_store):
    """Check, before the fixtures are undone, that the job ran and saw this test's store."""
    seen = []
    yield seen
    assert seen == [mock_metadata_store]


def test_a_background_touch_ends_before_the_fixtures_are_undone(
    stores_seen_by_the_touch, monkeypatch
):
    def _slow_touch(_user_id, _throttle_seconds):
        time.sleep(0.2)
        stores_seen_by_the_touch.append(config.get_metadata_store())

    # An operator's 0 would switch the update off.
    monkeypatch.setenv("USER_LAST_SEEN_THROTTLE_SECONDS", "300")
    monkeypatch.setattr("services.users.touch_last_seen", _slow_touch)

    auth._maybe_touch_last_seen(uuid.uuid4().hex)
