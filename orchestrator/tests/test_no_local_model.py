# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A home with no standard local model: what gets it, and what the background does."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from tests._standard_model_support import GEMMA_TAG
from tests._standard_model_support import Store
from tests._standard_model_support import computer
from tests._standard_model_support import ollama
from tests._standard_model_support import record
from tests._standard_model_support import set_choice
from tests._standard_model_support import use_store
from tests._task_models_support import CLOUD
from tests._task_models_support import GEMMA
from tests._task_models_support import install
from tests._task_models_support import set_policy
from tests.test_task_models_call_sites import _calendar_signal
from tests.test_task_models_call_sites import _run_weekly
from tests.test_task_models_call_sites import _signal
from tests.test_task_models_call_sites import _tp
from tests.test_task_models_call_sites import _two_entities
from tests.test_task_models_call_sites import pipeline  # noqa: F401 - fixture

import config
from services import chat_actions
from services import email_classifier
from services import entities
from services import facts_notice
from services import home_reader
from services import mcp_write
from services import memory
from services import offer_reader
from services import privacy_mode
from services import research_runs
from services import routing
from services import signal_processor as sp
from services import standard_model
from services import task_models
from services import web_search

OWN = dict(GEMMA, model="own:8b")
HOSTED = {**GEMMA, "base_url": "https://8.8.8.8/ollama/v1"}
LEFTOVER = {
    "adapter": "openai",
    "model": "llama3.2:3b",
    "base_url": "http://ollama:11434/v1",
    "dynamic_ollama": True,
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for var in ("OLLAMA_EXTRA_MODELS", "ANTHROPIC_API_KEY", "LUMOGIS_FF_TEMPORAL_KG"):
        monkeypatch.delenv(var, raising=False)
    computer(monkeypatch)


@pytest.fixture
def asked(monkeypatch):
    """Every model asked for, recorded: many callers swallow what a fake would raise."""
    calls: list = []

    class _Provider:
        def chat(self, *a, **k):
            return SimpleNamespace(text="[]", tool_calls=[], stop_reason="stop")

    def get(name, **kwargs):
        calls.append(name)
        return _Provider()

    monkeypatch.setattr(config, "get_llm_provider", get)
    return calls


def _no_model_home(monkeypatch, *, default=None, models=None, dynamic=None):
    install(monkeypatch, models=models, tasks={}, dynamic=dynamic)
    set_policy(monkeypatch, "allow_cloud")
    set_choice(monkeypatch, None, "existing", False)
    monkeypatch.setattr("services.default_model._stored_default", lambda *a, **k: default)


# ── who gets the standard ────────────────────────────────────────────────────


@pytest.mark.parametrize("users, after", [(0, "gemma-standard"), (1, None)])
def test_card_switched_on_later_counts_only_before_the_first_account(monkeypatch, users, after):
    computer(monkeypatch, card=False)
    store = use_store(Store())
    standard_model._reset_for_tests()
    standard_model.load_or_decide()
    assert standard_model.current() is None
    store.users = users
    computer(monkeypatch, card=True)
    standard_model.load_or_decide()
    assert standard_model.current() == after


def test_existing_home_on_gemma_when_it_starts_again_then_nothing_changes(monkeypatch):
    ollama(monkeypatch, GEMMA_TAG)
    stored = record("gemma-standard", "admin", passed=True)
    store = use_store(Store(users=2, stored=stored, default="gemma-standard"))
    standard_model._reset_for_tests()
    before = dict(store.settings)
    standard_model.load_or_decide()
    assert standard_model.current() == "gemma-standard"
    assert store.settings == before
    assert [n for r, n in config.get_ollama_startup_models() if r == "chat"] == [GEMMA_TAG]
    assert standard_model.notice(is_admin=False, has_model=True) is None


def test_ai_models_page_when_there_is_no_standard_then_still_offers_gemma(monkeypatch):
    from models.api_v1 import OllamaDiscoveryResponse
    from services.admin_ollama import build_ollama_discovery

    ollama(monkeypatch, GEMMA_TAG)
    monkeypatch.setattr("ollama_client.fetch_catalog", lambda: [])
    use_store(Store())
    set_choice(monkeypatch, None, "existing", False)
    body = build_ollama_discovery()
    assert body["alias_map"][GEMMA_TAG] == "gemma-standard"
    block = OllamaDiscoveryResponse.model_validate(body).standard
    assert (block.model_id, block.label, block.gemma_installed) == (None, None, True)
    assert block.chat_local_label is None and block.notice == "none"
    assert "gemma-standard" not in config.get_all_models_config()
    assert routing.resolve_chat_local("default", cache={}) is None


def test_ai_models_page_names_the_local_model_chat_uses(monkeypatch):
    from services.admin_ollama import build_standard_status

    ollama(monkeypatch, "qwen3:4b")
    use_store(Store())
    set_choice(monkeypatch, None, "existing", False)
    status = build_standard_status()
    assert (status.chat_local_label, status.notice) == ("Qwen 3 · 4B", None)


def test_admin_route_when_model_id_is_null_then_gemma_is_no_longer_the_standard(monkeypatch):
    monkeypatch.setattr("actions.audit.write_audit", lambda entry: None)
    ollama(monkeypatch, GEMMA_TAG)
    monkeypatch.setattr("ollama_client.fetch_catalog", lambda: [])
    store = use_store(Store(users=1, stored=record("gemma-standard", "admin")))
    standard_model._reset_for_tests()
    import main

    with TestClient(main.app) as client:
        resp = client.put("/api/v1/admin/ollama/standard", json={"model_id": None})
    assert resp.status_code == 200, resp.text
    assert resp.json()["model_id"] is None
    assert store.choice()["model"] is None


# ── the background default ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "default, expected",
    [
        ("own", "own"),
        ("hosted", None),  # online
        ("claude", None),
        ("auto", None),
        ("ghost", None),  # unknown
        (None, None),
        ("gemma-standard", None),  # installed but not the standard
    ],
)
def test_code_default_when_no_standard_then_only_a_local_household_default(
    monkeypatch, default, expected
):
    models = {"own": dict(OWN), "hosted": dict(HOSTED), "claude": dict(CLOUD)}
    _no_model_home(monkeypatch, default=default, models=models)
    for name, spec in task_models.TASKS.items():
        if name == "chat_cloud":
            continue
        want = None if spec.destructive else expected
        assert task_models.code_default(spec) == want, name


