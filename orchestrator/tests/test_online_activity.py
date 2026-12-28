# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Unit tests for ``services/online_activity.py`` (LUM-1038).

A fake metadata store answers by a substring of the SQL. Route rows are built with
``routing.record_route``'s own JSON, so the fake cannot drift from the writer. The SQL
semantics (owner keying, fork dedupe, window edges) are proven against Postgres in
``tests/integration/test_online_activity_live.py``.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from zoneinfo import ZoneInfo

import pytest
from models.api_v1 import HouseholdOnlineActivityResponse
from models.api_v1 import HouseholdOnlineMember

import config
from services import online_activity as oa
from services import routing

U1, U2, U3 = "user-1", "user-2", "user-3"
UTC = timezone.utc
BERLIN = ZoneInfo("Europe/Berlin")
TOKYO = ZoneInfo("Asia/Tokyo")
# Wed 2026-12-16 10:00 Berlin
NOW = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)


def _summary(path="cloud", model="claude", counts=None) -> str:
    written = []
    import actions.audit as audit_mod

    real = audit_mod.write_audit
    audit_mod.write_audit = lambda entry: written.append(entry)
    try:
        routing.record_route(
            routing.RouteDecision(
                requested="auto",
                auto=True,
                model=model,
                path=path,
                reasons=(),
                member_choice=False,
                counts=counts or {"typed": 1},
            ),
            user_id=U1,
            surface="web",
        )
    finally:
        audit_mod.write_audit = real
    return written[0].input_summary


def _row(user=U1, at=None, **kw) -> dict:
    return {
        "user_id": user,
        "executed_at": at or NOW - timedelta(days=5),  # inside last week (week 1)
        "input_summary": _summary(**kw),
    }


class _Store:
    def __init__(self):
        self.route_rows: list[dict] = []
        self.answers: list[dict] = []
        self.titles: list[dict] = []
        self.settings: dict[str, dict] = {}
        self.mcp_last_used = None
        self.migration_applied_at = None
        self.raise_on: set[str] = set()
        self.sql: list[tuple[str, tuple]] = []

    def _maybe_raise(self, q):
        for key in self.raise_on:
            if key in q:
                raise RuntimeError("db down")

    def fetch_all(self, query, params=None):
        q = " ".join(query.split())
        self.sql.append((q, params))
        self._maybe_raise(q)
        if "FROM audit_log" in q:
            wanted = set(params[0])
            # The real SQL filters the window; so does the fake, or edge tests prove nothing.
            return [
                r
                for r in self.route_rows
                if r["user_id"] in wanted and params[2] <= r["executed_at"] < params[3]
            ]
        if "FROM web_messages" in q:
            return list(self.answers)
        if "FROM web_conversations wc LEFT JOIN sessions" in q:
            return list(self.titles)
        if "FROM users" in q:
            return []
        return []

    def fetch_one(self, query, params=None):
        q = " ".join(query.split())
        self.sql.append((q, params))
        self._maybe_raise(q)
        if "FROM notification_user_settings" in q:
            return self.settings.get(params[0])
        if "FROM mcp_tokens" in q:
            return {"last_used_at": self.mcp_last_used}
        if "FROM schema_migrations" in q:
            if self.migration_applied_at is None:
                return None
            return {"applied_at": self.migration_applied_at}
        return None


@pytest.fixture
def store():
    s = _Store()
    config._instances["metadata_store"] = s
    return s


@pytest.fixture(autouse=True)
def _quiet_side_reads(monkeypatch):
    """Config reads the real files; keep background tasks local by default."""
    monkeypatch.setattr(
        "services.task_models.resolve_task_model", lambda task, user_id=None: "llama"
    )
    monkeypatch.setattr(
        "services.routing.path_of", lambda model, cache: "cloud" if model == "claude" else "local"
    )
    monkeypatch.setattr(
        config,
        "get_model_config",
        lambda name: (
            {"tools": name == "claude"}
            if name != "ghost"
            else (_ for _ in ()).throw(config.UnknownModelError("ghost"))
        ),
    )


