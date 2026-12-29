# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Unit tests for cloud LLM privacy mode (LUM-194)."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch

import pytest
from models.privacy_mode import InstancePrivacyMode
from models.privacy_mode import PrivacyUserRestriction
from services.privacy_mode import PrivacyModeBlocked
from services.privacy_mode import assert_remote_allowed
from services.privacy_mode import effective_privacy_mode
from services.privacy_mode import is_remote_model
from services.privacy_mode import resolve_local_fallback_model
from services.privacy_mode import resolve_model_for_request

import config


class PrivacyFakeStore:
    def __init__(self):
        self.app_settings: dict[str, str] = {}
        self.privacy_user: dict[str, str] = {}
        self.audit_rows: list[dict] = []

    def ping(self) -> bool:
        return True

    def execute(self, query: str, params: tuple | None = None) -> None:
        q = " ".join(query.lower().split())
        params = params or ()
        # The member upsert also says "on conflict", so test it before app_settings.
        if "delete from privacy_user_settings" in q:
            self.privacy_user.pop(params[0], None)
        elif "insert into privacy_user_settings" in q:
            self.privacy_user[params[0]] = params[1]
        elif "insert into app_settings" in q or "on conflict" in q:
            self.app_settings[params[0]] = params[1]
        elif "insert into audit_log" in q:
            self.audit_rows.append({"params": params})

    def fetch_one(self, query: str, params: tuple | None = None) -> dict | None:
        q = " ".join(query.lower().split())
        params = params or ()
        if "from app_settings" in q:
            v = self.app_settings.get(params[0])
            return {"value": v} if v is not None else None
        if "from privacy_user_settings" in q:
            r = self.privacy_user.get(params[0])
            return {"restriction": r} if r else None
        return None

    def fetch_all(self, query: str, params: tuple | None = None) -> list:
        return []

    def close(self) -> None:
        pass

    @contextmanager
    def transaction(self):
        yield


_FAKE_MODELS = {
    "claude": {"adapter": "anthropic", "api_key_env": "ANTHROPIC_API_KEY"},
    "chatgpt": {"adapter": "openai", "api_key_env": "OPENAI_API_KEY"},
    "llama": {"adapter": "openai", "base_url": "http://ollama:11434/v1"},
    "remote_no_key": {"adapter": "openai", "base_url": "http://remote-llm:8080/v1"},
}


@pytest.fixture
def privacy_store(monkeypatch):
    store = PrivacyFakeStore()
    monkeypatch.setitem(config._instances, "metadata_store", store)
    monkeypatch.setattr(config, "get_all_models_config", lambda: dict(_FAKE_MODELS))
    monkeypatch.setattr(
        config,
        "get_model_config",
        lambda name: dict(_FAKE_MODELS[name]),
    )
    monkeypatch.setattr(
        config,
        "is_local_model",
        lambda name: "ollama" in (_FAKE_MODELS.get(name, {}).get("base_url") or "").lower(),
    )
    monkeypatch.setattr("auth.auth_enabled", lambda: False)
    yield store


def test_absent_app_settings_defaults_local_only_fresh_install(privacy_store):
    pol = effective_privacy_mode("default")
    assert pol.effective == InstancePrivacyMode.LOCAL_ONLY
    assert pol.instance_mode == InstancePrivacyMode.LOCAL_ONLY


def test_instance_allow_cloud_user_inherit_allows_remote(privacy_store, monkeypatch):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    monkeypatch.setattr("auth.auth_enabled", lambda: True)
    pol = effective_privacy_mode("alice")
    assert pol.effective == InstancePrivacyMode.ALLOW_CLOUD
    assert_remote_allowed("claude", "alice")


def test_instance_local_only_blocks_remote_is_model_enabled(privacy_store):
    assert config.is_model_enabled("claude", _privacy_blocks_remote=True) is False
    assert config.is_model_enabled("llama", _privacy_blocks_remote=True) is True


def test_keyless_remote_base_url_blocked_under_local_only(privacy_store):
    assert is_remote_model("remote_no_key") is True
    with pytest.raises(PrivacyModeBlocked):
        assert_remote_allowed("remote_no_key", "default")


