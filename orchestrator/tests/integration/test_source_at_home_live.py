# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Migration 137 and a source's note on real Postgres: created, learned, held to (LUM-1204).

The routes, the calendar service and the pollers on the real ``sources`` table; only the
name lookups and the far end of the connection are fake. Skips without Postgres, and fails
instead under ``LUMOGIS_REQUIRE_INTEGRATION_DB=1``.
"""

# ruff: noqa: F811  (fixtures imported from other modules are test parameters)

from __future__ import annotations

import uuid
from pathlib import Path

import db_migrations
import pytest
from models.calendars import CalendarLink
from signals import feed_monitor
from tests.integration._kg_live import live_pg  # noqa: F401 (fixture)
from tests.test_source_at_home import _FEED
from tests.test_source_at_home import _ICS
from tests.test_source_at_home import _NAS
from tests.test_source_at_home import net  # noqa: F401 (fixture)

from services import calendars
from services import connector_credentials as ccs

_MIGRATION = Path(__file__).parents[3] / "postgres" / "migrations" / "137-source-at-home.sql"
_USER = "default"  # the account without sign-in


def test_migration_137_runs_twice_on_a_table_with_sources(live_pg):
    """As an upgrade: rows from before the column, inside a transaction that is undone."""
    conn = db_migrations._conn()
    try:
        with conn.cursor() as cur:
            cur.execute("ALTER TABLE sources DROP COLUMN at_home")
            cur.execute(
                "INSERT INTO sources (id, user_id, name, source_type, url, category, "
                "extraction_method) VALUES (%s, %s, 'old', 'rss', %s, 'c', 'feedparser')",
                (str(uuid.uuid4()), _USER, f"http://old.example/{uuid.uuid4()}"),
            )
            sql = _MIGRATION.read_text(encoding="utf-8")
            cur.execute(sql)
            cur.execute(sql)
            cur.execute("SELECT at_home FROM sources WHERE name = 'old'")
            assert cur.fetchall() == [(None,)]
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def rows(live_pg, monkeypatch):
    """Ids of the sources a test made; their rows are removed afterwards."""
    monkeypatch.setattr(feed_monitor, "schedule_source", lambda *_a: None)
    monkeypatch.setattr(feed_monitor, "process_signal", lambda *_a, **_k: None)
    made: list[str] = []
    yield made
    for source_id in made:
        _remove(live_pg, source_id)


def _remove(ms, source_id: str) -> None:
    ms.execute("DELETE FROM sources WHERE id::text = %s", (source_id,))
    ms.execute(
        "DELETE FROM user_connector_credentials "
        "WHERE user_id = %s AND connector = 'calendar' AND instance = %s",
        (_USER, source_id),
    )


def _row(ms, source_id: str) -> dict:
    return ms.fetch_one(
        "SELECT at_home, last_poll_error_code AS code FROM sources WHERE id::text = %s",
        (source_id,),
    )


def _poll(ms, source_id: str) -> None:
    row = ms.fetch_one(
        f"SELECT {feed_monitor._SOURCE_POLL_COLUMNS} FROM sources WHERE id::text = %s",
        (source_id,),
    )
    feed_monitor._poll_source(feed_monitor._row_to_source(row))


def _create(monkeypatch, url: str) -> str:
    import main
    from fastapi.testclient import TestClient
    from routes import signals as route

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.delenv("LUMOGIS_PUBLIC_ORIGIN", raising=False)
    route._source_detect_limiter.clear()
    resp = TestClient(main.app).post("/sources", json={"url": url, "confirm": True})
    assert resp.status_code == 200, resp.text
    return resp.json()["source_id"]


@pytest.mark.parametrize(("host", "at_home"), [("nas.lan", True), ("feeds.example", False)])
def test_a_created_feed_is_noted_and_held_to_it(live_pg, net, rows, monkeypatch, host, at_home):
    url = f"http://{host}/{uuid.uuid4()}"
    net.pages[url] = _FEED
    rows.append(_create(monkeypatch, url))
    assert _row(live_pg, rows[0])["at_home"] is at_home

    net.names[host] = [_NAS]
    net.tried.clear()
    _poll(live_pg, rows[0])

    assert bool(net.tried) is at_home
    assert _row(live_pg, rows[0])["code"] == (None if at_home else "leads_home")


def test_an_old_feed_learns_its_note_from_a_good_check(live_pg, net, rows):
    source_id = str(uuid.uuid4())
    url = f"http://old.example/{source_id}"
    net.pages[url] = _FEED
    rows.append(source_id)
    live_pg.execute(
        "INSERT INTO sources (id, user_id, name, source_type, url, category, "
        "extraction_method) VALUES (%s, %s, 'old', 'rss', %s, 'c', 'feedparser')",
        (source_id, _USER, url),
    )

    _poll(live_pg, source_id)
    assert _row(live_pg, source_id) == {"at_home": False, "code": None}

    net.names["old.example"] = [_NAS]
    net.tried.clear()
    _poll(live_pg, source_id)

    assert net.tried == []
    assert _row(live_pg, source_id) == {"at_home": False, "code": "leads_home"}


@pytest.fixture
def sealed(monkeypatch):
    """A key to seal logins with, and no scheduler."""
    from cryptography.fernet import Fernet

    monkeypatch.setenv("LUMOGIS_CREDENTIAL_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEYS", raising=False)
    monkeypatch.setattr(feed_monitor, "reconcile_source_schedule", lambda *_a, **_k: None)


def _add(net, url: str, **kwargs) -> str:
    net.pages[url] = _ICS
    link = CalendarLink(kind="link", link=url)
    return str(calendars.add(_USER, link, "c", at_cap=lambda: False, **kwargs).source_id)


def _logins(ms, source_id: str) -> int:
    return ms.fetch_one(
        "SELECT COUNT(*) AS n FROM user_connector_credentials "
        "WHERE user_id = %s AND connector = 'calendar' AND instance = %s",
        (_USER, source_id),
    )["n"]


def test_the_clean_up_removes_the_calendar_login(live_pg, net, sealed):
    source_id = _add(net, f"http://nas.lan/{uuid.uuid4()}")
    assert _logins(live_pg, source_id) == 1

    _remove(live_pg, source_id)

    assert _logins(live_pg, source_id) == 0


# The UPDATE of the changed calendar fails, or the audit row of its new login. From then
# on a login cannot be written a second time either.
_BREAKS = {
    "update": "BEFORE UPDATE ON sources FOR EACH ROW WHEN (NEW.url IS DISTINCT FROM OLD.url)",
    "audit": "BEFORE INSERT ON audit_log FOR EACH ROW "
    "WHEN (NEW.action_name = '__connector_credential__.put')",
}


@pytest.fixture
def breaks(live_pg):
    def _remove_triggers() -> None:
        live_pg.execute("DROP TRIGGER IF EXISTS t_fail ON sources")
        live_pg.execute("DROP TRIGGER IF EXISTS t_fail ON audit_log")
        live_pg.execute("DROP TRIGGER IF EXISTS t_once ON user_connector_credentials")
        live_pg.execute("DROP FUNCTION IF EXISTS t_fail(), t_once()")
        live_pg.execute("DROP SEQUENCE IF EXISTS t_writes")

    def _make(what: str) -> None:
        live_pg.execute("CREATE SEQUENCE t_writes")
        live_pg.execute(
            "CREATE FUNCTION t_fail() RETURNS trigger LANGUAGE plpgsql AS "
            "$$ BEGIN RAISE EXCEPTION 'broken for a test'; END $$"
        )
        live_pg.execute(
            "CREATE FUNCTION t_once() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
            "IF nextval('t_writes') > 1 THEN RAISE EXCEPTION 'broken for a test'; END IF; "
            "RETURN NEW; END $$"
        )
        live_pg.execute(f"CREATE TRIGGER t_fail {_BREAKS[what]} EXECUTE FUNCTION t_fail()")
        live_pg.execute(
            "CREATE TRIGGER t_once BEFORE INSERT ON user_connector_credentials "
            "FOR EACH ROW EXECUTE FUNCTION t_once()"
        )

    _remove_triggers()
    yield _make
    _remove_triggers()


@pytest.mark.parametrize("what", list(_BREAKS))
def test_a_link_change_that_fails_keeps_the_old_link(live_pg, net, rows, sealed, breaks, what):
    home = f"http://nas.lan/{uuid.uuid4()}"
    source_id = _add(net, home)
    rows.append(source_id)
    query = "SELECT url, extraction_method, at_home FROM sources WHERE id::text = %s"
    before = live_pg.fetch_one(query, (source_id,))
    breaks(what)

    with pytest.raises(calendars.CouldNotSave):
        _add(net, f"http://cal.example/{uuid.uuid4()}", replaces=uuid.UUID(source_id))

    assert live_pg.fetch_one(query, (source_id,)) == before
    assert before["at_home"] is True
    link = ccs.get_payload(_USER, "calendar", instance=source_id)["link"]
    assert link == home


def test_a_calendar_removed_during_its_check_leaves_no_login(
    live_pg, net, rows, sealed, monkeypatch
):
    source_id = _add(net, f"http://nas.lan/{uuid.uuid4()}")
    rows.append(source_id)
    real_check = calendars._check

    def check_then_remove(*args):
        result = real_check(*args)
        _remove(live_pg, source_id)
        return result

    monkeypatch.setattr(calendars, "_check", check_then_remove)

    with pytest.raises(calendars.NoSuchCalendar):
        _add(net, f"http://cal.example/{uuid.uuid4()}", replaces=uuid.UUID(source_id))

    assert _logins(live_pg, source_id) == 0


def test_a_calendar_link_is_noted_changed_and_held_to_it(live_pg, net, rows, sealed, monkeypatch):
    home = f"http://nas.lan/{uuid.uuid4()}"
    outside = f"http://cal.example/{uuid.uuid4()}"
    net.pages[home] = net.pages[outside] = _ICS

    made = calendars.add(_USER, CalendarLink(kind="link", link=home), "c", at_cap=lambda: False)
    source_id = str(made.source_id)
    rows.append(source_id)
    assert _row(live_pg, source_id)["at_home"] is True
    assert calendars.active_sources(_USER)[-1].at_home is True

    calendars.add(
        _USER,
        CalendarLink(kind="link", link=outside),
        "c",
        at_cap=lambda: False,
        replaces=uuid.UUID(source_id),
    )
    assert _row(live_pg, source_id)["at_home"] is False

    net.names["cal.example"] = [_NAS]
    net.tried.clear()
    _poll(live_pg, source_id)

    assert net.tried == []
    assert _row(live_pg, source_id)["code"] == "leads_home"