def test_code_default_when_the_store_fails_then_none(monkeypatch):
    _no_model_home(monkeypatch)

    def broken(*a, **k):
        raise RuntimeError("connection refused")

    monkeypatch.setattr("services.default_model._stored_default", broken)
    assert task_models.code_default(task_models.TASKS["session_summary"]) is None


def test_resolve_job_model_when_there_is_no_model_then_stays_none(monkeypatch):
    """One missed caller cannot turn "no model" into an online one."""
    _no_model_home(monkeypatch, default="claude", models={"claude": dict(CLOUD)})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert privacy_mode.resolve_job_model(None, "u1") is None
    # Nor into a pulled model at a level that swaps to a local one.
    install(monkeypatch, models={"own": dict(OWN)}, tasks={})
    set_policy(monkeypatch, "local_only")
    assert privacy_mode.resolve_job_model(None, "u1") is None


# ── every task, through its call site ────────────────────────────────────────


def _email_signal():
    return _signal(source_type="imap", category="email")


def _call_sites(monkeypatch, tmp_path) -> dict:
    monkeypatch.setenv("LUMOGIS_FF_TEMPORAL_KG", "true")
    tp = _tp()

    def temporal():
        return tp.on_episode_temporal_check(evidence_id="n1", evidence_type="NOTE", user_id="u1")

    def read(task):
        with pytest.raises(home_reader.HomeReadError) as err:
            home_reader.read(
                task,
                None,
                user_id="u1",
                system="s",
                content="c",
                max_tokens=10,
                breaker_scope="x",
            )
        assert err.value.code == "no_home_model"

    return {
        "signal_enrichment": lambda: (
            sp.process_signal(_signal(), user_id="u1"),
            sp.score_importance(_signal()),
        ),
        "calendar_enrichment": lambda: (
            sp.process_signal(_calendar_signal(), user_id="u1"),
            sp.score_importance(_calendar_signal()),
        ),
        "email_classify": lambda: (
            sp.process_signal(_email_signal(), user_id="u1"),
            sp.score_importance(_email_signal()),
        ),
        "email_reply_draft": lambda: email_classifier.require_local_model(
            "u1", task="email_reply_draft"
        ),
        "email_compose_refine": lambda: email_classifier.require_local_model(
            "u1", task="email_compose_refine"
        ),
        "entity_extraction": lambda: entities.extract_entities("Ann met Bob.", user_id="u1"),
        "relation_extraction": lambda: mcp_write.extract_relations(
            "Ann met Bob.", _two_entities(), user_id="u1"
        ),
        "session_summary": lambda: memory.summarize_session(
            [{"role": "user", "content": "hello"}], "s1", user_id="u1"
        ),
        "routine_weekly_review": lambda: _run_weekly(monkeypatch, tmp_path),
        "temporal_extract": temporal,
        "temporal_judge": temporal,
        "web_query": lambda: web_search.write_query("heron nests", user_id="u1"),
        "browser_offer": lambda: (offer_reader.model_state("u1"), read("browser_offer")),
        "chat_actions": lambda: (chat_actions.home_model("u1"), read("chat_actions")),
        "facts_notice": lambda: (facts_notice.home_model("u1"), read("facts_notice")),
        "research": lambda: (research_runs.model_ready("u1"), read("research")),
        "chat_local": lambda: routing.resolve_chat_local("u1", cache={}),
    }