def test_user_local_only_restriction_when_instance_allow_cloud(privacy_store, monkeypatch):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    privacy_store.privacy_user["alice"] = "local_only"
    monkeypatch.setattr("auth.auth_enabled", lambda: True)
    pol = effective_privacy_mode("alice")
    assert pol.effective == InstancePrivacyMode.LOCAL_ONLY


def test_effective_privacy_mode_none_user_uses_instance_only_auth_on(privacy_store, monkeypatch):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    privacy_store.privacy_user["alice"] = "local_only"
    monkeypatch.setattr("auth.auth_enabled", lambda: True)
    pol = effective_privacy_mode(None)
    assert pol.effective == InstancePrivacyMode.ALLOW_CLOUD
    assert pol.user_restriction == PrivacyUserRestriction.INHERIT


def test_resolve_model_for_request_swaps_remote_to_local_on_chat_path(privacy_store):
    model, meta = resolve_model_for_request("claude", "default")
    assert model == "llama"
    assert meta is not None
    assert meta["fallback_applied"] is True
    assert meta["requested_model"] == "claude"


def test_get_llm_provider_raises_privacy_mode_blocked_before_cache(privacy_store):
    with patch("services.privacy_mode.record_privacy_block"):
        with pytest.raises(PrivacyModeBlocked):
            config.get_llm_provider("claude", user_id="default")


def test_resolve_local_fallback_prefers_default_model_when_local(privacy_store):
    privacy_store.app_settings["default_model"] = "llama"
    assert resolve_local_fallback_model("default") == "llama"


def test_record_privacy_block_writes_audit_row(privacy_store):
    from services.privacy_mode import record_privacy_block

    with patch("services.privacy_mode.write_audit") as mock_write:
        record_privacy_block(requested_model="claude", user_id="default")
        mock_write.assert_called_once()
        entry = mock_write.call_args[0][0]
        assert entry.action_name == "privacy_mode_block"
        assert entry.connector == "llm"
        assert entry.mode == "privacy_gate"


def test_auth_off_ignores_privacy_user_settings(privacy_store, monkeypatch):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    privacy_store.privacy_user["default"] = "local_only"
    monkeypatch.setattr("auth.auth_enabled", lambda: False)
    pol = effective_privacy_mode("default")
    assert pol.effective == InstancePrivacyMode.ALLOW_CLOUD


def test_post_migration_allow_cloud_seed_preserves_cloud_access(privacy_store, monkeypatch):
    """Simulates migration 043 seeding privacy_mode=allow_cloud on upgrade."""
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    privacy_store.app_settings["OPENAI_API_KEY"] = "sk-test"
    monkeypatch.setattr("auth.auth_enabled", lambda: True)
    pol = effective_privacy_mode("alice")
    assert pol.effective == InstancePrivacyMode.ALLOW_CLOUD
    assert_remote_allowed("claude", "alice")


def test_fresh_install_stays_local_only_even_with_legacy_api_key_row(privacy_store):
    """Absent privacy_mode row defaults local-only (no cloud signals in migration)."""
    privacy_store.app_settings["OPENAI_API_KEY"] = "sk-test"
    pol = effective_privacy_mode("default")
    assert pol.effective == InstancePrivacyMode.LOCAL_ONLY


def test_privacy_gate_precedes_credential_resolution(privacy_store):
    with patch("services.privacy_mode.record_privacy_block"):
        with patch("services.llm_connector_map.effective_api_key") as mock_key:
            mock_key.side_effect = AssertionError(
                "credentials must not resolve before privacy gate"
            )
            with pytest.raises(PrivacyModeBlocked):
                config.get_llm_provider("claude", user_id="default")
            mock_key.assert_not_called()


def test_egress_guard_disabled_does_not_alter_privacy_gate(privacy_store, monkeypatch):
    monkeypatch.delenv("LUMOGIS_FF_EGRESS_GUARD", raising=False)
    with patch("services.privacy_mode.record_privacy_block"):
        with pytest.raises(PrivacyModeBlocked):
            config.get_llm_provider("claude", user_id="default")


# ---------------------------------------------------------------------------
# LUM-881 — disabled_reason against the real privacy store
# ---------------------------------------------------------------------------


def test_reason_privacy_mode_for_keyless_remote_under_local_only(privacy_store):
    assert config.model_disabled_reason("remote_no_key") == "privacy_mode"


