# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``services/text_cleaner_toggle.py``: Turn on / Turn off decisions (LUM-1124)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from tests.test_graph_toggle import RELEASE_HEADER
from tests.test_graph_toggle import FakeResponse
from tests.test_web_search_toggle import NOW
from tests.test_web_search_toggle import Install

import config
from services import compose_toggle
from services import graph_status
from services import graph_toggle
from services import text_cleaner_toggle as tct
from services import web_search_toggle as wst

GIB = 1024**3


class FakeCleaner:
    def __init__(self, health="ok"):
        self._health = health

    def health(self):
        return self._health


class CleanerInstall(Install):
    def __init__(self, tmp_path, monkeypatch) -> None:
        super().__init__(tmp_path, monkeypatch)
        self.cleaner = None
        self.memory = 16 * GIB
        self.compose.write_text(
            RELEASE_HEADER
            + "services:\n  lumogis-cleaner:\n    image: x\n    profiles: [cleaner]\n"
            + "  searxng:\n    image: x\n    profiles: [websearch]\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(graph_toggle, "CORE_STARTED_AT", NOW - timedelta(days=1))
        monkeypatch.setattr(config, "get_text_cleaner", lambda: self.cleaner)
        monkeypatch.setattr(graph_status, "total_memory_bytes", lambda: self.memory)


@pytest.fixture
def install(tmp_path, monkeypatch) -> CleanerInstall:
    monkeypatch.delenv("TEXT_CLEANER_URL", raising=False)
    return CleanerInstall(tmp_path, monkeypatch)


def _blocked(fn, **kw) -> str:
    with pytest.raises(graph_toggle.Blocked) as e:
        fn(actor="a", now=NOW, **kw)
    return e.value.code


def test_on_and_off_edit_only_their_own_settings(install, monkeypatch):
    install.env.write_text("A=1\nCOMPOSE_PROFILES=stt,websearch\n", encoding="utf-8")
    tct.enable(actor="admin-1", now=NOW)
    assert install.env_text() == (
        "A=1\nCOMPOSE_PROFILES=stt,websearch,cleaner\nTEXT_CLEANER_URL=http://lumogis-cleaner:8002\n"
    )
    assert install.store.data["text_cleaner_toggle_op"] == "start"
    assert install.audits[-1].action_name == "text_cleaner.turned_on"
    install.cleaner = FakeCleaner()
    monkeypatch.setattr(graph_toggle, "CORE_STARTED_AT", NOW + timedelta(minutes=1))
    tct.disable(actor="admin-1", now=NOW + timedelta(minutes=2))
    assert install.env_text() == "A=1\nCOMPOSE_PROFILES=stt,websearch\n"
    assert install.audits[-1].action_name == "text_cleaner.turned_off"


@pytest.mark.parametrize(
    ("memory", "block", "has"),
    [
        (int(13.4 * GIB), None, 13),  # a 14 GB computer, after the kernel's share
        (16 * GIB, None, 16),
        (12 * GIB, "low_memory", 12),
        (None, "memory_unknown", None),
    ],
)
def test_memory(install, memory, block, has):
    install.memory = memory
    st = tct.status(NOW)
    assert st["turn_on"] == {"available": block is None, "block": block}
    assert (st["needs_memory_gb"], st["has_memory_gb"]) == (14, has)
    if block:
        assert _blocked(tct.enable) == block
        assert "TEXT_CLEANER_URL" not in install.env_text() and install.store.data == {}


def test_turn_off_works_on_a_computer_with_too_little_memory(install):
    install.cleaner, install.memory = FakeCleaner(), 8 * GIB
    tct.disable(actor="a", now=NOW)
    assert install.store.data["text_cleaner_toggle_op"] == "stop"


def test_a_checkout_is_named_before_the_memory(install):
    install.memory = 8 * GIB
    install.compose.write_text("services: {}\n")
    graph_toggle._reset_caches_for_tests()
    assert _blocked(tct.enable) == "checkout"


def test_an_older_release_file_blocks(install):
    install.compose.write_text(RELEASE_HEADER + "services:\n  core:\n    image: x\n")
    compose_toggle._reset_caches_for_tests()
    assert _blocked(tct.enable) == "compose_too_old"


def test_already_on_and_off(install):
    assert _blocked(tct.disable) == "already_off"
    install.cleaner = FakeCleaner()
    assert _blocked(tct.enable) == "already_on"


def test_a_rejected_address_needs_attention_and_can_be_turned_off(install, monkeypatch):
    # Core builds no cleaner for an address it may not call (config.get_text_cleaner).
    monkeypatch.setenv("TEXT_CLEANER_URL", "http://lumogis-cleaner:8002")
    st = tct.status(NOW)
    assert st["state"] == "unreachable"
    assert st["turn_off"]["available"] is True
    assert tct.readiness() == "off"


def test_busy_with_every_other_part(install, monkeypatch):
    tct.enable(actor="a", now=NOW)
    later = NOW + timedelta(minutes=1)
    with pytest.raises(graph_toggle.Busy):
        tct.enable(actor="a", now=later)
    with pytest.raises(graph_toggle.Busy):
        wst.enable(confirm=True, actor="a", now=later)
    assert "text_cleaner" in compose_toggle.in_flight(later, exclude="graph")
    install.store.data.clear()
    wst.enable(confirm=True, actor="a", now=NOW)
    with pytest.raises(graph_toggle.Busy):
        tct.enable(actor="a", now=later)
    install.store.data.clear()
    monkeypatch.setattr(graph_toggle, "_update_running", lambda: True)
    with pytest.raises(graph_toggle.Busy):
        tct.enable(actor="a", now=later)


def test_loading_is_starting_with_turn_off_offered(install, monkeypatch):
    tct.enable(actor="a", now=NOW)
    install.cleaner = FakeCleaner("loading")
    during = tct.status(NOW + timedelta(minutes=1))
    assert during["state"] == "starting" and during["turn_off"]["block"] == "busy"
    recreated = NOW + timedelta(minutes=2)
    monkeypatch.setattr(graph_toggle, "CORE_STARTED_AT", recreated)
    st = tct.status(recreated + timedelta(minutes=9))
    assert st["state"] == "starting"
    assert st["turn_on"] == {"available": False, "block": "busy"}
    assert st["turn_off"] == {"available": True, "block": None}
    assert tct.status(recreated + timedelta(minutes=11))["state"] == "unreachable"
    install.cleaner = FakeCleaner("down")
    assert tct.status(recreated + timedelta(minutes=1))["state"] == "unreachable"
    install.cleaner = FakeCleaner("ok")
    assert tct.status(recreated + timedelta(minutes=1))["state"] == "on"


def test_failed_start_offers_retry(install):
    tct.enable(actor="a", now=NOW)
    compose_toggle.record_failure(tct.SPEC, "timeout", NOW + timedelta(minutes=1))
    st = tct.status(NOW + timedelta(minutes=2))
    assert (st["state"], st["failed_code"]) == ("start_failed", "timeout")
    assert st["turn_on"]["available"] is True


def test_run_asks_stack_control(install, monkeypatch):
    paths = []
    monkeypatch.setattr(
        compose_toggle.stack_control,
        "post",
        lambda path, *, json=None, timeout: paths.append(path) or FakeResponse(200, {"ok": True}),
    )
    tct.run("start")
    tct.run("stop")
    assert paths == ["/cleaner/start", "/cleaner/stop"]
