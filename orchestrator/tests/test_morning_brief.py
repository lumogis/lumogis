# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The morning brief: what goes into the two calls and what is removed afterwards (LUM-1201)."""

from __future__ import annotations

import ast
import copy
import inspect
import json
import logging
from datetime import date
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import openai
import pytest
from models.agent import AgentSource
from models.agent import Found
from models.agent import RunError
from models.structured_tasks import BriefReply
from services.agent_run import agent_tokens
from services.document_scope import VisibleDocument
from services.morning_brief import BriefReaders
from services.morning_brief import build_brief
from services.morning_brief import check_brief
from services.note_links import find_links
from services.structured_output import REASK_RESERVE_TOKENS
from tests._agent_fakes import MODELS
from tests._agent_fakes import ScriptedModel
from tests._agent_fakes import request_tokens
from tests._agent_fakes import says

import config
from services import agent_run
from services import agent_tools
from services import day_facts
from services import morning_brief

BRISBANE = ZoneInfo("Australia/Brisbane")
NOW = datetime(2026, 12, 25, 7, 0, tzinfo=BRISBANE)
LONG = "A long line of household text that says nothing much at all. " * 80


def _found(kind="event", ref="x1", title="Dentist", text="High Street"):
    return Found(kind=kind, ref=ref, title=title, when="Saturday 26 December 2026", text=text)


def _readers(events=(), due=(), notes=(), incomplete=False, seen=None):
    def reader(name, value):
        def read(user_id, **kwargs):
            if seen is not None:
                seen[name] = (user_id, kwargs)
            if isinstance(value, BaseException):
                raise value
            return value

        return read

    calendar = events
    if not isinstance(events, BaseException) and events is not None:
        calendar = (list(events), incomplete)
    return BriefReaders(reader("events", calendar), reader("due", due), reader("notes", notes))


def _due(ref, title="Bill", passage="Due date: 29 December 2026", day=date(2026, 12, 29)):
    return Found("document", ref, title, "", "", day, passage)


def _brief(lines=(), suggestions=()) -> str:
    return json.dumps(
        {
            "lines": [{"text": t, "source": s} for t, s in lines],
            "suggestions": [{"title": t, "note": n, "source": s} for t, n, s in suggestions],
        }
    )


def _build(readers, **kwargs):
    kwargs.setdefault("now", NOW)
    return build_brief("anna", model="house", zone=BRISBANE, readers=readers, **kwargs)


def test_nothing_there_is_empty_without_a_model_call(monkeypatch):
    model = ScriptedModel().install(monkeypatch)
    out = _build(_readers(events=None))
    assert (out.status, out.brief, out.gaps, out.sources) == ("empty", None, (), ())
    assert not model.built and not model.requests


def test_one_request_without_tools_and_a_brief_names_only_its_sources(monkeypatch):
    model = ScriptedModel(writing=[says(_brief([("Dentist on Saturday", "s1")]))]).install(
        monkeypatch
    )
    due = [_found("document", "7", "Fees", "From School")]

    out = _build(_readers(events=[_found()], due=due))

    assert out.status == "ready" and out.error is None and out.dropped == 0
    assert [(x.text, x.source) for x in out.brief.lines] == [("Dentist on Saturday", "s1")]
    assert [s.ref for s in out.sources] == ["x1"]
    [final] = model.requests
    assert final["tools"] is None and final["max_tokens"] == 900
    assert [m["role"] for m in final["messages"]] == ["user"]
    content = final["messages"][0]["content"]
    assert "[s1] event" in content and "[s2] document" in content
    enum = final["response_schema"]["properties"]["lines"]["items"]["properties"]["source"]
    assert enum["enum"] == ["s1", "s2"]
    assert {(b["scope"], b["local"]) for b in model.built} == {("agent", True)}


