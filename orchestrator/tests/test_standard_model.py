# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Which local model a home uses as standard: the decision, the button and the notice."""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient
from tests._standard_model_support import GEMMA_TAG
from tests._standard_model_support import GIB
from tests._standard_model_support import SMALL_TAG
from tests._standard_model_support import Store
from tests._standard_model_support import computer
from tests._standard_model_support import ollama
from tests._standard_model_support import record
from tests._standard_model_support import set_choice
from tests._standard_model_support import use_store

import config
from services import ollama_model_install
from services import standard_model

GEMMA = standard_model.GEMMA
SMALL = standard_model.SMALL
EMBEDDER = "nomic-embed-text"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for var in ("OLLAMA_EXTRA_MODELS", "EMBEDDING_MODEL", "LUMOGIS_FF_TEMPORAL_KG"):
        monkeypatch.delenv(var, raising=False)
    computer(monkeypatch)
    ollama(monkeypatch)


@pytest.fixture
def audit(monkeypatch):
    rows = []
    monkeypatch.setattr("actions.audit.write_audit", rows.append)
    return rows


def _chat_downloads() -> list[str]:
    return [name for role, name in config.get_ollama_startup_models() if role == "chat"]


# ── The decision ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "url, card, memory, model, reason",
    [
        ("http://ollama:11434", True, 28 * GIB, GEMMA, "ok"),
        ("http://ollama:11434", True, 28 * GIB - 1, SMALL, "memory"),
        ("http://ollama:11434", True, None, SMALL, "memory"),
        ("http://ollama:11434", False, 64 * GIB, SMALL, "no_card"),
        ("http://host.docker.internal:11434", True, 64 * GIB, SMALL, "ollama_elsewhere"),
        ("http://192.168.1.5:11434", False, 1 * GIB, SMALL, "ollama_elsewhere"),
    ],
)
def test_new_home_is_decided_by_the_computer(monkeypatch, url, card, memory, model, reason):
    computer(monkeypatch, memory=memory, card=card, url=url)
    store = use_store(Store())
    assert standard_model.load_or_decide() is True
    assert standard_model.current() == model
    assert store.choice() == {
        "model": model,
        "source": "first_run",
        "reason": reason,
        "passed": reason == "ok",
    }


@pytest.mark.parametrize(
    "extra, model",
    [
        (f"{SMALL_TAG},{GEMMA_TAG}", GEMMA),
        ("qwen3:4b", SMALL),
        ("", SMALL),
    ],
)
def test_the_download_list_decides_a_new_home(monkeypatch, extra, model):
    monkeypatch.setenv("OLLAMA_EXTRA_MODELS", extra)
    store = use_store(Store())
    standard_model.load_or_decide()
    assert standard_model.current() == model
    assert (store.choice()["source"], store.choice()["reason"]) == ("operator", "operator")


@pytest.mark.parametrize(
    "users, ledger, source",
    [
        (1, "fresh", "existing"),
        (0, "old", "existing"),
        (0, "fresh", "first_run"),
        (0, "none", "first_run"),
    ],
)
def test_an_existing_home_keeps_the_small_model(users, ledger, source):
    store = use_store(Store(users=users, ledger=ledger))
    standard_model.load_or_decide()
    assert store.choice()["source"] == source
    assert standard_model.current() == (SMALL if source == "existing" else GEMMA)


def test_a_stored_choice_wins_over_a_changed_computer_and_variable(monkeypatch):
    use_store(Store(users=1, stored=record(GEMMA, "first_run", "ok", True)))
    computer(monkeypatch, card=False, memory=4 * GIB)
    monkeypatch.setenv("OLLAMA_EXTRA_MODELS", SMALL_TAG)
    standard_model.load_or_decide()
    assert standard_model.current() == GEMMA


def test_first_run_is_decided_again_until_there_is_an_account(monkeypatch):
    computer(monkeypatch, card=False)
    store = use_store(Store(ledger="old", stored=record(SMALL, "first_run", "no_card")))
    standard_model.load_or_decide()
    assert standard_model.current() == SMALL
    computer(monkeypatch, card=True)
    standard_model.load_or_decide()
    assert standard_model.current() == GEMMA  # an old ledger does not make it "existing"
    store.users = 1
    computer(monkeypatch, card=False)
    standard_model.load_or_decide()
    assert standard_model.current() == GEMMA


