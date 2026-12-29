# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Everything that picks a local model follows the stored standard."""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from services.speaker import turn
from tests._standard_model_support import GEMMA_TAG
from tests._standard_model_support import SMALL_TAG
from tests._standard_model_support import Store
from tests._standard_model_support import computer
from tests._standard_model_support import ollama
from tests._standard_model_support import set_choice
from tests._standard_model_support import use_store
from tests.sessions_memory_store import SessionsMemoryMetadataStore

import config
from services import default_model
from services import privacy_mode
from services import routing
from services import standard_model
from services import task_models

GEMMA = standard_model.GEMMA
LEFTOVER = "llama"  # the former small model's entry name
E2B = "gemma4:e2b"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for var in ("OLLAMA_EXTRA_MODELS", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    computer(monkeypatch)
    ollama(monkeypatch, GEMMA_TAG, SMALL_TAG)
    task_models._fallthrough_warned.clear()
    use_store(Store())


def _followers() -> dict:
    tasks = {
        name: task_models.resolve_task_model(name, user_id=None)
        for name in task_models.TASKS
        if name != "chat_cloud"
    }
    assert len(tasks) == 17
    tasks["auto"] = routing.resolve_chat_local("default", cache={})
    tasks["privacy_fallback"] = privacy_mode.resolve_local_fallback_model("default")
    tasks["speaker"] = turn.speaker_model()
    return tasks


@pytest.mark.parametrize("model", [GEMMA, None])
def test_tasks_auto_fallback_and_speakers_follow(monkeypatch, model):
    """Without a standard, installed Gemma and a leftover llama are taken by nothing."""
    set_choice(monkeypatch, model)
    assert set(_followers().values()) == {model}
    if model:
        assert turn.model_supports_tools(turn.speaker_model()) is True
    assert task_models.explain_task("session_summary", user_id=None).resolved_model == model


@pytest.mark.parametrize("model", [GEMMA, None])
def test_the_fallback_has_no_last_resort_outside_the_list(monkeypatch, model):
    set_choice(monkeypatch, model)
    monkeypatch.setattr(config, "get_all_models_config", lambda: {})
    assert privacy_mode.resolve_local_fallback_model("default") is None


def test_only_code_default_reads_spec_default():
    root = Path(__file__).resolve().parents[1]
    reads = [
        (path.name, line.strip())
        for path in root.rglob("*.py")
        if "tests" not in path.parts
        for line in path.read_text().splitlines()
        if re.search(r"spec\.default\b", line)
    ]
    assert reads == [
        ("task_models.py", "if spec.default != STANDARD:"),
        ("task_models.py", "return spec.default"),
    ]


def test_a_third_local_default_keeps_chats_and_speakers(monkeypatch):
    ollama(monkeypatch, "qwen3:4b", GEMMA_TAG, SMALL_TAG)
    monkeypatch.setattr("actions.audit.write_audit", lambda entry: None)
    store = use_store(Store(default="qwen3"))
    standard_model.set_by_admin(GEMMA, actor_user_id="admin")
    assert store.settings["default_model"] == "qwen3"
    assert task_models.resolve_task_model("session_summary", user_id=None) == GEMMA
    assert routing.resolve_chat_local("default", cache={}) == "qwen3"
    assert turn.speaker_model() == "qwen3"
    from services.admin_ollama import build_standard_status

    assert build_standard_status().chat_default_label == "Qwen 3 · 4B"


def test_an_operators_own_tool_model_keeps_speakers(monkeypatch, tmp_path):
    """An older models.yaml with a local tool model: order and speakers as before."""
    own = {
        "mine": {
            "adapter": "openai",
            "model": "qwen2.5:7b",
            "base_url": "http://ollama:11434/v1",
            "tools": True,
        },
        "llama": {"adapter": "openai", "model": SMALL_TAG, "base_url": "http://ollama:11434/v1"},
    }
    path = tmp_path / "models.yaml"
    path.write_text(yaml.safe_dump({"models": own}, sort_keys=False))
    monkeypatch.setenv("MODELS_CONFIG", str(path))
    monkeypatch.setattr(config, "_models_config", None)
    ollama(monkeypatch)
    for stored in (False, True):
        if stored:
            set_choice(monkeypatch, GEMMA)
        assert list(config.get_all_models_config()) == ["mine", "llama"]
        assert turn.speaker_model() == "mine"
        assert turn.model_supports_tools("mine")


# ── Names of pulled models ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "tags, names, standard_alias",
    [
        ((GEMMA_TAG,), {}, "gemma4"),
        ((GEMMA_TAG, E2B), {"gemma4": E2B}, "gemma4-12b-it-qat"),
        ((GEMMA_TAG, "gemma:7b"), {"gemma": "gemma:7b"}, "gemma4"),
    ],
)
@pytest.mark.parametrize("newest_first", [True, False])
def test_names_do_not_depend_on_the_listing_order(
    monkeypatch, tags, names, standard_alias, newest_first
):
    ollama(monkeypatch, *(tags if newest_first else tags[::-1]))
    models = config.get_all_models_config()
    assert {n: c["model"] for n, c in models.items() if c.get("dynamic_ollama")} == names
    assert config.get_model_config(standard_alias)["model"] == GEMMA_TAG
    assert config.canonical_model_name(standard_alias) == GEMMA

    # The stored default, a ``tasks:`` entry and the delete mean the same model.
    use_store(Store(default=standard_alias))
    assert default_model.household_default_model(fallback=False) == GEMMA
    assert default_model.stored_default_names_ollama_model(GEMMA_TAG) == standard_alias
    assert privacy_mode.resolve_local_fallback_model("default") == GEMMA
    assert routing.resolve_chat_local("default", cache={}) == GEMMA
    monkeypatch.setattr(config, "_tasks_config", {"chat_local": [standard_alias]})
    assert routing.resolve_chat_local("default", cache={}) == GEMMA
    monkeypatch.setattr(config, "_tasks_config", {"session_summary": [standard_alias]})
    assert task_models.resolve_task_model("session_summary", user_id=None) == standard_alias
    assert task_models.explain_task("session_summary", user_id=None).entries[0].skip_reason is None