def _answer(conv, model="claude", at=None, kept=False) -> dict:
    return {
        "conversation_id": conv,
        "model": model,
        "created_at": at or NOW - timedelta(hours=5),
        "route_kept_local_sent": kept,
    }


# --- week maths ---------------------------------------------------------------


def test_week_bounds_monday_start_in_zone():
    s0, e0 = oa.week_bounds(BERLIN, 0, now=NOW)
    assert (s0.isoformat(), e0.isoformat()) == (
        "2026-12-14T00:00:00+01:00",
        "2026-12-21T00:00:00+01:00",
    )
    s1, e1 = oa.week_bounds(BERLIN, 1, now=NOW)
    assert (s1.isoformat(), e1.isoformat()) == (
        "2026-12-07T00:00:00+01:00",
        "2026-12-14T00:00:00+01:00",
    )


def test_week_bounds_on_monday_midnight_belongs_to_new_week():
    now = datetime(2026, 12, 14, 0, 0, tzinfo=BERLIN)
    start, _ = oa.week_bounds(BERLIN, 0, now=now)
    assert start == now


def test_week_bounds_zone_ahead_of_utc():
    now = datetime(2026, 12, 13, 23, 0, tzinfo=UTC)  # Mon 08:00 in Tokyo
    start, end = oa.week_bounds(TOKYO, 0, now=now)
    assert start.astimezone(UTC) == datetime(2026, 12, 13, 15, 0, tzinfo=UTC)
    assert end.astimezone(UTC) - start.astimezone(UTC) == timedelta(days=7)


def test_week_bounds_dst_week_is_167_hours():
    now = datetime(2026, 3, 25, 12, 0, tzinfo=UTC)  # the week holding 2026-03-29
    start, end = oa.week_bounds(BERLIN, 0, now=now)
    assert end.astimezone(UTC) - start.astimezone(UTC) == timedelta(hours=167)


@pytest.mark.parametrize("week", [2, -1])
def test_week_bounds_rejects_week_out_of_range(week):
    with pytest.raises(ValueError):
        oa.week_bounds(BERLIN, week, now=NOW)


# --- zone order -----------------------------------------------------------------


@pytest.mark.parametrize(
    "tz,expected",
    [
        ("Asia/Tokyo", ("Asia/Tokyo", "server")),
        ("UTC", ("UTC", "utc")),
        ("Etc/UTC", ("UTC", "utc")),
        ("Mars/Base", ("UTC", "utc")),
        ("", ("UTC", "utc")),
    ],
)
def test_member_timezone_falls_back_to_the_servers_tz(store, monkeypatch, tz, expected):
    monkeypatch.setenv("TZ", tz)
    zone, source = oa.member_timezone(U1, None)
    assert (zone.key, source) == expected
    # The browser's zone and a saved one both come before it.
    assert oa.member_timezone(U1, "Europe/Berlin") == (BERLIN, "browser")
    store.settings[U1] = {"timezone": "Europe/Berlin"}
    assert oa.member_timezone(U1, None) == (BERLIN, "saved")


def test_member_timezone_order(store, caplog):
    caplog.set_level(logging.DEBUG)
    store.settings[U1] = {"timezone": "Europe/Berlin"}
    assert oa.member_timezone(U1, "Asia/Tokyo") == (BERLIN, "saved")
    store.settings.clear()
    assert oa.member_timezone(U1, "Asia/Tokyo") == (TOKYO, "browser")
    store.settings[U1] = {"timezone": "Mars/Base"}
    tz, source = oa.member_timezone(U1, None)
    assert (tz.key, source) == ("UTC", "utc")
    store.settings.clear()
    store.raise_on = {"notification_user_settings"}
    assert oa.member_timezone(U1, "Asia/Tokyo") == (TOKYO, "browser")
    assert not [r for r in caplog.records if "notification_timezone_fallback" in r.getMessage()]


