# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Unit tests for services/email_classifier.py (LUM-170).

Covers the fixed taxonomy, deterministic rules, and — the headline privacy
boundary — the on-box-local model guard (cloud OR remote-Ollama must NOT pass).
"""

from __future__ import annotations

from services import email_classifier as ec


def test_taxonomy_is_the_fixed_set():
    assert ec.EMAIL_CATEGORIES == (
        "family_personal",
        "admin",
        "updates",
        "promotional_bulk",
        "school",
        "insurance_renewal",
        "bills_finance",
        "other",
    )


def test_rules_promotional_from_list_unsubscribe():
    cat = ec.classify_rules(
        title="Mega Sale",
        headers={"List-Unsubscribe": "<mailto:x>"},
        sender="promo@shop.com",
        known_contact=False,
    )
    assert cat == "promotional_bulk"


def test_rules_known_contact_bulk_header_not_promotional():
    # A known contact who happens to include List-Unsubscribe is not bulk.
    cat = ec.classify_rules(
        title="Hi",
        headers={"List-Unsubscribe": "<mailto:x>"},
        sender="mum@family.com",
        known_contact=True,
    )
    assert cat == "family_personal"


def test_rules_keyword_hints():
    assert (
        ec.classify_rules(
            title="Your insurance renewal", headers={}, sender="a@b.com", known_contact=False
        )
        == "insurance_renewal"
    )
    assert (
        ec.classify_rules(
            title="Invoice #42 overdue", headers={}, sender="a@b.com", known_contact=False
        )
        == "bills_finance"
    )
    assert (
        ec.classify_rules(title="random", headers={}, sender="a@b.com", known_contact=False) is None
    )


def test_finalize_bulk_deflates_importance():
    r = ec.finalize(
        category="promotional_bulk",
        llm_data={"importance_score": 0.9},
        headers={"List-Unsubscribe": "<x>"},
        known_contact=False,
        threshold=0.4,
    )
    assert r.category == "promotional_bulk"
    assert r.importance_score <= 0.15
    assert r.is_important is False


def test_finalize_known_contact_boosts_importance():
    r = ec.finalize(
        category="family_personal",
        llm_data={},
        headers={},
        known_contact=True,
        threshold=0.4,
    )
    assert r.importance_score >= 0.6
    assert r.is_important is True


# --- The hard privacy boundary: on-box-local model guard --------------------


def _models(monkeypatch, models: dict, tasks: dict):
    """Patch the model registry and the ``tasks:`` table (LUM-877 seams)."""
    import config

    monkeypatch.setattr(config, "_models_config", models)
    monkeypatch.setattr(config, "_tasks_config", tasks)
    monkeypatch.setattr(config, "_dynamic_ollama_models", lambda: {})


_GEMMA = {"adapter": "openai", "model": "gemma4:12b-it-qat", "base_url": "http://ollama:11434/v1"}


def test_require_local_model_allows_on_box(monkeypatch):
    _models(monkeypatch, {"gemma-standard": _GEMMA}, {"email_classify": ["gemma-standard"]})
    assert ec.require_local_model("u1", task="email_classify") == "gemma-standard"


def test_require_local_model_blocks_cloud(monkeypatch):
    # A cloud model listed for an email task is skipped (not_on_box); the on-box
    # code default then serves. The cloud model is never returned.
    cloud = {"adapter": "anthropic", "model": "claude", "api_key_env": "ANTHROPIC_API_KEY"}
    _models(
        monkeypatch, {"gemma-standard": _GEMMA, "claude": cloud}, {"email_classify": ["claude"]}
    )
    assert ec.require_local_model("u1", task="email_classify") == "gemma-standard"


def test_require_local_model_blocks_cloud_default(monkeypatch):
    # The email boundary also refuses an off-box CODE DEFAULT (today's rule).
    cloud = {"adapter": "anthropic", "model": "claude", "api_key_env": "ANTHROPIC_API_KEY"}
    _models(monkeypatch, {"gemma-standard": cloud}, {})
    assert ec.require_local_model("u1", task="email_classify") is None


def test_require_local_model_blocks_remote_ollama(monkeypatch):
    # "ollama" is in the base_url (config.is_local_model passes) but the host is
    # off-box/public.
    remote = {
        "adapter": "openai",
        "model": "x",
        "base_url": "http://ollama.example.com:11434/v1",
    }
    _models(monkeypatch, {"gemma-standard": remote}, {})
    monkeypatch.setattr("services.outbound_http_url._resolved_ips", lambda host: ["93.184.216.34"])
    assert ec.require_local_model("u1", task="email_classify") is None


def test_require_local_model_allowlist_overrides(monkeypatch):
    lan = {"adapter": "openai", "model": "x", "base_url": "http://gpu.lan:11434/ollama/v1"}
    _models(
        monkeypatch,
        {"gemma-standard": _GEMMA, "ollama-lan": lan},
        {"email_classify": ["ollama-lan"]},
    )
    monkeypatch.setenv("EMAIL_LLM_ALLOWLIST", "gpu.lan")
    assert ec.require_local_model("u1", task="email_classify") == "ollama-lan"


# --- LUM-629: dynamic taxonomy + rules precedence + importance cap ----------


def test_user_rule_beats_builtin_keyword():
    tax = frozenset({"school", "bills_finance", "receipts", "other"})
    rules = ({"category": "receipts", "match": {"subject_contains": ["invoice"]}},)
    cat = ec.classify_rules(
        title="Invoice #42",
        headers={},
        sender="a@b.com",
        known_contact=False,
        taxonomy=tax,
        user_rules=rules,
    )
    assert cat == "receipts"


def test_builtin_hint_skipped_when_category_disabled():
    tax = frozenset({"school", "other"})
    assert (
        ec.classify_rules(
            title="Your insurance renewal",
            headers={},
            sender="a@b.com",
            known_contact=False,
            taxonomy=tax,
        )
        is None
    )


def test_importance_cap_decoupled_from_slug():
    r = ec.finalize(
        category="newsletters",
        llm_data={"importance_score": 0.9},
        headers={"List-Unsubscribe": "<mailto:x>"},
        known_contact=False,
        threshold=0.5,
    )
    assert r.category == "newsletters"
    assert r.importance_score <= 0.15
    assert r.is_important is False


def test_classify_rules_body_keyword():
    tax = frozenset({"school", "receipts", "other"})
    rules = ({"category": "receipts", "match": {"body_contains": ["your order"]}},)
    # body present → body rule fires
    assert (
        ec.classify_rules(
            title="Shipping update",
            headers={},
            sender="a@b.com",
            known_contact=False,
            taxonomy=tax,
            user_rules=rules,
            body="Your order has shipped",
        )
        == "receipts"
    )
    # body empty (metadata/reclassify) → body rule inert, no match
    assert (
        ec.classify_rules(
            title="Shipping update",
            headers={},
            sender="a@b.com",
            known_contact=False,
            taxonomy=tax,
            user_rules=rules,
            body="",
        )
        is None
    )