def test_a_download_list_removed_before_the_first_account_no_longer_counts(monkeypatch):
    monkeypatch.setenv("OLLAMA_EXTRA_MODELS", SMALL_TAG)
    store = use_store(Store())
    standard_model.load_or_decide()
    assert (standard_model.current(), store.choice()["source"]) == (SMALL, "operator")
    monkeypatch.delenv("OLLAMA_EXTRA_MODELS")
    store.ledger = "old"  # the second start can be hours later
    standard_model.load_or_decide()
    assert (standard_model.current(), store.choice()["source"]) == (GEMMA, "first_run")


def test_unreadable_store_gives_llama_writes_nothing_and_loads_later(caplog):
    store = use_store(Store(users=1, stored=record(GEMMA, "admin")))
    store.broken = True
    with caplog.at_level(logging.WARNING):
        assert standard_model.load_or_decide() is False
    assert standard_model.current() == SMALL
    assert standard_model.choice() is None
    store.broken = False
    assert standard_model.ensure_loaded() is True
    assert standard_model.current() == GEMMA
    assert standard_model.ensure_loaded() is False


@pytest.mark.parametrize("raw", ["{not json", '{"model": "claude"}', "[1]"])
def test_an_invalid_stored_value_is_not_overwritten(raw):
    store = use_store(Store(stored=raw))
    assert standard_model.load_or_decide() is True
    assert standard_model.current() == SMALL
    assert store.settings["standard_model"] == raw


def test_without_the_entry_in_models_yaml_it_is_llama(monkeypatch, audit):
    monkeypatch.setattr(config, "_models_config", {SMALL: {"model": SMALL_TAG}})
    use_store(Store(users=1, stored=record(GEMMA, "admin")))
    standard_model.load_or_decide()
    assert standard_model.current() == SMALL
    with pytest.raises(standard_model.NotInstalled):
        standard_model.set_by_admin(GEMMA, actor_user_id="admin")


def test_boot_loads_the_choice_before_the_bootstrap_admin(monkeypatch):
    """With the admin already there, a new home would read as an existing one."""
    import main

    order = []
    monkeypatch.setattr(standard_model, "load_or_decide", lambda: order.append("standard"))
    monkeypatch.setattr("services.users.bootstrap_if_empty", lambda: order.append("admin"))
    with TestClient(main.app):
        pass
    assert order[:2] == ["standard", "admin"]


def test_boot_survives_a_failing_load(monkeypatch):
    import main

    def boom():
        raise RuntimeError("boom")

    monkeypatch.setattr(standard_model, "load_or_decide", boom)
    with TestClient(main.app):
        pass


def test_retry_tick_downloads_again_when_a_late_load_changes_the_model(monkeypatch):
    monkeypatch.delenv("OLLAMA_SKIP_WAIT", raising=False)
    kicks = []
    monkeypatch.setattr(ollama_model_install, "kick", lambda *, force=False: kicks.append(force))
    store = use_store(Store(users=1, stored=record(GEMMA, "admin")))
    store.broken = True
    ollama_model_install._retry_tick()
    store.broken = False
    ollama_model_install._retry_tick()
    ollama_model_install._retry_tick()
    assert kicks == [False, True, False]


# ── The button ──────────────────────────────────────────────────────────────


def _installed_home(monkeypatch, **store_kwargs) -> Store:
    ollama(monkeypatch, GEMMA_TAG, SMALL_TAG)
    store = use_store(Store(users=1, stored=record(SMALL), **store_kwargs))
    standard_model.load_or_decide()
    return store


@pytest.mark.parametrize(
    "default, after",
    [(SMALL, GEMMA), ("auto", "auto"), (None, None), ("claude", "claude")],
)
def test_set_by_admin_moves_only_a_default_on_the_old_standard(monkeypatch, audit, default, after):
    store = _installed_home(monkeypatch, default=default)
    monkeypatch.setattr(config, "model_disabled_reason", lambda *a, **k: None)
    standard_model.set_by_admin(GEMMA, actor_user_id="admin")
    assert standard_model.current() == GEMMA
    assert store.choice() == record(GEMMA, "admin", passed=True)
    assert store.settings.get("default_model") == after
    row = next(r for r in audit if r.action_name == "standard_model.changed")
    assert row.user_id == "admin"
    assert '"model_id": "gemma-standard"' in row.input_summary
    assert '"previous": "llama"' in row.input_summary


@pytest.mark.parametrize(
    "installed, down, error",
    [
        ((SMALL_TAG,), False, standard_model.NotInstalled),
        ((), True, standard_model.OllamaUnreachable),
    ],
)
def test_set_by_admin_refuses_and_changes_nothing(monkeypatch, audit, installed, down, error):
    store = _installed_home(monkeypatch)
    ollama(monkeypatch, *installed, down=down)
    before = dict(store.settings)
    with pytest.raises(error):
        standard_model.set_by_admin(GEMMA, actor_user_id="admin")
    assert store.settings == before
    assert standard_model.current() == SMALL
    assert audit == []


