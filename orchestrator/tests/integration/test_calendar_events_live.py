# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Calendar poll to stored rows: real ``caldav`` library, real Postgres (LUM-1132).

Only the language model and the notification are replaced. Skips without Postgres,
and fails instead under ``LUMOGIS_REQUIRE_INTEGRATION_DB=1``.
"""

# ruff: noqa: F811  (fixtures imported from _kg_live are test parameters)

from __future__ import annotations

import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import pytest
from adapters import calendar_adapter
from auth import UserContext
from models.signals import SourceConfig
from services.caldav_credentials import CaldavConnection
from services.point_ids import signal_point_id
from signals import feed_monitor
from tests.conftest import MockEmbedder
from tests.conftest import MockVectorStore
from tests.integration._kg_live import live_pg  # noqa: F401 (fixture)

import config
from services import calendar_events
from services import projection
from services import signal_processor
from tests import _caldav_server

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _event(uid="dentist", title="Dentist", hours=3, extra="", at=None):
    at = at or NOW + timedelta(hours=hours)
    return (
        f"UID:{uid}\nSUMMARY:{title}\nDTSTART:{at:%Y%m%dT%H%M%SZ}\n"
        f"DTEND:{at + timedelta(hours=1):%Y%m%dT%H%M%SZ}\n{extra}"
    )


class World:
    def __init__(self, ms, server, vectors, user_id):
        self.ms, self.server, self.vectors, self.user_id = ms, server, vectors, user_id
        self.model_calls: list[str] = []
        self.pushes: list[str] = []
        self.source = self.add_source(user_id)

    def add_source(self, user_id):
        source_id = str(uuid.uuid4())
        self.ms.execute(
            "INSERT INTO sources (id, user_id, name, source_type, url, category, active, "
            "poll_interval, extraction_method) "
            "VALUES (%s, %s, 'Calendar', 'caldav', %s, 'calendar', TRUE, 1800, 'caldav')",
            (source_id, user_id, f"{self.server.url}#{source_id}"),
        )
        return SourceConfig(
            id=source_id,
            name="Calendar",
            source_type="caldav",
            url=self.server.url,
            category="calendar",
            active=True,
            poll_interval=1800,
            extraction_method="caldav",
            css_selector_override=None,
            last_polled_at=None,
            last_signal_at=None,
            user_id=user_id,
        )

    def poll(self, source=None):
        feed_monitor._poll_source(source or self.source)

    def rows(self, user_id=None):
        return self.ms.fetch_all(
            "SELECT s.signal_id::text AS id, s.title, s.published_at, s.content_summary, "
            "s.notified, c.location, c.description, c.starts_at, c.ends_at, c.all_day "
            "FROM signals s JOIN calendar_events c USING (signal_id) "
            "WHERE s.user_id = %s AND s.published_from IS NULL ORDER BY c.starts_at",
            (user_id or self.user_id,),
        )

    def health(self):
        row = self.ms.fetch_one(
            "SELECT last_poll_error_code AS code, last_polled_at FROM sources WHERE id = %s",
            (self.source.id,),
        )
        assert row["last_polled_at"] is not None
        return row["code"]

    def points(self):
        return {i["id"] for i in self.vectors._collections.get("signals", [])}


@pytest.fixture
def world(live_pg, monkeypatch):
    vectors = MockVectorStore()
    monkeypatch.setitem(config._instances, "vector_store", vectors)
    monkeypatch.setitem(config._instances, "embedder", MockEmbedder())
    monkeypatch.setenv("SIGNAL_RELEVANCE_THRESHOLD", "0")  # every processed signal notifies
    user_id = f"cal-{uuid.uuid4().hex[:8]}"
    with _caldav_server.running() as server:
        monkeypatch.setattr(
            calendar_adapter.caldav_credentials,
            "load_connection",
            lambda _uid: CaldavConnection(base_url=server.url, username="u", password="p"),
        )
        w = World(live_pg, server, vectors, user_id)

        def model(title, content, **_kw):
            w.model_calls.append(content)
            return {"content_summary": f"About {title}", "topics": ["t"], "importance_score": 0.5}

        def push(signal):
            w.pushes.append(signal.title)
            return True

        monkeypatch.setattr(signal_processor, "_call_llm", model)
        monkeypatch.setattr(signal_processor, "_notify", push)
        yield w
        for table in ("signals", "sources"):
            live_pg.execute(f"DELETE FROM {table} WHERE user_id LIKE %s", (f"{user_id}%",))  # noqa: S608


def test_an_event_is_stored_with_its_details(world):
    world.server.put("d", _event(extra="LOCATION:12 High St\nDESCRIPTION:Bring the form"))
    world.poll()
    [row] = world.rows()
    assert row["title"] == "Upcoming: Dentist"
    assert (row["location"], row["description"]) == ("12 High St", "Bring the form")
    assert row["starts_at"] == row["published_at"] == NOW + timedelta(hours=3)
    assert row["ends_at"] == NOW + timedelta(hours=4)
    assert row["notified"] is True
    assert world.points() == {signal_point_id(row["id"])}
    assert world.health() is None


def test_a_day_stored_before_the_zone_was_known_is_corrected_at_the_next_poll(world, monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    day = (NOW + timedelta(days=1)).date()
    monkeypatch.setenv("CALENDAR_LOOKAHEAD_HOURS", "48")
    world.server.put("b", f"UID:b\nSUMMARY:Birthday\nDTSTART;VALUE=DATE:{day:%Y%m%d}")
    world.poll()
    [before] = world.rows()
    midnight = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    assert before["starts_at"] == midnight

    world.ms.execute(
        "INSERT INTO notification_user_settings (user_id, timezone) VALUES (%s, %s)",
        (world.user_id, "Australia/Brisbane"),
    )
    world.poll()

    [after] = world.rows()
    assert after["id"] == before["id"]
    brisbane = midnight - timedelta(hours=10)
    assert (after["starts_at"], after["published_at"]) == (brisbane, brisbane)
    assert after["ends_at"] == brisbane + timedelta(days=1)


def test_an_unchanged_event_costs_nothing(world):
    world.server.put("d", _event())
    for _ in range(3):
        world.poll()
    assert len(world.model_calls) == len(world.pushes) == len(world.rows()) == 1


def test_every_occurrence_is_a_row(world):
    hours = ",".join(str((NOW + timedelta(hours=h)).hour) for h in (3, 5, 7, 9))
    world.server.put("d", _event(extra=f"RRULE:FREQ=DAILY;BYHOUR={hours};COUNT=4"))
    world.poll()
    assert [r["starts_at"] - NOW for r in world.rows()] == [
        timedelta(hours=h) for h in (3, 5, 7, 9)
    ]


def test_a_moved_event_shows_the_new_time_everywhere(world):
    world.server.put("d", _event())
    world.poll()
    [before] = world.rows()
    _share(world, before["id"])

    world.server.put("d", _event(title="Dentist (moved)", hours=5))
    world.poll()
    [after] = world.rows()
    assert after["id"] == before["id"]
    assert after["published_at"] == after["starts_at"] == NOW + timedelta(hours=5)
    assert after["content_summary"] == "About Upcoming: Dentist (moved)"
    copy = _copy(world, before["id"])
    assert (copy["title"], copy["published_at"]) == (after["title"], after["published_at"])


def _count_copy_writes(world, monkeypatch) -> list:
    real, writes = world.ms.fetch_one, []

    def counted(query, params=None):
        if query == projection._REFRESH_SIGNAL_PROJECTION_SQL:
            writes.append(params)
        return real(query, params)

    monkeypatch.setattr(world.ms, "fetch_one", counted)
    return writes


def test_a_shared_copy_follows_when_the_details_were_never_stored(world, monkeypatch):
    """An earlier run stored the signal, not its calendar details, and it was shared since."""
    world.server.put("d", _event())
    world.poll()
    [before] = world.rows()
    _share(world, before["id"])
    world.ms.execute("DELETE FROM calendar_events WHERE signal_id = %s::uuid", (before["id"],))
    writes = _count_copy_writes(world, monkeypatch)

    world.server.put("d", _event(title="Dentist (moved)", hours=5))
    world.poll()

    [after] = world.rows()
    assert after["id"] == before["id"]
    copy = _copy(world, before["id"])
    assert (copy["title"], copy["published_at"]) == (after["title"], NOW + timedelta(hours=5))
    assert len(writes) == 1


def test_a_moved_shared_event_writes_its_copy_once(world, monkeypatch):
    world.server.put("d", _event())
    world.poll()
    [before] = world.rows()
    _share(world, before["id"])
    writes = _count_copy_writes(world, monkeypatch)

    world.server.put("d", _event(hours=5))
    world.poll()

    assert len(writes) == 1
    assert _copy(world, before["id"])["published_at"] == NOW + timedelta(hours=5)


def test_a_changed_event_is_read_once_while_the_vector_store_is_down(world, monkeypatch):
    world.server.put("d", _event())
    world.poll()
    signal_id = world.rows()[0]["id"]
    _share(world, signal_id)

    def down(**_kw):
        raise ConnectionError

    monkeypatch.setattr(world.vectors, "upsert", down)
    world.server.put("d", _event(hours=5))
    for _ in range(3):
        world.poll()
    assert len(world.model_calls) == len(world.pushes) == 2
    assert _copy(world, signal_id)["published_at"] == NOW + timedelta(hours=5)


def test_a_shared_event_never_keeps_the_old_time_after_a_failed_write(world, monkeypatch):
    world.server.put("d", _event())
    world.poll()
    [before] = world.rows()
    _share(world, before["id"])
    old_copy = _copy(world, before["id"])
    real = world.ms.fetch_one
    failures = []

    def fail_the_copy_once(query, params=None):
        if query == projection._REFRESH_SIGNAL_PROJECTION_SQL and not failures:
            failures.append(query)
            return real("SELECT 1/0")  # a real failed statement, as the database raises it
        return real(query, params)

    monkeypatch.setattr(world.ms, "fetch_one", fail_the_copy_once)
    world.server.put("d", _event(title="Dentist (moved)", hours=5))
    world.poll()

    assert failures and world.health() == "poll_failed"
    assert world.rows() == [before]
    assert _copy(world, before["id"]) == old_copy

    world.poll()

    [after] = world.rows()
    copy = _copy(world, before["id"])
    assert after["published_at"] == after["starts_at"] == NOW + timedelta(hours=5)
    assert (copy["title"], copy["published_at"]) == (after["title"], after["published_at"])
    assert len(world.model_calls) == 3  # first read, the failed one, the one that stored


def test_rows_numbered_for_another_user_id_are_not_doubled(world):
    """After an import, or when sign-in was turned on after the event was stored."""
    world.server.put("d", _event())
    world.poll()
    imported = f"{world.user_id}-imported"
    for table in ("signals", "calendar_events", "sources"):
        world.ms.execute(
            f"UPDATE {table} SET user_id = %s WHERE user_id = %s",  # noqa: S608
            (imported, world.user_id),
        )
    [before] = world.rows(imported)
    world.source.user_id = imported
    world.server.put("d", _event(hours=6))
    world.poll()
    [after] = world.rows(imported)
    assert after["id"] == before["id"]
    assert after["published_at"] == NOW + timedelta(hours=6)
    world.server.remove("d")
    world.poll()
    assert world.rows(imported) == []


def test_an_event_moved_out_of_the_window_keeps_its_row_with_the_new_time(world):
    world.server.put("d", _event())
    world.poll()
    world.server.put("d", _event(hours=24 * 7))
    world.poll()
    [row] = world.rows()
    assert row["starts_at"] == NOW + timedelta(days=7)


def test_a_deleted_event_goes_with_its_shared_copy_and_vectors(world):
    world.server.put("d", _event())
    world.server.put("keep", _event(uid="keep", title="Keep"))
    world.poll()
    [gone] = [r for r in world.rows() if "Dentist" in r["title"]]
    _share(world, gone["id"])
    assert len(world.points()) == 3

    world.server.remove("d")
    world.poll()
    [kept] = world.rows()
    assert kept["title"] == "Upcoming: Keep"
    assert _copy(world, gone["id"]) is None
    assert world.points() == {signal_point_id(kept["id"])}


def test_a_past_event_is_not_removed(world):
    world.server.put("d", _event())
    world.poll()
    world.ms.execute(
        "UPDATE calendar_events SET starts_at = %s, ends_at = %s WHERE user_id = %s",
        (NOW - timedelta(hours=2), NOW - timedelta(hours=1), world.user_id),
    )
    world.server.remove("d")
    world.poll()
    assert len(world.rows()) == 1


@pytest.mark.parametrize(
    ("path", "status", "code"),
    [("/me/", 401, "credential"), ("/me/home/", 500, "poll_failed")],
)
def test_a_failed_poll_removes_nothing_and_shows_in_health(world, path, status, code):
    world.server.put("d", _event())
    world.poll()
    world.server.status = {path: status}
    world.poll()
    assert len(world.rows()) == 1
    assert world.health() == code
    world.server.status = {}
    world.poll()
    assert world.health() is None


def test_an_event_the_library_drops_silently_is_kept(world):
    world.server.put("d", _event())
    world.poll()
    world.server.home["/me/home/d.ics"] = "not a calendar"
    world.poll()
    assert len(world.rows()) == 1


def test_unreadable_events_show_in_health_and_the_others_are_stored(world):
    world.server.put("bad", "UID:bad\nSUMMARY:No start")
    world.server.put("d", _event())
    world.poll()
    assert len(world.rows()) == 1
    assert world.health() == "events_unreadable"


def test_one_event_that_fails_does_not_stop_the_next(world, monkeypatch):
    real = calendar_events.process_signal

    def flaky(signal, *, user_id):
        if "Bad" in signal.title:
            raise ValueError("private words")
        return real(signal, user_id=user_id)

    monkeypatch.setattr(calendar_events, "process_signal", flaky)
    world.server.put("bad", _event(uid="bad", title="Bad", hours=1))
    world.server.put("d", _event())
    world.poll()
    assert [r["title"] for r in world.rows()] == ["Upcoming: Dentist"]
    assert world.health() == "poll_failed"

    monkeypatch.setattr(calendar_events, "process_signal", real)
    world.poll()
    assert len(world.rows()) == 2
    assert world.health() is None


def test_a_signal_that_could_not_be_written_is_tried_again(world, monkeypatch):
    world.server.put("d", _event())
    with monkeypatch.context() as broken:
        broken.setattr(signal_processor, "_persist", lambda signal: None)
        world.poll()
    assert world.rows() == []
    assert world.health() == "poll_failed"
    world.poll()
    assert len(world.rows()) == 1


def test_a_signal_without_details_is_completed(world):
    """A crash between the two writes leaves this state."""
    world.server.put("d", _event())
    world.poll()
    world.ms.execute("DELETE FROM calendar_events WHERE user_id = %s", (world.user_id,))
    world.server.put("d", _event(hours=6))
    world.poll()
    [row] = world.rows()
    assert row["published_at"] == NOW + timedelta(hours=6)


def test_two_sources_of_one_member_agree(world):
    world.server.put("d", _event())
    world.poll()
    second = world.add_source(world.user_id)
    world.poll(second)
    assert (len(world.rows()), len(world.model_calls)) == (1, 1)
    world.server.remove("d")
    world.poll(second)
    assert len(world.rows()) == 1  # only the calendar that brought it may find it gone
    world.poll()
    assert world.rows() == []


def test_members_do_not_touch_each_others_events(world):
    other = f"{world.user_id}-b"
    world.server.put("d", _event())
    world.poll()
    world.poll(world.add_source(other))
    assert world.rows()[0]["id"] != world.rows(other)[0]["id"]
    world.server.remove("d")
    world.poll()
    assert (len(world.rows()), len(world.rows(other))) == (0, 1)


def _actor(world):
    return UserContext(user_id=world.user_id, is_authenticated=True)


def _share(world, signal_id):
    row = world.ms.fetch_one("SELECT * FROM signals WHERE signal_id = %s", (signal_id,))
    projection.project_signal(row, target_scope="shared", actor=_actor(world))


def _copy(world, signal_id):
    return world.ms.fetch_one("SELECT * FROM signals WHERE published_from = %s", (signal_id,))


def _refresh(world, signal_id) -> bool:
    """Both halves, one after the other, as the calendar poll does them."""
    src, actor = {"signal_id": signal_id}, _actor(world)
    row = projection.refresh_signal_projection_row(src, target_scope="shared", actor=actor)
    return bool(row) and projection.refresh_signal_projection_point(
        row, src, target_scope="shared", actor=actor
    )


def test_refresh_never_creates_a_shared_copy(world):
    world.server.put("d", _event())
    world.poll()
    signal_id = world.rows()[0]["id"]
    points = world.points()
    assert not _refresh(world, signal_id)
    assert _copy(world, signal_id) is None
    assert world.points() == points


def test_refresh_takes_its_point_back_when_sharing_stops_meanwhile(world, monkeypatch):
    world.server.put("d", _event())
    world.poll()
    signal_id = world.rows()[0]["id"]
    _share(world, signal_id)

    def unshare_first(text):
        projection.unproject_signal(signal_id, "shared")
        return [0.0]

    monkeypatch.setattr(projection, "_embed_for_projection", unshare_first)
    assert not _refresh(world, signal_id)
    assert world.points() == {signal_point_id(signal_id)}
