# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
# ruff: noqa: F811 - imported fixtures
"""A home with no local model: the corners (LUM-1224)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from types import SimpleNamespace

import pytest
from models.signals import Signal
from tests._standard_model_support import GEMMA_TAG
from tests._standard_model_support import Store as SettingsStore
from tests._standard_model_support import computer
from tests._standard_model_support import ollama
from tests._standard_model_support import set_choice
from tests._standard_model_support import use_store
from tests._task_models_support import CLOUD
from tests._task_models_support import GEMMA
from tests._task_models_support import install
from tests._task_models_support import set_policy
from tests.test_auto_without_local_model import EARLIER
from tests.test_auto_without_local_model import _answer
from tests.test_auto_without_local_model import _ask
from tests.test_auto_without_local_model import _assert_online
from tests.test_auto_without_local_model import _assert_refused
from tests.test_auto_without_local_model import home  # noqa: F401 - fixture
from tests.test_chat_route_api import client  # noqa: F401 - fixture
from tests.test_chat_route_api import env  # noqa: F401 - fixture

import config
from services import entities
from services import routing
from services import signal_processor as sp
from services import standard_model
from services import task_models


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for var in ("OLLAMA_EXTRA_MODELS", "ANTHROPIC_API_KEY", "LUMOGIS_FF_TEMPORAL_KG"):
        monkeypatch.delenv(var, raising=False)
    computer(monkeypatch)


def _default(monkeypatch, name):
    monkeypatch.setattr("services.default_model.get_setting", lambda key, store: name)


def _no_model_home(monkeypatch, *, default=None, models=None, dynamic=None):
    install(monkeypatch, models=models, tasks={}, dynamic=dynamic)
    set_policy(monkeypatch, "allow_cloud")
    set_choice(monkeypatch, None, "existing", False)
    monkeypatch.setattr("services.default_model._stored_default", lambda *a, **k: default)


# ── 1: certain that there is no model here ──────────────────────────────────────


def test_auto_when_an_ollama_entry_does_not_resolve_now_then_nothing_goes_online(home, monkeypatch):
    nas = {"adapter": "openai", "model": "qwen:7b", "base_url": "http://nas.invalid/ollama/v1"}
    monkeypatch.setitem(config._models_config, "nas", nas)
    _assert_refused(home, _ask(home), "local_ai_unreachable")


def test_auto_when_a_listed_download_is_not_installed_yet_then_nothing_goes_online(
    home, monkeypatch
):
    monkeypatch.setenv("OLLAMA_EXTRA_MODELS", "qwen3:4b")
    _assert_refused(home, _ask(home), "local_ai_unreachable")


def test_auto_when_only_the_retired_download_is_missing_then_online(home, monkeypatch):
    monkeypatch.setenv("OLLAMA_EXTRA_MODELS", "llama3.2:3b")
    _assert_online(home, _ask(home))


def test_auto_when_the_household_default_cannot_be_seen_then_nothing_goes_online(home, monkeypatch):
    _default(monkeypatch, "qwen3")
    _assert_refused(home, _ask(home), "local_ai_unreachable")


def test_auto_when_the_household_default_cannot_be_read_then_nothing_goes_online(home, monkeypatch):
    def broken(key, store):
        raise RuntimeError("connection refused")

    monkeypatch.setattr("services.default_model.get_setting", broken)
    _assert_refused(home, _ask(home), "local_ai_unreachable")


@pytest.mark.parametrize(
    "name", ["llama", "llama3.2", "llama3.2:3b", "auto", "claude", "gpt-oss:120b-cloud"]
)
def test_auto_when_the_household_default_is_old_online_or_known_then_online(
    home, monkeypatch, name
):
    _default(monkeypatch, name)
    _assert_online(home, _ask(home))


# ── 2: what a model here wrote under Core's name ────────────────────────────────


def _replaced(*, home_model: bool) -> tuple[dict, tuple]:
    """The saved row a replaced Core answer leaves, and the statement's parameters."""
    from services.conversations import replace_core_answer

    calls: list[tuple] = []

    class Cursor:
        def fetch_one(self, query, params=None):
            calls.append((query, params))
            return {"conversation_id": uuid.uuid4()}

        def execute(self, query, params=None):
            pass

    mid = str(uuid.uuid4())
    assert replace_core_answer(
        Cursor(), user_id="u1", message_id=mid, content="r", home_model=home_model
    )
    query, params = calls[0]
    assert "route_kept_local_seen" not in query  # that one is about private content only
    step = [json.loads(p) for p in params if isinstance(p, str) and p.startswith("[")]
    steps = step[0] if step and params[1] else []
    return _answer(path="local", model="Lumogis", steps=steps), params


