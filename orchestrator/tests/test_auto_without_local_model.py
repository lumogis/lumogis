# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Chat "Auto" in a home with no local model: what the provider receives.

The real route, context builder, loop and router run (the edges of
``test_chat_route_api``). Every refusal is checked by what was sent: nothing.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import replace

import hooks
import ollama_client
import pytest
from events import Event
from models.llm import LLMToolCall
from models.memory import ContextHit
from routes.api_v1 import chat as v1_chat
from routes.chat import ContextInjectionResult
from services.conversations import CONTINUE_SUMMARY_PREFIX
from services.conversations import TurnIds
from tests._standard_model_support import GEMMA_TAG
from tests._standard_model_support import computer
from tests._standard_model_support import ollama
from tests._standard_model_support import set_choice
from tests._task_models_support import install
from tests._task_models_support import set_policy
from tests.test_chat_route_api import CLAUDE_T
from tests.test_chat_route_api import EMAIL
from tests.test_chat_route_api import LIB
from tests.test_chat_route_api import LONG
from tests.test_chat_route_api import MAILBOX
from tests.test_chat_route_api import Store as RouteStore
from tests.test_chat_route_api import _doc
from tests.test_chat_route_api import _hit
from tests.test_chat_route_api import _route
from tests.test_chat_route_api import client  # noqa: F401 - fixture
from tests.test_chat_route_api import env  # noqa: F401 - fixture

import config
from services import chat_attachments as attachments_svc
from services import routing
from services import standard_model
from services import task_models
from services import tools

_REAL_HISTORY_LABEL = routing.history_label
_REAL_DYNAMIC = config._dynamic_ollama_models
PHOTO = "/data/chat/photo.jpg"
QUESTION = "What is my balance?"
EARLIER = [
    {"role": "user", "content": "Tell me about herons."},
    {"role": "assistant", "content": "They fish."},
]


class Store(RouteStore):
    """Adds the saved chat's answers and the filed photos."""

    def __init__(self):
        super().__init__()
        self.answers: list[dict] = []
        self.photos: list[str] = []
        self.broken = False  # only the "answered here" lookup fails

    def fetch_all(self, query, params=None):
        if "FROM web_messages" in query and "route_kept_local_seen" in query:
            return list(self.answers)
        if "FROM chat_attachments" in query and "kind = 'image'" in query:
            return [{"stored_path": p} for p in self.photos if p in params[0]]
        return super().fetch_all(query, params)

    def fetch_one(self, query, params=None):
        if "FROM web_messages" in query and "route_path = 'local'" in query:
            if self.broken:
                raise RuntimeError("connection refused")
            core = params[2]
            (mark,) = json.loads(params[3])
            here = [
                a
                for a in self.answers
                if a["route_path"] == "local" and (a["model"] != core or mark in a["steps"])
            ]
            return {"here": 1} if here else None
        if "FROM file_index" in query:
            return {"ok": 1}
        return super().fetch_one(query, params)


def _answer(path="cloud", model="claude", seen=False, steps=()) -> dict:
    return {
        "route_path": path,
        "model": model,
        "route_kept_local_seen": seen,
        "steps": list(steps),
    }


@pytest.fixture
def home(env, client, monkeypatch):  # noqa: F811
    """No standard model, Ollama up with nothing pulled, one online model with a key."""
    env.store = Store()
    install(monkeypatch, models={"claude": CLAUDE_T}, real_dynamic=True)
    monkeypatch.setattr(config, "_dynamic_ollama_models", _REAL_DYNAMIC)  # env faked it
    computer(monkeypatch)
    env.installed = ollama(monkeypatch)
    set_choice(monkeypatch, None, "existing", False)
    monkeypatch.setattr(routing, "history_label", _REAL_HISTORY_LABEL)
    env.begun, env.finished = [], []

    def begin(**kw):
        env.begun.append(kw)
        return TurnIds(kw["user_message_id"], str(uuid.uuid4()))

    monkeypatch.setattr(v1_chat, "begin_turn", begin)
    monkeypatch.setattr(v1_chat, "finish_turn", lambda **kw: env.finished.append(kw))
    env.client = client
    return env