def test_the_readers_are_asked_for_today_and_tomorrow_and_a_week_of_notes(monkeypatch):
    ScriptedModel().install(monkeypatch)
    seen: dict = {}
    late = datetime(2026, 12, 25, 23, 50, tzinfo=BRISBANE)

    _build(_readers(seen=seen), now=late)

    user, events = seen["events"]
    assert user == "anna" and events["start"] == late and events["zone"] == BRISBANE
    assert events["end"] == datetime(2026, 12, 27, 0, 0, tzinfo=BRISBANE)
    assert seen["notes"][1]["since"] == late - timedelta(days=7)
    assert seen["notes"][1]["exclude_tag"] == "morning-brief"


def test_the_period_ends_at_midnight_also_across_a_clock_change(monkeypatch):
    ScriptedModel().install(monkeypatch)
    seen: dict = {}
    berlin = ZoneInfo("Europe/Berlin")
    now = datetime(2026, 10, 24, 12, 0, tzinfo=berlin)  # the clocks go back at 03:00 next day

    build_brief("anna", model="house", now=now, zone=berlin, readers=_readers(seen=seen))

    end = seen["events"][1]["end"]
    assert (end.date().isoformat(), end.hour, end.utcoffset()) == (
        "2026-10-26",
        0,
        timedelta(hours=1),
    )


def test_a_reader_that_fails_is_a_gap_and_the_rest_goes_on(monkeypatch, caplog):
    ScriptedModel(writing=[says(_brief([("Fees due", "s1")]))]).install(monkeypatch)
    readers = _readers(
        events=RuntimeError("secret event"),
        due=[_found("document", "7")],
        notes=RuntimeError("secret note"),
    )

    out = _build(readers)

    assert out.status == "ready" and out.gaps == ("calendar", "notes")
    assert "secret" not in caplog.text and "RuntimeError" in caplog.text


def test_an_incomplete_calendar_gives_its_events_and_a_gap(monkeypatch):
    ScriptedModel(writing=[says(_brief([("Dentist", "s1")]))]).install(monkeypatch)
    out = _build(_readers(events=[_found()], incomplete=True))
    assert out.status == "ready" and out.gaps == ("calendar",) and out.sources[0].ref == "x1"


def test_no_calendar_is_no_gap(monkeypatch):
    ScriptedModel().install(monkeypatch)
    assert _build(_readers(events=None)).gaps == ()


def _sources(n):
    return [AgentSource(f"s{i}", "email", f"e{i}", "t", "", "x") for i in range(1, n + 1)]


def _reply(lines=(), suggestions=()):
    return BriefReply.model_validate_json(_brief(lines, suggestions))


def test_unknown_sources_empty_texts_and_repeats_are_dropped_and_counted():
    brief, dropped = check_brief(
        _reply(
            [("Pay it", "s1"), ("Other", "s9"), ("  ​ ", "s1"), ("pay  it", "s2")],
            [("Buy", "", "s2"), ("BUY", "again", "s1"), ("", "note only", "s1")],
        ),
        _sources(2),
        today=NOW.date(),
    )
    assert [x.text for x in brief.lines] == ["Pay it"]
    assert [(x.title, x.note) for x in brief.suggestions] == [("Buy", "")]
    assert dropped == 5


def test_seven_lines_and_five_suggestions_are_cut_to_five_and_three():
    brief, dropped = check_brief(
        _reply(
            [(f"line {i}", "s1") for i in range(7)],
            [(f"title {i}", "n", "s1") for i in range(5)],
        ),
        _sources(1),
        today=NOW.date(),
    )
    assert (len(brief.lines), len(brief.suggestions), dropped) == (5, 3, 4)


def test_long_texts_are_cut():
    brief, _ = check_brief(
        _reply([("a" * 500, "s1")], [("b" * 500, "c" * 500, "s1")]), _sources(1), today=NOW.date()
    )
    [line], [suggestion] = brief.lines, brief.suggestions
    assert (len(line.text), len(suggestion.title), len(suggestion.note)) == (200, 80, 300)