def test_e2b_stays_gemma4_when_the_bigger_model_appears(monkeypatch):
    installed = ollama(monkeypatch, E2B)
    use_store(Store(default="gemma4"))
    assert config.get_model_config("gemma4")["model"] == E2B
    installed.insert(0, GEMMA_TAG)
    assert config.get_model_config("gemma4")["model"] == E2B
    assert default_model.household_default_model(fallback=False) == "gemma4"


def _listing(monkeypatch, *models) -> list:
    """Listing entries as ``/api/tags`` gives them; returns the calls made."""
    calls = []

    def listing(timeout=5.0):
        calls.append(1)
        return [{"size": 1, **m} for m in models]

    monkeypatch.setattr("ollama_client.list_local_models", listing)
    return calls


@pytest.mark.parametrize(
    "online",
    [
        {"name": "gemma4:31b-cloud"},
        {"name": "gemma4:cloud"},
        {"name": "gemma4:31b", "remote_host": "https://ollama.com:443"},
        {"name": "gemma4:31b", "remote_model": "gemma4:31b"},
    ],
)
def test_an_online_gemma_never_takes_the_plain_name(monkeypatch, online):
    _listing(monkeypatch, online, {"name": GEMMA_TAG})  # newest first
    use_store(Store(default="gemma4"))
    models = config.get_all_models_config()
    other = online["name"].replace(":", "-")
    assert [n for n, c in models.items() if c.get("dynamic_ollama")] == [other]
    assert default_model.household_default_model(fallback=False) == GEMMA
    assert config.is_local_model(default_model.household_default_model(fallback=False))


def test_a_local_gemma_is_named_before_the_standard_and_online_ones(monkeypatch):
    _listing(monkeypatch, {"name": "gemma4:31b-cloud"}, {"name": GEMMA_TAG}, {"name": E2B})
    models = config.get_all_models_config()
    assert {n: c["model"] for n, c in models.items() if c.get("dynamic_ollama")} == {
        "gemma4": E2B,
        "gemma4-31b-cloud": "gemma4:31b-cloud",
    }


def test_other_families_keep_the_listing_order(monkeypatch):
    _listing(monkeypatch, {"name": "qwen3:cloud"}, {"name": GEMMA_TAG}, {"name": "qwen3:4b"})
    models = config.get_all_models_config()
    assert [(n, c["model"]) for n, c in models.items() if c.get("dynamic_ollama")] == [
        ("qwen3", "qwen3:cloud"),
        ("qwen3-4b", "qwen3:4b"),
    ]


@pytest.mark.parametrize("field", ["remote_host", "remote_model"])
def test_a_remote_standard_tag_is_not_local(monkeypatch, field):
    monkeypatch.setattr(config, "_models_config", None)
    set_choice(monkeypatch, GEMMA)
    _listing(monkeypatch, {"name": GEMMA_TAG, field: "elsewhere"})
    config.get_all_models_config()
    assert config.is_local_model(GEMMA) is False
    assert task_models.resolve_on_box_model("email_classify", user_id=None) is None
    _listing(monkeypatch, {"name": GEMMA_TAG})
    config.get_all_models_config()
    assert "ollama_remote" not in config.get_model_config(GEMMA)
    assert task_models.resolve_on_box_model("email_classify", user_id=None) == GEMMA


