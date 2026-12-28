# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The Home Assistant fixture's skip-or-fail guard (LUM-1100, sibling of :mod:`_paperless_guard`).

Same contract as every live-backend guard here (LUM-718): with no fixture
running, skipping is correct; under
``scripts/test-env.sh run --with home-assistant``, where the fixture was just
prepared, "cannot reach Home Assistant" means the run is broken, and a skip
would report green while validating nothing.

An unset token is a different thing from an absent fixture. The script creates
both tokens at start-up and hands them over through the environment, so an
empty one means the wiring broke, which fails loudly even when the fixture is
not required. The same goes for the time zone: the shell holds the one runtime
default, so this module holds none.
"""

from __future__ import annotations

import os

import pytest

#: Set by `scripts/test-env.sh run --with home-assistant`. When "1", an
#: unreachable fixture is a hard failure rather than a skip.
HA_REQUIRE_ENV = "LUMOGIS_REQUIRE_HA_FIXTURE"
HA_URL_ENV = "LUMOGIS_TEST_HA_URL"
HA_TOKEN_ENV = "LUMOGIS_TEST_HA_TOKEN"
HA_USER_TOKEN_ENV = "LUMOGIS_TEST_HA_USER_TOKEN"
FRIGATE_URL_ENV = "LUMOGIS_TEST_FRIGATE_URL"
HA_TZ_ENV = "LUMOGIS_TEST_HA_TZ"


def ha_fixture_required() -> bool:
    return os.environ.get(HA_REQUIRE_ENV, "").strip() == "1"


def require_ha(exc_or_reason: object, *, what: str = "Home Assistant fixture") -> None:
    """Skip when the fixture is merely absent; **fail** when the run promised one."""
    if ha_fixture_required():
        pytest.fail(
            f"{HA_REQUIRE_ENV}=1 but {what} is unreachable: {exc_or_reason}. "
            "This fixture is required here: a skip would report green while "
            "validating nothing (LUM-718). It is started by "
            "`scripts/test-env.sh run --with home-assistant -- <command>`. If it "
            "answered before, Home Assistant may have stopped during the run; "
            "see the container logs the script prints.",
            pytrace=False,
        )
    pytest.skip(
        f"{what} not reachable: run `make test-env-home-assistant`, or set "
        f"{HA_REQUIRE_ENV}=1 to make this fatal: {exc_or_reason}"
    )


def _url(env: str, what: str) -> str:
    value = os.environ.get(env, "").strip().rstrip("/")
    if not value:
        require_ha(f"{env} is unset", what=what)
    return value


def ha_url() -> str:
    return _url(HA_URL_ENV, "Home Assistant fixture")


def frigate_url() -> str:
    return _url(FRIGATE_URL_ENV, "Frigate stub")


def _wired(env: str, what: str) -> str:
    value = os.environ.get(env, "").strip()
    if not value:
        pytest.fail(
            f"{env} is unset or empty. {what} is created at start-up by "
            "`scripts/test-env.sh run --with home-assistant` and passed through "
            "the environment; this means the wiring broke, not that Home "
            "Assistant is down.",
            pytrace=False,
        )
    return value


def ha_token() -> str:
    """The owner's long-lived token (setup and inspection only)."""
    return _wired(HA_TOKEN_ENV, "The owner token")


def ha_user_token() -> str:
    """The non-admin user's long-lived token: the credential code under test uses."""
    return _wired(HA_USER_TOKEN_ENV, "The user token")


def ha_tz() -> str:
    """The fixture's time zone, as the shell set it."""
    return _wired(HA_TZ_ENV, "The time zone")