def _ask(home, *, history=(), saved=False, model="auto", omit=False, **extra):
    if not saved and not omit and any(m["role"] == "assistant" for m in history):
        extra.setdefault("history_from_home", False)  # the web always says
    body = {
        "model": model,
        "stream": True,
        "messages": [*history, {"role": "user", "content": QUESTION}],
        **extra,
    }
    if saved:
        body.setdefault("conversation_id", str(uuid.uuid4()))
        body["user_message_id"] = str(uuid.uuid4())
    return home.client.post("/api/v1/chat/completions", json=body)


def _sent(home) -> str:
    """Everything any provider was given."""
    return json.dumps(home.providers.sent)


def _assert_refused(home, resp, code):
    assert (resp.status_code, resp.json()["detail"]) == (503, {"error": code}), resp.text
    assert home.providers.sent == []
    assert home.begun == []  # nothing saved


def _assert_online(home, resp):
    assert resp.status_code == 200, resp.text
    route = _route(resp)
    assert (route["path"], route["model"]) == ("cloud", "claude")
    assert QUESTION in _sent(home)
    return route


# ── the rows of the table, in order ──────────────────────────────────────────────


def test_auto_when_no_local_model_then_answers_online_and_says_why(home):
    route = _assert_online(home, _ask(home))
    assert route["reasons"] == ["no_local_model"] and route["auto"] is True
    assert home.route_rows()[0]["member_choice"] is False


@pytest.mark.parametrize("policy", [{"mode": "local_only"}, {"user": "local_only"}])
def test_auto_when_local_only_then_503_no_local_model(home, monkeypatch, policy):
    set_policy(monkeypatch, **policy)
    _assert_refused(home, _ask(home, route_hint="cloud"), "no_local_model")