@pytest.mark.parametrize(
    "name",
    [
        "../etc/passwd",
        "/etc/localtime",
        "A" * 65,
        "Europe/Berlin\n",
        "",
        None,
        "leapseconds",
        "zone.tab",
        "posixrules",
        "localtime",
        "Europe",
    ],
)
def test_zone_or_none_rejects_unsafe_names(name):
    assert oa.zone_or_none(name) is None


@pytest.mark.parametrize("name", ["America/Argentina/Buenos_Aires", "Etc/GMT+5"])
def test_zone_or_none_accepts_real_zones(name):
    assert oa.zone_or_none(name) is not None


# --- the JSON reader --------------------------------------------------------------


def test_parse_route_row_reads_writer_json():
    row = oa.parse_route_row(_row(counts={"typed": 1, "library": 2}))
    assert (row.path, row.model, dict(row.counts)) == (
        "cloud",
        "claude",
        {"typed": 1, "library": 2},
    )


def test_parse_route_row_skips_malformed_and_logs_one_count_only_warning(store, caplog):
    for bad in ("{", "[]", '{"model":"x"}'):
        assert (
            oa.parse_route_row(
                {"user_id": U1, "executed_at": NOW - timedelta(days=1), "input_summary": bad}
            )
            is None
        )
    store.route_rows = [
        {"user_id": U1, "executed_at": NOW - timedelta(days=1), "input_summary": "{"},
        {"user_id": U1, "executed_at": NOW - timedelta(days=1), "input_summary": "[]"},
        {
            "user_id": U1,
            "executed_at": NOW - timedelta(days=1),
            "input_summary": '{"model":"SECRET-MODEL"}',
        },
        _row(),
    ]
    caplog.set_level(logging.WARNING)
    rows = oa._route_rows(user_ids=[U1], start=NOW - timedelta(days=7), end=NOW)
    assert len(rows) == 1
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "3" in warnings[0] and "SECRET-MODEL" not in warnings[0]


# --- the member's week --------------------------------------------------------------


def _week(store, **kw):
    return oa.member_week(U1, kw.pop("week", 1), now=NOW, browser_tz="Europe/Berlin", **kw)


def test_member_week_counts_online_and_local(store):
    store.route_rows = (
        [_row(model="claude")] * 3
        + [_row(model="chatgpt")]
        + [_row(path="local", model="llama")] * 5
        + [_row(path="cleaned", model="claude")]
    )
    w = _week(store)
    assert (w.online_questions, w.cleaned_questions, w.local_questions) == (5, 1, 5)
    assert [(m.model, m.questions) for m in w.by_model] == [("claude", 4), ("chatgpt", 1)]


def test_member_week_kinds_count_questions_not_pieces(store):
    store.route_rows = [
        _row(counts={"typed": 1, "library": 3}),
        _row(counts={"typed": 1, "library": 1, "email": 1}),
        _row(path="local", counts={"typed": 1, "email": 2}),
    ]
    w = _week(store)
    assert [(k.kind, k.questions) for k in w.kinds] == [("library", 2), ("email", 1)]


def test_member_week_groups_saved_answers_by_chat(store):
    a, b = "a" * 8, "b" * 8
    store.route_rows = [_row()] * 3
    store.answers = [
        _answer(a, "claude", NOW - timedelta(hours=1)),
        _answer(b, "chatgpt", NOW - timedelta(hours=3), kept=True),
        _answer(a, "chatgpt", NOW - timedelta(hours=8)),
    ]
    store.titles = [
        {"conversation_id": a, "wc_title": "Lease", "summary": ""},
        {"conversation_id": b, "wc_title": "", "summary": "Tax questions\nmore"},
    ]
    w = _week(store)
    assert [c.conversation_id for c in w.chats] == [a, b]
    assert (w.chats[0].answers, w.chats[0].models) == (2, ["claude", "chatgpt"])
    assert w.chats[1].kept_local_sent is True
    assert [c.title for c in w.chats] == ["Lease", "Tax questions"]