def test_reason_none_for_keyless_remote_under_allow_cloud(privacy_store):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    assert config.model_disabled_reason("remote_no_key") is None


def test_reason_privacy_mode_from_user_restriction(privacy_store, monkeypatch):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    privacy_store.privacy_user["alice"] = "local_only"
    monkeypatch.setattr("auth.auth_enabled", lambda: True)
    assert config.model_disabled_reason("remote_no_key", user_id="alice") == "privacy_mode"


def test_models_route_end_to_end_reasons(privacy_store, monkeypatch):
    """The one route test with nothing reason-related patched: real
    ``model_disabled_reason`` and real ``blocks_remote_models`` against the store."""
    import main
    from fastapi.testclient import TestClient

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    with TestClient(main.app) as client:

        def reasons() -> dict:
            body = client.get("/api/v1/models").json()
            for d in body["models"]:
                assert (d["disabled_reason"] is None) == d["enabled"]
            return {d["id"]: d["disabled_reason"] for d in body["models"]}

        local_only = reasons()
        assert local_only["remote_no_key"] == "privacy_mode"
        assert local_only["llama"] is None
        assert local_only["claude"] == "no_credentials"

        privacy_store.app_settings["privacy_mode"] = "allow_cloud"
        assert reasons()["remote_no_key"] is None


# ---------------------------------------------------------------------------
# LUM-1092 — three privacy levels and the one `allows` check
# ---------------------------------------------------------------------------

import logging  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from models.privacy_mode import OutboundUse  # noqa: E402
from services.privacy_mode import allows  # noqa: E402
from services.privacy_mode import blocks_remote_models  # noqa: E402

from services import privacy_mode  # noqa: E402

_LEVELS = ["local_only", "allow_lookups", "allow_cleaned", "allow_cloud"]
_USES_OF = {
    "local_only": set(),
    "allow_lookups": {OutboundUse.ONLINE_LOOKUP},
    "allow_cleaned": {OutboundUse.ONLINE_LOOKUP, OutboundUse.ONLINE_AI_CLEANED},
    "allow_cloud": {
        OutboundUse.ONLINE_LOOKUP,
        OutboundUse.ONLINE_AI_CLEANED,
        OutboundUse.ONLINE_AI,
    },
}
# (household level, member's own choice) -> effective level; written out, not computed.
_EFFECTIVE = {
    ("local_only", "inherit"): "local_only",
    ("local_only", "allow_lookups"): "local_only",
    ("local_only", "local_only"): "local_only",
    ("allow_lookups", "inherit"): "allow_lookups",
    ("allow_lookups", "allow_lookups"): "allow_lookups",
    ("allow_lookups", "local_only"): "local_only",
    ("local_only", "allow_cleaned"): "local_only",
    ("allow_lookups", "allow_cleaned"): "allow_lookups",
    ("allow_cleaned", "inherit"): "allow_cleaned",
    ("allow_cleaned", "allow_cleaned"): "allow_cleaned",
    ("allow_cleaned", "allow_lookups"): "allow_lookups",
    ("allow_cleaned", "local_only"): "local_only",
    ("allow_cloud", "allow_cleaned"): "allow_cleaned",
    ("allow_cloud", "inherit"): "allow_cloud",
    ("allow_cloud", "allow_lookups"): "allow_lookups",
    ("allow_cloud", "local_only"): "local_only",
}


@pytest.fixture
def cleaned_on(monkeypatch):
    """A computer that can run the text cleaner."""
    # The offer needs a computer that can run the text cleaner; the test machine may be smaller.
    monkeypatch.setattr("services.graph_status.total_memory_bytes", lambda: 32 * 1024**3)


@pytest.fixture
def auth_on(monkeypatch):
    monkeypatch.setattr("auth.auth_enabled", lambda: True)


@pytest.mark.parametrize("use", list(OutboundUse))
@pytest.mark.parametrize(
    "member", [None, "inherit", "allow_cleaned", "allow_lookups", "local_only"]
)
@pytest.mark.parametrize("household", _LEVELS)
def test_allows_matrix(privacy_store, auth_on, cleaned_on, household, member, use):
    privacy_store.app_settings["privacy_mode"] = household
    if member is not None:
        privacy_store.privacy_user["alice"] = member
    effective = _EFFECTIVE[(household, member or "inherit")]
    assert allows("alice", use) is (use in _USES_OF[effective])


