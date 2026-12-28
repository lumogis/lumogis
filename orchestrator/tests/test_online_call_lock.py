# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The lock on every online model call, and every feature behind it (LUM-1125).

The real policy chain, provider factory and lock run against ``PrivacyFakeStore``. Only the
two model adapters are replaced: ``_Online`` and ``_Local`` record what reaches them, so
"nothing was sent" means that the adapter was never called.
"""

from __future__ import annotations

import ast
import json
from datetime import datetime
from datetime import timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from models.llm import LLMEvent
from models.llm import LLMResponse
from services.online_call_lock import OnlineCallNotApproved
from services.online_call_lock import approve
from services.privacy_mode import PrivacyModeBlocked
from tests._task_models_support import install
from tests.test_privacy_mode import PrivacyFakeStore

import config
from services import circuit_breaker

_REAL_DYNAMIC = config._dynamic_ollama_models  # ``install`` replaces it
_ROOT = Path(__file__).resolve().parent.parent
_CLAUDE = {
    "adapter": "anthropic",
    "model": "claude-test",
    "api_key_env": "ANTHROPIC_API_KEY",
    "context_budget": 100000,
    "tools": False,
}
_KEYLESS = {"adapter": "anthropic", "model": "own-server", "tools": False}
_TEXT = [{"role": "user", "content": "How long is the notice period of [PERSON_1]?"}]
_SYSTEM = "Answer shortly."


class _Recorder:
    calls: list[dict]

    def __init__(self, **kw):
        self.kw = kw

    def chat(self, messages, **kw):
        type(self).calls.append({"messages": messages, **kw})
        return LLMResponse(text="{}", tool_calls=[], stop_reason="end_turn")

    def chat_stream(self, messages, **kw):
        type(self).calls.append({"messages": messages, **kw})
        yield LLMEvent(type="text", content="hello")
        yield LLMEvent(type="end", content="end_turn")


class _Online(_Recorder):
    calls: list[dict] = []


class _Local(_Recorder):
    calls: list[dict] = []


@pytest.fixture
def world(monkeypatch, tmp_path):
    store = PrivacyFakeStore()
    monkeypatch.setitem(config._instances, "metadata_store", store)
    install(monkeypatch, models={"claude": dict(_CLAUDE), "keyless": dict(_KEYLESS)})
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr("services.llm_connector_map.key_tier", lambda *a, **k: "user")
    monkeypatch.setattr("services.llm_connector_map.effective_api_key", lambda *a, **k: "sk-test")
    monkeypatch.setattr("adapters.anthropic_llm.AnthropicLLM", _Online)
    monkeypatch.setattr("adapters.openai_llm.OpenAILLM", _Local)
    monkeypatch.setattr("services.routines._OUTBOX", tmp_path / "outbox")
    _Online.calls, _Local.calls = [], []
    circuit_breaker.reset_all()  # another test may have left "llama" switched off
    for key in [k for k in config._instances if str(k).startswith("llm:")]:
        monkeypatch.delitem(config._instances, key)
    yield store
    for key in [k for k in config._instances if str(k).startswith("llm:")]:
        del config._instances[key]


def _level(world, household: str, **members: str) -> None:
    world.app_settings["privacy_mode"] = household
    world.privacy_user.clear()
    world.privacy_user.update(members)


def _approved(**kw):
    args = {"user_id": "alice", "model_name": "claude", "messages": _TEXT, "system": _SYSTEM}
    return approve(**{**args, **kw})


def _provider(approval=None, model="claude", user="alice"):
    return config.get_llm_provider(model, user_id=user, approval=approval)


def _drain(provider, messages=_TEXT, **kw):
    return list(provider.chat_stream(messages, **kw))


# ── approved text ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("level", ["allow_cleaned", "allow_cloud"])
def test_approved_text_reaches_the_model_unchanged(world, level):
    _level(world, level)
    provider = _provider(_approved())
    provider.chat(_TEXT, system=_SYSTEM)
    assert [e.type for e in _drain(provider, system=_SYSTEM)] == ["text", "end"]
    assert [(c["messages"], c["system"], c["tools"]) for c in _Online.calls] == [
        (_TEXT, _SYSTEM, None)
    ] * 2


@pytest.mark.parametrize("level", ["local_only", "allow_lookups", "no-such-level"])
def test_an_approval_does_not_open_a_stricter_level(world, level):
    _level(world, level)
    with pytest.raises(PrivacyModeBlocked):
        _provider(_approved())


_PICTURE = [
    {"role": "user", "content": [{"type": "text", "text": "x"}, {"type": "image", "data": "…"}]}
]
_WRONG_CALLS = {
    "changed text": (([{"role": "user", "content": "Maria Lopez"}],), {"system": _SYSTEM}),
    "one more message": (([*_TEXT, {"role": "user", "content": "more"}],), {"system": _SYSTEM}),
    "changed role": (
        ([{"role": "assistant", "content": _TEXT[0]["content"]}],),
        {"system": _SYSTEM},
    ),
    "changed system": ((_TEXT,), {"system": "You are helping Maria Lopez."}),
    "no system": ((_TEXT,), {}),
    "picture": ((_PICTURE,), {"system": _SYSTEM}),
    "hidden key": (([{**_TEXT[0], "images": ["…"]}],), {"system": _SYSTEM}),
    "tools": ((_TEXT,), {"system": _SYSTEM, "tools": [{"name": "search_files"}]}),
}


@pytest.mark.parametrize("how", ["chat", "chat_stream"])
@pytest.mark.parametrize("level", ["allow_cleaned", "allow_cloud"])
@pytest.mark.parametrize("case", list(_WRONG_CALLS))
def test_anything_but_the_approved_text_is_refused(world, case, level, how):
    _level(world, level)
    args, kw = _WRONG_CALLS[case]
    provider = _provider(_approved())
    with pytest.raises(OnlineCallNotApproved):
        provider.chat(*args, **kw) if how == "chat" else list(provider.chat_stream(*args, **kw))
    assert _Online.calls == []


def test_a_reply_schema_is_refused(world):
    _level(world, "allow_cleaned")
    with pytest.raises(OnlineCallNotApproved):
        _provider(_approved()).chat(_TEXT, system=_SYSTEM, response_schema={"title": "Maria"})
    assert _Online.calls == []


@pytest.mark.parametrize("wrong", [{"user_id": "bob"}, {"model_name": "keyless"}])
def test_an_approval_counts_for_its_member_and_model_only(world, wrong):
    _level(world, "allow_cleaned")
    with pytest.raises(OnlineCallNotApproved):
        _provider(_approved(**wrong)).chat(_TEXT, system=_SYSTEM)
    assert _Online.calls == []


@pytest.mark.parametrize(
    "messages", [_PICTURE, [], "text", [{"role": "system", "content": "x"}], [{"role": "user"}]]
)
def test_only_plain_text_can_be_approved(messages):
    with pytest.raises(ValueError):
        _approved(messages=messages)


def test_the_digest_keeps_message_borders_apart():
    one = [{"role": "user", "content": "ab"}]
    two = [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]
    assert _approved(messages=one).digest != _approved(messages=two).digest
    assert _approved(system=None).digest != _approved(system="").digest


# ── the level is read on every call ─────────────────────────────────────────


@pytest.mark.parametrize("lower", ["allow_cleaned", "allow_lookups", "local_only"])
def test_a_held_provider_is_refused_once_the_level_drops(world, lower):
    _level(world, "allow_cloud")
    provider = _provider()
    provider.chat(_TEXT)
    stream = provider.chat_stream(_TEXT)  # made, not started
    _level(world, lower)
    with pytest.raises(PrivacyModeBlocked):
        provider.chat(_TEXT)
    with pytest.raises(PrivacyModeBlocked):
        next(stream)
    assert len(_Online.calls) == 1


def test_a_raised_level_takes_effect_on_the_next_call(world):
    _level(world, "allow_cloud")
    provider = _provider()
    _level(world, "allow_cloud", alice="local_only")
    with pytest.raises(PrivacyModeBlocked):
        provider.chat(_TEXT)
    _level(world, "allow_cloud")
    provider.chat(_TEXT)
    assert len(_Online.calls) == 1


def test_members_sharing_a_model_without_a_key_are_judged_one_by_one(world):
    _level(world, "allow_cloud", bob="allow_cleaned")
    alices = _provider(model="keyless")
    with pytest.raises(PrivacyModeBlocked):
        _provider(model="keyless", user="bob")
    bobs = _provider(_approved(user_id="bob", model_name="keyless"), model="keyless", user="bob")
    with pytest.raises(OnlineCallNotApproved):
        bobs.chat([{"role": "user", "content": "raw"}])
    alices.chat(_TEXT)
    assert len(_Online.calls) == 1


def test_an_unreadable_level_refuses(world, monkeypatch):
    _level(world, "allow_cloud")
    provider = _provider()

    def broken(*a, **k):
        raise RuntimeError("database gone")

    monkeypatch.setattr(world, "fetch_one", broken)
    with pytest.raises(PrivacyModeBlocked):
        provider.chat(_TEXT)
    assert _Online.calls == []


def test_refusals_do_not_open_the_circuit(world, monkeypatch):
    monkeypatch.setenv("LUMOGIS_LLM_CIRCUIT_ENABLED", "true")
    _level(world, "allow_cleaned")
    provider = _provider(_approved())
    for _ in range(20):
        with pytest.raises(OnlineCallNotApproved):
            provider.chat([{"role": "user", "content": "raw"}])
    provider.chat(_TEXT, system=_SYSTEM)
    assert len(_Online.calls) == 1


def test_a_refusal_is_recorded_without_text_and_stands_when_it_cannot_be(
    world, monkeypatch, caplog
):
    _level(world, "allow_cleaned")
    entries = []
    monkeypatch.setattr("services.privacy_mode.write_audit", entries.append)
    provider = _provider(_approved())
    with caplog.at_level("DEBUG"), pytest.raises(OnlineCallNotApproved):
        provider.chat([{"role": "user", "content": "Maria Lopez"}])
    (entry,) = entries
    assert json.loads(entry.input_summary)["reason"] == "not_approved"
    assert "Maria" not in repr(entry) + caplog.text

    def broken(_entry):
        raise RuntimeError("database gone")

    monkeypatch.setattr("services.privacy_mode.write_audit", broken)
    with pytest.raises(OnlineCallNotApproved):
        provider.chat([{"role": "user", "content": "Maria Lopez"}])
    assert _Online.calls == []


def test_a_model_at_home_needs_no_approval_and_no_lock(world):
    _level(world, "local_only")
    config.get_llm_provider("llama", user_id="alice").chat(_TEXT)
    assert len(_Local.calls) == 1


# ── Ollama's own online service ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "entry",
    [
        {"model": "gpt-oss:120b-cloud", "base_url": "http://ollama:11434/v1"},
        {"model": "glm-4.6:cloud", "base_url": "http://ollama:11434/v1"},
        {"model": "gpt-oss:120b", "base_url": "https://ollama.com/v1"},
        {"model": "renamed", "base_url": "http://ollama:11434/v1", "ollama_remote": True},
    ],
)
def test_a_model_ollama_passes_on_to_its_online_service_is_online(world, monkeypatch, entry):
    from services import task_models

    cfg = {"adapter": "openai", **entry}
    install(monkeypatch, models={"far": cfg})
    assert config.is_local_model("far") is False
    assert task_models.is_on_box_local("far") is False
    assert task_models.is_on_box_local("far", cfg=cfg) is False
    _level(world, "allow_cleaned")
    with pytest.raises(PrivacyModeBlocked):
        _provider(model="far")
    # A background task takes its next model instead of a blocked one.
    monkeypatch.setattr(config, "_tasks_config", {"signal_enrichment": ["far", "llama"]})
    assert task_models.resolve_task_model("signal_enrichment", user_id="alice") == "llama"
    # LibreChat's model list does not call it local.
    import librechat_config

    assert librechat_config._model_label("far", cfg, None).endswith("(Cloud)")


def test_ollamas_list_marks_the_models_it_answers_online(monkeypatch):
    listed = [
        {"name": "near:latest"},
        {"name": "copy-of-far:latest", "remote_host": "https://ollama.com:443"},
    ]
    monkeypatch.setattr("ollama_client.list_local_models", lambda: listed)
    monkeypatch.setattr(config, "_models_config", {})
    assert config.is_local_model("near") is True
    assert config.is_local_model("copy-of-far") is False


# ── the egress guard ────────────────────────────────────────────────────────


def test_only_an_online_models_scope_opens_at_the_cleaned_level(world):
    from services import egress_guard

    def hosts(**kw):
        return egress_guard.build_allowlist(user_id="alice", for_ceiling=False, **kw)

    _level(world, "allow_cleaned")
    assert "api.anthropic.com" in hosts(online=True)
    assert "api.anthropic.com" not in hosts()
    for level in ("local_only", "allow_lookups"):
        _level(world, level)
        assert "api.anthropic.com" not in hosts(online=True)


def test_the_provider_factory_tells_the_guard_which_model_is_online(world, monkeypatch):
    seen = {}

    def spy(adapter, *, user_id, online=False):
        seen[type(adapter).__name__] = online
        return adapter

    monkeypatch.setattr("services.egress_guard.wrap_llm_provider_egress", spy)
    _level(world, "allow_cloud")
    _provider()
    config.get_llm_provider("llama", user_id="alice")
    assert seen == {"_Online": True, "_Local": False}


# ── every feature that can call a model ─────────────────────────────────────

_NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)


def _chat(_mp):
    import loop

    loop.ask("q", model="claude", use_tools=False, user_id="alice")


def _chat_stream(_mp):
    import loop

    list(loop.ask_stream("q", model="claude", use_tools=False, user_id="alice"))


def _followups(_mp):
    import threading

    from routes.api_v1 import chat_followups as route

    from services import chat_followups

    model, provider, local, skip, _ = route._check_model("claude", "alice")
    if skip is None:
        chat_followups.suggest(
            provider, "q?", "a", deadline_s=5, cancel=threading.Event(), local=local, model=model
        )


def _entities(_mp):
    from services import entities

    entities.extract_entities("Maria Lopez met Ben.", user_id="alice")


def _summary(_mp):
    from services import memory

    memory.summarize_session([{"role": "user", "content": "Maria Lopez"}], user_id="alice")


def _signal(_mp):
    from services import signal_processor

    signal_processor._call_llm("title", "content", user_id="alice")


def _sorter(_mp):
    from services import email_sorter

    email_sorter.sort_mail(
        user_id="alice",
        source_id="s1",
        title="title",
        headers={},
        sender="maria@example.org",
        sender_name="Maria Lopez",
        body="content",
        known=False,
    )


def _own_words(_mp):
    from services import email_own_words

    email_own_words.read("alice", "Mail from Maria Lopez goes into Family.")


def _label_ideas(mp):
    from services import email_label_ideas

    mail = {"signal_id": "1", "title": "t", "from_addr": "m@example.org", "from_display": "Maria"}
    store = SimpleNamespace(fetch_all=lambda *a: [mail], execute=lambda *a: None)
    mp.setitem(config._instances, "metadata_store", store)
    email_label_ideas.ideas_tick(SimpleNamespace(id="s1", user_id="alice"))


def _words_bank(mp):
    # A measuring script with made-up mail; it asks the same model.
    from benchmarks import email_words_bank as bank

    mp.setattr(bank, "TUNED", bank.TUNED[:1])
    mp.setattr(bank, "UNSEEN", ())
    mp.setattr(bank, "_LABELS", bank._LABELS[:1])
    mp.setattr(bank, "_MAILS", bank._MAILS.strip().splitlines()[0])
    bank.main()


def _routine(_mp):
    from services import routines

    routines._run_weekly_review(user_id="alice")


def _relations(_mp):
    from models.entities import ExtractedEntity

    from services import mcp_write

    pair = [ExtractedEntity(name=n, entity_type="PERSON") for n in ("Maria", "Ben")]
    mcp_write.extract_relations("Maria knows Ben.", pair, user_id="alice")


def _bounded(_mp):
    # Refining a text, drafting an email reply and writing web search words.
    from services import local_llm_task

    local_llm_task.run_bounded_completion(
        "claude",
        system="s",
        prompt="p",
        user_id="alice",
        max_tokens=10,
        deadline_seconds=5,
    )


def _valid_at(_mp):
    from plugins.graph import temporal_pipeline

    temporal_pipeline.extract_valid_at("Maria moved in 2019.", _NOW, "alice")


def _judge(_mp):
    from plugins.graph import temporal_pipeline

    temporal_pipeline.judge_contradictions(
        "Maria moved.", [{"edge_uid": "e1", "fact_texts": ["x"]}], "alice", _NOW, model="claude"
    )


def _home_speaker(_mp):
    # The speaker's answer comes from the same loop; the household's level decides.
    import loop

    loop.ask("q", model="claude", use_tools=False, user_id="speaker-kitchen")


# Source file that asks for a provider -> the features run below that go through it.
_FEATURES = {
    "loop.py": (_chat, _chat_stream, _home_speaker),
    "routes/api_v1/chat_followups.py": (_followups,),
    "services/entities.py": (_entities,),
    "services/memory.py": (_summary,),
    "services/signal_processor.py": (_signal,),
    "services/email_sorter.py": (_sorter,),
    "services/email_own_words.py": (_own_words,),
    "services/email_label_ideas.py": (_label_ideas,),
    "benchmarks/email_words_bank.py": (_words_bank,),
    "services/routines.py": (_routine,),
    "services/mcp_write.py": (_relations,),
    "services/local_llm_task.py": (_bounded,),
    "plugins/graph/temporal_pipeline.py": (_valid_at, _judge),
}
# These only check that a provider can be had; the answer itself comes from loop.py.
_PREFLIGHT_ONLY = {"routes/chat.py", "routes/api_v1/chat.py"}
# The one place that sends a text the member approved. Its runs are in test_cleaned_question.py.
_APPROVED_ONLY = {"services/cleaned_question.py"}
# May use an online model at "Online AI allowed": the proof that the runs below reach one.
# The others are kept on this computer by their own task rule at every level.
_GOES_ONLINE_WHEN_ALLOWED = {
    _chat,
    _chat_stream,
    _home_speaker,
    _followups,
    _signal,
    _relations,
    _bounded,
    _judge,
}


def _run(feature, monkeypatch) -> None:
    tasks = ("signal_enrichment", "relation_extraction", "entity_extraction", "session_summary")
    tasks += ("routine_weekly_review", "temporal_extract", "temporal_judge")
    monkeypatch.setattr(config, "_tasks_config", {t: ["claude"] for t in tasks})
    try:
        feature(monkeypatch)
    except PrivacyModeBlocked:
        pass  # an error is allowed, a leak is not


_ALL_FEATURES = [f for fs in _FEATURES.values() for f in fs]


@pytest.mark.parametrize("own", [None, "allow_cleaned"])
@pytest.mark.parametrize("feature", _ALL_FEATURES, ids=lambda f: f.__name__.strip("_"))
def test_every_feature_stays_home_at_the_cleaned_level(world, monkeypatch, feature, own):
    if own is None:
        _level(world, "allow_cleaned")
    else:
        _level(world, "allow_cloud", alice=own, **{"speaker-kitchen": own})
    _run(feature, monkeypatch)
    assert _Online.calls == []


@pytest.mark.parametrize("feature", _ALL_FEATURES, ids=lambda f: f.__name__.strip("_"))
def test_the_feature_runs_reach_a_model(world, monkeypatch, feature):
    """Without this, the test above could pass because a feature did nothing at all."""
    _level(world, "allow_cloud")
    _run(feature, monkeypatch)
    if feature in _GOES_ONLINE_WHEN_ALLOWED:
        assert _Online.calls
    else:
        assert _Online.calls == [] and _Local.calls


def _calls(*names: str) -> dict[str, set[str]]:
    """{name: files of Core that call it}, tests left out."""
    found: dict[str, set[str]] = {n: set() for n in names}
    for path in _ROOT.rglob("*.py"):
        rel = path.relative_to(_ROOT).as_posix()
        if rel.startswith("tests/") or "/tests/" in rel or ".venv" in rel:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "attr", getattr(node.func, "id", None))
                if name in found:
                    found[name].add(rel)
    return found


def test_no_feature_is_missing_and_no_model_is_reached_around_the_lock():
    calls = _calls(
        "get_llm_provider",
        "AnthropicLLM",
        "OpenAILLM",
        "Anthropic",
        "AsyncAnthropic",
        "OpenAI",
        "AsyncOpenAI",
        "ApprovedText",
        "approve",
    )
    # A new caller belongs in _FEATURES, with a run of the feature.
    assert calls["get_llm_provider"] == set(_FEATURES) | _PREFLIGHT_ONLY | _APPROVED_ONLY
    assert calls["AnthropicLLM"] == calls["OpenAILLM"] == {"config.py"}
    assert calls["Anthropic"] == {"adapters/anthropic_llm.py"}
    assert calls["OpenAI"] == {"adapters/openai_llm.py"}
    assert calls["AsyncAnthropic"] == calls["AsyncOpenAI"] == set()
    # Only ``approve`` makes an approval, and one place calls it, after the member confirmed
    # the text.
    assert calls["ApprovedText"] == {"services/online_call_lock.py"}
    users = {
        p.relative_to(_ROOT).as_posix()
        for p in _ROOT.rglob("*.py")
        if "tests" not in p.parts and "online_call_lock" in p.read_text(encoding="utf-8")
    }
    assert users - {"services/online_call_lock.py", "services/egress_guard.py"} == {
        "config.py",
        *_APPROVED_ONLY,
    }
    # The other ``approve`` is an administrator's yes to a house speaker.
    assert calls["approve"] - {"routes/api_v1/speaker_requests.py"} == _APPROVED_ONLY


def _ollama_lists(monkeypatch, answers):
    """Ollama's model list, one answer per question, the last one from then on."""
    left = list(answers)

    def listing(timeout=5.0):
        names = left.pop(0) if len(left) > 1 else left[0]
        return [{"name": n} for n in names]

    monkeypatch.setattr(config, "_dynamic_ollama_models", _REAL_DYNAMIC)
    monkeypatch.setattr("ollama_client.list_local_models", listing)