def test_member_week_title_falls_back_to_chat_and_reads_titles_once(store):
    store.route_rows = [_row()]
    store.answers = [_answer("c" * 8)]
    store.titles = [{"conversation_id": "c" * 8, "wc_title": "  ", "summary": ""}]
    w = _week(store)
    assert w.chats[0].title == "Chat"
    title_reads = [s for s in store.sql if "LEFT JOIN sessions" in s[0]]
    assert len(title_reads) == 1 and title_reads[0][1][1] == ["c" * 8]


def test_member_week_other_online_is_remainder(store):
    store.route_rows = [_row()] * 5
    store.answers = [_answer(f"c{i}", at=NOW - timedelta(hours=i + 1)) for i in range(3)]
    assert _week(store).other_online == 2


def test_member_week_other_online_clamps_with_debug_only(store, caplog):
    caplog.set_level(logging.DEBUG)
    store.route_rows = [_row()]
    store.answers = [_answer("c1"), _answer("c2", at=NOW - timedelta(hours=9))]
    assert _week(store).other_online == 0
    assert [r for r in caplog.records if "exceed route rows" in r.getMessage()][
        0
    ].levelno == logging.DEBUG
    assert not [
        r for r in caplog.records if r.levelno >= logging.WARNING and "exceed" in r.getMessage()
    ]


def test_saved_answers_sql_dedupes_forks(store):
    store.route_rows = [_row()]
    _week(store)
    sql = [s for s, _ in store.sql if "FROM web_messages" in s][0]
    assert sql.startswith("SELECT DISTINCT ON (wm.created_at, wm.model)")
    assert "ORDER BY wm.created_at, wm.model, wc.created_at ASC" in sql


def test_member_week_caps_chats_after_dedupe(store):
    store.route_rows = [_row()] * 53
    store.answers = [_answer(f"c{i:02d}", at=NOW - timedelta(minutes=i + 1)) for i in range(53)]
    w = _week(store)
    assert (len(w.chats), w.more_chats) == (oa.MAX_CHATS, 3)
    (title_params,) = [p for s, p in store.sql if "LEFT JOIN sessions" in s]
    assert len(title_params[1]) == oa.MAX_CHATS


def test_lookup_models_follow_current_tools_flag(store):
    store.route_rows = [_row(model="claude"), _row(model="grok"), _row(model="ghost")]
    assert _week(store).lookup_models == ["claude"]


def test_a_question_with_names_hidden_gives_the_model_no_lookups(store):
    # It is sent without tools, so the page must not say that this model looked things up.
    store.route_rows = [_row(path="cleaned", model="claude")]
    assert _week(store).lookup_models == []
    store.route_rows.append(_row(model="claude"))
    assert _week(store).lookup_models == ["claude"]


def test_side_reads_fail_soft(store, monkeypatch):
    store.route_rows = [_row()]
    store.raise_on = {"FROM mcp_tokens"}
    monkeypatch.setattr(
        "services.task_models.resolve_task_model",
        lambda task, user_id=None: (_ for _ in ()).throw(RuntimeError("x")),
    )
    monkeypatch.setattr(
        config, "get_model_config", lambda name: (_ for _ in ()).throw(RuntimeError("x"))
    )
    w = _week(store)
    assert w.checks_failed == ["lookups", "connected_apps", "background"]
    assert (w.lookup_models, w.connected_app_last_used_at, w.background_online) == ([], None, [])
    assert w.online_questions == 1


def test_no_failure_means_no_checks_failed(store):
    store.route_rows = [_row()]
    assert _week(store).checks_failed == []


