# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Level x surface: online AI is refused below the top level, on every surface (LUM-1092).

"Online AI, cleaned" (LUM-1125) counts as below the top: nothing on these surfaces carries
text the member approved, so all of them stay at home there.

The route tests elsewhere patch ``blocks_remote_models`` to a constant, so they prove
nothing about levels. Here the **real** policy chain runs against ``PrivacyFakeStore``;
the level is set only by writing the store. Allowed stubs: the model registry, the
credential walk, the LLM call itself and the adapter constructor. An autouse guard
fails the test when any policy function was replaced, so a later edit cannot quietly
stub the chain.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from tests._task_models_support import install
from tests.test_privacy_mode import PrivacyFakeStore

import config
from services import egress_guard
from services import privacy_mode
from services import routing

_CLAUDE = {
    "adapter": "anthropic",
    "model": "claude-test",
    "api_key_env": "ANTHROPIC_API_KEY",
    "tools": False,
}

# column -> (household level, member's own choice, online AI allowed?). Written out.
_COLUMNS = {
    "household-local-only": ("local_only", None, False),
    "household-lookups": ("allow_lookups", None, False),
    "household-cleaned": ("allow_cleaned", None, False),
    "household-cloud": ("allow_cloud", None, True),
    "cloud-member-cleaned": ("allow_cloud", "allow_cleaned", False),
    "cloud-member-lookups": ("allow_cloud", "allow_lookups", False),
    "cloud-member-local-only": ("allow_cloud", "local_only", False),
}

_GUARDED = (
    (privacy_mode, "allows"),
    (privacy_mode, "blocks_remote_models"),
    (privacy_mode, "effective_privacy_mode"),
    (privacy_mode, "resolve_model_for_request"),
    (privacy_mode, "resolve_job_model"),
    (privacy_mode, "assert_remote_allowed"),
    (config, "is_model_enabled"),
    (config, "model_disabled_reason"),
)


@pytest.fixture(autouse=True)
def _policy_is_not_stubbed(monkeypatch):
    # Requesting ``monkeypatch`` makes this fixture tear down BEFORE the patches are undone,
    # so the identity check below sees what the test actually ran against.
    before = [(mod, name, getattr(mod, name)) for mod, name in _GUARDED]
    yield
    for mod, name, original in before:
        assert getattr(mod, name) is original, f"{mod.__name__}.{name} was patched"


@pytest.fixture
def client():
    import main

    with TestClient(main.app) as c:
        yield c


class _Adapter:
    """Stands in for the Anthropic adapter: the construction is what a refusal prevents."""

    def __init__(self, **kw):
        self.kw = kw


@pytest.fixture
def world(client, monkeypatch):
    """The fake store, the registry and a signed-in member ``alice`` with an online key."""
    store = PrivacyFakeStore()
    monkeypatch.setitem(config._instances, "metadata_store", store)
    install(monkeypatch, models={"claude": dict(_CLAUDE)})
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-privacy-surfaces-access-secret-do-not-use")
    # credentials: the key walk finds a key, and the adapter is not really built.
    monkeypatch.setattr("services.llm_connector_map.key_tier", lambda *a, **k: "user")
    monkeypatch.setattr("services.llm_connector_map.effective_api_key", lambda *a, **k: "sk-test")
    monkeypatch.setattr("adapters.anthropic_llm.AnthropicLLM", _Adapter)
    monkeypatch.setattr("services.egress_guard.wrap_llm_provider_egress", lambda a, **k: a)
    monkeypatch.setattr("services.circuit_breaker.wrap_llm_provider", lambda a, k: a)
    for key in [k for k in config._instances if str(k).startswith("llm:")]:
        monkeypatch.delitem(config._instances, key)
    return store


def _seed(world, column: str) -> bool:
    household, member, allowed = _COLUMNS[column]
    world.app_settings["privacy_mode"] = household
    if member:
        world.privacy_user["alice"] = member
    return allowed


def _hdr() -> dict[str, str]:
    from auth import mint_access_token

    return {"Authorization": f"Bearer {mint_access_token('alice', 'user')}"}


def _chat(client, path: str, monkeypatch) -> tuple[object, list[str]]:
    """POST a one-line chat for ``claude``; return the response and the models ``ask`` got."""
    import routes.api_v1.chat as v1_chat
    import routes.chat as legacy_chat

    seen: list[str] = []

    def fake_ask(question, *, model, **kw):
        seen.append(model)
        return "the answer"

    monkeypatch.setattr(v1_chat, "ask", fake_ask)
    monkeypatch.setattr(legacy_chat, "ask", fake_ask)
    resp = client.post(
        path,
        headers=_hdr(),
        json={"model": "claude", "stream": False, "messages": [{"role": "user", "content": "hi"}]},
    )
    return resp, seen


# Each surface answers: did an online AI model get through?
def _provider(client, monkeypatch) -> bool:
    try:
        config.get_llm_provider("claude", user_id="alice")
    except privacy_mode.PrivacyModeBlocked:
        return False
    return True


def _disabled_reason(client, monkeypatch) -> bool:
    return config.model_disabled_reason("claude", user_id="alice") != "privacy_mode"


def _api_models(client, monkeypatch) -> bool:
    body = client.get("/api/v1/models", headers=_hdr()).json()
    claude = {m["id"]: m for m in body["models"]}["claude"]
    return claude["disabled_reason"] != "privacy_mode" and claude["enabled"]


def _legacy_models(client, monkeypatch) -> bool:
    ids = [m["id"] for m in client.get("/v1/models", headers=_hdr()).json()["data"]]
    return "claude" in ids


