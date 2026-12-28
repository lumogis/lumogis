# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Shared fixtures of the Home Assistant live modules (LUM-1100, shared with LUM-908).

Lifted out of ``test_home_assistant_fixture_live`` unchanged so the house tools' live test
reads the same fixture the same way. Import the fixtures you use into the test module
(``from tests.integration._ha_fixtures import ha, ha_user  # noqa: F401``).
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from tests.integration import _ha_guard as guard

HOUSE = Path(__file__).resolve().parents[3] / "docker" / "test-env" / "house"
CALLS = "sensor.lumogis_test_off_limits_calls"
READY = "sensor.lumogis_test_night"


def _house_night():
    spec = importlib.util.spec_from_file_location("house_night", HOUSE / "house_night.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses looks its module up here
    spec.loader.exec_module(module)
    return module


def _utc_z(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _when(value: str | float) -> float:
    """A logbook `when`: ISO-8601 from the REST API, epoch seconds from the websocket."""
    if isinstance(value, (int, float)):
        return float(value)
    return datetime.fromisoformat(value).timestamp()


def _local(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, ZoneInfo(guard.ha_tz()))


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ── fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def ha() -> Iterator[httpx.Client]:
    url = guard.ha_url()
    try:
        # No header: any HTTP answer, a 401 included, means Home Assistant is up.
        httpx.get(f"{url}/api/", timeout=5)
    except httpx.HTTPError as exc:
        guard.require_ha(exc)
    with httpx.Client(base_url=url, headers=_bearer(guard.ha_token()), timeout=10) as client:
        status = client.get("/api/").status_code
        if status != 200:
            pytest.fail(f"the owner token is refused by Home Assistant (HTTP {status}): wiring bug")
        yield client


@pytest.fixture(scope="module")
def ha_user(ha) -> Iterator[httpx.Client]:
    with httpx.Client(
        base_url=guard.ha_url(), headers=_bearer(guard.ha_user_token()), timeout=10
    ) as client:
        yield client


@pytest.fixture(scope="module")
def frigate() -> Iterator[httpx.Client]:
    url = guard.frigate_url()
    try:
        httpx.get(f"{url}/api/version", timeout=5).raise_for_status()
    except httpx.HTTPError as exc:
        guard.require_ha(exc, what="Frigate stub")
    with httpx.Client(base_url=url, timeout=10) as client:
        yield client


@pytest.fixture(scope="module")
def house_night():
    return _house_night()


@pytest.fixture(scope="module")
def sensor(ha) -> dict:
    state = ha.get(f"/api/states/{READY}").json()
    assert state["state"] == "ready", state
    return state["attributes"]


@pytest.fixture(scope="module")
def night(house_night, sensor):
    """The night the fixture replayed, resolved from the same file and the sensor's window."""
    now = datetime.fromisoformat(sensor["window_end"]) + timedelta(seconds=1)
    resolved = house_night.resolve(
        house_night.load(str(HOUSE / "house-night.json")), guard.ha_tz(), now
    )
    assert resolved.date.isoformat() == sensor["night_date"]
    return resolved


@pytest.fixture
def clean_call_record(ha):
    """The record empty before and after, so whatever runs next starts clean."""

    def reset():
        resp = ha.post("/api/services/lumogis_test_night/reset_off_limits_calls", json={})
        assert resp.status_code == 200, resp.text

    reset()
    yield
    reset()