def test_auto_when_no_online_model_is_usable_then_503_no_local_model(home, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    _assert_refused(home, _ask(home), "no_local_model")


@pytest.mark.parametrize("state", ["store_failed", "unreadable", "gemma_not_in_yaml"])
def test_auto_when_the_choice_is_not_known_to_be_empty_then_nothing_goes_online(
    home, monkeypatch, state
):
    if state == "store_failed":
        standard_model._reset_for_tests()
    elif state == "unreadable":
        monkeypatch.setattr(standard_model, "_choice", None)
    else:
        set_choice(monkeypatch, standard_model.GEMMA)
        monkeypatch.setattr(config, "_models_config", {"claude": CLAUDE_T})
    _assert_refused(home, _ask(home), "local_ai_unreachable")


def test_auto_when_ollama_does_not_answer_then_nothing_goes_online(home, monkeypatch):
    ollama(monkeypatch, down=True)
    _assert_refused(home, _ask(home), "local_ai_unreachable")
    _assert_refused(home, _ask(home, saved=True), "local_ai_unreachable")


def test_ask_online_when_ollama_does_not_answer_then_it_is_still_the_members_choice(
    home, monkeypatch
):
    ollama(monkeypatch, down=True)
    _assert_refused(home, _ask(home, route_hint="cloud", stay_home=True), "no_local_model")
    route = _assert_online(home, _ask(home, route_hint="cloud"))
    assert route["reasons"] == ["ask_online"]


def test_auto_when_the_first_listing_missed_a_pulled_model_then_nothing_goes_online(
    home, monkeypatch
):
    monkeypatch.setattr("ollama_client.list_local_models", lambda timeout=5.0: [])
    monkeypatch.setattr(
        ollama_client, "installed_models", lambda timeout=5.0: [{"name": "qwen3:4b", "size": 1}]
    )
    _assert_refused(home, _ask(home), "local_ai_unreachable")


def test_auto_when_another_local_model_is_pulled_then_it_answers_here(home):
    home.installed.append("qwen3:4b")
    route = _route(_ask(home))
    assert (route["path"], route["model"]) == ("local", "qwen3")


@pytest.mark.parametrize("tag", [GEMMA_TAG, "llama3.2:3b"])
def test_auto_when_only_gemma_or_the_leftover_is_installed_then_neither_is_taken(home, tag):
    home.installed.append(tag)
    assert _assert_online(home, _ask(home))["reasons"] == ["no_local_model"]


@pytest.mark.parametrize("named_by", ["household_default", "chat_local"])
def test_auto_when_gemma_is_named_but_not_the_standard_then_it_is_not_taken(
    home, monkeypatch, named_by
):
    home.installed.append(GEMMA_TAG)
    if named_by == "chat_local":
        monkeypatch.setattr(config, "_tasks_config", {"chat_local": ["gemma-standard"]})
    else:
        monkeypatch.setattr(
            "services.default_model._stored_default", lambda *a, **k: "gemma-standard"
        )
    assert _assert_online(home, _ask(home))["reasons"] == ["no_local_model"]


def test_auto_when_the_member_asks_online_then_it_is_their_choice(home):
    home.docs = [_doc(EMAIL)]
    history = [{"role": "user", "content": f"{CONTINUE_SUMMARY_PREFIX}\nSummary: s"}]
    route = _assert_online(home, _ask(home, history=history, route_hint="cloud"))
    assert route["reasons"] == ["ask_online"] and route["kept_local_sent"] is True


def test_auto_when_answer_at_home_is_asked_then_503_no_local_model(home):
    """ "Answer at home" follows a cleaned question that may not go online."""
    _assert_refused(home, _ask(home, stay_home=True), "no_local_model")
    _assert_refused(home, _ask(home, stay_home=True, saved=True), "no_local_model")
    _assert_refused(home, _ask(home, stay_home=True, model="claude"), "no_local_model")


@pytest.mark.parametrize(
    "answers",
    [
        [_answer(seen=True)],  # held a kept-local piece
        [_answer(path=None, model=None)],  # no route: unlabelled
        [_answer(path="local", model="gemma-standard")],  # answered here
        [_answer(), _answer(path="local", model="qwen3")],
    ],
)
def test_auto_when_a_saved_chat_holds_what_stays_here_then_503(home, answers):
    home.store.answers = answers
    history = EARLIER * len(answers)
    resp = _ask(home, history=history, saved=True)
    _assert_refused(home, resp, "kept_local_needs_local_model")


def test_auto_when_the_saved_chats_answers_cannot_be_read_then_503(home):
    home.store.broken = True
    home.store.answers = [_answer()]  # the history's label alone would let it go
    resp = _ask(home, history=EARLIER, saved=True)
    _assert_refused(home, resp, "kept_local_needs_local_model")


@pytest.mark.parametrize(
    "answers",
    [[_answer()], [_answer(path="local", model="Lumogis")]],  # online; a reminder line
)
def test_auto_when_a_saved_chat_was_never_answered_by_a_model_here_then_online(home, answers):
    home.store.answers = answers
    _assert_online(home, _ask(home, history=EARLIER, saved=True))


@pytest.mark.parametrize("saved", [True, False])
@pytest.mark.parametrize("turns", [0, 1])
def test_auto_when_the_chat_started_from_a_summary_then_503(home, saved, turns):
    seed = [{"role": "user", "content": f"{CONTINUE_SUMMARY_PREFIX}\nSummary: her payslip"}]
    home.store.answers = [_answer()] * turns
    resp = _ask(home, history=seed + EARLIER * turns, saved=saved)
    _assert_refused(home, resp, "kept_local_needs_local_model")


def test_auto_when_an_unsaved_chat_holds_an_answer_from_home_then_503(home):
    resp = _ask(home, history=EARLIER, history_from_home=True)
    _assert_refused(home, resp, "kept_local_needs_local_model")


def test_auto_when_an_unsaved_chat_has_two_earlier_turns_then_answers_online(home):
    route = _assert_online(home, _ask(home, history=EARLIER * 2))
    assert route["kept_local_sent"] is False and "herons" in _sent(home)


@pytest.mark.parametrize("value", ["true", 1])
def test_history_from_home_is_a_real_boolean(home, value):
    assert _ask(home, history_from_home=value).status_code == 422
    assert home.providers.sent == []


# ── what is put into the request ─────────────────────────────────────────────────


@pytest.fixture
def looked_up(home, monkeypatch):
    """A memory, an email, a plain document, a plugin piece, a graph line and a note page."""
    memory = ContextHit(session_id="s1", summary="MEMORY-PIECE", score=0.9, scope="personal")
    monkeypatch.setattr("services.memory.retrieve_context", lambda *a, **k: [memory])
    page = type("Page", (), {"summary": "NOTE-PAGE", "host": "example.org"})()
    monkeypatch.setattr("services.memory.retrieve_note_pages", lambda *a, **k: [page])
    email, plain = _doc(EMAIL), _doc(LIB)
    email.chunk_text, plain.chunk_text = "EMAIL-PIECE", "DOCUMENT-PIECE"
    home.docs = [email, plain]

    def plugin(*, context_fragments, **_):
        context_fragments.append("PLUGIN-PIECE")

    hooks.register(Event.CONTEXT_BUILDING, plugin)
    monkeypatch.setattr(config, "get_graph_mode", lambda: "service")
    monkeypatch.setattr(
        "services.graph_webhook_dispatcher.get_context_sync", lambda **kw: ["GRAPH-LINE"]
    )
    yield home
    hooks._listeners[Event.CONTEXT_BUILDING].remove(plugin)


_PRIVATE = ("MEMORY-PIECE", "EMAIL-PIECE", "PLUGIN-PIECE", "GRAPH-LINE", "NOTE-PAGE")


def test_auto_without_local_model_sends_no_private_looked_up_piece(looked_up):
    resp = _ask(looked_up)
    route = _assert_online(looked_up, resp)
    assert route["kept_local_sent"] is False
    sent = _sent(looked_up)
    assert [p for p in _PRIVATE if p in sent] == []
    assert "DOCUMENT-PIECE" in sent
    first = next(ln for ln in resp.text.splitlines() if ln.startswith("data: "))
    cited = [c["file_path"] for c in json.loads(first[6:])["lumogis"]["context_citations"]]
    assert cited == [LIB]


def test_the_looked_up_pieces_are_there_when_the_member_asks_online(looked_up):
    """The control of the test above: each piece does reach a request that may carry it."""
    _assert_online(looked_up, _ask(looked_up, route_hint="cloud"))
    sent = _sent(looked_up)
    assert [p for p in (*_PRIVATE, "DOCUMENT-PIECE") if p not in sent] == []


def test_auto_when_context_building_fails_then_the_fallback_sends_nothing_private(
    looked_up, monkeypatch
):
    def broken(*args, **kwargs):
        raise RuntimeError("broken")

    monkeypatch.setattr(v1_chat, "build_injected_context", broken)
    _assert_online(looked_up, _ask(looked_up))
    assert [p for p in _PRIVATE if p in _sent(looked_up)] == []


def test_the_attachment_only_fallback_leaves_the_same_pieces_out(home, monkeypatch):
    calls = []

    def first_fails(question, history, model, user_id, **kwargs):
        calls.append(kwargs.get("leave_out_kept_local"))
        if len(calls) == 1:
            raise RuntimeError("broken")
        return ContextInjectionResult(messages=[{"role": "user", "content": question}])

    fields = {"id": "a1", "source": "library", "kind": "text", "index_path": LIB}
    library = type("Att", (), {**fields, "doc_file_path": LIB, "stored_path": None})()
    monkeypatch.setattr(
        v1_chat,
        "_load_attachment_context",
        lambda **kw: ([], [library], attachments_svc.ImageSelection([], 0, [])),
    )
    monkeypatch.setattr(v1_chat, "build_injected_context", first_fails)
    _assert_online(home, _ask(home, saved=True))
    assert calls == [True, True]


def _attachment(monkeypatch, **fields):
    attached = type("Att", (), {"id": "a1", "source": "upload", **fields})()
    monkeypatch.setattr(
        v1_chat,
        "_load_attachment_context",
        lambda **kw: ([], [attached], attachments_svc.ImageSelection([], 0, [])),
    )
    monkeypatch.setattr(
        v1_chat,
        "_resolve_scoped_injection",
        lambda body, request, **kw: ("q", [], set(), [], False, None),
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"kind": "image", "doc_file_path": None},
        {"kind": "text", "doc_file_path": EMAIL, "source": "library"},
    ],
)
def test_auto_when_an_attachment_stays_here_then_503_and_nothing_saved(home, monkeypatch, fields):
    _attachment(monkeypatch, stored_path=PHOTO, index_path=PHOTO, **fields)
    _assert_refused(home, _ask(home, saved=True), "kept_local_needs_local_model")


