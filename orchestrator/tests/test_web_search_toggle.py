# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``services/web_search_toggle.py`` — Turn on / Turn off decisions (LUM-56)."""

from __future__ import annotations

import re
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path

import pytest
from tests.test_graph_toggle import RELEASE_HEADER
from tests.test_graph_toggle import FakeSettingsStore

import config
from services import compose_toggle
from services import graph_toggle
from services import host_env
from services import web_search_toggle as wst

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _core_started_before_now(monkeypatch):
    # CORE_STARTED_AT is the real import time; with the fixed NOW above, every
    # "in flight" check failed once the clock passed NOW (2026-12-18 12:00 UTC).
    # Tests that need Core recreated after a start set it again themselves.
    monkeypatch.setattr(graph_toggle, "CORE_STARTED_AT", NOW - timedelta(days=1))


class FakeProvider:
    def __init__(self, healthy=True):
        self._healthy = healthy

    def healthy(self):
        return self._healthy


class Install:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.env = tmp_path / ".env"
        self.compose = tmp_path / "docker-compose.yml"
        self.cfg = tmp_path / "searxng-config"
        self.store = FakeSettingsStore()
        self.audits: list = []
        self.provider = None
        self.compose.write_text(
            RELEASE_HEADER
            + "services:\n  searxng:\n    image: x\n    profiles:\n    - websearch\n",
            encoding="utf-8",
        )
        self.env.write_text("A=1\nCOMPOSE_PROFILES=stt\n", encoding="utf-8")
        monkeypatch.setattr(host_env, "ENV_PATH", self.env)
        monkeypatch.setattr(graph_toggle, "COMPOSE_PATH", self.compose)
        graph_toggle._reset_caches_for_tests()
        compose_toggle._reset_caches_for_tests()
        monkeypatch.setattr(graph_toggle, "stack_control_reachable", lambda: True)
        monkeypatch.setattr(graph_toggle, "_update_running", lambda: False)
        monkeypatch.setitem(config._instances, "metadata_store", self.store)
        monkeypatch.setenv("SEARXNG_CONFIG_DIR", str(self.cfg))
        monkeypatch.setattr(config, "get_web_search_provider", lambda: self.provider)
        monkeypatch.setattr(
            "actions.audit.write_audit", lambda entry, reverse_token=None: self.audits.append(entry)
        )

    def env_text(self) -> str:
        return self.env.read_text(encoding="utf-8")


@pytest.fixture
def install(tmp_path, monkeypatch) -> Install:
    return Install(tmp_path, monkeypatch)


def test_enable_without_confirm_writes_nothing(install):
    with pytest.raises(graph_toggle.NeedsConfirmation):
        wst.enable(confirm=False, actor="a", now=NOW)
    assert install.env_text() == "A=1\nCOMPOSE_PROFILES=stt\n"
    assert install.store.data == {}


def test_enable_writes_profile_url_and_secret_and_audits(install):
    wst.enable(confirm=True, actor="admin-1", now=NOW)
    text = install.env_text()
    assert "COMPOSE_PROFILES=stt,websearch" in text
    assert "WEB_SEARCH_SEARXNG_URL=http://searxng:8080" in text
    secret = re.search(r"WEB_SEARCH_SEARXNG_SECRET=([0-9a-f]{64})\n", text).group(1)
    assert install.store.data["web_search_toggle_op"] == "start"
    assert install.audits[-1].action_name == "web_search.turned_on"
    assert '"confirmed": true' in install.audits[-1].input_summary
    assert secret not in install.audits[-1].input_summary
    # the secret survives a second enable and a placeholder is replaced
    install.store.data.clear()
    wst.enable(confirm=True, actor="a", now=NOW + timedelta(hours=1))
    assert secret in install.env_text()
    install.env.write_text("WEB_SEARCH_SEARXNG_SECRET=change-me-in-production\n")
    install.store.data.clear()
    wst.enable(confirm=True, actor="a", now=NOW + timedelta(hours=3))
    assert re.search(r"WEB_SEARCH_SEARXNG_SECRET=[0-9a-f]{64}", install.env_text())


def test_start_window_is_35_minutes():
    assert wst.SPEC.start_window == timedelta(minutes=35)