def test_background_online_only_when_online(store, monkeypatch):
    models = {"signal_enrichment": "claude", "relation_extraction": "llama"}
    monkeypatch.setattr(
        "services.task_models.resolve_task_model", lambda task, user_id=None: models[task]
    )
    w = _week(store)
    assert [(t.task, t.model) for t in w.background_online] == [("signal_enrichment", "claude")]
    models["signal_enrichment"] = "llama"
    assert _week(store).background_online == []


def test_the_links_task_is_only_named_while_ai_apps_can_connect(store, monkeypatch):
    monkeypatch.setattr(
        "services.task_models.resolve_task_model", lambda task, user_id=None: "claude"
    )
    monkeypatch.setenv("LUMOGIS_MCP_ENABLED", "true")
    assert [t.task for t in _week(store).background_online] == [
        "signal_enrichment",
        "relation_extraction",
    ]
    monkeypatch.delenv("LUMOGIS_MCP_ENABLED")
    assert [t.task for t in _week(store).background_online] == ["signal_enrichment"]


def test_connected_app_last_use(store):
    stamp = NOW - timedelta(days=2)
    store.mcp_last_used = stamp
    assert _week(store).connected_app_last_used_at == stamp
    store.mcp_last_used = None
    assert _week(store).connected_app_last_used_at is None


def test_recorded_since(store, caplog):
    assert oa.recorded_since() is None
    store.migration_applied_at = NOW
    assert oa.recorded_since() == NOW
    assert _week(store).recorded_since == NOW
    store.raise_on = {"FROM schema_migrations"}
    caplog.set_level(logging.WARNING)
    assert oa.recorded_since() is None
    assert len([r for r in caplog.records if "recorded_since" in r.getMessage()]) == 1


# --- household -----------------------------------------------------------------------


class _U:
    def __init__(self, uid):
        self.id = uid


def test_household_week_counts_per_member_and_model(store, monkeypatch):
    monkeypatch.setattr("services.users.list_users", lambda: [_U(U1), _U(U2), _U(U3)])
    monkeypatch.setattr(
        "services.users.display_labels_for", lambda ids: {U1: "Zed", U2: "Amy", U3: None}
    )
    store.route_rows = (
        [_row(U1, model="claude")] * 2
        + [_row(U1, path="local", model="llama")]
        + [_row(U3, path="cleaned", model="chatgpt")]
    )
    h = oa.household_week(U1, 1, now=NOW, browser_tz="Europe/Berlin")
    assert [(m.label, m.online_questions, m.cleaned_questions) for m in h.members] == [
        ("Amy", 0, 0),
        ("Zed", 2, 0),
        (None, 1, 1),
    ]
    assert [(m.model, m.questions) for m in h.by_model] == [("claude", 2), ("chatgpt", 1)]
    reads = [p for s, p in store.sql if "FROM audit_log" in s]
    assert len(reads) == 1 and set(reads[0][0]) == {U1, U2, U3}


def test_household_dto_has_no_time_title_kind_or_local_fields():
    assert set(HouseholdOnlineActivityResponse.model_fields) == {
        "week",
        "week_start",
        "week_end",
        "timezone",
        "timezone_source",
        "members",
        "by_model",
    }
    assert set(HouseholdOnlineMember.model_fields) == {
        "user_id",
        "label",
        "online_questions",
        "cleaned_questions",
    }


def test_household_uses_admin_timezone(store, monkeypatch):
    monkeypatch.setattr("services.users.list_users", lambda: [_U(U1)])
    monkeypatch.setattr("services.users.display_labels_for", lambda ids: {U1: None})
    store.settings[U1] = {"timezone": "Asia/Tokyo"}
    h = oa.household_week(U1, 1, now=NOW)
    assert h.week_start.utcoffset() == timedelta(hours=9)


# --- notification, counts, guards ------------------------------------------------------