@pytest.mark.parametrize("household,member", list(_EFFECTIVE))
def test_effective_level_table(household, member):
    got = privacy_mode._effective_level(
        InstancePrivacyMode(household), PrivacyUserRestriction(member)
    )
    assert got.value == _EFFECTIVE[(household, member)]


def test_allows_none_user_reads_household_level(privacy_store, auth_on):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    privacy_store.privacy_user["alice"] = "local_only"
    assert allows(None, OutboundUse.ONLINE_AI) is True
    assert allows("alice", OutboundUse.ONLINE_AI) is False


def test_allows_auth_off_ignores_member_choice(privacy_store):
    privacy_store.app_settings["privacy_mode"] = "allow_lookups"
    privacy_store.privacy_user["alice"] = "local_only"
    assert allows("alice", OutboundUse.ONLINE_LOOKUP) is True
    assert allows("alice", OutboundUse.ONLINE_AI) is False


def test_allows_fails_closed_when_level_unreadable(privacy_store, monkeypatch, caplog):
    def boom(uid):
        raise RuntimeError("store down")

    monkeypatch.setattr(privacy_mode, "effective_privacy_mode", boom)
    with caplog.at_level(logging.WARNING, logger="services.privacy_mode"):
        assert allows("alice", OutboundUse.ONLINE_AI) is False
        assert allows("alice", OutboundUse.ONLINE_LOOKUP) is False
    assert "level unreadable (RuntimeError); refusing online_ai" in caplog.text
    assert "alice" not in caplog.text


def test_allows_never_raises_on_store_error(privacy_store, auth_on, monkeypatch, caplog):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    assert allows("alice", OutboundUse.ONLINE_AI) is True

    def boom(*a, **k):
        raise RuntimeError("store down")

    monkeypatch.setattr(privacy_store, "fetch_one", boom)
    with caplog.at_level(logging.WARNING, logger="services.privacy_mode"):
        assert allows("alice", OutboundUse.ONLINE_AI) is False
        assert allows(None, OutboundUse.ONLINE_LOOKUP) is False
    assert caplog.text.count("level unreadable") == 2

    monkeypatch.undo()
    monkeypatch.setattr(config, "get_metadata_store", boom)
    assert allows("alice", OutboundUse.ONLINE_AI) is False


@pytest.mark.parametrize("bad", ["online_ai", None, 3])
def test_allows_refuses_non_member_use(privacy_store, bad):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    assert allows("alice", bad) is False


def test_allows_unknown_level_fails_closed(monkeypatch):
    monkeypatch.setattr(
        privacy_mode, "effective_privacy_mode", lambda uid: SimpleNamespace(effective="bogus")
    )
    assert allows("alice", OutboundUse.ONLINE_LOOKUP) is False
    assert allows("alice", OutboundUse.ONLINE_AI) is False


def test_unknown_stored_member_choice_reads_local_only(privacy_store, auth_on):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    privacy_store.privacy_user["alice"] = "bogus"
    assert effective_privacy_mode("alice").effective == InstancePrivacyMode.LOCAL_ONLY


def test_unknown_stored_household_level_reads_local_only(privacy_store):
    privacy_store.app_settings["privacy_mode"] = "bogus"
    assert effective_privacy_mode(None).effective == InstancePrivacyMode.LOCAL_ONLY


@pytest.mark.parametrize("member", [None, "inherit", "local_only"])
@pytest.mark.parametrize(
    "settings,old_answer",
    [
        ({}, False),
        ({"privacy_mode": "local_only"}, False),
        ({"privacy_mode": "local_only", "privacy_mode_locked": "true"}, False),
        ({"privacy_mode": "allow_cloud"}, True),
    ],
)
def test_carry_over_each_starting_state(privacy_store, auth_on, settings, old_answer, member):
    """Every state a 0.17 install can hold reads as before: the old answer is written out."""
    privacy_store.app_settings.update(settings)
    if member is not None:
        privacy_store.privacy_user["alice"] = member
    expected = old_answer and member != "local_only"
    assert allows("alice", OutboundUse.ONLINE_AI) is expected
    if settings.get("privacy_mode_locked"):
        assert effective_privacy_mode("alice").effective == InstancePrivacyMode.LOCAL_ONLY