@pytest.mark.parametrize("name", ["auto", LEFTOVER, "qwen3", GEMMA, "claude-x"])
def test_a_saved_name_of_another_model_makes_no_listing(monkeypatch, name):
    calls = _listing(monkeypatch, {"name": GEMMA_TAG})
    assert config.canonical_model_names({name, None}) == {}
    assert calls == []


@pytest.mark.parametrize("tags, expected", [((GEMMA_TAG,), GEMMA), ((GEMMA_TAG, E2B), "gemma4")])
def test_a_saved_chat_hands_the_web_the_current_name(monkeypatch, tags, expected):
    ollama(monkeypatch, *tags)
    config._instances["metadata_store"] = SessionsMemoryMetadataStore()
    import main

    with TestClient(main.app) as client:
        sid = str(uuid.uuid4())
        url = f"/api/v1/conversations/{sid}"
        assert client.put(url, json={"title": "Chat", "model": "gemma4"}).status_code == 200
        message = {"message_id": str(uuid.uuid4()), "role": "user", "content": "hi"}
        assert (
            client.post(f"{url}/messages", json={**message, "model": "gemma4"}).status_code == 201
        )
        body = client.get(url).json()
    assert body["model"] == expected
    assert body["messages"][0]["model"] == expected


# ── Model lists ─────────────────────────────────────────────────────────────


def _four_lists(client, tmp_path, monkeypatch) -> list[set[str]]:
    import librechat_config

    path = tmp_path / "librechat.yaml"
    monkeypatch.setattr(librechat_config, "_LIBRECHAT_CONFIG_PATH", path)
    libre: list[str] = []
    if librechat_config.generate_librechat_yaml():  # not written with nothing to list
        libre = yaml.safe_load(path.read_text())["endpoints"]["custom"][0]["models"]["default"]
    both = {GEMMA, LEFTOVER}
    return [
        both & {m["id"] for m in client.get("/api/v1/models").json()["models"]},
        both & {m["id"] for m in client.get("/v1/models").json()["data"]},
        both & set(libre),
        both & {m["name"] for m in client.get("/settings").json()["models"]},
    ]


@pytest.mark.parametrize(
    "standard, tags, down, default, shown",
    [
        (None, (), False, None, set()),
        (None, (GEMMA_TAG,), False, None, set()),
        (None, (GEMMA_TAG,), False, GEMMA, set()),
        (None, (), True, None, set()),
        (GEMMA, (GEMMA_TAG,), False, None, {GEMMA}),
        (GEMMA, (GEMMA_TAG, SMALL_TAG), False, None, {GEMMA}),
        # Ollama down: kept, so a saved chat is not moved off it.
        (GEMMA, (), True, None, {GEMMA}),
    ],
)
def test_gemma_is_listed_only_when_it_is_the_standard(
    monkeypatch, tmp_path, standard, tags, down, default, shown
):
    ollama(monkeypatch, *tags, down=down)
    set_choice(monkeypatch, standard)
    use_store(Store(default=default))
    import main

    with TestClient(main.app) as client:
        # Boot loads from the store; the choice under test is set after it.
        set_choice(monkeypatch, standard)
        assert _four_lists(client, tmp_path, monkeypatch) == [shown] * 4


def test_no_stored_default_stays_none_and_auto_is_first(monkeypatch):
    monkeypatch.setattr("actions.audit.write_audit", lambda entry: None)
    store = use_store(Store(users=1))
    import main

    with TestClient(main.app) as client:
        before = client.get("/api/v1/models").json()
        standard_model.set_by_admin(GEMMA, actor_user_id="default")
        after = client.get("/api/v1/models").json()
    assert before["default_model_id"] is None and after["default_model_id"] is None
    assert before["models"][0]["id"] == after["models"][0]["id"] == "auto"
    assert "default_model" not in store.settings


def test_the_model_list_carries_the_notice(monkeypatch):
    computer(monkeypatch, card=False)
    ollama(monkeypatch)
    import main

    with TestClient(main.app) as client:
        assert client.get("/api/v1/models").json()["model_notice"] == "none"


def test_is_agent_tested(monkeypatch):
    ollama(monkeypatch, "qwen3:4b")
    assert config.is_agent_tested(GEMMA) is False
    assert [config.is_agent_tested(n) for n in (LEFTOVER, "qwen3", "nope")] == [False] * 3


def test_the_bundled_entry_switches_thinking_off():
    llm = config.get_llm_provider(GEMMA, user_id=None)
    while hasattr(llm, "_inner"):
        llm = llm._inner
    assert llm._thinking_off is True
    config.invalidate_llm_cache()