@pytest.mark.parametrize("wrote", [True, False])
def test_a_replaced_answer_when_no_local_model_then_only_a_models_text_stays_home(home, wrote):
    home.store.answers = [_replaced(home_model=wrote)[0]]
    resp = _ask(home, history=EARLIER, saved=True)
    if wrote:
        _assert_refused(home, resp, "kept_local_needs_local_model")
    else:
        _assert_online(home, resp)


@pytest.mark.parametrize("wrote", [True, False])
def test_a_replaced_answer_when_gemma_is_the_standard_then_it_is_not_private(
    home, monkeypatch, wrote
):
    set_choice(monkeypatch, standard_model.GEMMA)
    home.store.answers = [_replaced(home_model=wrote)[0]]
    got = routing.history_label("u1", str(uuid.uuid4()), EARLIER)
    assert got is routing.DataClass.history


@pytest.mark.parametrize("source", ["document", "note", "nothing_found"])
def test_a_card_turn_is_at_home_and_private_only_with_a_private_source(home, monkeypatch, source):
    from routes.api_v1 import chat as v1_chat

    from services import chat_actions

    monkeypatch.setattr(v1_chat.chat_actions, "home_model", lambda user_id: "m")
    monkeypatch.setattr(v1_chat.chat_actions, "is_loaded", lambda model: True)
    monkeypatch.setattr(
        v1_chat.chat_actions,
        "ask",
        lambda *a: SimpleNamespace(wants="note", read_first="nothing", about="x"),
    )
    found = [] if source == "nothing_found" else [chat_actions.Source(source, "/d/a.pdf", "t")]
    monkeypatch.setattr(v1_chat.chat_actions, "find", lambda *a: found)
    monkeypatch.setattr(v1_chat.chat_actions, "not_found", lambda asked: "Nothing.")
    monkeypatch.setattr(
        v1_chat.chat_actions,
        "prepare",
        lambda *a, **k: SimpleNamespace(card=None, why="x", text="No date in it."),
    )
    body = SimpleNamespace(
        stream=True,
        attachment_ids=None,
        web_search=False,
        stay_home=False,
        model="auto",
        messages=[SimpleNamespace(content="Save the letter as a note", role="user")],
    )
    ids = v1_chat.TurnIdsIn(str(uuid.uuid4()), str(uuid.uuid4()), None, None)
    response, _ = v1_chat._prepared_turn(body, None, user_id="u1", turn_ids=ids, project_id=None)
    asyncio.run(_drain(response))
    (done,) = home.finished
    assert done["home_model"] is True
    assert done["kept_local_seen"] is (source != "document")


async def _drain(response):
    async for _ in response.body_iterator:
        pass
    response._on_close()


def test_finish_turn_saves_the_mark_and_no_reader_shows_it(monkeypatch):
    from services import conversations as conv

    saved: list[tuple] = []

    class Ms:
        def transaction(self):
            return contextlib.nullcontext()

        def fetch_one(self, query, params=None):
            saved.append(params)
            return None

    monkeypatch.setattr(config, "get_metadata_store", Ms)
    conv.finish_turn(
        user_id="u1",
        conversation_id=str(uuid.uuid4()),
        assistant_message_id=str(uuid.uuid4()),
        content="c",
        status="complete",
        home_model=True,
    )
    steps = json.loads(saved[0][4])
    assert steps == [{"kind": "home_model"}]
    assert conv._parse_steps(steps) is None


# ── 3: an unsaved chat that does not say ────────────────────────────────────────


