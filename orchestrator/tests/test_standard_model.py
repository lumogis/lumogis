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
EMBEDDER = "nomic-embed-text"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for var in ("OLLAMA_EXTRA_MODELS", "EMBEDDING_MODEL", "LUMOGIS_FF_TEMPORAL_KG"):
        monkeypatch.delenv(var, raising=False)
    standard_model._reset_for_tests()  # as at process start: nothing loaded yet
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
        ("http://ollama:11434", True, 28 * GIB - 1, None, "memory"),
        ("http://ollama:11434", True, None, None, "memory"),
        ("http://ollama:11434", False, 64 * GIB, None, "no_card"),
        ("http://host.docker.internal:11434", True, 64 * GIB, None, "ollama_elsewhere"),
        ("http://192.168.1.5:11434", False, 1 * GIB, None, "ollama_elsewhere"),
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
        ("qwen3:4b", None),
        ("", None),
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
def test_an_existing_home_gets_no_model_by_itself(users, ledger, source):
    store = use_store(Store(users=users, ledger=ledger))
    standard_model.load_or_decide()
    assert store.choice()["source"] == source
    assert standard_model.current() == (None if source == "existing" else GEMMA)


def test_a_stored_choice_wins_over_a_changed_computer_and_variable(monkeypatch):
    use_store(Store(users=1, stored=record(GEMMA, "first_run", "ok", True)))
    computer(monkeypatch, card=False, memory=4 * GIB)
    monkeypatch.setenv("OLLAMA_EXTRA_MODELS", SMALL_TAG)
    standard_model.load_or_decide()
    assert standard_model.current() == GEMMA


def test_first_run_is_decided_again_until_there_is_an_account(monkeypatch):
    computer(monkeypatch, card=False)
    store = use_store(Store(ledger="old", stored=record(None, "first_run", "no_card")))
    standard_model.load_or_decide()
    assert standard_model.current() is None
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
    assert (standard_model.current(), store.choice()["source"]) == (None, "operator")
    monkeypatch.delenv("OLLAMA_EXTRA_MODELS")
    store.ledger = "old"  # the second start can be hours later
    standard_model.load_or_decide()
    assert (standard_model.current(), store.choice()["source"]) == (GEMMA, "first_run")


def test_unreadable_store_gives_no_model_writes_nothing_and_loads_later(caplog):
    store = use_store(Store(users=1, stored=record(GEMMA, "admin")))
    store.broken = True
    with caplog.at_level(logging.WARNING):
        assert standard_model.load_or_decide() is False
    assert standard_model.current() is None
    assert standard_model.known_absent() is False
    assert standard_model.choice() is None
    store.broken = False
    assert standard_model.ensure_loaded() is True
    assert standard_model.current() == GEMMA
    assert standard_model.ensure_loaded() is False


@pytest.mark.parametrize(
    "raw, absent",
    [
        ("{not json", False),
        ("[1]", False),
        ('{"model": 4}', False),
        # A readable choice that names another model is a choice of no standard model.
        ('{"model": "claude"}', True),
        ('{"model": "llama"}', True),
        ('{"model": null}', True),
    ],
)
def test_a_stored_value_that_is_not_gemma_is_not_overwritten(raw, absent):
    store = use_store(Store(users=1, stored=raw))
    assert standard_model.load_or_decide() is True
    assert standard_model.current() is None
    assert standard_model.known_absent() is absent
    assert store.settings["standard_model"] == raw


def test_without_the_entry_in_models_yaml_there_is_no_standard(monkeypatch, audit):
    monkeypatch.setattr(config, "_models_config", {"mine": {"model": "qwen3:4b"}})
    use_store(Store(users=1, stored=record(GEMMA, "admin")))
    standard_model.load_or_decide()
    assert standard_model.current() is None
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


def _installed_home(monkeypatch, *, stored=None, **store_kwargs) -> Store:
    ollama(monkeypatch, GEMMA_TAG, SMALL_TAG)
    store = use_store(Store(users=1, stored=record(stored), **store_kwargs))
    standard_model.load_or_decide()
    return store