@pytest.mark.parametrize("path", [EMAIL, MAILBOX, PHOTO])
def test_read_file_of_a_kept_local_path_is_withheld(home, monkeypatch, path):
    home.store.external.append(("default", MAILBOX, "email"))
    home.store.photos.append(PHOTO)

    def read(input_, *, user_id):
        return json.dumps({"path": input_["path"], "content": "FILE-TEXT"})

    monkeypatch.setattr(
        tools,
        "TOOL_SPECS",
        [replace(s, handler=read) if s.name == "read_file" else s for s in tools.TOOL_SPECS],
    )
    home.providers.script = [LLMToolCall("1", "read_file", {"path": path})]
    _assert_online(home, _ask(home))
    assert len(home.providers.sent) == 2
    assert "FILE-TEXT" not in _sent(home)
    assert "stays_on_this_computer" in _sent(home)


@pytest.mark.parametrize(
    "raw, withheld",
    [
        (json.dumps({"path": LIB, "content": "x"}), False),
        (json.dumps({"path": PHOTO, "content": "x"}), True),
        (json.dumps({"path": "/data/u/../chat/photo.jpg", "content": "x"}), True),
        (json.dumps({"content": "x"}), True),  # no path to label
        (json.dumps({"error": "File not found"}), False),
        ("not json", True),
    ],
)
def test_the_guard_labels_the_file_it_was_given_when_no_local_model(home, raw, withheld):
    home.store.photos.append(PHOTO)
    guard = routing.ToolRouteGuard(withhold=True, no_local=True)
    out = guard.apply("read_file", raw, user_id="default")
    assert (out != raw) is withheld
    assert guard.seen_kept_local is False