def test_disable_removes_url_and_profile_keeps_secret(install):
    wst.enable(confirm=True, actor="a", now=NOW)
    install.provider = FakeProvider()
    wst.disable(actor="a", now=NOW + timedelta(hours=2))
    text = install.env_text()
    assert "COMPOSE_PROFILES=stt\n" in text
    assert "WEB_SEARCH_SEARXNG_URL" not in text
    assert "WEB_SEARCH_SEARXNG_SECRET=" in text
    assert install.audits[-1].action_name == "web_search.turned_off"


def test_enable_busy_while_graph_changes_touches_nothing(install):
    install.store.data["graph_toggle_op"] = "start"
    install.store.data["graph_toggle_started_at"] = NOW.isoformat()
    before = dict(install.store.data)
    with pytest.raises(graph_toggle.Busy):
        wst.enable(confirm=True, actor="a", now=NOW + timedelta(minutes=1))
    assert install.env_text() == "A=1\nCOMPOSE_PROFILES=stt\n"
    assert install.store.data == before


def test_enable_busy_while_own_record_in_window(install):
    wst.enable(confirm=True, actor="a", now=NOW)
    with pytest.raises(graph_toggle.Busy):
        wst.enable(confirm=True, actor="a", now=NOW + timedelta(minutes=1))


def test_update_running_is_checked_first(install, monkeypatch):
    monkeypatch.setattr(graph_toggle, "_update_running", lambda: True)
    monkeypatch.setattr(
        compose_toggle, "in_flight", lambda *a, **k: pytest.fail("checked before the update check")
    )
    with pytest.raises(graph_toggle.Busy):
        wst.enable(confirm=True, actor="a", now=NOW)
    assert install.store.data == {}


def test_blocks(install, monkeypatch):
    install.compose.write_text("services: {}\n")  # a checkout
    graph_toggle._reset_caches_for_tests()
    with pytest.raises(graph_toggle.Blocked) as e:
        wst.enable(confirm=True, actor="a", now=NOW)
    assert e.value.code == "checkout"
    install.compose.write_text(RELEASE_HEADER + "services:\n  core:\n    image: x\n")
    compose_toggle._reset_caches_for_tests()
    with pytest.raises(graph_toggle.Blocked) as e:
        wst.enable(confirm=True, actor="a", now=NOW)
    assert e.value.code == "compose_too_old"
    install.compose.write_text(
        RELEASE_HEADER + "services:\n  searxng:\n    image: x\n    profiles: [websearch]\n"
    )
    compose_toggle._reset_caches_for_tests()
    monkeypatch.setattr(graph_toggle, "stack_control_reachable", lambda: False)
    with pytest.raises(graph_toggle.Blocked) as e:
        wst.enable(confirm=True, actor="a", now=NOW)
    assert e.value.code == "stack_control_unreachable"
    monkeypatch.setattr(graph_toggle, "stack_control_reachable", lambda: True)
    monkeypatch.setattr(host_env, "writable", lambda path=None: False)
    with pytest.raises(graph_toggle.Blocked) as e:
        wst.enable(confirm=True, actor="a", now=NOW)
    assert e.value.code == "env_unwritable"


def test_already_on_and_off_blocks(install):
    install.provider = FakeProvider()
    with pytest.raises(graph_toggle.Blocked) as e:
        wst.enable(confirm=True, actor="a", now=NOW)
    assert e.value.code == "already_on"
    install.provider = None
    with pytest.raises(graph_toggle.Blocked) as e:
        wst.disable(actor="a", now=NOW)
    assert e.value.code == "already_off"


def test_status_states(install):
    assert wst.status(NOW)["state"] == "off"
    wst.enable(confirm=True, actor="a", now=NOW)
    st = wst.status(NOW + timedelta(minutes=1))
    assert st["state"] == "starting" and st["turn_on"]["block"] == "busy"
    install.provider = FakeProvider(True)
    assert wst.status(NOW + timedelta(minutes=1))["state"] == "on"


def test_start_window_expired_unhealthy_is_unreachable_not_on(install):
    wst.enable(confirm=True, actor="a", now=NOW)
    install.provider = FakeProvider(False)
    assert wst.status(NOW + timedelta(minutes=36))["state"] == "unreachable"


