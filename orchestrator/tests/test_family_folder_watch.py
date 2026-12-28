# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""When the library watcher asks for a comparison run, and when it must not (LUM-891)."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from services.memory_purge import PurgeResult

from services import document_purge
from services import family_sync
from services import family_watch


@pytest.fixture
def asked(monkeypatch):
    calls: list[float] = []
    monkeypatch.setattr(family_sync, "request_sync", lambda **_k: calls.append(1) or True)
    return calls


@pytest.fixture
def folder(tmp_path):
    root = (tmp_path / "library").resolve()
    root.mkdir()
    (root / "a.txt").write_text("one")
    return root


def _watch(mode, *roots):
    return family_watch.Watch(mode, tuple(str(r) for r in roots))


def test_the_first_check_after_a_start_always_asks(asked, folder):
    assert _watch("poll", folder).tick(0) is True


def test_polling_asks_only_when_the_listing_differs(asked, folder):
    w = _watch("poll", folder)
    w.tick(0)
    assert w.tick(61) is False
    (folder / "a.txt").write_text("changed")
    assert w.tick(62) is False, "not due yet"
    assert w.tick(122) is True
    assert w.tick(183) is False


@pytest.mark.parametrize("mode", ["event", "poll"])
def test_a_sweep_catches_what_was_missed(asked, folder, mode):
    w = _watch(mode, folder)
    w._watch_existing_folders = lambda: None
    w.tick(0)
    assert w.tick(family_watch.SWEEP_S - 1) is False
    assert w.tick(family_watch.SWEEP_S) is True


def test_events_wait_until_a_copy_has_settled(asked, folder):
    w = _watch("event", folder)
    w._watch_existing_folders = lambda: None
    w.tick(0)
    w.mark_dirty(1)
    assert w.tick(2) is False
    w.mark_dirty(3)
    assert w.tick(5) is False
    assert w.tick(6) is True
    assert w.tick(20) is False


def test_a_copy_that_never_settles_is_not_waited_for_forever(asked, folder):
    w = _watch("event", folder)
    w._watch_existing_folders = lambda: None
    w.tick(0)
    fired = []
    for second in range(1, 40):
        w.mark_dirty(second)
        if w.tick(second):
            fired.append(second)
    assert fired == [1 + family_watch.MAX_WAIT_S]


@pytest.mark.parametrize("mode", ["event", "poll"])
def test_a_change_is_not_lost_when_asking_fails(asked, folder, monkeypatch, mode):
    w = _watch(mode, folder)
    w._watch_existing_folders = lambda: None

    def down(**_k):
        raise ConnectionError("no database")

    with monkeypatch.context() as m:
        m.setattr(family_sync, "request_sync", down)
        with pytest.raises(ConnectionError):
            w.tick(0)
    assert w.tick(61) is True


def _wait_dirty(w, seconds=5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if w._first_change is not None:
            return True
        time.sleep(0.02)
    return False


def test_reading_a_file_does_not_start_the_next_run(asked, folder):
    w = _watch("event", folder)
    try:
        w._watch_existing_folders()
        w._first_change = None
        (folder / "a.txt").read_text()
        assert not _wait_dirty(w, 0.5)
        (folder / "a.txt").write_text("new")
        assert _wait_dirty(w)
    finally:
        w.stop()


def test_a_folder_that_is_mounted_later_is_watched(asked, folder, tmp_path):
    late = tmp_path / "late"
    w = _watch("event", folder, late)
    try:
        w._watch_existing_folders()
        assert w._watched == (str(folder),)
        late.mkdir()
        w._watch_existing_folders()
        assert w._watched == (str(folder), str(late))
        w._first_change = None
        (late / "b.txt").write_text("x")
        assert _wait_dirty(w)
    finally:
        w.stop()


def test_the_watch_thread_survives_a_failing_tick(asked, folder, monkeypatch):
    monkeypatch.setattr(family_watch, "_TICK_S", 0.01)
    w = _watch("poll", folder)
    seen: list[int] = []

    def tick(_now):
        seen.append(1)
        raise ConnectionError("no database")

    w.tick = tick
    w.start()
    try:
        end = time.monotonic() + 5
        while len(seen) < 3 and time.monotonic() < end:
            time.sleep(0.01)
        assert len(seen) >= 3 and w.alive()
    finally:
        w.stop()
    assert not w.alive()


def test_a_removal_that_deleted_nothing_is_not_counted_as_done(monkeypatch):
    monkeypatch.setattr(document_purge, "purge_document", lambda **_k: PurgeResult())
    assert family_sync._remove(SimpleNamespace(id=1, user_id="anna", shared=False)) is False