def test_auto_when_an_unsaved_chat_with_answers_does_not_say_then_503(home):
    resp = _ask(home, history=EARLIER, history_from_home=None)
    _assert_refused(home, resp, "kept_local_needs_local_model")
    _assert_refused(home, _ask(home, history=EARLIER, omit=True), "kept_local_needs_local_model")


def test_auto_when_an_unsaved_chat_says_false_then_online(home):
    _assert_online(home, _ask(home, history=EARLIER, history_from_home=False))


def test_auto_when_a_first_question_does_not_say_then_online(home):
    _assert_online(home, _ask(home, omit=True))


# ── 4: an imported photo ────────────────────────────────────────────────────────


def test_classify_paths_when_an_imported_picture_then_photo(monkeypatch):
    monkeypatch.setattr(routing, "_store", lambda: SimpleNamespace(fetch_all=lambda *a: []))
    got = routing.classify_paths(
        ["imported://a/Beach.JPG", "imported://a/scan.heic", "imported://a/letter.pdf"],
        user_id="u1",
    )
    assert [c.value for c in got.values()] == ["photo", "photo", "library"]


# ── 5: the session-end job without a model ──────────────────────────────────────


def test_session_end_when_no_summary_model_then_nothing_is_stored(monkeypatch, caplog):
    from services.batch_handlers import session_end

    ran: list[str] = []
    monkeypatch.setattr("services.memory_purge.is_conversation_purged", lambda **k: False)
    monkeypatch.setattr("services.conversations.assert_writable_conversation_id", lambda *a: None)
    monkeypatch.setattr(session_end, "session_summary_model", lambda user_id: None, raising=False)
    monkeypatch.setattr(session_end, "summarise_and_store", lambda **k: ran.append("stored"))
    payload = session_end.SessionEndPayload(
        session_id=str(uuid.uuid4()), messages=[{"role": "user", "content": "SECRET"}]
    )
    with caplog.at_level(logging.INFO, logger=session_end.__name__):
        session_end.handle(user_id="u1", payload=payload, job_id=1)
    assert ran == []
    assert len(caplog.records) == 1 and "SECRET" not in caplog.text


def test_session_end_when_the_household_model_cannot_be_seen_then_the_queue_retries(monkeypatch):
    from services.batch_handlers import session_end

    monkeypatch.setattr("services.memory_purge.is_conversation_purged", lambda **k: False)
    monkeypatch.setattr("services.conversations.assert_writable_conversation_id", lambda *a: None)
    monkeypatch.setattr(session_end, "session_summary_model", lambda user_id: None)
    monkeypatch.setattr(task_models, "household_model_unseen", lambda: True)
    payload = session_end.SessionEndPayload(
        session_id=str(uuid.uuid4()), messages=[{"role": "user", "content": "SECRET"}]
    )
    with pytest.raises(RuntimeError):
        session_end.handle(user_id="u1", payload=payload, job_id=1)


# ── 6: the notice and the admin page ────────────────────────────────────────────


@pytest.mark.parametrize("why", ["ollama_down", "download_pending"])
def test_notice_when_it_is_not_certain_there_is_no_model_then_none_is_not_said(monkeypatch, why):
    _no_model_home(monkeypatch)
    ollama(monkeypatch, down=why == "ollama_down")
    if why == "download_pending":
        monkeypatch.setenv("OLLAMA_EXTRA_MODELS", "qwen3:4b")
    assert standard_model.notice(is_admin=True, has_model=False) is None


def test_admin_page_and_models_agree_for_the_asking_admin(monkeypatch):
    from services.admin_ollama import build_standard_status

    ollama(monkeypatch)
    use_store(SettingsStore())
    set_choice(monkeypatch, None, "existing", False)
    mine = {"claude": dict(CLOUD)}
    install(monkeypatch, models=mine, real_dynamic=True)
    monkeypatch.setattr(config, "is_model_enabled", lambda name, **k: k.get("user_id") == "admin-1")
    models = config.get_all_models_config()
    assert build_standard_status(models, user_id="admin-1").notice is None
    assert build_standard_status(models, user_id="admin-2").notice == "none"