def test_lock_setting_is_not_read(privacy_store):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    privacy_store.app_settings["privacy_mode_locked"] = "true"
    assert effective_privacy_mode(None).effective == InstancePrivacyMode.ALLOW_CLOUD


def test_blocks_remote_models_is_not_allows_online_ai(privacy_store):
    """Trap 2: 'not local_only' used to mean cloud; the middle level must still block."""
    for level in _LEVELS:
        privacy_store.app_settings["privacy_mode"] = level
        assert blocks_remote_models(None) is (level != "allow_cloud")
    privacy_store.app_settings["privacy_mode"] = "allow_lookups"
    assert blocks_remote_models(None) is True


def test_instance_effective_follows_household_level(privacy_store, auth_on):
    """Trap 1: `instance_effective` used to collapse anything but local_only to allow_cloud."""
    privacy_store.app_settings["privacy_mode"] = "allow_lookups"
    pol = effective_privacy_mode(None)
    assert pol.instance_effective is InstancePrivacyMode.ALLOW_LOOKUPS
    assert pol.effective is InstancePrivacyMode.ALLOW_LOOKUPS
    assert privacy_mode.get_instance_privacy_settings()["privacy_effective"] == "allow_lookups"


def test_lookups_level_blocks_remote_model_with_audit(privacy_store):
    privacy_store.app_settings["privacy_mode"] = "allow_lookups"
    with patch("services.privacy_mode.write_audit") as mock_write:
        with pytest.raises(PrivacyModeBlocked) as exc:
            assert_remote_allowed("claude", None)
    assert exc.value.effective_policy == "allow_lookups"
    mock_write.assert_called_once()
    import json

    summary = json.loads(mock_write.call_args[0][0].input_summary)
    assert summary["decline_type"] == "external_call_denied"
    assert "instance_locked" not in summary


def test_lookups_level_falls_back_to_local_on_chat_path(privacy_store):
    privacy_store.app_settings["privacy_mode"] = "allow_lookups"
    model, meta = resolve_model_for_request("claude", None)
    assert model == "llama"
    assert "privacy level keeps this answer on this computer" in meta["message"]


def test_refusal_path_fails_closed_when_policy_unreadable(privacy_store, monkeypatch):
    def boom(uid):
        raise RuntimeError("store down")

    monkeypatch.setattr(privacy_mode, "effective_privacy_mode", boom)
    with patch("services.privacy_mode.write_audit") as mock_write:
        with pytest.raises(PrivacyModeBlocked) as exc:
            assert_remote_allowed("claude", "alice")
    assert exc.value.effective_policy == "local_only"
    mock_write.assert_not_called()


def test_refusal_after_flaky_read_writes_no_contradicting_audit_row(privacy_store, monkeypatch):
    calls = {"n": 0}
    open_policy = SimpleNamespace(
        effective=InstancePrivacyMode.ALLOW_CLOUD,
        instance_mode=InstancePrivacyMode.ALLOW_CLOUD,
        user_restriction=PrivacyUserRestriction.INHERIT,
    )

    def flaky(uid):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("blip")
        return open_policy

    monkeypatch.setattr(privacy_mode, "effective_privacy_mode", flaky)
    with patch("services.privacy_mode.write_audit") as mock_write:
        with pytest.raises(PrivacyModeBlocked) as exc:
            assert_remote_allowed("claude", "alice")
    assert exc.value.effective_policy == "local_only"
    mock_write.assert_not_called()


def test_reason_privacy_mode_under_lookups_level(privacy_store):
    privacy_store.app_settings["privacy_mode"] = "allow_lookups"
    assert config.model_disabled_reason("remote_no_key") == "privacy_mode"


@pytest.mark.parametrize(
    "household,choices",
    [
        ("local_only", ["local_only"]),
        ("allow_lookups", ["local_only", "allow_lookups"]),
        ("allow_cleaned", ["local_only", "allow_lookups", "allow_cleaned"]),
        ("allow_cloud", ["local_only", "allow_lookups", "allow_cleaned", "allow_cloud"]),
    ],
)
def test_me_privacy_choices_per_household_level(privacy_store, auth_on, household, choices):
    privacy_store.app_settings["privacy_mode"] = household
    assert privacy_mode.get_me_privacy_mode("alice")["choices"] == choices