@pytest.mark.parametrize("before", [0, 1, 2, 3])
def test_a_name_that_turns_online_while_it_is_looked_up_never_skips_the_lock(
    world, monkeypatch, before
):
    """The short name ``gpt-oss`` goes to whichever model Ollama lists first."""
    home = ["gpt-oss:20b", "gpt-oss:120b-cloud"]
    online = home[::-1]
    made = []

    class Adapter(_Recorder):
        calls: list[dict] = []

        def __init__(self, **kw):
            super().__init__(**kw)
            made.append(self)

        def chat(self, messages, **kw):
            assert not self.kw["model"].endswith("-cloud"), "sent online at Local only"
            return super().chat(messages, **kw)

    monkeypatch.setattr("adapters.openai_llm.OpenAILLM", Adapter)
    world.app_settings["privacy_mode"] = "local_only"
    # The order changes for exactly one question during the lookup, then changes back.
    _ollama_lists(monkeypatch, [home] * before + [online, home])

    for _ in range(3):
        try:
            config.get_llm_provider("gpt-oss", user_id="alice").chat(_TEXT)
        except PrivacyModeBlocked:
            pass
    cached = config._instances.get("llm:_local:gpt-oss")
    assert cached is not None and Adapter.calls
    assert all(m.kw["model"] == "gpt-oss:20b" for m in made if m.calls)