def test_admin_page_counts_the_cleaned_level_like_the_model_list(monkeypatch):
    from services.admin_ollama import build_standard_status

    _no_model_home(monkeypatch)
    monkeypatch.setattr("services.cleaned_question.online_models", lambda uid, **k: ["claude"])
    assert build_standard_status({}, user_id="admin-1").notice is None


# ── 7: a home whose Ollama is not called "ollama" ───────────────────────────────


def _found(host, **extra):
    return {"model": "qwen3:4b", "base_url": f"http://{host}/v1", "dynamic_ollama": True, **extra}


@pytest.mark.parametrize(
    "cfg, local",
    [
        (_found("192.168.1.20:11434"), True),
        (_found("8.8.8.8:11434"), False),
        (_found("192.168.1.20:11434", ollama_remote=True), False),
        (_found("192.168.1.20:11434", model="gpt-oss:120b-cloud"), False),
        ({"model": "m", "base_url": "http://192.168.1.20:11434/v1"}, False),  # not found there
    ],
)
def test_is_on_box_local_for_a_model_found_at_ollama_url(cfg, local):
    assert task_models.is_on_box_local("qwen3", cfg=cfg) is local


@pytest.mark.parametrize("host, local", [("192.168.1.20:11434", True), ("8.8.8.8", False)])
def test_listed_and_default_agree_about_a_found_model(monkeypatch, host, local):
    _no_model_home(monkeypatch, default="qwen3", dynamic={"qwen3": _found(host)})
    monkeypatch.setattr(config, "_tasks_config", {"session_summary": ["qwen3"]})
    spec = task_models.TASKS["session_summary"]
    (entry,) = task_models.explain_task("session_summary", user_id="u1").entries
    assert (entry.skip_reason is None) is local
    assert (task_models.code_default(spec) == "qwen3") is local


# ── 8: mail and documents in a home without a model ─────────────────────────────


def _mail() -> Signal:
    from tests.test_task_models_call_sites import _signal

    return _signal(source_type="imap", category="email")


def _quiet(caplog, needle):
    return [r for r in caplog.records if needle in r.getMessage()]


def test_mail_when_no_model_then_no_warning_and_at_most_one_line(monkeypatch, caplog):
    from tests.test_task_models_call_sites import _signal  # noqa: F401

    _no_model_home(monkeypatch)
    sp._score_cache.clear()
    with caplog.at_level(logging.INFO, logger=sp.__name__):
        sp._email_llm_data("u1", "src", title="t", content="c")
        sp.score_importance(_mail())
    assert _quiet(caplog, "email_body_cloud_blocked") == []
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert len(caplog.records) <= 1


def test_mail_when_the_model_is_online_then_the_warning_stays(monkeypatch, caplog):
    _no_model_home(monkeypatch)
    set_choice(monkeypatch, standard_model.GEMMA)
    monkeypatch.setitem(
        config._models_config, "gemma-standard", {**GEMMA, "base_url": "https://8.8.8.8/ollama"}
    )
    sp._score_cache.clear()
    with caplog.at_level(logging.INFO, logger=sp.__name__):
        sp._email_llm_data("u1", "src", title="t", content="c")
        sp.score_importance(_mail())
    assert len(_quiet(caplog, "email_body_cloud_blocked")) == 2


@pytest.mark.parametrize("model", [None, "gemma-standard"])
def test_document_entities_warn_only_when_there_is_a_model(monkeypatch, caplog, model):
    from services import ingest

    _no_model_home(monkeypatch)
    if model:
        set_choice(monkeypatch, standard_model.GEMMA)
    monkeypatch.setattr(entities, "entity_extraction_model", lambda user_id: None)
    monkeypatch.setattr(ingest.hooks, "fire_background", lambda *a, **k: None)
    with caplog.at_level(logging.INFO, logger=ingest.__name__):
        ingest._emit_document_ingested_and_entities(
            logical_path="/d/a.pdf", chunk_count_written=1, user_id="u1", text="Ann met Bob."
        )
    warned = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert bool(warned) is bool(model)


# ── 10: LibreChat keeps its list ────────────────────────────────────────────────