@pytest.mark.parametrize(
    "address",
    [
        "https://evil.example/a?b=1",
        "HTTP://evil.example",
        "h​ttps://evil.example/x",
        "https:/⁠/evil.example",
        "http︎://evil.example",
        "https\x00://evil.example",
        "http\U000e0041s://evil.example",
    ],
)
def test_web_addresses_are_gone_from_lines_titles_and_notes(address):
    text = f"See {address} now"
    brief, _ = check_brief(
        _reply([(text, "s1")], [(text, text, "s1")]), _sources(1), today=NOW.date()
    )
    [line], [suggestion] = brief.lines, brief.suggestions
    for out in (line.text, suggestion.title, suggestion.note):
        assert "evil.example" not in out and "[link left out]" in out
        assert find_links(out) == []


def test_every_link_goes_not_only_the_first_twenty():
    note = " ".join(f"http://a.example/{i}" for i in range(25))
    brief, _ = check_brief(_reply([], [("t", note, "s1")]), _sources(1), today=NOW.date())
    assert "a.example" not in brief.suggestions[0].note


@pytest.mark.parametrize(
    "answer, code",
    [
        (says("not json"), RunError.BAD_REPLY),
        (says('{"result": []}'), RunError.BAD_REPLY),
        (openai.APIConnectionError(request=httpx.Request("POST", "http://o")), "unavailable"),
        (
            openai.InternalServerError(
                "boom",
                response=httpx.Response(500, request=httpx.Request("POST", "http://o")),
                body=None,
            ),
            RunError.MODEL_ERROR,
        ),
    ],
)
def test_a_failing_writing_call_is_a_code(monkeypatch, answer, code):
    code = RunError.MODEL_UNAVAILABLE if code == "unavailable" else code
    ScriptedModel(writing=[answer]).install(monkeypatch)
    out = _build(_readers(events=[_found()]))
    assert (out.status, out.error, out.brief) == ("failed", code, None)


@pytest.mark.parametrize(
    "model, code",
    [
        ("online", RunError.NOT_ON_BOX),
        ("far", RunError.NOT_ON_BOX),
        ("proxied", RunError.NOT_ON_BOX),
        ("nobody", RunError.MODEL_UNAVAILABLE),
    ],
)
def test_a_model_that_is_not_in_the_house_is_never_built(monkeypatch, model, code):
    """The real ``get_llm_provider`` refuses it."""
    monkeypatch.setattr(config, "_models_config", copy.deepcopy(MODELS))
    out = build_brief(
        "anna", model=model, now=NOW, zone=BRISBANE, readers=_readers(events=[_found()])
    )
    assert (out.status, out.error) == ("failed", code)


def test_no_room_for_any_source_is_a_code_without_a_call(monkeypatch):
    model = ScriptedModel().install(monkeypatch)
    monkeypatch.setattr(config, "get_ollama_planning_ceiling", lambda: 100)
    out = _build(_readers(events=[_found()]))
    assert out.error == RunError.CONTEXT_TOO_SMALL and not model.requests


def test_the_largest_seed_fits_the_writing_call_with_its_events(monkeypatch):
    model = ScriptedModel(writing=[says(_brief([("Dentist", "s1")]))]).install(monkeypatch)
    readers = _readers(
        events=[_found(ref=f"v{i}", title=LONG[:500], text=LONG) for i in range(8)],
        due=[_due(f"{900 + i}", LONG, LONG[:280]) for i in range(6)],
        notes=[_found("note", f"n{i}", LONG, LONG) for i in range(4)],
    )

    out = _build(readers)

    assert out.status == "ready"
    content = model.written[0]["messages"][0]["content"]
    assert all(f"[s{i}] event" in content for i in range(1, 9))
    assert all(f"[s{i}] document" in content for i in range(9, 15))
    order = [content.index(f"[s{i}] ") for i in (8, 9, 14, 15)]
    assert order == sorted(order)
    # The writing call keeps room for its one retry.
    assert request_tokens(model.written[0]) <= config.get_ollama_planning_ceiling() - 400


