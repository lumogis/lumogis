# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Documents deleted in paperless leave Lumogis, and nothing else does (LUM-733).

A mock paperless answers over a real ``httpx`` transport, so URLs, parameters and
status codes go through the adapter as they do in production. The real server is
covered by ``tests/integration/test_paperless_live_reconcile.py``.
"""

from __future__ import annotations

import httpx
import pytest
from models.signals import SourceConfig
from services.memory_purge import PurgeResult
from services.paperless_credentials import PaperlessConnection

import config
from services import document_purge
from services import external_document_index
from services import paperless_reconcile

BASE = "http://paperless.test:8000"
SOURCE = "550e8400-e29b-41d4-a716-446655440001"


class FakePaperless:
    def __init__(self, live):
        self.live = set(live)
        self.trash: set[int] = set()
        self.hidden: set[int] = set()
        self.override = None  # request -> Response | Exception | None
        self.requests: list[httpx.Request] = []

    def text(self, doc_id: int) -> str:
        return f"Invoice number {doc_id} from the washing machine shop."

    def added(self, doc_id: int) -> str:
        return f"2026-01-{doc_id:02d}T10:00:00Z"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.override is not None:
            answer = self.override(request)
            if isinstance(answer, Exception):
                raise answer
            if answer is not None:
                return answer
        path = request.url.path
        if path == "/api/documents/":
            asked = {int(i) for i in request.url.params["id__in"].split(",")}
            rows = [{"id": i} for i in sorted(asked & self.live)]
            if request.url.params.get("fields") != "id":
                for row in rows:
                    i = row["id"]
                    row |= {"title": f"Doc {i}", "content": self.text(i), "added": self.added(i)}
            return httpx.Response(200, json={"count": len(rows), "next": None, "results": rows})
        if path == "/api/trash/":
            rows = [{"id": i} for i in sorted(self.trash)]
            return httpx.Response(200, json={"count": len(rows), "next": None, "results": rows})
        doc_id = int(path.split("/")[3])
        if doc_id in self.live:
            return httpx.Response(200, json={"id": doc_id})
        if path.endswith("/metadata/") and doc_id in self.hidden:
            return httpx.Response(403, json={"detail": "no"})
        return httpx.Response(404, json={"detail": "No Document matches the given query."})


class Store:
    """Just enough Postgres for the statements the sweep issues."""

    def __init__(self, ids):
        self.docs = {
            i: {
                "id": 1000 + i,
                "external_id": str(i),
                "logical_path": f"paperless://{SOURCE}/documents/{i}",
                "content_hash": f"h{i}",
                "chunk_count": 2,
            }
            for i in ids
        }
        self.stamped: set[int] = set()
        self.missing: dict[int, bool] = {}  # id -> has the waiting time passed
        self.held: set[int] = set()
        self.library = {d["logical_path"]: (i, f"Doc {i}") for i, d in self.docs.items()}
        self.tombstones: list[int] = []
        self.audit: list[tuple] = []

    def fetch_all(self, sql, params=None):
        if "FROM purged_documents" in sql:
            return [{"document_id": i} for i in self.tombstones]
        if "removed_upstream_at IS NOT NULL" in sql:
            return []  # restore is covered against real Postgres
        assert "FROM external_documents" in sql and "purged_at IS NULL" in sql
        if sql.startswith("SELECT id, external_id, logical_path, held_at"):
            return [
                {**d, "held": i in self.held, "marked": i in self.missing}
                for i, d in self.docs.items()
            ]
        due = [
            {**d, "waited": self.missing.get(i, False), "held": i in self.held}
            for i, d in self.docs.items()
            if i not in self.stamped
        ]
        return due[: params[-1]]

    def next_day(self):
        """Every document is due again and every mark is old enough."""
        self.stamped.clear()
        self.missing = dict.fromkeys(self.missing, True)

    def fetch_one(self, sql, params=None):
        if sql.startswith("SELECT purged_at, removed_upstream_at"):
            return {"purged_at": None, "removed_upstream_at": None}
        if "FROM file_index" in sql:
            hit = self.library.get(params[1])
            return {"id": hit[0], "display_name": hit[1]} if hit else None
        if "FROM audit_log" in sql:
            seen = any(a[1] == params[1] and a[4] == params[2] for a in self.audit)
            return {"seen": 1} if seen else None
        if "INSERT INTO audit_log" in sql:
            self.audit.append(params)
            return {"id": len(self.audit)}
        raise AssertionError(sql)

    def execute(self, sql, params=None):
        if "removed_upstream_at = NOW()" in sql:
            del self.docs[params[1] - 1000]
            self.missing.pop(params[1] - 1000, None)
        elif sql.startswith("UPDATE external_documents"):
            ids = {i - 1000 for i in params[1]}
            if "held_at = NOW()" in sql:
                self.held |= ids
                self.missing.update({i: self.missing.get(i, False) for i in ids})
                return
            self.stamped |= ids
            if "held_at = NULL" in sql:
                self.held -= ids
            if "COALESCE(missing_since" in sql:
                self.missing.update({i: self.missing.get(i, False) for i in ids})
            else:
                assert "missing_since = NULL" in sql
                self.missing = {i: w for i, w in self.missing.items() if i not in ids}
        else:
            raise AssertionError(sql)


@pytest.fixture
def world(monkeypatch):
    def _build(ids, live):
        paperless, store, purged = FakePaperless(live), Store(ids), []

        original = httpx.Client
        monkeypatch.setattr(
            "adapters.paperless_source.httpx.Client",
            lambda *a, **k: original(*a, **{**k, "transport": httpx.MockTransport(paperless)}),
        )
        monkeypatch.setitem(config._instances, "metadata_store", store)

        def _purge(*, user_id, document_id):
            assert user_id == "alice"
            purged.append(document_id)
            return PurgeResult(postgres_deleted=True, qdrant_deleted=True, graph_deleted=True)

        monkeypatch.setattr(document_purge, "purge_document", _purge)
        return paperless, store, purged

    return _build


def _sweep(url=BASE, conn_url=BASE):
    source = SourceConfig(
        id=SOURCE,
        name="p",
        source_type="paperless",
        url=url,
        category="",
        active=True,
        poll_interval=3600,
        extraction_method="paperless_http",
        css_selector_override=None,
        last_polled_at=None,
        last_signal_at=None,
        poll_cursor=None,
        user_id="alice",
    )
    return paperless_reconcile.sweep_source(source, PaperlessConnection(conn_url, "t0ken"))


def test_a_document_deleted_in_paperless_is_purged_and_named_in_activity(world):
    paperless, store, purged = world([1, 2, 3], live=[1, 3])
    paperless.trash = {2}

    result = _sweep()

    assert purged == [2]
    assert result.removed == ["Doc 2"]
    assert set(store.docs) == {1, 3}, "it is no longer checked as a live document"
    assert store.stamped == {1, 3}
    [row] = store.audit
    assert row[:2] == ("alice", "paperless_documents_removed")
    assert "Doc 2" in row[5]


def test_a_deletion_from_an_emptied_trash_goes_only_after_a_later_check(world):
    _paperless, store, purged = world([1, 2, 3], live=[1, 3])

    _sweep()
    assert purged == [] and store.missing == {2: False}

    store.stamped.clear()
    _sweep()
    assert purged == [], "a second check is not enough before the waiting time is over"

    store.next_day()
    assert _sweep().removed == ["Doc 2"]
    assert purged == [2]


def test_a_document_that_comes_back_starts_over(world):
    paperless, store, purged = world([1, 2], live=[1])
    _sweep()
    paperless.live.add(2)
    store.next_day()
    _sweep()
    assert store.missing == {}
    paperless.live.discard(2)
    store.stamped.clear()
    _sweep()
    assert purged == [] and store.missing == {2: False}


@pytest.mark.parametrize("count", [1, 3, 5])
def test_a_small_library_is_never_emptied_without_proof(world, count):
    """A new or reset paperless at the same address looks exactly like this."""
    _paperless, store, purged = world(range(1, count + 1), live=[])
    for _ in range(3):
        _sweep()
        store.next_day()
    assert purged == []
    assert [a[1] for a in store.audit] == ["paperless_removal_held"]
    assert "none of the documents" in store.audit[0][5]


@pytest.mark.parametrize("count", [2, 5, 6])
def test_one_document_coming_back_after_all_were_gone_removes_none(world, count):
    """Review finding: the rest had waited a day, though paperless showed nothing meanwhile."""
    paperless, store, purged = world(range(1, count + 1), live=[])
    _sweep()
    paperless.live = {1}
    for _ in range(3):
        store.next_day()
        _sweep()
    assert purged == []
    assert store.held == set(range(2, count + 1))

    paperless.trash = {2}
    store.next_day()
    assert _sweep().removed == ["Doc 2"], "the trash is still evidence"


def _fail_list(paperless, number):
    """The ``number``-th list request from now on is not answered."""
    lists = []

    def _answer(request):
        if request.url.path == "/api/documents/":
            lists.append(request)
            if len(lists) == number:
                return httpx.ConnectError("gone")
        return None

    paperless.override = _answer


def test_a_confirmation_that_breaks_off_starts_no_waiting_time(world):
    """Paperless showed nothing, then went away; a day later one document is back."""
    paperless, store, purged = world(range(1, 7), live=[])
    _fail_list(paperless, 2)
    assert _sweep().aborted == "unreachable"
    assert store.missing == {}

    paperless.override = None
    paperless.live = {1}
    store.next_day()
    _sweep()
    assert purged == []


@pytest.mark.parametrize("why", ["hidden", "not_due"])
def test_an_empty_paperless_is_noticed_though_one_document_is_not_missing(world, why):
    """Document 1 answers 403, or was checked just before; it is not marked as missing."""
    paperless, store, purged = world(range(1, 7), live=[])
    if why == "hidden":
        paperless.hidden = {1}
    else:
        store.stamped = {1}
    assert _sweep().held == 6
    paperless.live, paperless.hidden = {1}, set()
    for _ in range(2):
        store.next_day()
        _sweep()
    assert purged == []


def test_kept_documents_cost_no_question_about_the_whole_source(world):
    paperless, store, _purged = world([1, 2], live=[])
    _sweep()
    assert store.held == {1, 2}
    store.next_day()
    paperless.requests.clear()
    _sweep()
    assert [r.url.path for r in paperless.requests].count("/api/documents/") == 1


def test_a_document_seen_before_the_question_broke_off_starts_over(world):
    paperless, store, purged = world(range(1, 151), live=range(3, 151))
    _sweep()
    store.next_day()
    paperless.live.add(1)
    store.stamped = set(store.docs) - {2}
    _fail_list(paperless, 3)  # the sweep's own, then the second half of the whole source
    assert _sweep().aborted == "unreachable"
    assert store.missing == {2: True} and purged == []


def test_a_document_listed_while_asking_about_every_one_gets_no_mark(world):
    """Documents 1 and 2 are missing from the first list; 2 is back in the second."""
    paperless, store, _purged = world([1, 2], live=[])
    lists = []

    def _back_in_the_second(request):
        if request.url.path == "/api/documents/":
            lists.append(request)
            if len(lists) == 2:
                paperless.live = {2}

    paperless.override = _back_in_the_second
    _sweep()
    assert store.missing == {1: False}


def test_a_document_seen_while_asking_about_every_one_starts_over(world, monkeypatch):
    """Review finding: document 1 was back, but not due, so its old mark stayed."""
    paperless, store, purged = world([1, 2, 3], live=[3])
    _sweep()
    store.next_day()
    paperless.live.add(1)
    store.stamped = {1, 3}
    assert _sweep().removed == ["Doc 2"]

    paperless.live.discard(1)
    store.stamped.clear()
    _sweep()
    assert purged == [2] and store.missing == {1: False}


def test_a_confirmation_that_loses_paperless_removes_nothing(world):
    paperless, store, purged = world([1, 2, 3], live=[1, 3])
    _sweep()
    store.next_day()
    _fail_list(paperless, 2)
    assert _sweep().aborted == "unreachable"
    assert purged == []


def test_paperless_is_only_ever_read(world):
    paperless, _store, _purged = world([1, 2], live=[1])
    _sweep()
    assert {r.method for r in paperless.requests} == {"GET"}


def _status(code, **kw):
    return lambda _r: httpx.Response(code, **kw)


@pytest.mark.parametrize(
    "answer",
    [
        lambda _r: httpx.ConnectError("refused"),
        lambda _r: httpx.ReadTimeout("slow"),
        _status(401, json={"detail": "bad token"}),
        _status(403, json={"detail": "no"}),
        _status(404, json={"detail": "Not found."}),
        _status(404, text="<html>nginx</html>"),
        _status(500, text="boom"),
        _status(302, headers={"location": "/login"}),
        _status(200, text="<html>Sign in</html>"),
        _status(200, json={"detail": "maintenance"}),
        _status(200, json=[]),
    ],
)
def test_an_unusable_answer_removes_nothing(world, answer):
    """The named mutation target: no answer is not the same as no document."""
    paperless, store, purged = world([1, 2, 3], live=[])
    paperless.trash = {1, 2, 3}
    paperless.override = answer

    result = _sweep()

    assert result.aborted
    assert purged == [] and set(store.docs) == {1, 2, 3}
    assert store.stamped == set(), "an unanswered document must be asked about again"


@pytest.mark.parametrize("path_end", ["/documents/2/", "/documents/2/metadata/"])
@pytest.mark.parametrize(
    "answer",
    [
        httpx.ConnectError("gone"),
        httpx.Response(502, text="bad gateway"),
        httpx.Response(404, text="<html>nginx</html>"),
        httpx.Response(401, json={"detail": "bad token"}),
    ],
)
def test_losing_paperless_half_way_removes_nothing(world, path_end, answer):
    """Document 1 was already found missing when the connection went."""
    paperless, _store, purged = world([1, 2], live=[])
    paperless.trash = {1, 2}
    paperless.override = lambda r: answer if r.url.path.endswith(path_end) else None
    assert _sweep().aborted
    assert purged == []


def test_a_document_missing_from_the_list_but_still_there_is_kept(world):
    paperless, store, purged = world([1, 2], live=[1, 2])
    paperless.override = lambda r: (
        httpx.Response(200, json={"count": 0, "results": []})
        if r.url.path == "/api/documents/"
        else None
    )
    _sweep()
    assert purged == [] and store.stamped == {1, 2}


def test_a_document_the_token_may_no_longer_see_is_kept(world):
    paperless, store, purged = world([1, 2], live=[1])
    paperless.hidden = {2}
    _sweep()
    assert purged == [] and store.stamped == {1, 2}
    # Not even marked as missing, so no later check can take it for gone.
    assert set(store.missing) == set()
    store.next_day()
    _sweep()
    assert purged == []


def test_many_unexplained_disappearances_are_kept_and_reported_once(world):
    _paperless, store, purged = world(range(1, 21), live=range(1, 11))

    assert _sweep().held == 10
    for _ in range(3):
        store.next_day()
        assert _sweep().held == 0

    assert purged == []
    assert [a[1] for a in store.audit] == ["paperless_removal_held"]
    assert "Kept 10 documents" in store.audit[0][5]


def test_the_guard_counts_the_whole_library_not_one_sweep(world):
    """Review finding: with 203 missing, 200 were kept and the next sweep removed 3."""
    _paperless, store, purged = world(range(1, 304), live=range(204, 304))
    for _ in range(4):
        _sweep()  # the rest of the library, as later polls reach it
    assert len(store.missing) == 203
    store.next_day()
    for _ in range(4):
        _sweep()
    assert purged == []


def test_the_guard_counts_documents_no_sweep_has_reached_yet(world, monkeypatch):
    """Only 3 are marked and waited, but 20 are gone."""
    monkeypatch.setenv("PAPERLESS_RECONCILE_MAX_DOCS", "4")
    _paperless, store, purged = world(range(1, 31), live=[1, *range(22, 31)])
    _sweep()
    assert len(store.missing) == 3
    store.next_day()
    assert _sweep().held == 20
    assert purged == []


def test_a_large_deletion_found_in_the_trash_goes_through(world):
    paperless, _store, purged = world(range(1, 21), live=range(1, 11))
    paperless.trash = set(range(11, 21))
    _sweep()
    assert purged == list(range(11, 21))


def test_an_unreadable_trash_is_not_evidence(world):
    paperless, _store, purged = world(range(1, 21), live=range(1, 11))
    paperless.override = lambda r: (
        httpx.Response(403, json={}) if r.url.path == "/api/trash/" else None
    )
    assert _sweep().held == 10
    assert purged == []


def test_another_servers_address_is_never_asked(world):
    paperless, store, purged = world([1, 2], live=[])
    _sweep(conn_url="http://other.test:8000")
    assert paperless.requests == [] and purged == []
    assert [a[1] for a in store.audit] == ["paperless_removal_held"]


def test_a_resumed_connection_from_before_sign_in_is_still_checked(world):
    """LUM-31: it was set aside with a marked address; its documents came from the plain one."""
    from signals.feed_monitor import _row_to_source

    row = {
        "id": SOURCE,
        "name": "Paperless (from before sign-in)",
        "source_type": "paperless",
        "url": f"{BASE}#before-sign-in-{SOURCE[:8]}",
        "active": True,
        "user_id": "alice",
    }
    paperless, store, purged = world([1, 2, 3], live=[1, 2])
    paperless.trash = {3}
    result = _sweep(url=_row_to_source(row).url)
    assert result.aborted is None
    assert purged == [3]


def test_sweeps_are_bounded_and_move_through_the_library(world, monkeypatch):
    monkeypatch.setenv("PAPERLESS_RECONCILE_MAX_DOCS", "2")
    _paperless, store, _purged = world([1, 2, 3, 4], live=[1, 2, 3, 4])
    _sweep()
    assert store.stamped == {1, 2}
    _sweep()
    assert store.stamped == {1, 2, 3, 4}


def test_single_lookups_are_capped(world, monkeypatch):
    monkeypatch.setattr(paperless_reconcile, "_MAX_LOOKUPS", 3)
    paperless, _store, purged = world(range(1, 11), live=[])
    paperless.trash = set(range(1, 11))
    _sweep()
    assert purged == [1, 2, 3]


def test_nothing_due_or_switched_off_sends_no_request(world, monkeypatch):
    paperless, _store, _purged = world([], live=[])
    _sweep()
    assert paperless.requests == []
    paperless, _store, _purged = world([1, 2], live=[1])
    monkeypatch.setenv("PAPERLESS_RECONCILE_MAX_DOCS", "0")
    _sweep()
    assert paperless.requests == []


def test_one_failed_purge_does_not_stop_the_rest_or_claim_success(world, monkeypatch):
    paperless, store, _purged = world([1, 2], live=[])
    paperless.trash = {1, 2}

    def _purge(*, user_id, document_id):
        return PurgeResult(postgres_deleted=document_id == 2)

    monkeypatch.setattr(document_purge, "purge_document", _purge)
    result = _sweep()
    assert result.removed == ["Doc 2"]
    assert set(store.docs) == {1} and store.stamped == set(), "document 1 is tried again"


def test_a_document_without_a_library_row_is_given_one_so_it_can_be_purged(world, monkeypatch):
    paperless, store, purged = world([1], live=[])
    paperless.trash = {1}
    store.library.clear()

    def _record(**kw):
        store.library[kw["logical_path"]] = (77, kw["display_name"])

    monkeypatch.setattr(external_document_index, "record", _record)
    assert _sweep().removed == ["Paperless document 1"]
    assert purged == [77]


def test_an_unfinished_earlier_purge_is_retried(world):
    _paperless, store, purged = world([], live=[])
    store.tombstones = [42]
    _sweep()
    assert purged == [42]


# --- the poll tick that drives it --------------------------------------------


@pytest.mark.parametrize("auth_failed, expected", [(False, 1), (True, 0)])
def test_the_poll_runs_the_sweep_unless_the_token_was_refused(monkeypatch, auth_failed, expected):
    from adapters.paperless_source import PaperlessPage
    from adapters.paperless_source import PaperlessPoller
    from signals import feed_monitor

    from services import paperless_credentials

    calls = []
    monkeypatch.setattr(
        paperless_credentials, "load_connection", lambda _u: PaperlessConnection(BASE, "t")
    )
    monkeypatch.setattr(
        PaperlessPoller,
        "fetch_documents_page",
        lambda self, **_k: PaperlessPage([], auth_failed=auth_failed),
    )

    def _boom(source, conn):
        calls.append(source.id)
        raise RuntimeError("a failed sweep must not fail the poll")

    monkeypatch.setattr(paperless_reconcile, "sweep_source", _boom)
    feed_monitor._poll_paperless_source(
        SourceConfig(
            id=SOURCE,
            name="p",
            source_type="paperless",
            url=BASE,
            category="",
            active=True,
            poll_interval=3600,
            extraction_method="paperless_http",
            css_selector_override=None,
            last_polled_at=None,
            last_signal_at=None,
            poll_cursor=None,
            user_id="alice",
        )
    )
    assert len(calls) == expected