def test_patch_allow_lookups_refused_under_local_only(privacy_store, auth_on):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        privacy_mode.patch_me_privacy_mode("alice", PrivacyUserRestriction.ALLOW_LOOKUPS)
    assert exc.value.status_code == 403
    assert "alice" not in privacy_store.privacy_user


def test_a_refused_level_saves_nothing_of_the_same_request(privacy_store, auth_on, monkeypatch):
    from fastapi import HTTPException
    from models.privacy_mode import MePrivacyModePatch
    from routes.api_v1.privacy_mode import patch_my_privacy_mode

    saved = []
    monkeypatch.setattr(privacy_mode, "set_health_may_go_online", lambda *a: saved.append(a))
    privacy_store.app_settings["privacy_mode"] = "allow_lookups"
    body = MePrivacyModePatch(health_online=False, user_restriction="allow_cleaned")
    with pytest.raises(HTTPException) as exc:
        patch_my_privacy_mode(body, SimpleNamespace(user_id="alice"))
    assert exc.value.status_code == 403
    assert saved == [] and "alice" not in privacy_store.privacy_user


def test_patch_allow_lookups_under_allow_cloud(privacy_store, auth_on):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    out = privacy_mode.patch_me_privacy_mode("alice", PrivacyUserRestriction.ALLOW_LOOKUPS)
    assert out["privacy_effective"] == "allow_lookups"
    assert allows("alice", OutboundUse.ONLINE_AI) is False
    assert allows("alice", OutboundUse.ONLINE_LOOKUP) is True


def test_patch_inherit_refused_when_household_local_only_and_choice_stored(privacy_store, auth_on):
    from fastapi import HTTPException

    privacy_store.privacy_user["alice"] = "local_only"
    with pytest.raises(HTTPException) as exc:
        privacy_mode.patch_me_privacy_mode("alice", PrivacyUserRestriction.INHERIT)
    assert exc.value.status_code == 403
    assert privacy_store.privacy_user["alice"] == "local_only"


def test_patch_inherit_clears_choice_under_allow_cloud(privacy_store, auth_on):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    privacy_store.privacy_user["alice"] = "local_only"
    privacy_mode.patch_me_privacy_mode("alice", PrivacyUserRestriction.INHERIT)
    assert "alice" not in privacy_store.privacy_user
    assert allows("alice", OutboundUse.ONLINE_AI) is True


def test_member_choice_does_not_affect_other_member(privacy_store, auth_on):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    privacy_store.privacy_user["alice"] = "local_only"
    assert allows("bob", OutboundUse.ONLINE_AI) is True


def test_instance_settings_have_no_lock_key(privacy_store):
    assert set(privacy_mode.get_instance_privacy_settings()) == {
        "privacy_mode",
        "privacy_effective",
        "privacy_choices",
        "privacy_cleaned_offer",
        "privacy_text_cleaner",
    }


# ---------------------------------------------------------------------------
# LUM-1125 — "Online AI, cleaned": the switch, the one-time offer, who may choose it
# ---------------------------------------------------------------------------


def test_an_old_env_line_that_names_the_removed_flag_changes_nothing(
    privacy_store, auth_on, monkeypatch
):
    monkeypatch.setenv("LUMOGIS_FF_CLEANED_ONLINE_AI", "false")
    privacy_store.app_settings["privacy_mode"] = "allow_cleaned"
    assert effective_privacy_mode("alice").effective == InstancePrivacyMode.ALLOW_CLEANED
    assert allows("alice", OutboundUse.ONLINE_AI_CLEANED) is True
    assert privacy_mode.get_instance_privacy_settings()["privacy_choices"] == _LEVELS


def test_the_four_levels_are_offered_in_order(privacy_store, auth_on, cleaned_on):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    assert privacy_mode.get_instance_privacy_settings()["privacy_choices"] == _LEVELS
    assert privacy_mode.get_me_privacy_mode("alice")["choices"] == _LEVELS
    privacy_store.app_settings["privacy_mode"] = "allow_cleaned"
    assert privacy_mode.get_me_privacy_mode("alice")["choices"] == _LEVELS[:3]