def test_a_failed_default_move_keeps_the_standard(monkeypatch, audit, caplog):
    store = _installed_home(monkeypatch, default=SMALL)

    def refuse(*a, **k):
        raise RuntimeError("store went away")

    monkeypatch.setattr("services.default_model.set_household_default_model", refuse)
    with caplog.at_level(logging.WARNING):
        standard_model.set_by_admin(GEMMA, actor_user_id="admin")
    assert standard_model.current() == GEMMA
    assert store.settings["default_model"] == SMALL
    assert "household default not moved" in caplog.text


# ── The notice ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "model, source, default, passed, computer_ok, member, admin",
    [
        (SMALL, "first_run", None, False, False, "small", "small"),
        (SMALL, "operator", "auto", True, True, "small", "small"),
        (SMALL, "operator", SMALL, True, True, "small", "small"),
        (SMALL, "first_run", "claude", False, False, None, None),
        (SMALL, "existing", None, False, False, None, None),
        (SMALL, "admin", None, False, False, None, None),
        (GEMMA, "first_run", None, True, True, None, None),
        (GEMMA, "admin", None, True, False, None, "slow"),
        # The admin chose it although the check failed: they have seen the reason.
        (GEMMA, "admin", None, False, False, None, None),
    ],
)
def test_notice(monkeypatch, model, source, default, passed, computer_ok, member, admin):
    use_store(Store(default=default))
    set_choice(monkeypatch, model, source, passed)
    computer(monkeypatch, card=computer_ok)
    assert standard_model.notice(is_admin=False) == member
    assert standard_model.notice(is_admin=True) == admin


def test_no_notice_before_a_choice_is_loaded():
    assert standard_model.notice(is_admin=True) is None
    assert standard_model.small_by_start() is False


# ── What Core downloads ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "model, source, extra, downloads",
    [
        # Unset: the standard.
        (SMALL, "existing", None, [SMALL_TAG]),
        (SMALL, "first_run", None, [SMALL_TAG]),
        (GEMMA, "first_run", None, [GEMMA_TAG]),
        (GEMMA, "admin", None, [GEMMA_TAG]),
        # Set but empty: no chat model.
        (GEMMA, "first_run", "", []),
        (SMALL, "existing", "", []),
        # An old .env names only the small model.
        (SMALL, "existing", SMALL_TAG, [SMALL_TAG]),
        (SMALL, "existing", "qwen3:4b", ["qwen3:4b"]),
        (SMALL, "operator", "qwen3:4b", ["qwen3:4b", SMALL_TAG]),
        (SMALL, "first_run", SMALL_TAG, [SMALL_TAG]),
        (GEMMA, "admin", SMALL_TAG, [SMALL_TAG, GEMMA_TAG]),
        (GEMMA, "operator", f"{SMALL_TAG},{GEMMA_TAG}", [SMALL_TAG, GEMMA_TAG]),
    ],
)
def test_startup_downloads(monkeypatch, model, source, extra, downloads):
    set_choice(monkeypatch, model, source)
    if extra is not None:
        monkeypatch.setenv("OLLAMA_EXTRA_MODELS", extra)
    assert _chat_downloads() == downloads


@pytest.mark.parametrize(
    "model, extra, downloads",
    [
        (GEMMA, None, [GEMMA_TAG, SMALL_TAG]),
        (GEMMA, "", []),
        (SMALL, None, [SMALL_TAG]),
    ],
)
def test_the_temporal_judge_brings_the_small_model(monkeypatch, model, extra, downloads):
    monkeypatch.setenv("LUMOGIS_FF_TEMPORAL_KG", "true")
    set_choice(monkeypatch, model)
    if extra is not None:
        monkeypatch.setenv("OLLAMA_EXTRA_MODELS", extra)
    assert _chat_downloads() == downloads


def test_a_download_cycle_loads_the_choice_first(monkeypatch):
    monkeypatch.delenv("OLLAMA_SKIP_WAIT", raising=False)
    use_store(Store())
    ollama(monkeypatch, EMBEDDER, GEMMA_TAG)
    ollama_model_install._run_cycle()
    assert standard_model.current() == GEMMA
    assert [i.role for i in ollama_model_install.public_status().items] == ["search", "chat"]
    assert ollama_model_install.public_status().state == "ready"
