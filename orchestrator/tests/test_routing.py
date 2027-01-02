# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Chat router (LUM-878): labels, candidates, decisions, the tool guard and the audit row.

Hermetic: the model registry and the privacy policy are patched with the task-model
seams; the metadata store is a small fake that answers the router's three queries the way
Postgres would (rows filtered by the caller's ``user_id``).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from services.routing import DataClass
from tests._task_models_support import CLOUD
from tests._task_models_support import GEMMA
from tests._task_models_support import install
from tests._task_models_support import set_policy

import config
from services import context_budget
from services import routing

U1 = "u1"
U2 = "u2"
CONV = "00000000-0000-0000-0000-000000000001"
HOSTED = {
    "adapter": "openai",
    "model": "llama3.2:3b",
    "base_url": "https://ollama.example.com/v1",
    "context_budget": 8192,
}
_MIG = (
    Path(__file__).resolve().parents[2] / "postgres" / "migrations" / "099-web-messages-route.sql"
)


class FakeStore:
    """Answers the router's queries from in-memory rows, keyed by the caller's user_id."""

    def __init__(self, *, external=(), photos=(), messages=(), fail=False):
        self.external = list(external)  # (user_id, logical_path, external_kind)
        self.photos = list(photos)  # (user_id, stored_path)
        self.messages = list(messages)  # dicts: user_id, conversation_id, role, route_*
        self.fail = fail
        self.queries: list[str] = []

    def fetch_all(self, query, params=None):
        self.queries.append(query)
        if self.fail:
            raise RuntimeError("store down")
        if "FROM external_documents" in query:
            uid, paths = params
            return [
                {"logical_path": p, "external_kind": k}
                for (u, p, k) in self.external
                if u == uid and p in paths
            ]
        if "FROM chat_attachments" in query:
            *owner, paths = params  # owner empty: the lookup is by path alone
            return [
                {"stored_path": p}
                for (u, p) in self.photos
                if p in paths and (not owner or u == owner[0])
            ]
        if "FROM web_messages" in query:
            uid, conv = params
            return [
                m
                for m in self.messages
                if m["user_id"] == uid and m["conversation_id"] == conv and m["role"] == "assistant"
            ]
        raise AssertionError(f"unexpected query {query}")


def _store(monkeypatch, store: FakeStore) -> FakeStore:
    monkeypatch.setattr(config, "get_metadata_store", lambda: store)
    return store


@pytest.fixture
def models(monkeypatch):
    """llama on the box, claude online with a key, cloud allowed, no saved default."""
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-present")
    # A stored key is "present" when the test's environment names one.
    monkeypatch.setattr(
        "services.llm_connector_map.key_tier",
        lambda uid, env, *, snapshot=None: "env" if os.environ.get(env) else "none",
    )
    install(monkeypatch, models={"claude": dict(CLOUD)})
    set_policy(monkeypatch, "allow_cloud")
    monkeypatch.setattr("services.default_model.get_setting", lambda key, store: None)
    monkeypatch.setattr("services.task_models._ohu._resolved_ips", lambda host: ["93.184.216.34"])
    _store(monkeypatch, FakeStore())


def _candidate(
    requested="auto", *, tokens=0, history_class=DataClass.history, hint=None, stay_home=False
):
    return routing.choose_candidate(
        requested,
        user_id=U1,
        history_tokens=tokens,
        member_tokens=0,
        history_class=history_class,
        route_hint=hint,
        cache={},
        stay_home=stay_home,
    )


def _local_budget() -> int:
    return context_budget.history_budget("gemma-standard", member_tokens=0)


# ── contract snapshot ───────────────────────────────────────────────────────────────


def test_dataclass_values_snapshot():
    assert [d.value for d in DataClass] == [
        "typed",
        "history",
        "history_kept_local",
        "library",
        "attachment_text",
        "photo",
        "email",
        "money",
        "id_document",
        "instructions",
        "memory",
        "tool_result",
        "web",
        "unlabelled",
    ]
    assert routing.REASON_CODES == (
        "local_first",
        "too_long_for_local",
        "kept_local:email",
        "kept_local:photo",
        "kept_local:history",
        "kept_local:memory",
        "kept_local:unlabelled",
        "kept_local:money",
        "kept_local:id_document",
        "ask_online",
        "named_model",
        "local_only_policy",
        "no_cloud_model",
        "privacy_fallback",
        "approved_cleaned",
        "no_local_model",
    )
    assert {d.value for d in routing.KEPT_LOCAL_UNDER_AUTO} == {
        "email",
        "photo",
        "money",
        "id_document",
        "history_kept_local",
        "memory",
        "unlabelled",
    }


def test_migration_099_adds_the_four_route_columns_idempotently():
    sql = " ".join(re.sub(r"--[^\n]*", "", _MIG.read_text()).split())
    for column in ("route_path TEXT NULL", "route_auto BOOLEAN NOT NULL DEFAULT FALSE"):
        assert f"ADD COLUMN IF NOT EXISTS {column}" in sql
    for column in ("route_kept_local_sent", "route_kept_local_seen"):
        assert f"ADD COLUMN IF NOT EXISTS {column} BOOLEAN NOT NULL DEFAULT FALSE" in sql
    assert "route_path IN ('local', 'cloud', 'cleaned')" in sql
    assert "-- Rollback" in _MIG.read_text()


# ── choose_candidate ────────────────────────────────────────────────────────────────


def test_auto_starts_local(models):
    c = _candidate(tokens=10)
    assert (c.path, c.model, c.reasons, c.auto, c.member_choice) == (
        "local",
        "gemma-standard",
        ("local_first",),
        True,
        False,
    )


def test_auto_goes_online_when_too_long(models):
    budget = _local_budget()
    over = _candidate(tokens=budget + 1)
    assert (over.path, over.model, over.reasons, over.member_choice) == (
        "cloud",
        "claude",
        ("too_long_for_local",),
        False,
    )
    at = _candidate(tokens=budget)
    assert at.path == "local"
    # The control of "Answer at home": without it, nothing marks the answer.
    d = routing.finalise(over, {"library": 2}, user_id=U1, effective_model="claude", cache={})
    assert d.kept_local_seen is False


@pytest.mark.parametrize(
    "requested, long, hint",
    [
        ("auto", True, None),
        ("auto", False, "cloud"),
        ("auto", True, "cloud"),
        ("claude", False, None),
        ("claude", True, None),
    ],
)
def test_answer_at_home_is_never_online(models, requested, long, hint):
    tokens = _local_budget() + 1 if long else 0
    c = _candidate(requested, tokens=tokens, hint=hint, stay_home=True)
    assert (c.path, c.model, c.auto, c.reasons, c.member_choice) == (
        "local",
        "gemma-standard",
        True,
        ("local_first",),
        False,
    )
    d = routing.finalise(
        c, {"typed": 1, "library": 2}, user_id=U1, effective_model="gemma-standard", cache={}
    )
    assert (d.kept_local_seen, d.kept_local_sent, d.switched) == (True, False, False)


def test_answer_at_home_keeps_a_named_local_model(models):
    c = _candidate("gemma-standard", stay_home=True)
    assert (c.path, c.auto, c.reasons) == ("local", False, ("named_model",))
    d = routing.finalise(c, {"typed": 1}, user_id=U1, effective_model=c.model, cache={})
    assert d.kept_local_seen is True


def test_answer_at_home_under_local_only(models, monkeypatch):
    set_policy(monkeypatch, "allow_cloud", user="local_only")
    c = _candidate(stay_home=True)
    assert (c.path, c.reasons) == ("local", ("local_only_policy",))


def test_auto_long_history_kept_local_history_stays_local(models):
    c = _candidate(tokens=_local_budget() + 1, history_class=DataClass.history_kept_local)
    assert c.path == "local"
    assert c.reasons == ("local_first", "kept_local:history")


def test_auto_long_unlabelled_history_stays_local(models):
    c = _candidate(tokens=_local_budget() + 1, history_class=DataClass.unlabelled)
    assert c.path == "local"
    assert c.reasons == ("local_first", "kept_local:unlabelled")


def test_named_cloud_is_the_members_choice(models):
    c = _candidate("claude")
    assert (c.path, c.auto, c.member_choice, c.reasons) == ("cloud", False, True, ("named_model",))
    local = _candidate("gemma-standard")
    assert (local.path, local.member_choice) == ("local", False)


def test_ask_online_picks_chat_cloud(models):
    c = _candidate(hint="cloud")
    assert (c.path, c.model, c.member_choice, c.reasons) == (
        "cloud",
        "claude",
        True,
        ("ask_online",),
    )


def test_local_only_beats_everything(models, monkeypatch):
    set_policy(monkeypatch, "allow_cloud", user="local_only")
    for kwargs in ({}, {"hint": "cloud"}, {"tokens": 10**6}):
        c = _candidate(**kwargs)
        assert (c.path, c.model, c.reasons) == (
            "local",
            "gemma-standard",
            ("local_only_policy",),
        ), kwargs
    named = _candidate("claude")
    # The privacy check runs after the router and falls back to the local model.
    d = routing.finalise(named, {}, user_id=U1, effective_model="gemma-standard", cache={})
    assert (d.path, d.model, d.member_choice) == ("local", "gemma-standard", False)
    assert d.reasons == ("named_model", "privacy_fallback")
    assert d.kept_local_sent is False


def test_no_cloud_model_keeps_auto_local(models, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    c = _candidate(tokens=_local_budget() + 1)
    assert (c.path, c.reasons) == ("local", ("no_cloud_model",))
    assert _candidate(hint="cloud").reasons == ("no_cloud_model",)
    assert routing.auto_can_go_online(U1, cache={}) is False


def test_auto_can_go_online(models, monkeypatch):
    assert routing.auto_can_go_online(U1, cache={}) is True
    set_policy(monkeypatch, "local_only")
    assert routing.auto_can_go_online(U1, cache={}) is False


# ── finalise ────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "label, reason",
    [
        (DataClass.email, "kept_local:email"),
        (DataClass.photo, "kept_local:photo"),
        (DataClass.memory, "kept_local:memory"),
        (DataClass.unlabelled, "kept_local:unlabelled"),
        (DataClass.history_kept_local, "kept_local:history"),
    ],
)
def test_finalise_switches_for_each_kept_local_label(models, label, reason):
    c = _candidate(tokens=_local_budget() + 1)
    assert c.path == "cloud"
    d = routing.finalise(
        c, {"typed": 1, label.value: 2}, user_id=U1, effective_model=c.model, cache={}
    )
    assert (d.path, d.model, d.switched) == ("local", "gemma-standard", True)
    assert d.reasons == ("too_long_for_local", reason)
    assert d.kept_local_seen is True and d.kept_local_sent is False


def test_finalise_online_auto_without_kept_local_stays_online(models):
    c = _candidate(tokens=_local_budget() + 1)
    d = routing.finalise(
        c, {"typed": 1, "library": 3}, user_id=U1, effective_model="claude", cache={}
    )
    assert (d.path, d.switched, d.kept_local_seen, d.kept_local_sent) == (
        "cloud",
        False,
        False,
        False,
    )


def test_finalise_ask_online_never_switches(models):
    c = _candidate(hint="cloud")
    d = routing.finalise(
        c, {"typed": 1, "email": 1}, user_id=U1, effective_model="claude", cache={}
    )
    assert (d.path, d.member_choice, d.kept_local_sent, d.switched) == ("cloud", True, True, False)


def test_named_cloud_keeps_cloud_and_flags(models):
    c = _candidate("claude")
    d = routing.finalise(
        c, {"typed": 1, "photo": 1}, user_id=U1, effective_model="claude", cache={}
    )
    assert (d.path, d.kept_local_sent, d.member_choice, d.switched) == ("cloud", True, True, False)


def test_finalise_privacy_fallback_sets_path_from_effective_model(models, monkeypatch):
    install(monkeypatch, models={"claude": dict(CLOUD), "hosted": dict(HOSTED)})
    c = _candidate("claude")
    d = routing.finalise(c, {"email": 1}, user_id=U1, effective_model="hosted", cache={})
    # A hosted Ollama is "cloud" for the router, whatever privacy mode calls it.
    assert (d.model, d.path, d.member_choice) == ("hosted", "cloud", False)
    assert d.reasons[-1] == "privacy_fallback" and d.kept_local_sent is True


def test_with_counts_recomputes_flags(models):
    c = _candidate(tokens=_local_budget() + 1)
    d = routing.finalise(c, {"email": 1}, user_id=U1, effective_model="claude", cache={})
    again = routing.with_counts(d, {"typed": 1, "library": 0, "memory": 1})
    assert again.counts == {"typed": 1, "memory": 1}
    assert again.kept_local_seen is True and again.kept_local_sent is False


# ── models ──────────────────────────────────────────────────────────────────────────


def test_resolve_chat_local(models, monkeypatch):
    install(
        monkeypatch,
        models={"claude": dict(CLOUD), "hosted": dict(HOSTED), "big": dict(GEMMA)},
        tasks={"chat_local": ["hosted", "big"]},
    )
    # A listed on-box entry wins; a hosted Ollama listed first is skipped.
    assert routing.resolve_chat_local(U1, cache={}) == "big"
    install(monkeypatch, models={"claude": dict(CLOUD), "big": dict(GEMMA)})
    # Empty list: the household's local default.
    monkeypatch.setattr("services.default_model.get_setting", lambda key, store: "big")
    assert routing.resolve_chat_local(U1, cache={}) == "big"
    # A household default that is "auto" or a hosted Ollama is skipped.
    for stored in ("auto", "hosted"):
        install(monkeypatch, models={"claude": dict(CLOUD), "hosted": dict(HOSTED)})
        monkeypatch.setattr("services.default_model.get_setting", lambda key, store, s=stored: s)
        assert routing.resolve_chat_local(U1, cache={}) == "gemma-standard", stored


def test_resolve_chat_local_none_with_a_standard_stored_stays_off_the_internet(models, monkeypatch):
    monkeypatch.setattr(config, "_models_config", {"claude": dict(CLOUD), "hosted": dict(HOSTED)})
    assert routing.resolve_chat_local(U1, cache={}) is None
    with pytest.raises(routing.LocalAiUnreachable):
        _candidate()


def test_resolve_chat_cloud_first_enabled_remote(models, monkeypatch):
    other = dict(CLOUD, api_key_env="OPENAI_API_KEY")
    install(
        monkeypatch,
        models={"gpt": other, "claude": dict(CLOUD)},
        tasks={"chat_cloud": ["gpt", "claude"]},
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert routing.resolve_chat_cloud(U1, cache={}) == "claude"  # gpt has no key


def test_resolve_chat_cloud_none(models, monkeypatch):
    install(monkeypatch)
    assert routing.resolve_chat_cloud(U1, cache={}) is None


def test_path_of_hosted_ollama_is_cloud(models, monkeypatch):
    install(monkeypatch, models={"hosted": dict(HOSTED)})
    assert routing.path_of("hosted", cache={}) == "cloud"
    assert routing.path_of("gemma-standard", cache={}) == "local"
    assert config.is_local_model("hosted") is False  # privacy mode says the same


def test_path_of_memoised(models, monkeypatch):
    calls = []

    def fake(name, **kw):
        calls.append(name)
        return True

    monkeypatch.setattr("services.task_models.is_on_box_local", fake)
    cache: dict[str, str] = {}
    for _ in range(3):
        routing.path_of("gemma-standard", cache=cache)
    assert calls == ["gemma-standard"]


# ── labels ──────────────────────────────────────────────────────────────────────────


def test_classify_paths(monkeypatch):
    store = _store(
        monkeypatch,
        FakeStore(
            external=[
                (U1, "paperless://S/documents/1", "email"),
                (U1, "paperless://S/documents/2", "paperless"),
                (U2, "paperless://S/documents/3", "paperless"),
            ],
            photos=[(U1, "/data/chat/p.jpg")],
        ),
    )
    got = routing.classify_paths(
        [
            "email-attachment://acct/1/a.pdf",
            "paperless://S/documents/1",
            "paperless://S/documents/2",
            "paperless://S/documents/3",  # another member's row: not read
            "paperless://S/documents/9",
            "/data/a.pdf",
            "/data/chat/p.jpg",
        ],
        user_id=U1,
    )
    assert got == {
        "email-attachment://acct/1/a.pdf": DataClass.email,
        "paperless://S/documents/1": DataClass.email,
        "paperless://S/documents/2": DataClass.library,
        "paperless://S/documents/3": DataClass.unlabelled,
        "paperless://S/documents/9": DataClass.unlabelled,
        "/data/a.pdf": DataClass.library,
        "/data/chat/p.jpg": DataClass.photo,
    }
    assert len(store.queries) == 2  # one batched query per kind


def test_classify_paths_another_members_photo_is_a_photo(monkeypatch):
    _store(monkeypatch, FakeStore(photos=[(U1, "/data/chat/p.jpg")]))
    got = routing.classify_paths(["/data/chat/p.jpg"], user_id=U2)
    assert got == {"/data/chat/p.jpg": DataClass.photo}


def test_classify_paths_store_error_fails_closed(monkeypatch):
    _store(monkeypatch, FakeStore(fail=True))
    got = routing.classify_paths(
        ["email-attachment://x", "paperless://S/documents/1", "/data/a.pdf"], user_id=U1
    )
    assert got == {
        "email-attachment://x": DataClass.email,
        "paperless://S/documents/1": DataClass.unlabelled,
        "/data/a.pdf": DataClass.unlabelled,
    }


def _answer(user=U1, conv=CONV, path="local", seen=False):
    return {
        "user_id": user,
        "conversation_id": conv,
        "role": "assistant",
        "route_path": path,
        "route_kept_local_seen": seen,
    }


_HISTORY = [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}]


def test_history_label(monkeypatch):
    def label(rows, history=_HISTORY, conv=CONV, fail=False):
        _store(monkeypatch, FakeStore(messages=rows, fail=fail))
        return routing.history_label(U1, conv, history)

    assert label([], history=[]) == DataClass.history
    assert label([_answer()], conv=None) == DataClass.unlabelled
    assert label([_answer()]) == DataClass.history
    assert label([_answer(), _answer(seen=True)]) == DataClass.history_kept_local
    assert label([_answer(path=None)]) == DataClass.unlabelled
    assert label([]) == DataClass.unlabelled  # history the server did not save
    assert label([_answer()], fail=True) == DataClass.unlabelled
    # Another member's rows under the same conversation id are not read.
    assert label([_answer(user=U2, seen=True), _answer()]) == DataClass.history
    assert label([_answer(user=U2)]) == DataClass.unlabelled


# ── tool guard ──────────────────────────────────────────────────────────────────────


def _search_result(*paths):
    return json.dumps(
        {"results": [{"path": p, "text": "t", "score": 1.0} for p in paths], "count": len(paths)}
    )


@pytest.fixture
def tool_store(monkeypatch):
    return _store(
        monkeypatch,
        FakeStore(external=[(U1, "paperless://S/documents/1", "email")]),
    )


def test_tool_route_guard_withholds_kept_local_search_hits(tool_store):
    raw = _search_result("email-attachment://x", "paperless://S/documents/1", "/data/a.pdf")
    guard = routing.ToolRouteGuard(withhold=True)
    out = json.loads(guard.apply("search_files", raw, user_id=U1))
    assert out["results"][0] == {"path": "", "withheld": "stays_on_this_computer"}
    assert out["results"][1] == {"path": "", "withheld": "stays_on_this_computer"}
    assert out["results"][2]["path"] == "/data/a.pdf"
    assert guard.seen_kept_local is True


def test_tool_route_guard_notes_without_withholding(tool_store):
    raw = _search_result("email-attachment://x", "/data/a.pdf")
    guard = routing.ToolRouteGuard(withhold=False)
    assert guard.apply("search_files", raw, user_id=U1) == raw
    assert guard.seen_kept_local is True


def test_tool_route_guard_library_and_error_shapes_pass(tool_store):
    guard = routing.ToolRouteGuard(withhold=True)
    lib = _search_result("/data/a.pdf")
    assert guard.apply("search_files", lib, user_id=U1) == lib
    err = json.dumps({"results": [], "count": 0, "error": "search unavailable"})
    assert guard.apply("search_files", err, user_id=U1) == err
    stub = json.dumps({"lumogis_blocked": True, "reason": "tool_chain_cap"})
    assert guard.apply("search_files", stub, user_id=U1) == stub
    assert guard.apply("read_file", '{"content": "x"}', user_id=U1) == '{"content": "x"}'
    assert guard.seen_kept_local is False


@pytest.mark.parametrize("tool", ["query_entity", "some_plugin_tool", "calendar.list"])
def test_tool_route_guard_memory_and_unlabelled_tools(tool):
    withholding = routing.ToolRouteGuard(withhold=True)
    assert json.loads(withholding.apply(tool, '{"x": 1}', user_id=U1)) == {
        "withheld": "stays_on_this_computer"
    }
    assert withholding.seen_kept_local is True
    noting = routing.ToolRouteGuard(withhold=False)
    assert noting.apply(tool, '{"x": 1}', user_id=U1) == '{"x": 1}'
    assert noting.seen_kept_local is True


def test_tool_route_guard_for_decision(models):
    online_auto = routing.finalise(
        _candidate(tokens=_local_budget() + 1),
        {"typed": 1},
        user_id=U1,
        effective_model="claude",
        cache={},
    )
    assert routing.ToolRouteGuard.for_decision(online_auto).withhold is True
    ask_online = routing.finalise(
        _candidate(hint="cloud"), {}, user_id=U1, effective_model="claude", cache={}
    )
    assert routing.ToolRouteGuard.for_decision(ask_online).withhold is False
    named = routing.finalise(
        _candidate("claude"), {}, user_id=U1, effective_model="claude", cache={}
    )
    assert routing.ToolRouteGuard.for_decision(named).withhold is False
    local = routing.finalise(
        _candidate(), {}, user_id=U1, effective_model="gemma-standard", cache={}
    )
    assert routing.ToolRouteGuard.for_decision(local).withhold is False


# ── audit row ───────────────────────────────────────────────────────────────────────


def _decision(**over):
    base = dict(
        requested="auto",
        auto=True,
        model="claude",
        path="cloud",
        reasons=("too_long_for_local",),
        member_choice=False,
        counts={"typed": 1, "library": 2},
    )
    base.update(over)
    return routing.RouteDecision(**base)


def test_record_route_has_no_content(monkeypatch):
    written = []
    monkeypatch.setattr("actions.audit.write_audit", lambda entry: written.append(entry))
    routing.record_route(_decision(), user_id=U1, surface="web")
    (entry,) = written
    assert (entry.action_name, entry.connector, entry.mode, entry.user_id) == (
        "chat_route",
        "llm",
        "router",
        U1,
    )
    body = json.loads(entry.input_summary)
    assert set(body) == {
        "path",
        "auto",
        "model",
        "requested",
        "reasons",
        "counts",
        "member_choice",
        "kept_local_sent",
        "switched",
        "surface",
    }
    assert body["counts"] == {"typed": 1, "library": 2}
    for sentinel in ("What is my bank balance", "/data/statement.pdf", CONV):
        assert sentinel not in entry.input_summary + entry.result_summary


def test_record_route_failsoft(monkeypatch):
    monkeypatch.setattr("actions.audit.write_audit", lambda entry: None)
    routing.record_route(_decision(), user_id=U1, surface="web")

    def boom(entry):
        raise RuntimeError("audit down")

    monkeypatch.setattr("actions.audit.write_audit", boom)
    routing.record_route(_decision(), user_id=U1, surface="openai_compat")
    # A count key that is not a string still serialises (string keys everywhere).
    routing.record_route(_decision(counts={DataClass.email: 1}), user_id=U1, surface="web")


# ── shared history budget ───────────────────────────────────────────────────────────


def test_history_budget_shared(models, monkeypatch):
    """The builder's plain-turn history share is the number the router compares with."""
    from routes import chat as chat_route

    seen = {}

    def spy(history, max_tokens):
        seen["max_tokens"] = max_tokens
        return history

    monkeypatch.setattr(chat_route, "truncate_messages", spy)
    monkeypatch.setattr("services.memory.retrieve_context", lambda *a, **k: [])
    monkeypatch.setattr("services.auto_rag.retrieve_document_context", lambda *a, **k: [])
    monkeypatch.setattr(config, "get_graph_mode", lambda: "disabled")
    chat_route.build_injected_context("q", _HISTORY, "gemma-standard", U1, member_tokens=37)
    assert seen["max_tokens"] == context_budget.history_budget("gemma-standard", member_tokens=37)


def test_record_route_keys_read_by_online_activity(monkeypatch):
    """LUM-1038: ``services/online_activity.py`` reads ``path``, ``model`` and ``counts``."""
    written = []
    monkeypatch.setattr("actions.audit.write_audit", lambda entry: written.append(entry))
    routing.record_route(_decision(), user_id=U1, surface="web")
    body = json.loads(written[0].input_summary)
    assert isinstance(body["path"], str)
    assert isinstance(body["model"], str)
    assert isinstance(body["counts"], dict)
    assert all(isinstance(k, str) and isinstance(v, int) for k, v in body["counts"].items())


def test_web_label_not_kept_local():
    assert DataClass.web not in routing.KEPT_LOCAL_UNDER_AUTO
    assert DataClass.web not in routing.REASON_FOR