@pytest.mark.parametrize("household", ["local_only", "allow_lookups"])
def test_a_member_cannot_store_cleaned_above_the_household(
    privacy_store, auth_on, cleaned_on, household
):
    from fastapi import HTTPException

    privacy_store.app_settings["privacy_mode"] = household
    with pytest.raises(HTTPException) as exc:
        privacy_mode.patch_me_privacy_mode("alice", PrivacyUserRestriction.ALLOW_CLEANED)
    assert exc.value.status_code == 403
    assert privacy_store.privacy_user == {}


def test_a_member_chooses_cleaned_under_online_ai_allowed(privacy_store, auth_on, cleaned_on):
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    out = privacy_mode.patch_me_privacy_mode("alice", PrivacyUserRestriction.ALLOW_CLEANED)
    assert out["privacy_effective"] == "allow_cleaned"
    assert allows("alice", OutboundUse.ONLINE_AI) is False
    assert allows("bob", OutboundUse.ONLINE_AI) is True


def test_the_cleaned_level_is_offered_once_to_a_household_with_online_ai(
    privacy_store, cleaned_on, monkeypatch
):
    def offered():
        return privacy_mode.get_instance_privacy_settings()["privacy_cleaned_offer"]

    assert offered() is False  # a new household chooses among four levels anyway
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    assert offered() is True
    # Keeping the level answers the offer for good.
    privacy_store.app_settings.update(
        privacy_mode.household_level_updates(InstancePrivacyMode.ALLOW_CLOUD)
    )
    assert privacy_store.app_settings["privacy_mode"] == "allow_cloud"
    assert offered() is False


def test_no_offer_on_a_computer_that_cannot_run_the_text_cleaner(
    privacy_store, cleaned_on, monkeypatch
):
    from services import graph_status

    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    seen = {}
    for total in (8, 32, None):
        monkeypatch.setattr(graph_status, "total_memory_bytes", lambda t=total: t and t * 1024**3)
        out = privacy_mode.get_instance_privacy_settings()
        seen[total] = (out["privacy_text_cleaner"], out["privacy_cleaned_offer"])
    assert seen == {8: ("low_memory", False), 32: ("off", True), None: ("off", True)}
    monkeypatch.setattr("config.get_text_cleaner", lambda: object())
    assert privacy_mode.get_instance_privacy_settings()["privacy_text_cleaner"] == "on"


@pytest.mark.parametrize(
    "household,member",
    [("local_only", "allow_lookups"), ("allow_lookups", "allow_lookups")],
)
def test_household_lowered_below_a_stored_choice(privacy_store, auth_on, household, member):
    privacy_store.app_settings["privacy_mode"] = household
    privacy_store.privacy_user["alice"] = member
    out = privacy_mode.get_me_privacy_mode("alice")
    assert out["privacy_effective"] == household
    assert out["choices"] == _LEVELS[: _LEVELS.index(household) + 1]


def test_household_raised_after_a_member_chose_lookups(privacy_store, auth_on):
    privacy_store.privacy_user["alice"] = "allow_lookups"
    privacy_store.app_settings["privacy_mode"] = "allow_cloud"
    assert effective_privacy_mode("alice").effective == InstancePrivacyMode.ALLOW_LOOKUPS


def test_allows_or_raise_and_allows_agree(privacy_store):
    from models.privacy_mode import InstancePrivacyMode
    from services.privacy_mode import allows_or_raise

    for level in InstancePrivacyMode:
        privacy_store.app_settings["privacy_mode"] = level.value
        for use in OutboundUse:
            assert allows_or_raise("alice", use) is allows("alice", use)


def test_allows_or_raise_raises_on_unreadable_level_while_allows_stays_false(
    privacy_store, monkeypatch, caplog
):
    from services.privacy_mode import PrivacyLevelUnreadable
    from services.privacy_mode import allows_or_raise

    def boom(uid):
        raise RuntimeError("store down: secret-detail")

    monkeypatch.setattr(privacy_mode, "effective_privacy_mode", boom)
    with pytest.raises(PrivacyLevelUnreadable) as info:
        allows_or_raise("alice", OutboundUse.ONLINE_LOOKUP)
    assert "secret-detail" not in str(info.value)
    with caplog.at_level(logging.WARNING, logger="services.privacy_mode"):
        assert allows("alice", OutboundUse.ONLINE_LOOKUP) is False
    assert "level unreadable (RuntimeError)" in caplog.text