def _api_chat(client, monkeypatch) -> bool:
    resp, seen = _chat(client, "/api/v1/chat/completions", monkeypatch)
    assert resp.status_code == 200, resp.text
    assert seen in (["claude"], ["gemma-standard"]), seen
    if seen == ["gemma-standard"]:
        assert resp.json()["lumogis"]["privacy"]["fallback_applied"] is True
    return seen == ["claude"]


def _legacy_chat(client, monkeypatch) -> bool:
    resp, seen = _chat(client, "/v1/chat/completions", monkeypatch)
    assert resp.status_code == 200, resp.text
    assert seen in (["claude"], ["gemma-standard"]), seen
    if seen == ["gemma-standard"]:
        assert resp.json()["lumogis"]["privacy"]["fallback_applied"] is True
    return seen == ["claude"]


def _auto(client, monkeypatch) -> bool:
    cand = routing.choose_candidate(
        routing.AUTO_MODEL_ID,
        user_id="alice",
        history_tokens=10,
        member_tokens=0,
        history_class=routing.DataClass.typed,
        route_hint="cloud",
        cache={},
    )
    if cand.path != "cloud":
        assert cand.reasons == ("local_only_policy",)
    return cand.path == "cloud"


def _followups(client, monkeypatch) -> bool:
    from routes.api_v1 import chat_followups

    effective, _provider_obj, _local, outcome, _exc = chat_followups._check_model("claude", "alice")
    if effective == "claude" and outcome is None:
        return True
    assert outcome in ("privacy_blocked", "model_disabled") or effective == "gemma-standard", (
        effective,
        outcome,
    )
    return False


def _job(client, monkeypatch) -> bool:
    return privacy_mode.resolve_job_model("claude", "alice") == "claude"


def _egress(client, monkeypatch) -> bool:
    hosts = egress_guard.build_allowlist(user_id="alice", for_ceiling=False)
    return "api.anthropic.com" in hosts


def _me_shell(client, monkeypatch) -> bool:
    return client.get("/api/v1/me/shell", headers=_hdr()).json()["online_ai_allowed"]


_SURFACES = {
    "get_llm_provider": _provider,
    "model_disabled_reason": _disabled_reason,
    "api_models": _api_models,
    "legacy_models": _legacy_models,
    "api_chat": _api_chat,
    "legacy_chat": _legacy_chat,
    "auto_router": _auto,
    "followups": _followups,
    "background_job": _job,
    "egress_allowlist": _egress,
    "me_shell": _me_shell,
}


@pytest.mark.parametrize("column", list(_COLUMNS))
@pytest.mark.parametrize("surface", list(_SURFACES))
def test_surface_refuses_online_ai_below_top_level(world, client, monkeypatch, surface, column):
    allowed = _seed(world, column)
    assert _SURFACES[surface](client, monkeypatch) is allowed


@pytest.mark.parametrize("column", [c for c in _COLUMNS if not _COLUMNS[c][2]])
@pytest.mark.parametrize("path", ["/api/v1/chat/completions", "/v1/chat/completions"])
def test_chat_answers_403_when_refused_and_no_local_model(world, client, monkeypatch, path, column):
    _seed(world, column)
    models = {"claude": dict(_CLAUDE)}
    monkeypatch.setattr(config, "_models_config", models)  # no local model at all
    resp, seen = _chat(client, path, monkeypatch)
    assert resp.status_code == 403, resp.text
    assert resp.json()["error"]["code"] == "privacy_mode_blocked"
    assert seen == []


def test_the_ceiling_allowlist_follows_the_household_level(world, monkeypatch):
    # At the cleaned level the ceiling holds the online AI hosts: it is fixed at start, and an
    # approved question could not leave otherwise. The lock on each call decides what does.
    for level, expect in (
        ("local_only", False),
        ("allow_lookups", False),
        ("allow_cleaned", True),
        ("allow_cloud", True),
    ):
        world.app_settings["privacy_mode"] = level
        hosts = egress_guard.build_allowlist(user_id=None, for_ceiling=True)
        assert ("api.anthropic.com" in hosts) is expect, level


@pytest.mark.parametrize("path", ["/api/v1/chat/completions", "/v1/chat/completions"])
def test_a_level_lowered_during_an_answer_is_a_privacy_refusal(world, client, monkeypatch, path):
    """The lock can refuse a later call of the same answer (LUM-1125): 403, not "unavailable"."""
    import routes.api_v1.chat as v1_chat
    import routes.chat as legacy_chat

    _seed(world, "household-cloud")

    def lowered(question, *, model, user_id, **kw):
        provider = config.get_llm_provider(model, user_id=user_id)
        world.app_settings["privacy_mode"] = "allow_cleaned"
        return provider.chat([{"role": "user", "content": question}])

    monkeypatch.setattr(v1_chat, "ask", lowered)
    monkeypatch.setattr(legacy_chat, "ask", lowered)
    resp = client.post(
        path,
        headers=_hdr(),
        json={"model": "claude", "stream": False, "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 403, resp.text
    assert resp.json()["error"]["code"] == "privacy_mode_blocked"


def test_a_streamed_answer_names_the_privacy_level_when_the_lock_refuses(world):
    import loop

    said = loop._friendly_error(privacy_mode.PrivacyModeBlocked("claude"))
    assert "privacy level" in said


def test_a_background_task_does_not_report_a_refusal_as_a_bug(world, caplog):
    from models.structured_tasks import SignalReply

    from services import structured_output

    _seed(world, "household-cloud")
    provider = config.get_llm_provider("claude", user_id="alice")
    world.app_settings["privacy_mode"] = "allow_cleaned"
    result = structured_output.structured_call(
        "signal_enrichment",
        SignalReply,
        provider=provider,
        model="claude",
        messages=[{"role": "user", "content": "x"}],
        system="s",
        max_tokens=64,
    )
    assert result.ok is False
    assert "a bug" not in caplog.text
