# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Notices that a library folder changed and asks for a run (LUM-891).

Runs only after an admin has decided about the family folder; before that the older
watcher in ``services.ingest`` is unchanged. Nothing here reads a document: file events
and listings only decide *when* ``services.family_sync`` compares the folder.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from pathlib import Path

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

import config
from services import family_folder
from services import family_sync

_log = logging.getLogger(__name__)

QUIET_S = 3.0  # wait until a copy or a rename of many files has settled
MAX_WAIT_S = 30.0
SWEEP_S = 900.0  # catches events the system dropped
_FOLDERS_CHECK_S = 60.0
_TICK_S = 1.0

# Reading a file also raises events ("opened", "closed without writing"); reacting to
# those would make every run start the next one.
_CHANGES = frozenset({"created", "modified", "moved", "deleted", "closed"})


class _AnyChange(FileSystemEventHandler):
    def __init__(self, watch: "Watch") -> None:
        super().__init__()
        self._watch = watch

    def on_any_event(self, event) -> None:
        if event.event_type in _CHANGES:
            self._watch.mark_dirty()


class Watch:
    """The state of one watcher. ``tick`` holds all decisions and takes the time as input."""

    def __init__(self, mode: str, roots: tuple[str, ...]) -> None:
        self.mode = mode
        self.roots = roots
        self._lock = threading.Lock()
        self._first_change: float | None = None
        self._last_change = 0.0
        self._observer = None
        self._watched: tuple[str, ...] = ()
        self._next_folder_check = 0.0
        self._next_sweep = 0.0
        self._next_poll = 0.0
        self._signature: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- life --------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="family-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._stop_observer()

    def alive(self) -> bool:
        if self._thread is None or not self._thread.is_alive():
            return False
        if self.mode != "event":
            return True
        return bool(self._watched) and self._observer is not None and self._observer.is_alive()

    def _loop(self) -> None:
        while not self._stop.wait(_TICK_S):
            try:
                self.tick(time.monotonic())
            except Exception:  # noqa: BLE001 - the next tick tries again
                _log.warning("family folder: watch tick failed", exc_info=True)

    # -- decisions ---------------------------------------------------------
    def mark_dirty(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            if self._first_change is None:
                self._first_change = now
            self._last_change = now

    def _settled(self, now: float) -> bool:
        with self._lock:
            if self._first_change is None:
                return False
            quiet = now - self._last_change >= QUIET_S
            if not quiet and now - self._first_change < MAX_WAIT_S:
                return False
            self._first_change = None
            return True

    def tick(self, now: float) -> bool:
        """Ask for a run if there is a reason. Returns whether it did."""
        wanted = False
        if self.mode == "event":
            if now >= self._next_folder_check:
                self._next_folder_check = now + _FOLDERS_CHECK_S
                self._watch_existing_folders()
            wanted = self._settled(now)
        elif now >= self._next_poll:
            self._next_poll = now + config.get_ingest_paths_poll_interval_s()
            signature = listing_signature(self.roots)
            if signature != self._signature:
                wanted = True
                self._signature = signature
        # The first tick after a start always asks: files may have changed while Core was off.
        if now >= self._next_sweep:
            self._next_sweep = now + SWEEP_S
            wanted = True
        if wanted:
            try:
                family_sync.request_sync()
            except Exception:
                self.mark_dirty(now)  # the database was away; do not lose the change
                self._signature = None
                raise
        return wanted

    # -- file events -------------------------------------------------------
    def _watch_existing_folders(self) -> None:
        """(Re)start the observer when folders appeared or went away, e.g. a late mount."""
        existing = tuple(r for r in self.roots if Path(r).is_dir())
        healthy = self._observer is not None and self._observer.is_alive()
        if existing == self._watched and (healthy or not existing):
            return
        self._stop_observer()
        if existing:
            observer = Observer()
            observer.daemon = True
            for root in existing:
                observer.schedule(_AnyChange(self), root, recursive=True)
            observer.start()
            self._observer = observer
            self.mark_dirty()
        self._watched = existing
        _log.info("family folder: watching %d folder(s)", len(existing))

    def _stop_observer(self) -> None:
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=5)
            self._observer = None
        self._watched = ()


def listing_signature(roots: tuple[str, ...]) -> str:
    listing = family_sync.list_files(roots)
    digest = hashlib.sha256()
    digest.update(repr((sorted(listing.absent_roots), sorted(listing.empty_roots))).encode())
    for path, st in sorted(listing.files.items()):
        digest.update(f"{path}\0{st[0]}\0{st[1]}\n".encode("utf-8", "surrogateescape"))
    return digest.hexdigest()


_watch: Watch | None = None
_watch_lock = threading.Lock()


def start() -> bool:
    """Start watching if an admin has decided and watching is on."""
    global _watch
    with _watch_lock:
        if _watch is not None:
            return True
        layout = family_folder.load_layout()
        mode = config.get_library_watch_mode()
        if layout is None or mode == "off":
            return False
        _watch = Watch(mode, layout.roots)
        _watch.start()
        _log.info("family folder: watch started (mode=%s)", mode)
        return True


def stop() -> None:
    global _watch
    with _watch_lock:
        current, _watch = _watch, None
    if current is not None:
        current.stop()


def restart() -> None:
    """After a save: the folders may differ, and the older watcher must stand down."""
    from services import ingest

    ingest.stop_legacy_library_watchers()
    stop()
    start()


def state() -> str:
    """``ok``, ``degraded`` or ``off`` for ``/healthz``."""
    if config.get_library_watch_mode() == "off":
        return "off"
    current = _watch
    return "ok" if current is not None and current.alive() else "degraded"


def watched_folders() -> int:
    current = _watch
    if current is None:
        return 0
    return len([r for r in current.roots if Path(r).is_dir()])
