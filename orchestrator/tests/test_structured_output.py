# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-975: ``services.structured_output`` — parse, validate, retry, count."""

from __future__ import annotations

import logging
import sys
import threading

import anthropic
import httpx
import openai
import pytest
from models.llm import LLMResponse
from models.structured_tasks import EntityReply
from models.structured_tasks import FollowUpsReply
from models.structured_tasks import SessionSummaryReply
from models.structured_tasks import SignalReply
from pydantic import BaseModel
from services.egress_guard import EgressBlockedError
from services.llm_json import salvage_json_array_items
from services.structured_output import parse_structured
from services.structured_output import schema_for
from services.structured_output import structured_call

from services import circuit_breaker as cb
from services import structured_output as so

SENTINEL = "ZQX-SENTINEL-7781"
MSGS = [{"role": "user", "content": "do it"}]

GOOD = '{"entities": [{"name": "Ada", "entity_type": "PERSON", "aliases": [], "context_tags": []}]}'


@pytest.fixture(autouse=True)
def _reset():
    so.reset_counts()
    cb.reset_all()
    yield
    so.reset_counts()
    cb.reset_all()


class Fake:
    """Scripted provider: each item is an LLMResponse, a str (reply text) or an exception."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls: list[dict] = []

    def chat(self, messages, system=None, max_tokens=4096, **kw):
        self.calls.append({"messages": messages, "system": system, "max_tokens": max_tokens, **kw})
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item if isinstance(item, LLMResponse) else LLMResponse(text=item)


def _call(provider, **kw):
    args = dict(
        provider=provider,
        model="llama",
        messages=MSGS,
        system="sys",
        max_tokens=100,
        constrain=False,
    )
    args.update(kw)
    return structured_call("entity_extraction", EntityReply, **args)


def _row(task="entity_extraction", model="llama", outcome="ok"):
    return so.snapshot().get((task, model, outcome))


# -- S1–S5: parsing ------------------------------------------------------------------------------


def test_valid_json_reply_is_ok_with_one_attempt():
    res = _call(Fake(GOOD))
    assert res.ok and res.reason == "ok" and res.attempts == 1
    assert res.value.entities[0]["name"] == "Ada"


def test_fenced_json_is_ok():
    assert _call(Fake(f"```json\n{GOOD}\n```")).ok


def test_prose_around_json_is_ok():
    assert _call(Fake(f"Sure, here you go:\n{GOOD}\nHope that helps!")).ok


def test_two_valid_values_the_first_wins():
    first = '{"entities": [{"name": "Echo"}]}'
    res = _call(Fake(f"{first} and then {GOOD}"))
    assert res.value.entities == [{"name": "Echo"}]


def test_trailing_comma_is_forgiven():
    assert _call(Fake('{"entities": [{"name": "Ada"},],}')).ok


# -- S6–S9, S13: retry modes ---------------------------------------------------------------------


def test_reask_invalid_then_valid_is_ok_after_two_attempts():
    prov = Fake("not json at all " + SENTINEL, GOOD)
    res = _call(prov, retry="reask")
    assert res.ok and res.attempts == 2
    second = prov.calls[1]["messages"]
    assert second[: len(MSGS)] == MSGS
    assert second[-2]["role"] == "assistant" and len(second[-2]["content"]) <= so.REASK_REPLY_CHARS
    assert second[-1]["role"] == "user" and "not valid JSON" in second[-1]["content"]
    assert _row() == {
        "count": 1,
        "retried": 1,
        "schema_rejected": 0,
        "constrained": 0,
        "empty": 0,
    }


def test_resample_sends_the_identical_request_again():
    prov = Fake("nope", GOOD)
    res = _call(prov, retry="resample", temperature=0.2)
    assert res.ok and res.attempts == 2
    assert prov.calls[0] == prov.calls[1]


def test_retry_none_is_one_call():
    prov = Fake("nope")
    res = _call(prov)
    assert res.reason == "invalid_json" and res.attempts == 1 and len(prov.calls) == 1


def test_reask_quotes_problems_but_not_the_bad_value():
    bad = f'{{"result": ["{SENTINEL}"]}}'
    prov = Fake(bad, GOOD)
    res = _call(prov, retry="reask")
    assert res.ok
    msgs = prov.calls[1]["messages"]
    assert SENTINEL in msgs[-2]["content"]  # the model's own reply is echoed back to it
    assert SENTINEL not in msgs[-1]["content"]
    assert "entities" in msgs[-1]["content"]  # loc: msg


@pytest.mark.parametrize("retry", ["reask", "resample"])
def test_invalid_twice_is_invalid_json(retry):
    res = _call(Fake("a", "b"), retry=retry)
    assert res.reason == "invalid_json" and res.attempts == 2


@pytest.mark.parametrize("retry", ["reask", "resample"])
def test_mismatch_twice_is_schema_mismatch(retry):
    res = _call(Fake('{"x": 1}', '{"y": 2}'), retry=retry)
    assert res.reason == "schema_mismatch" and res.attempts == 2
    assert res.error_type == "ValidationError"


@pytest.mark.parametrize("retry", ["reask", "resample"])
def test_the_retry_itself_raising_is_that_reason(retry):
    res = _call(
        Fake("nope", openai.APITimeoutError(request=httpx.Request("POST", "http://x"))), retry=retry
    )
    assert res.reason == "timeout" and res.attempts == 2


# -- S10, S11, S35: cut-off ----------------------------------------------------------------------


def test_cut_off_reply_is_truncated_and_never_parsed_or_retried():
    prov = Fake(LLMResponse(text=GOOD, stop_reason="length"))
    res = _call(prov, retry="reask")
    assert res.reason == "truncated" and res.attempts == 1 and res.value is None


def test_parse_cut_off_uses_a_complete_reply_and_keeps_text_of_a_broken_one():
    ok = structured_call(
        "session_summary",
        SessionSummaryReply,
        provider=Fake(LLMResponse(text='{"summary": "hi"}', stop_reason="length")),
        model="llama",
        messages=MSGS,
        system=None,
        max_tokens=10,
        constrain=False,
        parse_cut_off=True,
    )
    assert ok.ok and ok.value.summary == "hi"
    cut = structured_call(
        "session_summary",
        SessionSummaryReply,
        provider=Fake(LLMResponse(text='{"summary": "hi th', stop_reason="length")),
        model="llama",
        messages=MSGS,
        system=None,
        max_tokens=10,
        constrain=False,
        parse_cut_off=True,
    )
    assert cut.reason == "truncated" and cut.text == '{"summary": "hi th'


def test_constrained_cut_off_is_counted_constrained_and_logged(caplog):
    with caplog.at_level(logging.WARNING):
        res = _call(Fake(LLMResponse(text="{", stop_reason="length")), constrain=True)
    assert res.reason == "truncated" and res.constrained
    assert _row(outcome="truncated")["constrained"] == 1
    assert "constrained=true" in caplog.text


# -- S12, S31, S37: exceptions -------------------------------------------------------------------

_REQ = httpx.Request("POST", "http://x")


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (openai.APITimeoutError(request=_REQ), "timeout"),
        (anthropic.APITimeoutError(request=_REQ), "timeout"),
        (httpx.ReadTimeout("slow"), "timeout"),
        (TimeoutError(), "timeout"),
        (openai.APIConnectionError(request=_REQ), "unavailable"),
        (anthropic.APIConnectionError(request=_REQ), "unavailable"),
        (cb.CircuitOpenError("u:m", 5.0), "unavailable"),
        (EgressBlockedError(host="h", port=1), "unavailable"),
        (ValueError("x"), "error"),
    ],
)
def test_exceptions_are_classified_and_never_retried(exc, reason):
    prov = Fake(exc, GOOD)
    res = _call(prov, retry="reask")
    assert res.reason == reason and res.attempts == 1 and len(prov.calls) == 1


def test_non_provider_exception_is_counted_error_and_logged_at_error(caplog):
    with caplog.at_level(logging.WARNING):
        res = _call(Fake(TypeError("chat() got an unexpected keyword argument 'x'")))
    assert res.reason == "error"
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert errors and "TypeError" in errors[0].getMessage()


@pytest.mark.parametrize("exc", [KeyError("k"), AttributeError("a")])
def test_any_non_provider_exception_logs_at_error(exc, caplog):
    with caplog.at_level(logging.WARNING):
        assert _call(Fake(exc)).reason == "error"
    assert any(r.levelno == logging.ERROR for r in caplog.records)


def test_a_provider_error_is_a_warning_not_an_error(caplog):
    exc = openai.InternalServerError("boom", response=httpx.Response(500, request=_REQ), body=None)
    with caplog.at_level(logging.WARNING):
        res = _call(Fake(exc))
    assert res.reason == "error"
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert [r for r in caplog.records if r.levelno == logging.WARNING]


# -- S14–S16: what is sent -----------------------------------------------------------------------


def test_constrain_sends_the_schema_and_not_constraining_omits_it():
    on, off = Fake(GOOD), Fake(GOOD)
    _call(on, constrain=True)
    _call(off, constrain=False)
    assert on.calls[0]["response_schema"] == schema_for(EntityReply)
    assert "response_schema" not in off.calls[0]


def test_temperature_is_sent_only_when_set():
    a, b = Fake(GOOD), Fake(GOOD)
    _call(a, temperature=None)
    _call(b, temperature=0.2)
    assert "temperature" not in a.calls[0] and b.calls[0]["temperature"] == 0.2


def test_schema_patch_applies_to_the_sent_copy_only():
    def patch(s):
        s["properties"]["entities"]["maxItems"] = 3

    first, second = Fake(GOOD), Fake(GOOD)
    _call(first, constrain=True, schema_patch=patch)
    _call(second, constrain=True)
    assert first.calls[0]["response_schema"]["properties"]["entities"]["maxItems"] == 3
    assert second.calls[0]["response_schema"]["properties"]["entities"]["maxItems"] == 40


# -- S17, S25, S27: salvage ----------------------------------------------------------------------


def test_salvage_is_used_only_after_the_other_producers_fail():
    calls = []

    def salvage(text):
        calls.append(text)
        return [{"name": "Salvaged"}]

    assert _call(Fake(GOOD), salvage=salvage).ok and calls == []
    res = _call(Fake("nothing parseable"), salvage=salvage)
    assert res.ok and res.value.entities == [{"name": "Salvaged"}] and len(calls) == 1


def test_a_broken_array_is_rescued_by_salvage_in_one_attempt():
    broken = '[{"name": "Ada"}, {"name": \'Bob", "entity_type": "PERSON"}, {"name": "Cy"}]'
    prov = Fake(broken)
    res = _call(prov, salvage=salvage_json_array_items, retry="resample")
    assert res.ok and res.attempts == 1
    assert [e["name"] for e in res.value.entities] == ["Ada", "Cy"]


def test_a_broken_array_with_nested_lists_is_rescued_not_shadowed_by_an_inner_list():
    # The real 0.16.1 shape: the slip sits between items that carry well-formed alias lists.
    broken = (
        '[{"name": "Ada", "aliases": ["A"]}, {"name": \'Bob", "aliases": ["B"]}, '
        '{"name": "Cy", "aliases": []}]'
    )
    res = _call(Fake(broken), salvage=salvage_json_array_items)
    assert res.ok and [e["name"] for e in res.value.entities] == ["Ada", "Cy"]


def test_a_bare_list_inside_prose_is_accepted():
    res = _call(Fake('Here you go: [{"name": "Ada"}] done'), salvage=salvage_json_array_items)
    assert res.ok and res.value.entities == [{"name": "Ada"}]


def test_empty_salvage_counts_as_nothing():
    res = _call(Fake("garbage"), salvage=lambda t: [])
    assert res.reason == "invalid_json"


def test_grammar_lists_keep_wrong_typed_items_in_python():
    res = _call(Fake('{"entities": ["Ada", {"name": "Bo", "aliases": null}]}'))
    assert res.ok and res.value.entities == ["Ada", {"name": "Bo", "aliases": None}]


# -- S18, S26: envelope --------------------------------------------------------------------------


def test_a_bare_array_reply_is_wrapped():
    res = _call(Fake('[{"name": "Ada"}]'))
    assert res.ok and res.value.entities == [{"name": "Ada"}]


def test_an_object_without_the_array_field_is_a_mismatch_never_an_empty_success():
    res = _call(Fake('{"result": [{"name": "Ada"}]}', '{"result": []}'), retry="reask")
    assert res.reason == "schema_mismatch" and res.value is None


# -- S19, S7, S32: no content in logs or reprs ---------------------------------------------------


@pytest.mark.parametrize(
    "script",
    [
        [f"prose {SENTINEL}"],
        [f'{{"x": "{SENTINEL}"}}'],
        [LLMResponse(text=SENTINEL, stop_reason="length")],
        [TimeoutError(SENTINEL[:0])],
    ],
)
def test_failure_logs_carry_no_reply_text(script, caplog):
    with caplog.at_level(logging.DEBUG):
        res = _call(Fake(*script))
    assert not res.ok
    assert "llm_structured_failed:" in caplog.text
    assert "task=entity_extraction" in caplog.text and "model=llama" in caplog.text
    assert SENTINEL not in caplog.text


def test_reask_logs_carry_no_reply_text(caplog):
    with caplog.at_level(logging.DEBUG):
        _call(Fake(f"x {SENTINEL}", f'{{"a": "{SENTINEL}"}}'), retry="reask")
    assert SENTINEL not in caplog.text


def test_repr_and_str_of_a_result_hold_no_content():
    res = _call(Fake(f'{{"entities": [{{"name": "{SENTINEL}"}}]}}'))
    assert res.ok and SENTINEL in res.text
    assert SENTINEL not in repr(res) and SENTINEL not in str(res)


# -- S20, S33: counting --------------------------------------------------------------------------


def test_snapshot_counts_per_task_model_and_outcome_and_sorts_rows():
    _call(Fake(GOOD))
    _call(Fake("nope"))
    structured_call(
        "session_summary",
        SessionSummaryReply,
        provider=Fake('{"summary": "s"}'),
        model="alpha",
        messages=MSGS,
        system=None,
        max_tokens=10,
        constrain=False,
    )
    assert _row()["count"] == 1 and _row(outcome="invalid_json")["count"] == 1
    rows = so.counts_for_task("entity_extraction")
    assert [(r["model"], r["outcome"]) for r in rows] == [
        ("llama", "invalid_json"),
        ("llama", "ok"),
    ]
    assert so.counts_for_task("session_summary")[0]["model"] == "alpha"
    so.reset_counts()
    assert so.snapshot() == {}


def test_counting_is_thread_safe():
    def work():
        for _ in range(500):
            _call(Fake(GOOD))

    threads = [threading.Thread(target=work) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert _row()["count"] == 1000


def test_many_distinct_models_stay_under_the_key_cap():
    for i in range(1000):
        _call(Fake(GOOD), model=f"m{i}")
    snap = so.snapshot()
    # Real keys are capped; the overflow rows (one per task and outcome) are the bound's cost.
    assert len([k for k in snap if k[1] != "other"]) <= so.MAX_COUNTER_KEYS
    assert len(snap) <= so.MAX_COUNTER_KEYS + 1
    assert ("entity_extraction", "other", "ok") in snap
    assert sum(v["count"] for v in snap.values()) == 1000


def test_schema_rejected_is_counted_in_its_column_and_survives_to_the_result():
    res = _call(Fake(LLMResponse(text=GOOD, schema_rejected=True)), constrain=True)
    assert res.ok and res.schema_rejected
    assert _row()["schema_rejected"] == 1 and _row()["constrained"] == 1


def test_a_magic_mock_flag_is_not_read_as_a_rejected_grammar():
    from unittest.mock import MagicMock

    resp = MagicMock()
    resp.text, resp.stop_reason = GOOD, "stop"
    assert _call(Fake(resp)).schema_rejected is False


# -- S21: the breaker is never touched -----------------------------------------------------------


def test_invalid_replies_never_reach_the_breaker():
    from unittest.mock import MagicMock

    breaker = MagicMock(wraps=cb.CircuitBreaker("t", max_failures=1))
    prov = cb.CircuitBreakingLLMProvider(Fake("a", "b"), breaker)
    res = _call(prov, retry="resample")
    assert res.reason == "invalid_json" and res.attempts == 2
    breaker.record_failure.assert_not_called()
    assert breaker.record_success.call_count == 2  # one per chat(), however bad the reply


# -- S22: parse_structured -----------------------------------------------------------------------


def test_parse_structured_records_only_when_asked():
    parse_structured(GOOD, EntityReply, task="entity_extraction", model="m", record=False)
    assert so.snapshot() == {}
    res = parse_structured(GOOD, EntityReply, task="entity_extraction", model="m")
    assert res.ok and res.attempts == 0
    assert so.snapshot()[("entity_extraction", "m", "ok")]["count"] == 1


def test_parse_structured_failure_kinds():
    assert (
        parse_structured("hello", FollowUpsReply, task="chat_followups", model="m").reason
        == "invalid_json"
    )
    assert (
        parse_structured('{"a": 1}', FollowUpsReply, task="chat_followups", model="m").reason
        == "schema_mismatch"
    )


# -- S28, S34: text order and declared keys ------------------------------------------------------


def _signal(text):
    return parse_structured(text, SignalReply, task="signal_enrichment", model="m", record=False)


def test_a_note_with_braces_after_the_answer_does_not_beat_it():
    sig = _signal('{"content_summary": "the answer", "topics": ["a"]} e.g. {"example": 1}')
    assert sig.value.content_summary == "the answer"


def test_a_value_with_a_declared_key_beats_one_without():
    sig = _signal('{"example": 1} {"content_summary": "x"}')
    assert sig.value.content_summary == "x" and not sig.empty


def test_a_lone_empty_object_is_ok_but_flagged_empty():
    res = _signal("{}")
    assert res.ok and res.empty
    structured_call(
        "email_classify",
        SignalReply,
        provider=Fake("{}"),
        model="m",
        messages=MSGS,
        system=None,
        max_tokens=10,
        constrain=False,
    )
    assert so.snapshot()[("email_classify", "m", "ok")]["empty"] == 1


# -- S36: registered schemas only ----------------------------------------------------------------


def test_an_unregistered_schema_or_task_is_a_programming_error():
    class Other(BaseModel):
        x: int = 0

    with pytest.raises(ValueError):
        parse_structured("{}", Other, task="entity_extraction", model="m")
    with pytest.raises(ValueError):
        parse_structured("{}", EntityReply, task="no_such_task", model="m")
    with pytest.raises(ValueError):
        structured_call(
            "entity_extraction",
            Other,
            provider=Fake("{}"),
            model="m",
            messages=MSGS,
            system=None,
            max_tokens=1,
        )


# -- S38: schema_for -----------------------------------------------------------------------------


def test_schema_for_returns_a_fresh_copy_and_keeps_the_class_name():
    from adapters.openai_llm import _schema_name

    a = schema_for(EntityReply)
    a["properties"].clear()
    b = schema_for(EntityReply)
    assert b["properties"]
    assert b["title"] == "EntityReply" and _schema_name(b) == "EntityReply"


# -- S24: caps are grammar-only ------------------------------------------------------------------


def test_caps_do_not_cut_or_reject_in_python():
    long = "x" * 5000
    topics = [f"t{i}" for i in range(12)]
    reply = SessionSummaryReply.model_validate({"summary": long, "topics": topics})
    assert reply.summary == long and reply.topics == topics
    assert schema_for(SessionSummaryReply)["properties"]["summary"]["maxLength"] == 1000
    assert schema_for(SessionSummaryReply)["properties"]["topics"]["maxItems"] == 10


# -- Core works without the graph plugin ---------------------------------------------------------


def test_the_helper_does_not_import_the_graph_plugin():
    import subprocess

    code = (
        "import sys; import services.structured_output; import models.structured_tasks;"
        "sys.exit(1 if any(m.startswith('plugins.graph') for m in sys.modules) else 0)"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def test_a_reply_nested_thousands_deep_is_a_failed_reply_not_an_exception():
    res = parse_structured(
        "[" * 20_000 + "]" * 20_000,
        EntityReply,
        task="entity_extraction",
        model="m",
        salvage=salvage_json_array_items,
    )
    assert not res.ok
    from services.llm_json import parse_json_list

    res = parse_structured(
        "[" * 20_000, FollowUpsReply, task="chat_followups", model="m", salvage=parse_json_list
    )
    assert not res.ok
    assert not _call(Fake("{" * 20_000), retry="resample").ok


def test_a_reask_of_an_empty_reply_sends_a_non_empty_assistant_turn():
    prov = Fake("", GOOD)
    assert _call(prov, retry="reask").ok
    assert prov.calls[1]["messages"][-2]["content"]
