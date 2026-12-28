# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-928: LLM keys move from plaintext ``app_settings`` into the system tier.

The move must never change the key chat uses today and never delete the only
readable copy of a key, so every "left in place" outcome is tested next to the
"moved" one it could be confused with.
"""

from __future__ import annotations

import pytest
from tests._app_settings_fake import AppSettingsTiersStore
from tests.test_credential_tiers_routes import _TEST_FERNET_KEY

from services import llm_key_migration as mig

_SECRETS = ("sk-a", "sk-b", "sk-o", "sk-old", "sk-env", "sk-sys", "sk-c", "sk-n")


@pytest.fixture
def store(monkeypatch, caplog):
    import config as _config
    from services import _credential_internals as ci

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("LUMOGIS_CREDENTIAL_KEY", _TEST_FERNET_KEY)
    monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEYS", raising=False)
    for var in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CUSTOM_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(
        _config,
        "_models_config",
        {
            "claude": {"adapter": "anthropic", "api_key_env": "ANTHROPIC_API_KEY"},
            "chatgpt": {"adapter": "openai", "api_key_env": "OPENAI_API_KEY"},
            "custom": {"adapter": "openai", "api_key_env": "CUSTOM_API_KEY"},
            "llama": {"adapter": "openai", "base_url": "http://ollama:11434/v1"},
        },
    )
    s = AppSettingsTiersStore()
    _config._instances["metadata_store"] = s
    ci.reset_for_tests()
    caplog.set_level("DEBUG")
    yield s
    # B12: no key value ever reaches a log line. ``caplog.text`` is empty in
    # teardown (each phase has its own handler), so read the call phase.
    logged = "\n".join(r.getMessage() for r in caplog.get_records("call"))
    for secret in _SECRETS:
        assert secret not in logged, secret
    _config._instances.pop("metadata_store", None)
    ci.reset_for_tests()


def _system(connector="llm_anthropic"):
    from services import credential_tiers as ct

    return ct.system_get_payload(connector)


def _audits(store):
    return [a for a in store.audit_log_rows if '"tier": "system"' in a["input_summary"]]


def test_a_mapped_key_moves_and_the_plaintext_row_goes(store):
    """B1."""
    store.app_settings["ANTHROPIC_API_KEY"] = "sk-a"
    report = mig.move_legacy_llm_keys()
    assert report.moved == ("ANTHROPIC_API_KEY",)
    assert _system() == {"api_key": "sk-a"}
    assert "ANTHROPIC_API_KEY" not in store.app_settings
    audits = _audits(store)
    assert len(audits) == 1 and '"actor": "system"' in audits[0]["input_summary"]


def test_a_second_run_does_nothing(store):
    """B2."""
    store.app_settings["ANTHROPIC_API_KEY"] = "sk-a"
    mig.move_legacy_llm_keys()
    before = len(store.audit_log_rows)
    assert mig.move_legacy_llm_keys() == mig.MoveReport()
    assert len(store.audit_log_rows) == before


def test_an_equal_existing_system_key_is_kept_and_the_copy_deleted(store):
    """B3."""
    from services import credential_tiers as ct

    ct.system_put_payload("llm_anthropic", {"api_key": "sk-sys"}, actor="admin:root")
    puts = len(_audits(store))
    store.app_settings["ANTHROPIC_API_KEY"] = " sk-sys "
    report = mig.move_legacy_llm_keys()
    assert report.kept_existing == ("ANTHROPIC_API_KEY",)
    assert _system() == {"api_key": "sk-sys"}
    assert "ANTHROPIC_API_KEY" not in store.app_settings
    assert len(_audits(store)) == puts


def test_a_read_back_mismatch_keeps_the_row(store, monkeypatch, caplog):
    """B4."""
    from services import credential_tiers as ct

    store.app_settings["ANTHROPIC_API_KEY"] = "sk-a"
    monkeypatch.setattr(ct, "system_get_payload", lambda c: {"api_key": "other"})
    report = mig.move_legacy_llm_keys()
    assert report.failed == ("ANTHROPIC_API_KEY",)
    assert store.app_settings["ANTHROPIC_API_KEY"] == "sk-a"
    assert "llm key move: ANTHROPIC_API_KEY not moved (RuntimeError)" in caplog.text


def test_one_failing_vendor_does_not_stop_the_others(store, monkeypatch):
    """B5."""
    from services import credential_tiers as ct

    real_put = ct.system_put_payload

    def put(connector, payload, *, actor):
        if connector == "llm_anthropic":
            raise RuntimeError("boom")
        return real_put(connector, payload, actor=actor)

    monkeypatch.setattr(ct, "system_put_payload", put)
    store.app_settings["ANTHROPIC_API_KEY"] = "sk-a"
    store.app_settings["OPENAI_API_KEY"] = "sk-o"
    report = mig.move_legacy_llm_keys()
    assert report.failed == ("ANTHROPIC_API_KEY",)
    assert report.moved == ("OPENAI_API_KEY",)
    assert store.app_settings == {"ANTHROPIC_API_KEY": "sk-a"}


def test_an_unmapped_vendor_key_is_left_and_named_once(store, caplog):
    """B6."""
    store.app_settings["CUSTOM_API_KEY"] = "sk-c"
    report = mig.move_legacy_llm_keys()
    assert report.left_unmapped == ("CUSTOM_API_KEY",)
    assert store.app_settings["CUSTOM_API_KEY"] == "sk-c"
    assert caplog.text.count("CUSTOM_API_KEY in app_settings is not used") == 1


def test_without_a_credential_key_nothing_changes(store, monkeypatch, caplog):
    """B7 — not even blank rows: one WARN and a report that says why."""
    from services import _credential_internals as ci

    monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEY", raising=False)
    ci.reset_for_tests()
    store.app_settings["ANTHROPIC_API_KEY"] = "sk-a"
    store.app_settings["OPENAI_API_KEY"] = "  "
    report = mig.move_legacy_llm_keys()
    assert report.skipped_reason == "no_credential_key"
    assert store.app_settings == {"ANTHROPIC_API_KEY": "sk-a", "OPENAI_API_KEY": "  "}
    assert caplog.text.count("LUMOGIS_CREDENTIAL_KEY is not set") == 1


def test_an_install_that_had_sign_in_on_reads_nothing(store, monkeypatch):
    """B8."""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    store.app_settings["ANTHROPIC_API_KEY"] = "sk-a"
    calls = []
    monkeypatch.setattr(store, "fetch_one", lambda *a, **k: calls.append(a))
    assert mig.move_legacy_llm_keys().skipped_reason == "sign_in_was_on"
    assert calls == []


def test_an_install_that_ran_without_sign_in_moves_its_keys(store, monkeypatch):
    """LUM-31: with sign-in always on, the keys of the old mode must not be stranded."""
    import auth

    monkeypatch.setattr(auth, "_env_switch_for_tests", False)
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    store.app_settings["ANTHROPIC_API_KEY"] = "sk-a"
    assert mig.move_legacy_llm_keys().moved == ("ANTHROPIC_API_KEY",)
    assert _system() == {"api_key": "sk-a"}


def test_removing_the_auth_enabled_line_later_moves_nothing(store, monkeypatch):
    """LUM-31: accounts exist, so sign-in was on; the missing line does not change that."""
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    monkeypatch.setattr("services.users.count_users", lambda: 3)
    store.app_settings["ANTHROPIC_API_KEY"] = "sk-a"
    assert mig.move_legacy_llm_keys().skipped_reason == "sign_in_was_on"
    assert store.app_settings == {"ANTHROPIC_API_KEY": "sk-a"}


def test_a_blank_row_is_cleared_without_a_write(store):
    """B9."""
    store.app_settings["ANTHROPIC_API_KEY"] = "   "
    report = mig.move_legacy_llm_keys()
    assert report.cleared_blank == ("ANTHROPIC_API_KEY",)
    assert "ANTHROPIC_API_KEY" not in store.app_settings
    assert _system() is None


def test_a_padded_value_is_stored_stripped(store):
    """B10."""
    store.app_settings["ANTHROPIC_API_KEY"] = " sk-a "
    mig.move_legacy_llm_keys()
    assert _system() == {"api_key": "sk-a"}
    assert "ANTHROPIC_API_KEY" not in store.app_settings


def test_a_store_failure_never_raises(store, monkeypatch, caplog):
    """B11."""

    def boom(*_a, **_k):
        raise RuntimeError("connection refused: INSERT ... sk-a")

    monkeypatch.setattr(store, "fetch_one", boom)
    report = mig.move_legacy_llm_keys()
    assert report.moved == ()
    assert "llm key move: failed (RuntimeError)" in caplog.text


def test_conditional_delete_leaves_a_changed_row(store):
    """B13."""
    store.app_settings["ANTHROPIC_API_KEY"] = "sk-b"
    mig._delete_legacy_row("ANTHROPIC_API_KEY", expected="sk-a")
    assert store.app_settings["ANTHROPIC_API_KEY"] == "sk-b"
    assert store.app_settings_deletes[-1] == ("ANTHROPIC_API_KEY", "sk-a")


def test_a_half_done_move_heals_on_the_next_start(store, monkeypatch):
    """B14."""
    real_delete = mig._delete_legacy_row
    monkeypatch.setattr(
        mig, "_delete_legacy_row", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
    )
    store.app_settings["ANTHROPIC_API_KEY"] = "sk-a"
    assert mig.move_legacy_llm_keys().failed == ("ANTHROPIC_API_KEY",)
    assert store.app_settings["ANTHROPIC_API_KEY"] == "sk-a"
    monkeypatch.setattr(mig, "_delete_legacy_row", real_delete)
    assert mig.move_legacy_llm_keys().kept_existing == ("ANTHROPIC_API_KEY",)
    assert "ANTHROPIC_API_KEY" not in store.app_settings


def test_a_non_text_setting_is_ignored(store, monkeypatch, caplog):
    """B15 — a mocked store in a lifespan test returns a MagicMock."""
    from unittest.mock import MagicMock

    monkeypatch.setattr(mig, "get_setting", lambda key, s: MagicMock())
    assert mig.move_legacy_llm_keys() == mig.MoveReport()
    assert "llm key move" not in caplog.text


def test_an_unreadable_system_key_keeps_the_plaintext_copy(store, monkeypatch, caplog):
    """B16 — never delete the only readable copy."""
    from services._credential_internals import CredentialUnavailable

    from services import credential_tiers as ct

    ct.system_put_payload("llm_anthropic", {"api_key": "sk-sys"}, actor="admin:root")
    store.app_settings["ANTHROPIC_API_KEY"] = "sk-a"

    def unreadable(_c):
        raise CredentialUnavailable("decrypt failed")

    monkeypatch.setattr(ct, "system_get_payload", unreadable)
    report = mig.move_legacy_llm_keys()
    assert report.failed == ("ANTHROPIC_API_KEY",)
    assert store.app_settings["ANTHROPIC_API_KEY"] == "sk-a"
    assert "cannot be read (CredentialUnavailable)" in caplog.text


def test_a_different_system_key_is_kept_and_the_copy_left(store):
    """B16, twin — chat keeps using the system key."""
    from services import credential_tiers as ct

    ct.system_put_payload("llm_anthropic", {"api_key": "sk-sys"}, actor="admin:root")
    store.app_settings["ANTHROPIC_API_KEY"] = "sk-old"
    report = mig.move_legacy_llm_keys()
    assert report.left_differs == ("ANTHROPIC_API_KEY",)
    assert _system() == {"api_key": "sk-sys"}
    assert store.app_settings["ANTHROPIC_API_KEY"] == "sk-old"


def test_a_copy_that_differs_from_the_env_key_does_not_outrank_it(store, monkeypatch):
    """B17 — chat uses the env key today, and still does after the move."""
    from services.llm_connector_map import effective_api_key

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    store.app_settings["ANTHROPIC_API_KEY"] = "sk-old"
    report = mig.move_legacy_llm_keys()
    assert report.left_differs == ("ANTHROPIC_API_KEY",)
    assert _system() is None
    assert store.app_settings["ANTHROPIC_API_KEY"] == "sk-old"
    assert effective_api_key("default", "ANTHROPIC_API_KEY") == "sk-env"


def test_a_copy_equal_to_the_env_key_is_removed_not_moved(store, monkeypatch):
    """B17, twin — the env key keeps its place, so a later .env rotation still works."""
    from services.llm_connector_map import effective_api_key

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    store.app_settings["ANTHROPIC_API_KEY"] = "sk-env"
    assert mig.move_legacy_llm_keys().kept_existing == ("ANTHROPIC_API_KEY",)
    assert _system() is None
    assert "ANTHROPIC_API_KEY" not in store.app_settings
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-b")  # rotated in .env
    assert effective_api_key("default", "ANTHROPIC_API_KEY") == "sk-b"


def test_save_writes_the_system_tier_and_drops_the_copy(store):
    """S1."""
    store.app_settings["ANTHROPIC_API_KEY"] = "sk-old"
    mig.save_legacy_llm_key("ANTHROPIC_API_KEY", " sk-n ", actor="admin:default")
    assert _system() == {"api_key": "sk-n"}
    assert "ANTHROPIC_API_KEY" not in store.app_settings
    assert '"actor": "admin:default"' in _audits(store)[-1]["input_summary"]


def test_save_blank_deletes_the_system_key(store):
    """S2."""
    mig.save_legacy_llm_key("ANTHROPIC_API_KEY", "sk-n", actor="admin:default")
    mig.save_legacy_llm_key("ANTHROPIC_API_KEY", "  ", actor="admin:default")
    assert _system() is None
    mig.save_legacy_llm_key("ANTHROPIC_API_KEY", "", actor="admin:default")  # no row: no error


def test_save_refuses_an_unmapped_env(store):
    """S3."""
    with pytest.raises(ValueError):
        mig.save_legacy_llm_key("CUSTOM_API_KEY", "sk-c", actor="admin:default")