def test_unhealthy_after_core_recreated_offers_turn_off(install, monkeypatch):
    """VERIFY-PLAN: once Core was recreated the start is over; an unhealthy SearXNG inside the
    35-minute window reads as unreachable with Turn off offered, not as starting/busy."""
    monkeypatch.setattr(graph_toggle, "CORE_STARTED_AT", datetime(2026, 1, 1, tzinfo=timezone.utc))
    wst.enable(confirm=True, actor="a", now=NOW)
    install.provider = FakeProvider(False)
    st = wst.status(NOW + timedelta(minutes=1))
    assert st["state"] == "starting" and st["turn_off"]["block"] == "busy"
    monkeypatch.setattr(graph_toggle, "CORE_STARTED_AT", NOW + timedelta(minutes=2))
    st = wst.status(NOW + timedelta(minutes=3))
    assert st["state"] == "unreachable"
    assert st["turn_off"] == {"available": True, "block": None}
    assert st["turn_on"]["block"] == "already_on"
    wst.disable(actor="a", now=NOW + timedelta(minutes=4))
    assert "WEB_SEARCH_SEARXNG_URL" not in install.env_text()


def test_stop_with_url_still_held_after_recreate_is_stop_failed(install, monkeypatch):
    monkeypatch.setattr(graph_toggle, "CORE_STARTED_AT", datetime(2026, 1, 1, tzinfo=timezone.utc))
    install.provider = FakeProvider(True)
    wst.disable(actor="a", now=NOW)
    assert wst.status(NOW + timedelta(minutes=1))["state"] == "stopping"
    monkeypatch.setattr(graph_toggle, "CORE_STARTED_AT", NOW + timedelta(minutes=2))
    st = wst.status(NOW + timedelta(minutes=3))
    assert st["state"] == "stop_failed" and st["turn_off"]["available"] is True


def test_failed_start_and_stop(install):
    wst.enable(confirm=True, actor="a", now=NOW)
    compose_toggle.record_failure(wst.SPEC, "busy", NOW + timedelta(minutes=1))
    st = wst.status(NOW + timedelta(minutes=2))
    assert st["state"] == "start_failed" and st["failed_code"] == "busy"
    assert st["turn_on"]["available"] is True  # Retry


def test_config_written_follows_the_file(install):
    assert wst.status(NOW)["config_written"] is False
    install.cfg.mkdir()
    (install.cfg / "settings.yml").write_text("x")
    assert wst.status(NOW)["config_written"] is True


def test_run_posts_start_path(install, monkeypatch):
    paths = []
    from tests.test_graph_toggle import FakeResponse

    monkeypatch.setattr(
        compose_toggle.stack_control,
        "post",
        lambda path, *, json=None, timeout: paths.append(path) or FakeResponse(200, {"ok": True}),
    )
    wst.run("start")
    assert paths == ["/websearch/start"]


def test_a_finished_operation_does_not_block_the_next_one(install, monkeypatch):
    """After Core was recreated the record's window is still open, but the operation is over:
    Turn off right after Turn on works (and the reverse)."""
    monkeypatch.setattr(graph_toggle, "CORE_STARTED_AT", datetime(2026, 1, 1, tzinfo=timezone.utc))
    wst.enable(confirm=True, actor="a", now=NOW)
    with pytest.raises(graph_toggle.Busy):  # Core not recreated yet
        wst.disable(actor="a", now=NOW + timedelta(minutes=1))
    monkeypatch.setattr(graph_toggle, "CORE_STARTED_AT", NOW + timedelta(minutes=2))
    install.provider = FakeProvider(True)
    wst.disable(actor="a", now=NOW + timedelta(minutes=5))
    assert "WEB_SEARCH_SEARXNG_URL" not in install.env_text()
    assert compose_toggle.in_flight(NOW + timedelta(minutes=6)) == ["web_search"]  # the stop runs
    monkeypatch.setattr(graph_toggle, "CORE_STARTED_AT", NOW + timedelta(minutes=7))
    assert compose_toggle.in_flight(NOW + timedelta(minutes=8)) == []