@pytest.mark.parametrize("default", ["llama", "auto", None, "claude"])
def test_set_by_admin_chooses_gemma_and_leaves_the_default(monkeypatch, audit, default):
    store = _installed_home(monkeypatch, default=default)
    monkeypatch.setattr(config, "model_disabled_reason", lambda *a, **k: None)
    standard_model.set_by_admin(GEMMA, actor_user_id="admin")
    assert standard_model.current() == GEMMA
    assert store.choice() == record(GEMMA, "admin", passed=True)
    assert store.settings.get("default_model") == default
    row = next(r for r in audit if r.action_name == "standard_model.changed")
    assert row.user_id == "admin"
    assert '"model_id": "gemma-standard"' in row.input_summary
    assert '"previous": null' in row.input_summary


@pytest.mark.parametrize(
    "default, after",
    [(GEMMA, None), ("auto", "auto"), (None, None), ("claude", "claude")],
)
def test_set_by_admin_none_clears_only_a_gemma_default(monkeypatch, audit, default, after):
    store = _installed_home(monkeypatch, stored=GEMMA, default=default)
    ollama(monkeypatch, down=True)  # stopping needs no answer from Ollama
    standard_model.set_by_admin(None, actor_user_id="admin")
    assert standard_model.current() is None
    assert standard_model.known_absent() is True
    assert store.choice() == record(None, "admin", passed=True)
    assert (store.settings.get("default_model") or None) == after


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
    assert standard_model.current() is None
    assert audit == []


def test_a_failed_default_clear_keeps_the_choice(monkeypatch, audit, caplog):
    _installed_home(monkeypatch, stored=GEMMA, default=GEMMA)

    def refuse(*a, **k):
        raise RuntimeError("store went away")

    monkeypatch.setattr("services.default_model.clear_household_default", refuse)
    with caplog.at_level(logging.WARNING):
        standard_model.set_by_admin(None, actor_user_id="admin")
    assert standard_model.current() is None
    assert "household default not cleared" in caplog.text


# ── The notice ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "model, source, has_model, passed, computer_ok, member, admin",
    [
        (None, "first_run", False, False, False, "none", "none"),
        (None, "existing", False, False, False, "none", "none"),
        (None, "admin", False, True, True, "none", "none"),
        (None, "first_run", True, False, False, None, None),
        (GEMMA, "first_run", True, True, True, None, None),
        (GEMMA, "admin", True, True, False, None, "slow"),
        # The admin chose it although the check failed: they have seen the reason.
        (GEMMA, "admin", True, False, False, None, None),
    ],
)
def test_notice(monkeypatch, model, source, has_model, passed, computer_ok, member, admin):
    set_choice(monkeypatch, model, source, passed)
    computer(monkeypatch, card=computer_ok)
    assert standard_model.notice(is_admin=False, has_model=has_model) == member
    assert standard_model.notice(is_admin=True, has_model=has_model) == admin


def test_no_slow_notice_before_a_choice_is_loaded():
    standard_model._reset_for_tests()
    assert standard_model.notice(is_admin=True, has_model=True) is None
    assert standard_model.known_absent() is False


# ── What Core downloads ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "model, source, extra, downloads",
    [
        # Unset: the standard, else no chat model.
        (None, "existing", None, []),
        (None, "first_run", None, []),
        (GEMMA, "first_run", None, [GEMMA_TAG]),
        (GEMMA, "admin", None, [GEMMA_TAG]),
        # Set but empty: no chat model.
        (GEMMA, "first_run", "", []),
        (None, "existing", "", []),
        # An old .env still downloads what it names.
        (None, "existing", SMALL_TAG, [SMALL_TAG]),
        (None, "existing", "qwen3:4b", ["qwen3:4b"]),
        (None, "operator", "qwen3:4b", ["qwen3:4b"]),
        (None, "first_run", SMALL_TAG, [SMALL_TAG]),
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
        (GEMMA, None, [GEMMA_TAG]),
        (GEMMA, "", []),
        (None, None, []),
    ],
)
def test_the_temporal_judge_brings_no_extra_model(monkeypatch, model, extra, downloads):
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