def test_a_withheld_tool_result_does_not_mark_the_chat(home):
    home.search = [_hit(EMAIL), _hit(LIB)]
    home.providers.script = [LLMToolCall("1", "search_files", {"query": "balance"})]
    _assert_online(home, _ask(home, saved=True))
    assert "stays_on_this_computer" in _sent(home) and EMAIL not in _sent(home)
    (done,) = home.finished
    assert done["kept_local_seen"] is False
    home.store.answers = [_answer(seen=done["kept_local_seen"])]
    home.providers.sent.clear()
    _assert_online(home, _ask(home, history=EARLIER, saved=True))


def test_too_long_for_local_is_unchanged_with_a_local_model(home, monkeypatch):
    set_choice(monkeypatch, standard_model.GEMMA)
    home.store.answers = [_answer()]
    resp = _ask(home, history=LONG, saved=True, history_from_home=True)
    assert _route(resp)["reasons"] == ["too_long_for_local"]


# ── the model list, a model that is gone, cleaned, speakers ──────────────────────


@pytest.mark.parametrize("key", [True, False])
def test_models_when_no_local_model_then_auto_follows_the_members_key(home, monkeypatch, key):
    if not key:
        monkeypatch.delenv("ANTHROPIC_API_KEY")
    body = home.client.get("/api/v1/models").json()
    auto = body["models"][0]
    assert (auto["id"], auto["enabled"], auto["accepts_images"]) == ("auto", key, False)
    assert (body["auto_online_only"], body["auto_can_go_online"]) == (key, key)
    assert body["model_notice"] == (None if key else "none")


@pytest.mark.parametrize("why", ["ollama_down", "choice_unknown"])
def test_models_when_it_cannot_be_told_then_auto_is_off(home, monkeypatch, why):
    if why == "ollama_down":
        ollama(monkeypatch, down=True)
    else:
        standard_model._reset_for_tests()
    body = home.client.get("/api/v1/models").json()
    assert body["models"][0]["enabled"] is False and body["auto_online_only"] is False


