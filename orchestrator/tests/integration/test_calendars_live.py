# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Several calendars of one member on real Postgres: who owns an event, adding and removing.

The calendars are real files behind links on a local web server, read with their own sealed
credential. Only the language model, the notification, the vectors and the scheduler are
replaced. Skips without Postgres, and fails instead under ``LUMOGIS_REQUIRE_INTEGRATION_DB=1``.
"""

# ruff: noqa: F811  (fixtures imported from _kg_live are test parameters)

from __future__ import annotations

import threading
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import pytest
from adapters.calendar_link import CalendarLinkAdapter
from auth import UserContext
from connectors.registry import CALENDAR
from models.calendars import CalendarLink
from signals import feed_monitor
from tests._caldav_server import ics
from tests.conftest import MockEmbedder
from tests.conftest import MockVectorStore
from tests.integration._kg_live import live_pg  # noqa: F401 (fixture)

import config
from services import calendar_events
from services import calendars
from services import connector_credentials as ccs
from services import projection
from services import signal_processor
from tests import _ics_server

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _event(uid="dentist", title="Dentist", hours=3, extra=""):
    lines = [] if uid is None else [f"UID:{uid}"]
    at = NOW + timedelta(hours=hours)
    lines += [f"SUMMARY:{title}", f"DTSTART:{at:%Y%m%dT%H%M%SZ}", extra]
    return "\n".join(lines)


class World:
    def __init__(self, ms, web, vectors, user_id):
        self.ms, self.web, self.vectors, self.user_id = ms, web, vectors, user_id
        self.model_calls: list[str] = []
        self.queued: list[str] = []

    def publish(self, name, *events):
        text = ics("\n---\n".join(events)) if events else "BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n"
        self.web.publish(text, self.path(name))

    def path(self, name):
        return f"/{_ics_server.SECRET}/{self.user_id}/{name}.ics"

    def access(self, name):
        return CalendarLink(kind="link", link=f"{self.web.url}{self.path(name)}")

    def add(self, name, *events):
        self.publish(name, *events)
        made = calendars.add(self.user_id, self.access(name), name, at_cap=lambda: False)
        return str(made.source_id)

    def source(self, source_id):
        return next(s for s in calendars.active_sources(self.user_id) if s.id == source_id)

    def poll(self, source_id):
        feed_monitor._poll_source(self.source(source_id))

    def health(self, source_id):
        return self.ms.fetch_one(
            "SELECT last_poll_error_code AS code FROM sources WHERE id::text = %s", (source_id,)
        )["code"]

    def rows(self):
        return self.ms.fetch_all(
            "SELECT s.signal_id::text AS id, s.title, s.source_id, s.source_label, s.source_url "
            "FROM signals s JOIN calendar_events c USING (signal_id) "
            "WHERE s.user_id = %s AND s.published_from IS NULL ORDER BY c.starts_at, s.title",
            (self.user_id,),
        )

    def signals(self):
        return self.ms.fetch_all("SELECT title FROM signals WHERE user_id = %s", (self.user_id,))

    def share(self, signal_id):
        row = self.ms.fetch_one("SELECT * FROM signals WHERE signal_id = %s", (signal_id,))
        actor = UserContext(user_id=self.user_id, is_authenticated=True)
        projection.project_signal(row, target_scope="shared", actor=actor)

    def copy(self, signal_id):
        return self.ms.fetch_one("SELECT * FROM signals WHERE published_from = %s", (signal_id,))

    def pause(self, source_id):
        self.ms.execute("UPDATE sources SET active = FALSE WHERE id::text = %s", (source_id,))

    def remove(self, source_id):
        """What ``DELETE /sources/{id}`` does with a calendar."""
        calendar_events.forget_source(self.user_id, source_id)
        self.ms.execute("DELETE FROM sources WHERE id::text = %s", (source_id,))
        calendar_events.forget_source(self.user_id, source_id)


@pytest.fixture
def world(live_pg, monkeypatch):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("LUMOGIS_CREDENTIAL_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("LUMOGIS_CREDENTIAL_KEYS", raising=False)
    monkeypatch.setenv("SIGNAL_RELEVANCE_THRESHOLD", "0")
    vectors = MockVectorStore()
    monkeypatch.setitem(config._instances, "vector_store", vectors)
    monkeypatch.setitem(config._instances, "embedder", MockEmbedder())
    user_id = f"cals-{uuid.uuid4().hex[:8]}"
    with _ics_server.running() as web:
        w = World(live_pg, web, vectors, user_id)

        def model(title, content, **_kw):
            w.model_calls.append(content)
            return {"content_summary": f"About {title}", "topics": ["t"], "importance_score": 0.5}

        monkeypatch.setattr(signal_processor, "_call_llm", model)
        monkeypatch.setattr(signal_processor, "_notify", lambda signal: True)
        monkeypatch.setattr(
            feed_monitor,
            "reconcile_source_schedule",
            lambda source_id, user_id, **_kw: w.queued.append(source_id),
        )
        yield w
        for table in ("signals", "sources", "user_connector_credentials"):
            live_pg.execute(f"DELETE FROM {table} WHERE user_id = %s", (user_id,))  # noqa: S608


def test_adding_saves_the_calendar_with_its_login_and_queues_a_read(world):
    a = world.add("family", _event())

    [source] = calendars.active_sources(world.user_id)
    assert (source.id, source.name, source.extraction_method) == (a, "family", "calendar_link")
    assert _ics_server.SECRET not in source.url
    assert ccs.get_payload(world.user_id, CALENDAR, instance=a)["kind"] == "link"
    assert world.queued == [a]


def test_an_event_missing_from_one_calendar_is_not_removed_by_another(world):
    a = world.add("a", _event())
    b = world.add("b", _event(uid="other", title="Other", hours=4))
    world.poll(a)
    world.poll(b)
    assert [r["title"] for r in world.rows()] == ["Upcoming: Dentist", "Upcoming: Other"]

    world.publish("b")
    world.poll(b)
    assert [r["title"] for r in world.rows()] == ["Upcoming: Dentist"]


def test_the_same_invitation_is_stored_once_and_read_once(world):
    a = world.add("a", _event(extra="DESCRIPTION:from a"))
    b = world.add("b", _event(extra="DESCRIPTION:from b"))
    for _ in range(3):
        world.poll(a)
        world.poll(b)

    [row] = world.rows()
    assert (row["source_id"], row["source_label"], len(world.model_calls)) == (a, "a", 1)


def test_another_calendar_takes_over_from_a_paused_one(world):
    a = world.add("a", _event())
    b = world.add("b", _event(extra="DESCRIPTION:from b"))
    world.poll(a)
    world.pause(a)
    world.poll(b)

    [row] = world.rows()
    assert (row["source_id"], row["source_label"]) == (b, "b")
    assert len(world.model_calls) == 2


def test_after_a_reset_link_the_new_calendar_takes_over_and_the_old_one_can_go(world):
    old = world.add("old", _event())
    world.poll(old)
    [event] = world.rows()
    world.share(event["id"])

    del world.web.files[world.path("old")]  # the link was reset
    world.poll(old)
    assert world.health(old) == "link_gone"
    new = world.add("new", _event())
    world.poll(new)

    [row] = world.rows()
    assert (row["id"], row["source_id"], row["source_label"]) == (event["id"], new, "new")
    assert world.copy(event["id"])["source_id"] == new
    assert world.copy(event["id"])["source_url"] == row["source_url"]
    assert len(world.model_calls) == 1

    world.remove(old)
    assert [r["id"] for r in world.rows()] == [event["id"]]
    assert world.copy(event["id"]) is not None


def test_a_calendar_that_is_only_unreachable_keeps_its_events(world):
    a = world.add("a", _event())
    b = world.add("b", _event(extra="DESCRIPTION:from b"))
    world.poll(a)
    world.web.status[world.path("a")] = 500
    world.poll(a)
    assert world.health(a) == "network"
    world.poll(b)

    [row] = world.rows()
    assert (row["source_id"], len(world.model_calls)) == (a, 1)


def test_removing_a_calendar_removes_its_events_and_shared_copies_only(world):
    a = world.add("a", _event(), _event(uid="two", title="Two", hours=5))
    b = world.add("b", _event(uid="other", title="Other", hours=4))
    world.poll(a)
    world.poll(b)
    mine = {r["title"]: r["id"] for r in world.rows()}
    world.share(mine["Upcoming: Dentist"])
    world.share(mine["Upcoming: Other"])

    world.remove(a)

    assert sorted(r["title"] for r in world.signals()) == ["Upcoming: Other"] * 2
    assert world.copy(mine["Upcoming: Dentist"]) is None
    assert {i["id"] for i in world.vectors._collections["signals"]} == {
        calendar_events.signal_point_id(mine["Upcoming: Other"]),
        projection.projection_point_id("signals", mine["Upcoming: Other"], "shared"),
    }


def test_a_calendar_removed_during_a_read_leaves_nothing(world, monkeypatch):
    a = world.add("a", _event(), _event(uid="two", title="Two", hours=5))
    source = world.source(a)
    real = signal_processor._call_llm

    def remove_meanwhile(title, content, **kw):
        world.remove(a)
        return real(title, content, **kw)

    monkeypatch.setattr(signal_processor, "_call_llm", remove_meanwhile)
    feed_monitor._poll_source(source)

    assert world.signals() == []
    assert len(world.model_calls) == 1


def test_a_read_of_one_calendar_does_not_stop_another(world, monkeypatch):
    a = world.add("a", _event())
    b = world.add("b", _event(uid="other", title="Other", hours=4))
    other = world.source(b)
    real = signal_processor._call_llm

    def read_b_meanwhile(title, content, **kw):
        if "Dentist" in title:
            feed_monitor._poll_source(other)
        return real(title, content, **kw)

    monkeypatch.setattr(signal_processor, "_call_llm", read_b_meanwhile)
    world.poll(a)

    assert [r["title"] for r in world.rows()] == ["Upcoming: Dentist", "Upcoming: Other"]


def test_events_without_a_uid_stay_three(world):
    a = world.add(
        "a", *[_event(uid=None, title=t, hours=h) for t, h in (("x", 1), ("y", 2), ("z", 3))]
    )
    world.poll(a)
    world.poll(a)
    assert [r["title"] for r in world.rows()] == ["Upcoming: x", "Upcoming: y", "Upcoming: z"]


def test_a_shared_copy_of_a_moved_event_survives_removing_the_first_calendar(world):
    a = world.add("a", _event())
    b = world.add("b", _event())
    world.poll(a)
    [event] = world.rows()
    world.share(event["id"])
    world.pause(a)
    world.publish("b", _event(hours=6))
    world.poll(b)

    world.remove(a)

    assert [r["id"] for r in world.rows()] == [event["id"]]
    assert world.copy(event["id"])["source_id"] == b


def test_adding_the_same_calendar_again_repairs_it(world):
    a = world.add("a", _event())
    world.poll(a)
    [event] = world.rows()
    world.share(event["id"])
    world.pause(a)
    world.ms.execute(
        "UPDATE sources SET last_poll_error_code = 'credential' WHERE id::text = %s", (a,)
    )
    ccs.delete_payload(world.user_id, CALENDAR, actor="self", instance=a)

    again = calendars.add(world.user_id, world.access("a"), "Renamed", at_cap=lambda: True)

    assert (str(again.source_id), again.replaced, again.name) == (a, True, "Renamed")
    [source] = calendars.active_sources(world.user_id)
    assert (source.id, source.name) == (a, "Renamed")
    assert world.health(a) is None
    assert ccs.get_payload(world.user_id, CALENDAR, instance=a) is not None
    assert [r["id"] for r in world.rows()] == [event["id"]]
    assert world.copy(event["id"]) is not None


def test_delete_removes_the_calendar_its_events_and_its_login(world, monkeypatch):
    """The route itself, so that its statements run on a real database."""
    import main
    from authz import require_user
    from fastapi.testclient import TestClient

    queued = []
    monkeypatch.setattr(
        feed_monitor, "enqueue_sync_now", lambda source_id, _user: queued.append(source_id)
    )
    a = world.add("a", _event())
    b = world.add("b", _event(uid="other", title="Other", hours=4))
    world.poll(a)
    world.poll(b)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        require_user,
        lambda: UserContext(user_id=world.user_id, is_authenticated=True),
    )

    answer = TestClient(main.app).delete(f"/sources/{a}")

    assert answer.status_code == 200
    assert [r["title"] for r in world.rows()] == ["Upcoming: Other"]
    assert [s.id for s in calendars.active_sources(world.user_id)] == [b]
    assert ccs.get_payload(world.user_id, CALENDAR, instance=a) is None
    assert ccs.get_payload(world.user_id, CALENDAR, instance=b) is not None
    assert queued == [b]


@pytest.fixture
def delete(world, monkeypatch):
    """``DELETE /sources/{id}`` as this member."""
    import main
    from authz import require_user
    from fastapi.testclient import TestClient

    monkeypatch.setattr(feed_monitor, "enqueue_sync_now", lambda *_a: None)
    monkeypatch.setitem(
        main.app.dependency_overrides,
        require_user,
        lambda: UserContext(user_id=world.user_id, is_authenticated=True),
    )
    client = TestClient(main.app)
    return lambda source_id: client.delete(f"/sources/{source_id}")


def test_delete_hands_a_coming_event_to_a_calendar_that_was_not_read_yet(world, delete):
    old = world.add("old", _event(), _event(uid="two", title="Two", hours=5))
    world.poll(old)
    ids = {r["title"]: r["id"] for r in world.rows()}
    for signal_id in ids.values():
        world.share(signal_id)
    new = world.add("new", _event())  # added, but its first read has not run

    assert delete(old).status_code == 200

    [row] = world.rows()
    assert (row["id"], row["source_id"]) == (ids["Upcoming: Dentist"], new)
    assert world.copy(row["id"])["source_id"] == new
    assert world.copy(ids["Upcoming: Two"]) is None
    assert len(world.model_calls) == 2


def test_delete_does_not_wait_for_a_calendar_that_is_too_slow(world, delete, monkeypatch):
    old = world.add("old", _event())
    world.poll(old)
    new = world.add("new", _event())
    go = threading.Event()
    real = calendars.reader_for

    class Slow:
        def __init__(self, reader):
            self.reader = reader

        def read(self, *window):
            go.wait(10)
            return self.reader.read(*window)

    monkeypatch.setattr(calendars, "reader_for", lambda source: Slow(real(source)))
    monkeypatch.setattr(calendar_events, "HAND_OVER_SECONDS", 0.2)
    try:
        assert delete(old).status_code == 200
        assert world.rows() == []
    finally:
        go.set()
    assert [s.id for s in calendars.active_sources(world.user_id)] == [new]


def test_an_event_is_not_handed_to_a_calendar_that_is_being_removed_too(world, delete, monkeypatch):
    old = world.add("old", _event())
    world.poll(old)
    new = world.add("new", _event())
    real = CalendarLinkAdapter.read

    def removed_meanwhile(self, *args, **kw):
        world.pause(new)  # the first step of a removal in another tab
        return real(self, *args, **kw)

    monkeypatch.setattr(CalendarLinkAdapter, "read", removed_meanwhile)
    assert delete(old).status_code == 200
    assert world.signals() == []


def test_a_read_that_ends_after_the_hand_over_leaves_the_event_alone(world, delete, monkeypatch):
    old = world.add("old", _event())
    world.poll(old)
    [event] = world.rows()
    world.share(event["id"])
    new = world.add("new", _event())
    world.publish("old", _event(title="Dentist, changed"))
    source = world.source(old)
    real = signal_processor._call_llm

    def remove_meanwhile(title, content, **kw):
        assert delete(old).status_code == 200
        return real(title, content, **kw)

    monkeypatch.setattr(signal_processor, "_call_llm", remove_meanwhile)
    feed_monitor._poll_source(source)

    [row] = world.rows()
    assert (row["id"], row["source_id"], row["title"]) == (event["id"], new, "Upcoming: Dentist")
    assert world.copy(event["id"])["source_id"] == new


def test_an_event_moved_to_next_week_is_handed_over_too(world, delete):
    old = world.add("old", _event())
    world.poll(old)
    [event] = world.rows()
    world.publish("old", _event(hours=24 * 7))
    world.poll(old)
    new = world.add("new", _event(hours=24 * 7))

    assert delete(old).status_code == 200
    assert [(r["id"], r["source_id"]) for r in world.rows()] == [(event["id"], new)]


def test_an_event_that_is_later_in_the_other_calendar_is_handed_over_too(world, delete):
    old = world.add("old", _event())
    world.poll(old)
    [event] = world.rows()
    new = world.add("new", _event(hours=20))

    assert delete(old).status_code == 200
    assert [(r["id"], r["source_id"]) for r in world.rows()] == [(event["id"], new)]


def test_a_read_that_misses_an_event_does_not_remove_it_after_the_hand_over(
    world, delete, monkeypatch
):
    old = world.add("old", _event())
    world.poll(old)
    [event] = world.rows()
    world.share(event["id"])
    new = world.add("new", _event())
    world.publish("old")
    source = world.source(old)
    real = CalendarLinkAdapter.recheck

    def remove_meanwhile(self, *args):
        assert delete(old).status_code == 200
        return real(self, *args)

    monkeypatch.setattr(CalendarLinkAdapter, "recheck", remove_meanwhile)
    feed_monitor._poll_source(source)

    assert [(r["id"], r["source_id"]) for r in world.rows()] == [(event["id"], new)]
    assert world.copy(event["id"]) is not None


def test_a_handed_over_event_has_the_address_of_its_new_calendar(world, delete):
    old = world.add("old", _event())
    world.poll(old)
    world.ms.execute(
        "UPDATE calendar_events SET object_url = 'https://old.example/1.ics' WHERE user_id = %s",
        (world.user_id,),
    )
    world.add("new", _event())

    assert delete(old).status_code == 200
    [details] = world.ms.fetch_all(
        "SELECT object_url FROM calendar_events WHERE user_id = %s", (world.user_id,)
    )
    assert details["object_url"] == ""


def test_a_paused_calendar_is_not_handed_anything(world, delete):
    old = world.add("old", _event())
    world.poll(old)
    world.pause(world.add("new", _event()))

    assert delete(old).status_code == 200
    assert world.signals() == []


def test_removing_a_calendar_removes_what_a_cut_off_read_left(world):
    a = world.add("a", _event())
    world.poll(a)
    [event] = world.rows()
    # The signal is written first; a crash then leaves it without its calendar row.
    world.ms.execute("DELETE FROM calendar_events WHERE signal_id = %s::uuid", (event["id"],))

    world.remove(a)

    assert world.signals() == []


def test_what_a_cut_off_read_left_does_not_keep_the_event_from_another_calendar(world):
    a = world.add("a", _event())
    b = world.add("b", _event())
    world.poll(a)
    [event] = world.rows()
    world.ms.execute("DELETE FROM calendar_events WHERE signal_id = %s::uuid", (event["id"],))

    world.poll(b)

    assert [(r["id"], r["source_id"]) for r in world.rows()] == [(event["id"], b)]


def test_two_first_reads_at_once_leave_the_event_to_the_first(world, monkeypatch):
    a = world.add("a", _event(extra="DESCRIPTION:from a"))
    b = world.add("b", _event(extra="DESCRIPTION:from b"))
    real = signal_processor._call_llm

    def b_overtakes(title, content, **kw):
        monkeypatch.setattr(signal_processor, "_call_llm", real)
        world.poll(b)
        return real(title, content, **kw)

    monkeypatch.setattr(signal_processor, "_call_llm", b_overtakes)
    world.poll(a)

    [row] = world.rows()
    [details] = world.ms.fetch_all(
        "SELECT description FROM calendar_events WHERE signal_id = %s::uuid", (row["id"],)
    )
    assert (row["source_id"], details["description"]) == (b, "from b")


@pytest.mark.parametrize("code", ["not_a_calendar", "address_refused", "too_large"])
def test_another_calendar_takes_over_from_one_that_stays_broken(world, code):
    a = world.add("a", _event())
    b = world.add("b", _event(extra="DESCRIPTION:from b"))
    world.poll(a)
    world.ms.execute("UPDATE sources SET last_poll_error_code = %s WHERE id::text = %s", (code, a))
    world.poll(b)

    [row] = world.rows()
    assert row["source_id"] == b


def test_a_calendar_removed_while_it_takes_an_event_over_leaves_nothing(world, monkeypatch):
    a = world.add("a", _event())
    b = world.add("b", _event())
    world.poll(a)
    world.pause(a)
    take = calendar_events._take_over

    def take_and_remove(*args):
        take(*args)
        world.ms.execute("DELETE FROM sources WHERE id::text = %s", (b,))

    monkeypatch.setattr(calendar_events, "_take_over", take_and_remove)
    world.poll(b)

    assert world.rows() == []


# ---- changing the link or login of a calendar ----


def _state(world, source_id):
    row = world.ms.fetch_one(
        "SELECT name, url, extraction_method, active, last_poll_error_code FROM sources "
        "WHERE id::text = %s",
        (source_id,),
    )
    return row, ccs.get_payload(world.user_id, CALENDAR, instance=source_id)


def _change(world, source_id, name, user_id=None):
    return calendars.add(
        user_id or world.user_id,
        world.access(name),
        "ignored",
        at_cap=lambda: True,
        replaces=uuid.UUID(source_id),
    )


def test_a_past_event_and_its_shared_copy_survive_a_changed_link(world):
    a = world.add("family", _event(uid="past"), _event(uid="next", title="Next", hours=4))
    world.poll(a)
    past = next(r for r in world.rows() if r["title"] == "Upcoming: Dentist")
    world.share(past["id"])
    world.ms.execute(
        "UPDATE calendar_events SET starts_at = NOW() - INTERVAL '30 days', "
        "ends_at = NOW() - INTERVAL '29 days' WHERE signal_id = %s::uuid",
        (past["id"],),
    )
    world.pause(a)
    world.ms.execute(
        "UPDATE sources SET last_poll_error_code = 'link_gone' WHERE id::text = %s", (a,)
    )
    world.publish("reset", _event(uid="next", title="Next", hours=4))
    world.queued.clear()

    made = _change(world, a, "reset")

    assert (str(made.source_id), made.name, made.replaced) == (a, "family", True)
    row, login = _state(world, a)
    assert (row["name"], row["active"], row["last_poll_error_code"]) == ("family", True, None)
    assert row["url"] == calendars.source_url(world.access("reset"))
    assert login["link"] == world.access("reset").link and world.queued == [a]
    world.poll(a)
    assert [r["id"] for r in world.rows()][0] == past["id"]
    assert len(world.rows()) == 2 and world.copy(past["id"]) is not None


def test_a_row_added_by_sql_can_be_given_a_link(world):
    source_id = str(uuid.uuid4())
    world.ms.execute(
        "INSERT INTO sources (id, user_id, name, source_type, url, category, active, "
        "poll_interval, extraction_method) VALUES (%s, %s, 'Old', 'caldav', 'x', 'calendar', "
        "TRUE, 3600, 'caldav')",
        (source_id, world.user_id),
    )
    world.publish("a", _event())

    _change(world, source_id, "a")

    row, login = _state(world, source_id)
    assert (row["extraction_method"], login["kind"]) == ("calendar_link", "link")


def test_only_the_members_own_calendar_can_be_changed(world):
    a = world.add("a", _event())
    rss = str(uuid.uuid4())
    world.ms.execute(
        "INSERT INTO sources (id, user_id, name, source_type, url, category, active, "
        "poll_interval, extraction_method) VALUES (%s, %s, 'Feed', 'rss', 'u', 'c', TRUE, "
        "3600, 'feedparser')",
        (rss, world.user_id),
    )
    world.publish("b")
    before = _state(world, a)

    for source_id, user_id in ((a, "someone-else"), (rss, None), (str(uuid.uuid4()), None)):
        with pytest.raises(calendars.NoSuchCalendar):
            _change(world, source_id, "b", user_id)

    assert _state(world, a) == before
    assert _state(world, rss)[1] is None


def test_changing_to_a_calendar_the_member_has_already_is_refused(world):
    a = world.add("a", _event())
    b = world.add("b", _event(uid="other"))
    before = _state(world, a), _state(world, b)

    with pytest.raises(calendars.AlreadyAdded):
        _change(world, a, "b")

    assert (_state(world, a), _state(world, b)) == before


@pytest.mark.parametrize("fails", ["credential", "row"])
def test_a_change_that_cannot_be_saved_leaves_the_calendar_as_it_was(world, monkeypatch, fails):
    a = world.add("a", _event())
    world.publish("b")
    before = _state(world, a)

    def down(*_args, **_kwargs):
        raise RuntimeError("down")

    with monkeypatch.context() as patch:
        if fails == "credential":
            patch.setattr(ccs, "put_payload", down)
        else:
            fetch_one = world.ms.fetch_one
            patch.setattr(
                world.ms,
                "fetch_one",
                lambda q, p=(): down() if q.startswith("UPDATE sources SET") else fetch_one(q, p),
            )
        with pytest.raises(calendars.CouldNotSave):
            _change(world, a, "b")

    assert _state(world, a) == before
