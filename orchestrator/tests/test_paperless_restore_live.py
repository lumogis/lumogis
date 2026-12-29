# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A document restored in paperless comes back; one deleted in Lumogis does not (LUM-733).

Runs the real statements of the deletion sweep, the purge and the ingest against a fully
migrated throwaway Postgres. Paperless is the mock server of ``test_paperless_reconcile``.
"""

# ruff: noqa: F811  (fixtures imported from _fresh_db are used as test parameters)

from __future__ import annotations

import uuid
from pathlib import Path

import db_migrations
import httpx
import pytest
from adapters.paperless_source import PaperlessExistenceReader
from adapters.postgres_store import PostgresStore
from models.signals import SourceConfig
from services.ingest import ingest_external_document
from services.paperless_credentials import PaperlessConnection
from tests._fresh_db import _conn_kwargs
from tests._fresh_db import fresh_db  # noqa: F401 — fixture
from tests._fresh_db import superuser  # noqa: F401 — fixture
from tests.test_paperless_reconcile import BASE
from tests.test_paperless_reconcile import FakePaperless

import config
from services import document_purge
from services import ingest as ingest_service
from services import paperless_reconcile

_MIGRATIONS = Path(__file__).resolve().parent.parent.parent / "postgres" / "migrations"
_ME = "u1"


@pytest.fixture
def ms(fresh_db, monkeypatch):
    kwargs = _conn_kwargs(fresh_db())
    monkeypatch.setenv("POSTGRES_DB", kwargs["dbname"])
    monkeypatch.setenv("LUMOGIS_MIGRATIONS_DIR", str(_MIGRATIONS))
    assert db_migrations.main([]) == 0
    store = PostgresStore(**{k: kwargs[k] for k in ("host", "port", "user", "password", "dbname")})
    monkeypatch.setitem(config._instances, "metadata_store", store)
    monkeypatch.setenv("PAPERLESS_RECONCILE_INTERVAL_S", "0")
    return store


@pytest.fixture
def paperless(monkeypatch):
    fake = FakePaperless([])
    original = httpx.Client
    monkeypatch.setattr(
        "adapters.paperless_source.httpx.Client",
        lambda *a, **k: original(*a, **{**k, "transport": httpx.MockTransport(fake)}),
    )
    return fake


class Library:
    """One paperless source of one member, holding documents 1 to ``count``."""

    def __init__(self, ms, paperless, count: int):
        self.ms = ms
        self.paperless = paperless
        sid = str(uuid.uuid4())
        ms.execute(
            "INSERT INTO sources (id, user_id, name, source_type, url, extraction_method) "
            "VALUES (%s, %s, 'Paperless', 'paperless', %s, 'paperless_http')",
            (sid, _ME, BASE),
        )
        self.source = SourceConfig(
            id=sid,
            name="Paperless",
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
            user_id=_ME,
        )
        for i in range(1, count + 1):
            ingest_external_document(
                user_id=_ME,
                source_id=sid,
                external_kind="paperless",
                external_document_id=str(i),
                content=paperless.text(i),
                title=f"Doc {i}",
                poll_watermark=paperless.added(i),
                stored_source_poll_cursor=None,
            )
        paperless.live = set(range(1, count + 1))

    def sweep(self):
        return paperless_reconcile.sweep_source(self.source, PaperlessConnection(BASE, "t"))

    def names(self) -> list[str]:
        rows = self.ms.fetch_all(
            "SELECT display_name FROM file_index WHERE user_id = %s ORDER BY display_name", (_ME,)
        )
        return [r["display_name"] for r in rows]

    def document_id(self, name: str) -> int:
        return self.ms.fetch_one(
            "SELECT id FROM file_index WHERE user_id = %s AND display_name = %s", (_ME, name)
        )["id"]

    def cursor(self) -> str:
        return self.ms.fetch_one(
            "SELECT poll_cursor FROM sources WHERE id = %s", (str(self.source.id),)
        )["poll_cursor"]

    def trash(self, doc_id: int) -> None:
        self.paperless.live.discard(doc_id)
        self.paperless.trash.add(doc_id)

    def restore(self, doc_id: int) -> None:
        self.paperless.trash.discard(doc_id)
        self.paperless.live.add(doc_id)

    def actions(self) -> list[tuple[str, str]]:
        rows = self.ms.fetch_all(
            "SELECT action_name, result_summary FROM audit_log WHERE user_id = %s ORDER BY id",
            (_ME,),
        )
        return [(r["action_name"], r["result_summary"]) for r in rows]


def test_a_document_restored_from_the_trash_comes_back_by_itself(ms, paperless):
    library = Library(ms, paperless, 3)
    cursor = library.cursor()
    library.trash(1)
    library.sweep()
    assert library.names() == ["Doc 2", "Doc 3"]

    library.sweep()
    assert library.names() == ["Doc 2", "Doc 3"], "still in the trash"

    library.restore(1)
    library.sweep()
    assert library.names() == ["Doc 1", "Doc 2", "Doc 3"]
    assert library.cursor() == cursor
    assert library.actions()[-1] == (
        "paperless_documents_restored",
        "Back in Paperless, so back in Lumogis: Doc 1",
    )

    library.trash(1)
    library.sweep()
    assert library.names() == ["Doc 2", "Doc 3"], "it is checked like any other again"


def test_a_document_deleted_in_lumogis_never_comes_back_this_way(ms, paperless):
    library = Library(ms, paperless, 3)
    document_purge.purge_document(user_id=_ME, document_id=library.document_id("Doc 1"))
    library.sweep()

    # Even after paperless trashes and restores it.
    library.trash(1)
    library.sweep()
    library.restore(1)
    library.sweep()

    assert library.names() == ["Doc 2", "Doc 3"]


def test_a_restored_document_deleted_in_lumogis_stays_deleted(ms, paperless):
    library = Library(ms, paperless, 2)
    library.trash(1)
    library.sweep()
    library.restore(1)
    library.sweep()
    document_purge.purge_document(user_id=_ME, document_id=library.document_id("Doc 1"))
    library.sweep()
    assert library.names() == ["Doc 2"]


def _delete_in_lumogis(library: Library, name: str) -> None:
    document_purge.purge_document(user_id=_ME, document_id=library.document_id(name))


def test_a_delete_in_lumogis_while_a_sweep_is_removing_it_wins(ms, paperless, monkeypatch):
    """The sweep has read the document; the member deletes it before the sweep does."""
    library = Library(ms, paperless, 3)
    library.trash(1)
    original = PaperlessExistenceReader.trashed

    def _member_deletes_first(reader):
        _delete_in_lumogis(library, "Doc 1")
        return original(reader)

    with monkeypatch.context() as patch:
        patch.setattr(PaperlessExistenceReader, "trashed", _member_deletes_first)
        assert library.sweep().removed == []

    library.restore(1)
    library.sweep()
    assert library.names() == ["Doc 2", "Doc 3"]


def _removed_then_read_again_by_the_poll(library: Library) -> None:
    """Restored with changed text, and the normal poll gets there before the sweep."""
    library.trash(2)
    library.sweep()
    library.restore(2)
    ingest_external_document(
        user_id=_ME,
        source_id=str(library.source.id),
        external_kind="paperless",
        external_document_id="2",
        content=library.paperless.text(2) + " changed",
        title="Doc 2",
        poll_watermark=library.paperless.added(2),
        stored_source_poll_cursor=library.cursor(),
    )
    assert library.names() == ["Doc 1", "Doc 2"]


def test_a_delete_after_the_poll_re_read_a_removed_document_wins(ms, paperless):
    library = Library(ms, paperless, 2)
    _removed_then_read_again_by_the_poll(library)

    _delete_in_lumogis(library, "Doc 2")
    library.sweep()

    assert library.names() == ["Doc 1"]


@pytest.mark.parametrize("moment", ["before", "after"])
def test_a_delete_while_a_sweep_is_restoring_wins(ms, paperless, monkeypatch, moment):
    """The sweep has read the document to restore it; the member deletes it meanwhile."""
    library = Library(ms, paperless, 2)
    _removed_then_read_again_by_the_poll(library)
    if moment == "before":
        owner, name = PaperlessExistenceReader, "documents"
    else:
        owner, name = ingest_service, "ingest_external_document"
    original = getattr(owner, name)

    def _delete_around(*args, **kwargs):
        out = original(*args, **kwargs)
        _delete_in_lumogis(library, "Doc 2")
        return out

    with monkeypatch.context() as patch:
        patch.setattr(owner, name, _delete_around)
        assert library.sweep().restored == []

    library.sweep()
    assert library.names() == ["Doc 1"]


def test_a_restore_that_fails_is_tried_again(ms, paperless, monkeypatch):
    library = Library(ms, paperless, 2)
    library.trash(1)
    library.sweep()
    library.restore(1)

    def _down(**_kw):
        raise RuntimeError("vector store down")

    with monkeypatch.context() as patch:
        patch.setattr("services.ingest.ingest_external_document", _down)
        library.sweep()
    assert library.names() == ["Doc 2"]

    library.sweep()
    assert library.names() == ["Doc 1", "Doc 2"]


def _a_day_later(library: Library) -> None:
    library.ms.execute(
        "UPDATE external_documents SET missing_since = missing_since - INTERVAL '2 days'"
    )


def _kept_rows(library: Library) -> list[str]:
    return [text for action, text in library.actions() if action == "paperless_removal_held"]


def test_kept_documents_are_named_and_do_not_block_a_later_removal(ms, paperless):
    """Six deleted with the trash already emptied, then one more weeks later."""
    library = Library(ms, paperless, 9)
    paperless.live -= {1, 2, 3, 4, 5, 6}
    library.sweep()
    _a_day_later(library)
    library.sweep()

    [kept] = _kept_rows(library)
    assert "Kept 6 documents" in kept
    for i in range(1, 7):
        assert f"Doc {i}" in kept

    paperless.live.discard(7)
    library.sweep()
    _a_day_later(library)
    library.sweep()

    assert library.names() == [f"Doc {i}" for i in (1, 2, 3, 4, 5, 6, 8, 9)]
    assert len(_kept_rows(library)) == 1


def test_a_kept_document_is_never_removed_without_the_trash(ms, paperless):
    library = Library(ms, paperless, 30)
    paperless.live -= set(range(1, 26))
    for _ in range(3):
        library.sweep()
        _a_day_later(library)

    assert len(library.names()) == 30
    [kept] = _kept_rows(library)
    assert "Kept 25 documents" in kept and kept.count("Doc ") == 20
    assert "and 5 more" in kept

    paperless.trash = {1}
    library.sweep()
    assert len(library.names()) == 29


def test_a_second_large_loss_is_kept_and_named_too(ms, paperless):
    library = Library(ms, paperless, 14)
    paperless.live -= {1, 2, 3, 4, 5, 6}
    library.sweep()
    paperless.live -= {7, 8, 9, 10, 11, 12}
    library.sweep()
    _a_day_later(library)
    library.sweep()

    assert len(library.names()) == 14
    first, second = _kept_rows(library)
    assert "Doc 7" in second and "Doc 1," not in second


def test_a_paperless_that_was_empty_for_a_day_costs_no_document(ms, paperless):
    """A restore that brings the documents back one after the other."""
    library = Library(ms, paperless, 6)
    paperless.live = set()
    library.sweep()
    _a_day_later(library)
    paperless.live = {1}
    library.sweep()
    _a_day_later(library)
    library.sweep()

    assert library.names() == [f"Doc {i}" for i in range(1, 7)]
    [kept] = _kept_rows(library)
    assert "none of the documents" in kept

    paperless.live = {1, 2, 3, 4, 5, 6}
    library.sweep()
    paperless.live.discard(2)
    library.sweep()
    _a_day_later(library)
    library.sweep()
    assert library.names() == [f"Doc {i}" for i in (1, 3, 4, 5, 6)], "checked as usual again"


def test_a_document_back_before_its_own_check_waits_a_day_again(ms, paperless, monkeypatch):
    """Document 1 is back but not due when document 2 leads to asking about every one."""
    library = Library(ms, paperless, 4)
    paperless.live = {3, 4}
    library.sweep()
    _a_day_later(library)
    paperless.live.add(1)
    monkeypatch.setenv("PAPERLESS_RECONCILE_INTERVAL_S", "1800")
    ms.execute("UPDATE external_documents SET last_reconciled_at = NULL WHERE external_id = '2'")
    library.sweep()
    assert library.names() == ["Doc 1", "Doc 3", "Doc 4"]

    monkeypatch.setenv("PAPERLESS_RECONCILE_INTERVAL_S", "0")
    paperless.live.discard(1)
    library.sweep()
    assert library.names() == ["Doc 1", "Doc 3", "Doc 4"]


def test_hidden_documents_that_were_kept_do_not_block_a_later_removal(ms, paperless):
    """The key lost access to six documents; a single deletion weeks later still counts."""
    library = Library(ms, paperless, 9)
    paperless.live -= {1, 2, 3, 4, 5, 6}
    library.sweep()
    paperless.hidden = {1, 2, 3, 4, 5, 6}
    library.sweep()

    paperless.live.discard(7)
    library.sweep()
    _a_day_later(library)
    library.sweep()

    assert library.names() == [f"Doc {i}" for i in (1, 2, 3, 4, 5, 6, 8, 9)]