def test_librechat_when_no_model_is_usable_then_the_file_is_left(monkeypatch, tmp_path):
    import librechat_config

    path = tmp_path / "librechat.yaml"
    path.write_text("cold start")
    monkeypatch.setattr(librechat_config, "_LIBRECHAT_CONFIG_PATH", path)
    monkeypatch.setattr(config, "get_all_models_config", dict)
    ollama(monkeypatch)
    monkeypatch.setattr("ollama_client.get_curated_catalog", list)
    assert librechat_config.generate_librechat_yaml() is False
    assert path.read_text() == "cold start"


# ── 11: one writer per search ───────────────────────────────────────────────────


def test_web_search_resolves_its_writer_once(monkeypatch):
    from services import web_search

    asked: list = []
    monkeypatch.setattr(web_search, "_writer_model", lambda *a: asked.append(a) or "qwen3")
    used: list = []
    monkeypatch.setattr(
        "services.local_llm_task.run_bounded_completion", lambda model, **k: used.append(model)
    )
    monkeypatch.setattr(web_search, "_unavailable", lambda user_id: None)
    monkeypatch.setattr(
        config, "get_web_search_provider", lambda: SimpleNamespace(healthy=lambda: True)
    )
    out = web_search.run("heron nests", user_id="u1")
    assert out.step["label"] == web_search.LABEL_BUSY  # the writer wrote nothing
    assert used == ["qwen3"] and len(asked) == 1


# ── 13: the explanation says which default it used ──────────────────────────────


def test_explain_task_carries_the_default_model(monkeypatch):
    _no_model_home(monkeypatch)
    set_choice(monkeypatch, standard_model.GEMMA)
    exp = task_models.explain_task("session_summary", user_id="u1")
    assert exp.default_model == "gemma-standard"


def test_gemma_tag_is_the_one_the_tests_use():
    assert GEMMA["model"] == GEMMA_TAG


# ── second review ───────────────────────────────────────────────────────────────


def test_models_marks_a_downloaded_copy_of_the_former_small_model(home):
    home.installed.extend(["llama3.2:3b", "qwen3:4b"])
    models = home.client.get("/api/v1/models").json()["models"]
    retired = {m["id"]: m["retired"] for m in models}
    assert retired.pop("llama3.2") is True
    assert not any(retired.values())


def test_models_when_the_member_can_ask_cleaned_then_no_notice(home, monkeypatch):
    from services import cleaned_question

    set_policy(monkeypatch, "allow_cleaned")
    monkeypatch.setattr(cleaned_question, "online_models", lambda *a, **k: ["claude"])
    body = home.client.get("/api/v1/models").json()
    assert (body["cleaned_models"], body["model_notice"]) == (["claude"], None)


def test_a_chat_naming_gemma_that_is_not_the_standard_is_refused(home):
    home.installed.append(GEMMA_TAG)
    resp = _ask(home, model="gemma-standard", saved=True)
    assert (resp.status_code, resp.json()["detail"]) == (400, "invalid_model:gemma-standard")
    assert home.providers.sent == [] and home.begun == []


@pytest.mark.parametrize("kind", ["reminder", "list", "price"])
def test_an_old_chat_naming_gemma_still_gets_answers_that_need_no_model(home, monkeypatch, kind):
    from routes.api_v1 import chat as v1_chat

    said = SimpleNamespace(text="Done.", card=None, settled=True, request=None)
    said.begin = lambda answer_id: said.text
    if kind == "reminder":
        monkeypatch.setattr(v1_chat.reminder_chat, "answer", lambda *a, **k: said)
    elif kind == "list":
        monkeypatch.setattr(v1_chat, "_list_command", lambda body: lambda: ("Done.", False))
    else:
        monkeypatch.setattr(v1_chat.market_chat, "answer", lambda *a, **k: said)
    resp = _ask(home, model="gemma-standard", saved=True)
    assert resp.status_code == 200 and "Done." in resp.text, resp.text
    assert home.providers.sent == []


def test_the_openai_route_refuses_gemma_that_is_not_the_standard(home):
    home.installed.append(GEMMA_TAG)
    resp = home.client.post(
        "/v1/chat/completions",
        json={"model": "gemma-standard", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 404 and "'gemma-standard' is not available" in resp.json()["detail"]
    assert home.providers.sent == []
