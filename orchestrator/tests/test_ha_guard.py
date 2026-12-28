# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The Home Assistant fixture guard's own branch logic (LUM-1100).

Needs no backend, so it lives beside ``test_paperless_guard.py`` and not in
``tests/integration/``. Inside a fixture run (``scripts/test-env.sh run --with
home-assistant -- make test``) every variable the guard reads is set, so each
test sets or deletes all of them with ``monkeypatch``.
"""

from __future__ import annotations

import pytest

from tests.integration import _ha_guard as guard

_ALL = (
    guard.HA_REQUIRE_ENV,
    guard.HA_URL_ENV,
    guard.HA_TOKEN_ENV,
    guard.HA_USER_TOKEN_ENV,
    guard.FRIGATE_URL_ENV,
    guard.HA_TZ_ENV,
)


def _outcome(call) -> str:
    """ "fail", "skip" or "returned". A skip raised inside `pytest.raises(Failed)`
    would otherwise end the test as a skip, and a guard that stopped failing
    would read as a skipped test, not a red one."""
    try:
        call()
    except pytest.fail.Exception:
        return "fail"
    except pytest.skip.Exception:
        return "skip"
    return "returned"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in _ALL:
        monkeypatch.delenv(name, raising=False)


def test_g1_an_unreachable_fixture_fails_when_required(monkeypatch):
    monkeypatch.setenv(guard.HA_REQUIRE_ENV, "1")
    assert _outcome(lambda: guard.require_ha(RuntimeError("refused"))) == "fail"
    with pytest.raises(pytest.fail.Exception) as required:
        guard.require_ha(RuntimeError("refused"))
    message = str(required.value)
    assert "would report green while validating nothing" in message
    assert "may have stopped during the run" in message
    assert "scripts/test-env.sh run --with home-assistant" in message


def test_g2_an_unreachable_fixture_skips_when_not_required():
    assert _outcome(lambda: guard.require_ha(RuntimeError("refused"))) == "skip"
    with pytest.raises(pytest.skip.Exception) as skipped:
        guard.require_ha(RuntimeError("refused"))
    assert "make test-env-home-assistant" in str(skipped.value)


def test_g3_an_unset_url_skips_or_fails_with_the_requirement(monkeypatch):
    for getter in (guard.ha_url, guard.frigate_url):
        assert _outcome(getter) == "skip"
    monkeypatch.setenv(guard.HA_REQUIRE_ENV, "1")
    for getter in (guard.ha_url, guard.frigate_url):
        assert _outcome(getter) == "fail"
    monkeypatch.setenv(guard.HA_URL_ENV, "http://homeassistant:8123/")
    monkeypatch.setenv(guard.FRIGATE_URL_ENV, "http://frigate-stub:5000/")
    assert guard.ha_url() == "http://homeassistant:8123"
    assert guard.frigate_url() == "http://frigate-stub:5000"


@pytest.mark.parametrize(
    ("getter", "env"),
    [
        (guard.ha_token, guard.HA_TOKEN_ENV),
        (guard.ha_user_token, guard.HA_USER_TOKEN_ENV),
        (guard.ha_tz, guard.HA_TZ_ENV),
    ],
)
def test_g4_a_missing_credential_or_zone_is_a_wiring_failure_even_when_not_required(
    monkeypatch, getter, env
):
    assert _outcome(getter) == "fail"
    with pytest.raises(pytest.fail.Exception) as unset:
        getter()
    assert env in str(unset.value)
    monkeypatch.setenv(env, "   ")
    assert _outcome(getter) == "fail"
    monkeypatch.setenv(env, "value")
    assert getter() == "value"