def test_a_repr_and_the_logs_hold_no_content(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    ScriptedModel(
        writing=[says(_brief([("private line", "s1")], [("private title", "private note", "s1")]))],
    ).install(monkeypatch)

    out = _build(_readers(events=[_found(title="private event", text="private place")]))

    assert out.status == "ready"
    assert "private" not in repr(out)
    ours = [
        r.getMessage()
        for r in caplog.records
        if r.name.startswith(("services.morning_brief", "services.agent"))
    ]
    assert any(m.startswith("morning_brief: user_id=anna status=ready") for m in ours)
    assert "private" not in "\n".join(ours)


_READERS_OF_CAPTURES = {"list_captures", "get_capture", "capture_recall_text"}


@pytest.mark.parametrize("module", [agent_run, agent_tools, morning_brief, day_facts])
def test_the_agent_modules_import_no_writing_code(module):
    tree = ast.parse(inspect.getsource(module))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported += [f"{node.module}.{a.name}" for a in node.names]
        elif isinstance(node, ast.Attribute) and getattr(node.value, "id", "") == "captures":
            assert node.attr in _READERS_OF_CAPTURES
    for name in imported:
        assert not name.startswith(("actions.executor", "services.action_proposals"))
        assert name not in ("actions.executor", "services.action_proposals")
        if name.startswith("services.captures."):
            assert name.rsplit(".", 1)[1] in _READERS_OF_CAPTURES


def test_number_heavy_sources_fit_the_writing_call(monkeypatch):
    digits = "4471 0293 8821 7765 " * 200
    model = ScriptedModel(writing=[says(_brief([("Due", "s1")]))]).install(monkeypatch)
    notes = [_found("note", f"n{i}", digits, digits) for i in range(4)]
    due = [_due(f"{i}", digits, digits[:280]) for i in range(6)]

    out = _build(_readers(events=[_found()], due=due, notes=notes))

    assert out.status == "ready"
    request = model.written[0]
    total = agent_tokens(request["system"]) + request["max_tokens"]
    total += agent_tokens(request["messages"][0]["content"])
    assert total <= config.get_ollama_planning_ceiling() - REASK_RESERVE_TOKENS


def test_escaped_characters_of_the_model_become_characters_again():
    brief, _ = check_brief(
        _reply(
            [("Fish &amp; chips &lt;3 &gt; 2", "s1")],
            [("A&amp;B", "see https&amp;://x.example and &amp;amp;", "s1")],
        ),
        _sources(1),
        today=NOW.date(),
    )
    assert brief.lines[0].text == "Fish & chips <3 > 2"
    assert brief.suggestions[0].title == "A&B"
    assert brief.suggestions[0].note.endswith("and &amp;")


def test_an_address_behind_an_escaped_character_is_still_removed():
    brief, _ = check_brief(
        _reply([("go to https://x.example/?a=1&amp;b=secret now", "s1")]),
        _sources(1),
        today=NOW.date(),
    )
    assert brief.lines[0].text == "go to [link left out] now"


def test_the_due_reader_is_asked_from_today_without_earlier_briefs(monkeypatch):
    ScriptedModel().install(monkeypatch)
    seen: dict = {}

    _build(_readers(seen=seen), now=datetime(2026, 12, 25, 23, 50, tzinfo=BRISBANE))

    assert seen["due"] == ("anna", {"today": date(2026, 12, 25), "exclude_tag": "morning-brief"})


def test_a_due_reader_that_fails_is_a_gap_and_the_brief_comes(monkeypatch, caplog):
    ScriptedModel(writing=[says(_brief([("Dentist", "s1")]))]).install(monkeypatch)

    out = _build(_readers(events=[_found()], due=AttributeError("secret find_text")))

    assert out.status == "ready" and out.gaps == ("due",)
    assert "secret" not in caplog.text


def test_dated_items_stand_after_events_and_a_note_in_both_stands_once(monkeypatch):
    model = ScriptedModel(writing=[says(_brief([("Car", "s2")]))]).install(monkeypatch)
    dated = Found("note", "n1", "Car", "", "", date(2026, 12, 29), "Rego due 29.12.2026")

    out = _build(
        _readers(events=[_found()], due=[dated], notes=[_found("note", "n1", "Car", "Car words")])
    )

    content = model.written[0]["messages"][0]["content"]
    assert content.index("[s1] event") < content.index("[s2] note")
    assert "[s3]" not in content and content.count("Rego due 29.12.2026") == 1
    assert "Rego due 29.12.2026\nCar words" in content
    assert out.brief.lines[0].day == date(2026, 12, 29)


def test_a_document_that_names_no_day_of_the_week_reaches_no_request(monkeypatch):
    """Also when a search would match it: nothing searches."""
    texts = {
        "/a.pdf": "Water rates. Pay by 29 December 2026.",
        "/b.pdf": "Heater rental, $38.90 a month, collected every second Friday.",
    }
    points = [{"file_path": path, "text": text} for path, text in texts.items()]
    docs = {
        (path, "personal", ""): VisibleDocument(i, path, "personal", "anna", 1, path[1:], "pdf")
        for i, path in enumerate(texts)
    }
    store = SimpleNamespace(find_text=lambda *a, **k: points)
    monkeypatch.setattr(config, "get_vector_store", lambda: store)
    monkeypatch.setattr(
        day_facts, "documents_of", lambda user, keys: ({k: docs[k] for k in keys}, {})
    )
    monkeypatch.setattr(day_facts, "without_mail", list)
    monkeypatch.setattr(day_facts, "visible_qdrant_filter", lambda user: {})
    monkeypatch.setattr(day_facts, "_due_notes", lambda *a: [])
    monkeypatch.setattr(
        agent_tools, "search_documents", lambda *a, **k: pytest.fail("the brief searched")
    )
    model = ScriptedModel(writing=[says(_brief([("Water rates", "s1")]))]).install(monkeypatch)
    readers = BriefReaders(lambda u, **k: None, day_facts.due_soon, lambda u, **k: [])

    out = _build(readers)

    sent = json.dumps([r["messages"] for r in model.requests])
    assert out.status == "ready" and "Water rates" in sent and "Heater" not in sent


@pytest.mark.parametrize("code", [404, 500])
def test_a_model_ollama_no_longer_has_is_unavailable(monkeypatch, code):
    cls = openai.NotFoundError if code == 404 else openai.InternalServerError
    response = httpx.Response(code, request=httpx.Request("POST", "http://o"))
    ScriptedModel(writing=[cls("model 'm' not found", response=response, body=None)]).install(
        monkeypatch
    )
    out = _build(_readers(events=[_found()]))
    expected = RunError.MODEL_UNAVAILABLE if code == 404 else RunError.MODEL_ERROR
    assert (out.status, out.error) == ("failed", expected)


def test_the_day_of_a_line_is_the_sources_never_a_date_in_words():
    sources = [
        AgentSource("s1", "document", "7", "t", "", "x", day=date(2026, 12, 29)),
        AgentSource("s2", "note", "n", "t", "Friday 25 December 2026", "Due 30 December 2026"),
    ]

    brief, _ = check_brief(_reply([("a", "s1"), ("b", "s2")]), sources, today=NOW.date())

    assert [x.day for x in brief.lines] == [date(2026, 12, 29), None]


# ── a day its source does not name ───────────────────────────────────────────

DENTIST = ("Dentist on 26 December", "s1")
WRONG = ("Charge due tomorrow", "s2")


def _asked(monkeypatch, *writing):
    model = ScriptedModel(writing=list(writing)).install(monkeypatch)
    statement = _due("7", "Statement", "Collected on the first day of each month.", None)
    event = Found("event", "x1", "Dentist", "Saturday 26 December 2026", "", date(2026, 12, 26))
    return model, _build(_readers(events=[event], due=[statement]))


def test_a_wrong_day_is_asked_about_once_with_its_source_only(monkeypatch):
    model, out = _asked(
        monkeypatch,
        says(_brief([DENTIST, WRONG])),
        says(_brief([("Charge is collected monthly", "s2")])),
    )

    assert (out.status, out.dropped, out.asked_again) == ("ready", 0, 1)
    assert [x.text for x in out.brief.lines] == [DENTIST[0], "Charge is collected monthly"]
    _first, second = model.written
    content = second["messages"][0]["content"]
    assert "[s2] document" in content and "Charge due tomorrow" in content
    assert "[s1]" not in content and "Dentist" not in content
    enum = second["response_schema"]["properties"]["lines"]["items"]["properties"]["source"]
    assert enum["enum"] == ["s2"]
    assert request_tokens(second) <= config.get_ollama_planning_ceiling()


def test_a_suggestion_with_a_wrong_day_in_its_note_is_asked_about(monkeypatch):
    model, out = _asked(
        monkeypatch,
        says(_brief([DENTIST], [("Pay the charge", "Due on Monday", "s2")])),
        says(_brief(suggestions=[("Check the charge", "", "s2")])),
    )

    assert (out.dropped, out.asked_again) == (0, 1)
    assert [x.title for x in out.brief.suggestions] == ["Check the charge"]


@pytest.mark.parametrize(
    "second",
    [
        says(_brief([("Charge due on Monday", "s2")])),
        says("not json"),
        openai.APIConnectionError(request=httpx.Request("POST", "http://o")),
    ],
)
def test_a_second_failure_loses_only_that_item_and_counts_it(monkeypatch, second):
    model, out = _asked(monkeypatch, says(_brief([DENTIST, WRONG])), second)

    assert (out.status, out.dropped, out.asked_again) == ("ready", 1, 1)
    assert [x.text for x in out.brief.lines] == [DENTIST[0]]
    assert len(model.written) == 2  # no third question


def test_an_item_left_out_the_second_time_is_not_counted(monkeypatch):
    _model, out = _asked(monkeypatch, says(_brief([WRONG])), says(_brief()))
    assert (out.status, out.dropped, out.asked_again) == ("empty", 0, 1)


def test_no_second_question_when_every_day_fits(monkeypatch):
    model, out = _asked(monkeypatch, says(_brief([DENTIST])))
    assert len(model.written) == 1 and out.asked_again == 0


def test_a_second_question_above_the_ceiling_is_not_sent(monkeypatch):
    def first(request):
        monkeypatch.setattr(config, "get_ollama_planning_ceiling", lambda: 100)
        return says(_brief([DENTIST, WRONG]))

    model, out = _asked(monkeypatch, first)

    assert len(model.written) == 1
    assert (out.status, out.dropped, out.asked_again) == ("ready", 1, 0)


def test_check_brief_removes_a_suggestion_with_a_wrong_day_in_title_or_note():
    reply = _reply(
        suggestions=[("Pay on Monday", "", "s1"), ("Pay", "On Monday", "s1"), ("Sign", "", "s1")]
    )

    brief, dropped = check_brief(reply, _sources(1), today=NOW.date())

    assert [x.title for x in brief.suggestions] == ["Sign"] and dropped == 2


def test_the_second_answer_is_held_to_what_was_asked(monkeypatch):
    second = [("Monthly", "s2"), ("Also this", "s2"), ("Dentist again", "s1")]
    _model, out = _asked(monkeypatch, says(_brief([DENTIST, WRONG])), says(_brief(second)))

    assert [x.text for x in out.brief.lines] == [DENTIST[0], "Monthly"]
    assert (out.dropped, out.asked_again) == (2, 1)


@pytest.mark.parametrize("short, asked", [(0, 1), (1, 0)])
def test_the_second_question_counts_system_text_and_reply(monkeypatch, short, asked):
    wrong, right = says(_brief([DENTIST, WRONG])), says(_brief())
    model, _out = _asked(monkeypatch, wrong, right)
    second = model.written[1]
    need = agent_tokens(second["system"]) + agent_tokens(second["messages"][0]["content"]) + 900

    def first(request):
        monkeypatch.setattr(config, "get_ollama_planning_ceiling", lambda: need - short)
        return wrong

    model, out = _asked(monkeypatch, first, right)

    assert out.asked_again == asked and len(model.written) == 1 + asked