@pytest.mark.parametrize("home", ["new", "upgraded", "online_default"])
def test_every_task_when_no_model_then_no_model_is_asked(
    monkeypatch,
    tmp_path,
    asked,
    pipeline,  # noqa: F811
    home,
):
    if home == "upgraded":  # stored llama, and the leftover still pulled
        _no_model_home(monkeypatch, default="llama", dynamic={"llama3.2": dict(LEFTOVER)})
        use_store(Store(users=1, stored=record("llama"), default="llama"))
        standard_model._reset_for_tests()
        standard_model.load_or_decide()
        assert standard_model.known_absent()
    elif home == "online_default":
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        _no_model_home(monkeypatch, default="claude", models={"claude": dict(CLOUD)})
    else:
        _no_model_home(monkeypatch)
    sites = _call_sites(monkeypatch, tmp_path)
    assert set(sites) == set(task_models.TASKS) - {"chat_cloud"}
    for name, call in sites.items():
        call()
        assert asked == [], name


def test_offer_and_actions_when_no_model_then_say_there_is_none(monkeypatch):
    _no_model_home(monkeypatch)
    assert offer_reader.model_state("u1") == (None, False)
    assert chat_actions.home_model("u1") is None
    assert facts_notice.home_model("u1") is None
    assert research_runs.model_ready("u1") is False


# ── boot ─────────────────────────────────────────────────────────────────────


def test_boot_when_only_keyed_models_and_no_standard_then_warns_and_starts(monkeypatch, caplog):
    install(
        monkeypatch,
        models={"claude": dict(CLOUD)},
        tasks={"signal_enrichment": ["claude"]},
    )
    set_choice(monkeypatch, None, "existing", False)
    monkeypatch.setattr("services.default_model._stored_default", lambda *a, **k: None)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    with caplog.at_level(logging.WARNING, logger="services.task_models"):
        config._check_background_model_defaults()
    assert any("signal_enrichment" in r.getMessage() for r in caplog.records)