@pytest.mark.parametrize(
    "online,cleaned,local,body",
    [
        (0, 0, 0, None),
        (0, 0, 4, "None of your chat questions went to an online AI model."),
        (1, 0, 0, "Your one chat question went to an online AI model."),
        (1, 0, 4, "1 of your 5 chat questions went to an online AI model."),
        (3, 0, 5, "3 of your 8 chat questions went to an online AI model."),
        (
            1,
            1,
            0,
            "Your one chat question went to an online AI model, with names and numbers hidden.",
        ),
        (
            1,
            1,
            4,
            "1 of your 5 chat questions went to an online AI model, with names and numbers hidden.",
        ),
        (
            3,
            2,
            5,
            "3 of your 8 chat questions went to an online AI model, "
            "2 of them with names and numbers hidden.",
        ),
        (
            3,
            3,
            5,
            "3 of your 8 chat questions went to an online AI model, "
            "all with names and numbers hidden.",
        ),
    ],
)
def test_notification_text_table(online, cleaned, local, body):
    result = oa.notification_text(online, cleaned, local)
    assert (result and result[1]) == body
    if result:
        assert result[0] == "What went online last week"


def test_member_counts_reads_route_rows_only(store):
    store.route_rows = [
        _row(model="claude"),
        _row(path="cleaned", model="claude"),
        _row(path="local", model="llama"),
    ]
    assert oa.member_counts(U1, 1, tz=TOKYO, now=NOW) == (2, 1, 1)
    assert len(store.sql) == 1 and "FROM audit_log" in store.sql[0][0]
    start, end = store.sql[0][1][2], store.sql[0][1][3]
    assert start.utcoffset() == timedelta(0) and end - start == timedelta(days=7)


def test_push_counts_match_the_page_it_opens(store):
    # Sun 2026-12-13 23:30Z: last week in UTC, this week (Mon 00:30) in Berlin.
    edge = datetime(2026, 12, 13, 23, 30, tzinfo=UTC)
    store.route_rows = [_row(at=edge), _row(at=NOW - timedelta(days=5))]
    utc_counts = oa.member_counts(U1, 1, tz=ZoneInfo("UTC"), now=NOW)
    page_utc = oa.member_week(U1, 1, browser_tz="UTC", now=NOW)
    page_berlin = oa.member_week(U1, 1, browser_tz="Europe/Berlin", now=NOW)
    assert utc_counts == (page_utc.online_questions, 0, page_utc.local_questions)
    assert utc_counts != (page_berlin.online_questions, 0, page_berlin.local_questions)


def test_route_record_is_in_download_my_data():
    from services import user_export

    assert {"audit_log", "web_messages", "web_conversations"} <= set(
        user_export._USER_EXPORT_TABLES
    )


def test_service_never_selects_message_content(store):
    store.route_rows = [_row()]
    store.answers = [_answer("c1")]
    store.titles = [{"conversation_id": "c1", "wc_title": "T", "summary": ""}]
    _week(store)
    for sql, _ in store.sql:
        stripped = re.sub(r"--[^\n]*", "", sql)
        assert not re.search(r"\bcontent\b", stripped)
        if "FROM web_messages" in stripped:
            assert "summary" not in stripped


def test_chat_list_title_rules():
    from services.conversations import chat_list_title

    assert chat_list_title("  Lease  ", "x") == "Lease"
    assert chat_list_title("   ", "Lease questions\nmore") == "Lease questions"
    assert chat_list_title(None, None) == "Chat"
    assert chat_list_title("", "") == "Chat"


def test_row_to_summary_whitespace_title_uses_summary():
    """The sidebar list path now agrees with the single-chat read (one title rule)."""
    from services.conversations import _row_to_summary

    row = {
        "session_id": "c1",
        "wc_title": "   ",
        "summary": "Lease questions\nmore",
        "updated_at": NOW,
        "scope": "personal",
    }
    assert _row_to_summary(row).title == "Lease questions"