def test_upgraded_home_when_the_leftover_is_pulled_then_auto_does_not_take_it(home, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    home.installed.append("llama3.2:3b")
    monkeypatch.setattr("services.default_model._stored_default", lambda *a, **k: "llama")
    _assert_refused(home, _ask(home), "no_local_model")
    body = home.client.get("/api/v1/models").json()
    assert body["model_notice"] == "none" and body["models"][0]["enabled"] is False
    for name, spec in task_models.TASKS.items():
        if name not in ("chat_local", "chat_cloud"):
            assert task_models.code_default(spec) is None, name
    # Picking it by name works.
    route = _route(_ask(home, model="llama3.2"))
    assert (route["path"], route["model"]) == ("local", "llama3.2")


@pytest.mark.parametrize(
    "policy",
    [
        {"mode": "allow_cloud"},
        {"mode": "allow_cleaned"},
        {"mode": "allow_lookups"},
        {"mode": "local_only"},
        {"user": "local_only"},
    ],
)
def test_a_chat_naming_a_model_that_is_gone_answers_invalid_model(home, monkeypatch, policy):
    set_policy(monkeypatch, **policy)
    resp = _ask(home, model="llama", saved=True)
    assert (resp.status_code, resp.json()["detail"]) == (400, "invalid_model:llama")
    assert home.providers.sent == [] and home.begun == []


def _openai(home, model):
    return home.client.post(
        "/v1/chat/completions",
        json={"model": model, "messages": [{"role": "user", "content": QUESTION}]},
    )


def _assert_no_such_model(home, model):
    resp = _ask(home, model=model, saved=True)
    assert (resp.status_code, resp.json()["detail"]) == (400, f"invalid_model:{model}"), resp.text
    resp = _openai(home, model)
    assert resp.status_code == 404 and "not available" in resp.text, resp.text
    assert home.providers.sent == [] and home.begun == []


@pytest.mark.parametrize("installed", [(), ("qwen3:4b",)])
@pytest.mark.parametrize(
    "policy",
    [
        {"mode": "allow_cloud"},
        {"mode": "allow_cleaned"},
        {"mode": "allow_lookups"},
        {"mode": "local_only"},
        {"user": "local_only"},
    ],
)
def test_a_name_nobody_knows_is_refused_on_both_routes(home, monkeypatch, policy, installed):
    set_policy(monkeypatch, **policy)
    home.installed.extend(installed)
    _assert_no_such_model(home, "llama")
    assert home.audits == []  # not a privacy matter


@pytest.mark.parametrize("name", [standard_model.GEMMA, "gemma4", "gemma4-12b-it-qat"])
@pytest.mark.parametrize("policy", ["allow_cloud", "local_only"])
def test_gemma_under_any_name_is_refused_while_not_the_standard(home, monkeypatch, policy, name):
    set_policy(monkeypatch, policy)
    home.installed.extend([GEMMA_TAG, "qwen3:4b"])
    config.get_all_models_config()  # the listing that gives Gemma its old names
    if name == "gemma4-12b-it-qat":
        monkeypatch.setattr(config, "_old_model_names", {name: standard_model.GEMMA})
        monkeypatch.setattr(config, "_dynamic_ollama_models", lambda listing=None: {})
    _assert_no_such_model(home, name)


def test_a_saved_chat_on_a_pulled_model_while_ollama_is_away_stays_home(home, monkeypatch):
    """It cannot be told from a wrong name, so it takes the usual path."""
    ollama(monkeypatch, down=True)
    set_policy(monkeypatch, "local_only")
    monkeypatch.setattr(
        "services.privacy_mode.resolve_local_fallback_model", lambda uid: "qwen3-at-home"
    )
    seen = []
    monkeypatch.setattr(config, "is_model_enabled", lambda name, **k: seen.append(name) or False)
    resp = _ask(home, model="qwen3", saved=True)
    assert resp.json()["detail"] == "invalid_model:qwen3-at-home" and seen == ["qwen3-at-home"]
