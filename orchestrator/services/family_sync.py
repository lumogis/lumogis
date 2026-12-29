# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The mirror: makes the document index match the library folders (LUM-891).

One run compares three things that are all stored: the files on disk, the ``file_index``
rows, and the setting (:mod:`services.family_folder`). It never relies on what an earlier
run remembered, so a run that stopped anywhere is finished by the next one. File events
and polling (:mod:`services.family_watch`) only ask for a run.

Order inside a run: take back copies the household should not have, then read new and
changed files, then remove documents whose file is gone. Taking back comes first because
it is the private direction; removing comes last so entries survive a renamed file.
"""

from __future__ import annotations

import logging
import os
import stat
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from pathlib import Path
from pathlib import PurePosixPath

from auth import UserContext
from services.family_folder import Layout

import config
from services import data_folders
from services import family_folder
from services import ingest
from services import unread_files

_log = logging.getLogger(__name__)

KIND = "family_folder_sync"
SLICE_S = 300.0
BUSY_RETRY_S = 15
RETRY_S = 300.0
MAX_READS = 3
# A removal this large is held until an admin confirms it: it looks more like a disk that
# went away than like someone tidying up.
HOLD_MIN = 10
HOLD_SHARE = 0.2

Stat = tuple[int, int]  # (mtime_ns, size)

_state_lock = threading.Lock()
# Files that were tried and will not get better by themselves: no text, too large,
# unreadable. Forgotten on a restart, by Rescan, and when the file changes.
_given_up: dict[str, Stat] = {}
# How often a file could not be read while nothing else was wrong.
_failed_reads: dict[str, tuple[Stat, int]] = {}


@dataclass
class Listing:
    files: dict[str, Stat] = field(default_factory=dict)
    # A run also adds the family folder here while it is away.
    absent_roots: set[str] = field(default_factory=set)
    empty_roots: set[str] = field(default_factory=set)
    # Second paths to an "only me" folder, e.g. the same disk mounted twice.
    aliases: set[str] = field(default_factory=set)
    truncated: bool = False


@dataclass
class _Doc:
    id: int
    user_id: str
    file_path: str
    file_hash: str
    ingest_version: int
    chunk_count: int
    stat: Stat | None
    shared: bool = False
    folder_share: str | None = None
    text_is_current: bool = False  # this run read the file, so the index holds its text


class _SettingChanged(Exception):
    """An admin saved while this run was going on, so its idea of who owns what is old."""


# ---------------------------------------------------------------------------
# Asking for a run
# ---------------------------------------------------------------------------


def request_sync(
    *, reread_older: bool = False, confirm_removals: bool = False, delay_s: float = 0
) -> bool:
    """Queue a run. ``False`` when one is already waiting that does all of this."""
    settings = family_folder.get_settings()
    if settings is None:
        return False
    return _enqueue(settings.owner_user_id, reread_older, confirm_removals, None, delay_s)


def _enqueue(
    owner: str, reread_older: bool, confirm: bool, resume_after: str | None, delay_s: float = 0
) -> bool:
    from services.batch_queue import enqueue

    from services import batch_handlers as _batch_handlers_registered  # noqa: F401

    wanted_at = datetime.now(timezone.utc) + timedelta(seconds=delay_s)
    pending = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: queue bookkeeping of the library owner's own jobs.
        "SELECT payload->>'resume_after' AS cursor, payload->>'reread_older' AS reread, "
        "payload->>'confirm_removals' AS confirm FROM user_batch_jobs "
        "WHERE kind = %s AND user_id = %s AND status = 'pending' AND run_after <= %s",
        (KIND, owner, wanted_at),
    )
    for job in pending or []:
        # A waiting job without a cursor covers every path; one with a cursor covers the
        # paths after it. It must also carry every flag asked for, and not run later.
        cursor = job.get("cursor")
        covers = cursor is None or (
            resume_after is not None and _order(cursor) <= _order(resume_after)
        )
        if (
            covers
            and (job.get("reread") == "true" or not reread_older)
            and (job.get("confirm") == "true" or not confirm)
        ):
            return False
    enqueue(
        user_id=owner,
        kind=KIND,
        payload={
            "reread_older": reread_older,
            "confirm_removals": confirm,
            "resume_after": resume_after,
        },
        run_after=wanted_at if delay_s else None,
    )
    return True


def forget_given_up() -> None:
    with _state_lock:
        _given_up.clear()
        _failed_reads.clear()


def _retry_later(owner: str) -> None:
    """Repeat the run after a pause. A queued job, so it also happens with watching off."""
    _enqueue(owner, False, False, None, RETRY_S)


# ---------------------------------------------------------------------------
# Looking at the disk
# ---------------------------------------------------------------------------


def _order(path: str) -> tuple[str, ...]:
    return PurePosixPath(path).parts


def _identity(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_dev, st.st_ino


def _other_path_to(path: str, private: dict[tuple[int, int], str]) -> bool:
    """``path`` is an "only me" folder, reached under another name than its own."""
    own = private.get(_identity(path) or (0, 0))
    return own is not None and own != path


def list_files(
    roots: tuple[str, ...],
    *,
    private: tuple[str, ...] = (),
    limit: int | None = None,
    own_root: bool = False,
) -> Listing:
    """Every file the mirror may index, with its time and size.

    Left out: links (one could point into an "only me" folder), hidden files and folders,
    temporary names, names that are not valid text, any folder that carries the marker of
    Lumogis' own data, and any second path to one of the ``private`` folders. A
    ``limit`` stops early and says so; a run never sets one, it would take the rest for gone.
    ``own_root``: a root may carry the marker itself (the inbox outside the workspace does).
    """
    supported = set(config.get_extractors())
    out = Listing()
    marked = {i: p for p in private if (i := _identity(p)) is not None}
    for root in roots:
        if marked and any(
            _other_path_to(str(p), marked) for p in [Path(root), *Path(root).parents]
        ):
            out.aliases.add(root)
            continue
        try:
            entries = os.listdir(root)
        except (FileNotFoundError, NotADirectoryError):
            out.absent_roots.add(root)
            continue
        except OSError:
            _log.warning("cannot list folder %s", root)
            out.absent_roots.add(root)
            continue
        if not entries:
            out.empty_roots.add(root)
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            if data_folders.MARKER_NAME in filenames and not (own_root and dirpath == root):
                dirnames[:] = []
                continue
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            if marked:
                hidden = {d for d in dirnames if _other_path_to(os.path.join(dirpath, d), marked)}
                out.aliases.update(os.path.join(dirpath, d) for d in hidden)
                dirnames[:] = [d for d in dirnames if d not in hidden]
            for name in filenames:
                if Path(name).suffix.lower() not in supported:
                    continue
                if ingest._should_ignore_inbox_basename(name):
                    continue
                full = os.path.join(dirpath, name)
                try:
                    full.encode("utf-8")
                    st = os.lstat(full)
                except UnicodeEncodeError:
                    _log.warning("skipped a file with an unreadable name")
                    continue
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode):
                    if limit is not None and len(out.files) >= limit:
                        out.truncated = True
                        return out
                    out.files[full] = (st.st_mtime_ns, st.st_size)
    return out


def subfolders(folder: str, *, private: tuple[str, ...] = ()) -> list[str]:
    """Names of the folders directly in ``folder``, also empty ones, for an admin to open.

    Left out as in :func:`list_files`: links, hidden folders, names that are not valid text,
    folders of Lumogis' own data and second paths to one of the ``private`` folders.
    """
    marked = {i: p for p in private if (i := _identity(p)) is not None}
    names = []
    try:
        with os.scandir(folder) as entries:
            for e in entries:
                if e.name.startswith(".") or not e.is_dir(follow_symlinks=False):
                    continue
                try:
                    e.name.encode("utf-8")
                except UnicodeEncodeError:
                    continue
                if os.path.lexists(os.path.join(e.path, data_folders.MARKER_NAME)):
                    continue
                if not (marked and _other_path_to(e.path, marked)):
                    names.append(e.name)
    except OSError:
        return []
    return sorted(names)


def family_folder_away(layout: Layout | None) -> bool:
    """No file can be read from the family folder, and not because someone emptied it.

    An emptied folder keeps its number; the mount point of a missing disk has another.
    """
    if layout is None or layout.settings.path is None:
        return False
    path = layout.settings.path
    found = list_files((path,), limit=1)
    if found.files:
        return False
    return bool(found.absent_roots) or family_folder.folder_id(path) != layout.settings.folder_id


def _is_gone(path: str) -> bool:
    """The file is certainly not there any more. A permission or network error is not that.

    A folder that was moved and left a link behind is gone too: links are not followed.
    """
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return True
        folder = os.path.dirname(path)
        return os.path.realpath(folder) != folder
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Looking at the index
# ---------------------------------------------------------------------------


def library_documents(roots: tuple[str, ...]) -> list[_Doc]:
    """The personal documents below these folders, whoever holds them."""
    if not roots:
        return []
    rows = config.get_metadata_store().fetch_all(
        "SELECT s.id, s.user_id, s.file_path, s.file_hash, s.ingest_version, s.chunk_count, "
        "s.source_mtime_ns, s.source_size, p.id AS copy_id, p.folder_share "
        "FROM file_index s "
        "LEFT JOIN file_index p ON p.published_from = s.id AND p.scope = 'shared' "
        # SCOPE-EXEMPT: the mirror settles library paths across accounts.
        "WHERE s.published_from IS NULL AND s.scope = 'personal' AND s.file_path LIKE ANY(%s)",
        ([data_folders.like_prefix(Path(r)) for r in roots],),
    )
    return [_doc(r) for r in rows or []]


def _doc(r: dict) -> _Doc:
    has_stat = r.get("source_mtime_ns") is not None and r.get("source_size") is not None
    return _Doc(
        id=int(r["id"]),
        user_id=str(r["user_id"]),
        file_path=str(r["file_path"]),
        file_hash=str(r.get("file_hash") or ""),
        ingest_version=int(r.get("ingest_version") or 1),
        chunk_count=int(r.get("chunk_count") or 0),
        stat=(int(r["source_mtime_ns"]), int(r["source_size"])) if has_stat else None,
        shared=r.get("copy_id") is not None,
        folder_share=r.get("folder_share"),
    )


def _load_doc(user_id: str, path: str) -> _Doc | None:
    row = config.get_metadata_store().fetch_one(
        "SELECT s.id, s.user_id, s.file_path, s.file_hash, s.ingest_version, s.chunk_count, "
        "s.source_mtime_ns, s.source_size, p.id AS copy_id, p.folder_share "
        "FROM file_index s "
        "LEFT JOIN file_index p ON p.published_from = s.id AND p.scope = 'shared' "
        "WHERE s.published_from IS NULL AND s.scope = 'personal' "
        "AND s.user_id = %s AND s.file_path = %s",
        (user_id, path),
    )
    return _doc(row) if row else None


# ---------------------------------------------------------------------------
# Sharing and taking back
# ---------------------------------------------------------------------------


def take_back(document_id: int) -> None:
    """Remove a document's household copy. The row stays until its text is gone."""
    from services.share_lock import share_document_lock

    from services import projection

    with share_document_lock(document_id, required=True):
        projection.unproject_file(document_id, "shared")


def take_back_misplaced(layout: Layout, *, deadline: float | None = None) -> tuple[int, int]:
    """Take back every copy the setting no longer allows. Returns ``(taken, failed)``."""
    rows = config.get_metadata_store().fetch_all(
        "SELECT published_from, user_id, file_path, folder_share FROM file_index "
        # SCOPE-EXEMPT: household copies across accounts, compared with the setting.
        "WHERE scope = 'shared' AND published_from IS NOT NULL "
        "AND (folder_share IS NOT NULL OR file_path LIKE ANY(%s))",
        ([data_folders.like_prefix(Path(m.path)) for m in layout.marks],),
    )
    todo = [
        (int(r["published_from"]), str(r["user_id"]))
        for r in rows or []
        if family_folder.must_leave(layout, str(r["file_path"]), r.get("folder_share"))
    ]
    taken = failed = 0
    for i, (doc_id, _owner) in enumerate(todo):
        if deadline is not None and time.monotonic() > deadline:
            failed += len(todo) - i
            break
        if _try_take_back(doc_id):
            taken += 1
        else:
            failed += 1
    for owner in {o for _, o in todo}:
        _settle_entities(owner)
    if todo:
        _log.info("family folder: copies taken back=%d not yet=%d", taken, failed)
    return taken, failed


def _try_take_back(document_id: int) -> bool:
    try:
        take_back(document_id)
        return True
    except Exception:  # noqa: BLE001 - the row stays and the next run tries again
        _log.warning("family folder: copy not taken back document=%s", document_id, exc_info=True)
        return False


def _settle_entities(owner_user_id: str) -> None:
    from services import document_entity_cascade

    try:
        document_entity_cascade.retract_unjustified_entities(owner_user_id)
    except Exception:  # noqa: BLE001 - state-based, so the next run repeats it
        _log.warning("family folder: shared entries not settled", exc_info=True)
        settings = family_folder.get_settings()
        if settings is not None:
            _retry_later(settings.owner_user_id)


def share(user_id: str, path: str) -> bool:
    """Give the household a copy, if the setting allows it at this moment.

    The placement is read again under the gate, because an admin may have saved since the
    run began. ``False``: not shared, or not completely; a later run tries again.
    """
    from services.share_lock import share_document_lock

    from services import document_entity_cascade
    from services import projection

    with family_folder.gate():
        layout = family_folder.load_layout()
        place = layout.placement_for(path) if layout else None
        if layout is None or place is None or not place.shared:
            return False
        if place.owner_user_id != user_id or layout.missing_marks():
            return False
        doc = _load_doc(user_id, path)
        if doc is None:
            return False
        actor = UserContext(user_id=user_id, is_authenticated=True)
        with share_document_lock(doc.id, required=True):
            ms = config.get_metadata_store()
            src = ms.fetch_one(
                "SELECT * FROM file_index WHERE id = %s AND user_id = %s AND scope = 'personal'",
                (doc.id, user_id),
            )
            if src is None:
                return False
            _row, copied, failed = projection.project_file_with_status(
                src, target_scope="shared", actor=actor, folder_share="pending"
            )
            _ok, entities_failed = document_entity_cascade.cascade_share_document_entities(
                src_file=src, actor=actor
            )
            if failed or entities_failed or (int(src.get("chunk_count") or 0) > 0 and not copied):
                return False
            ms.execute(
                # SCOPE-EXEMPT: the owner's own household copy, named by its source.
                "UPDATE file_index SET folder_share = 'done' WHERE published_from = %s "
                "AND scope = 'shared' AND folder_share = 'pending'",
                (doc.id,),
            )
    return True


def _remove(doc: _Doc) -> bool:
    """Remove a document everywhere. The file itself is never touched."""
    from services.document_purge import DocumentNotFoundError
    from services.document_purge import purge_document

    # A purge deletes the shared row before the shared points, so take the copy back first.
    if doc.shared and not _try_take_back(doc.id):
        return False
    try:
        return not purge_document(user_id=doc.user_id, document_id=doc.id).partial
    except DocumentNotFoundError:
        return True
    except Exception:  # noqa: BLE001 - the row or its tombstone is still there
        _log.warning("family folder: document not removed id=%s", doc.id, exc_info=True)
        return False


def _finish_purges(layout: Layout) -> bool:
    """Repeat removals that a store failed halfway. ``False`` when some still fail."""
    from services.document_purge import purge_document

    if not layout.roots:
        return True
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: tombstones of library documents, whoever owned them.
        "SELECT user_id, document_id FROM purged_documents "
        "WHERE resolved_at IS NULL AND file_path LIKE ANY(%s) ORDER BY document_id LIMIT 500",
        ([data_folders.like_prefix(Path(r)) for r in layout.roots],),
    )
    ok = True
    for r in rows or []:
        try:
            result = purge_document(user_id=str(r["user_id"]), document_id=int(r["document_id"]))
            ok = ok and not result.partial
        except Exception:  # noqa: BLE001 - tried again at the next run
            _log.warning("family folder: purge not finished", exc_info=True)
            ok = False
    return ok


# ---------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------


@dataclass
class _Run:
    layout: Layout
    reread_older: bool
    confirm: bool
    resume_after: str | None
    started: float = field(default_factory=time.monotonic)
    listing: Listing = field(default_factory=Listing)
    docs: dict[str, dict[str, _Doc]] = field(default_factory=dict)
    missing: tuple[str, ...] = ()  # "only me" folders that are not where they were
    retry: bool = False
    # Files that could not be read this time. A moved one must not count as lost.
    unread: set[str] = field(default_factory=set)
    read: int = 0
    skipped: int = 0
    errors: int = 0
    _folded: set[str] | None = None

    def over_time(self) -> bool:
        return time.monotonic() - self.started > SLICE_S

    def is_gone(self, path: str) -> bool:
        """Like :func:`_is_gone`, and also when only the spelling of the path changed.

        A mount that ignores case still finds ``a.txt`` after it became ``A.txt``. A file
        that is really there is in the listing itself and never asked about here.
        """
        if any(family_folder.is_within(path, a) for a in self.listing.aliases):
            return True
        if self._folded is None:
            self._folded = {p.casefold() for p in self.listing.files}
        return path.casefold() in self._folded or _is_gone(path)


def run(
    *, reread_older: bool = False, confirm_removals: bool = False, resume_after: str | None = None
) -> None:
    """Do one slice of a comparison. Continuations and repeats queue themselves."""
    from services.consolidation_lock import try_acquire_session_lock

    layout = family_folder.load_layout()
    if layout is None:
        return
    lock = try_acquire_session_lock(
        family_folder.ADVISORY_KEY1, family_folder.RUN_KEY2, raise_on_error=True
    )
    if lock is None:
        _enqueue(
            layout.settings.owner_user_id,
            reread_older,
            confirm_removals,
            resume_after,
            BUSY_RETRY_S,
        )
        return
    with lock:
        if family_folder.remember_folders(layout):
            layout = family_folder.load_layout() or layout
        _run_locked(_Run(layout, reread_older, confirm_removals, resume_after))


def _run_locked(r: _Run) -> None:
    from services import index_bootstrap
    from services import ollama_model_install

    owner = r.layout.settings.owner_user_id
    _taken, failed = take_back_misplaced(r.layout, deadline=r.started + SLICE_S)
    r.retry = failed > 0
    if failed and r.over_time():
        _enqueue(owner, r.reread_older, r.confirm, r.resume_after, BUSY_RETRY_S)
        return
    if not _finish_purges(r.layout):
        r.retry = True
    if not family_folder.account_exists(owner):
        _log.warning("family folder: the owner's account is gone; an admin must save again")
        return

    family = r.layout.settings.path
    number_before = family_folder.folder_id(family) if family else ""
    r.listing = list_files(r.layout.roots, private=tuple(m.path for m in r.layout.marks))
    # After the listing: a folder renamed before it is listed under a name nobody marked.
    r.missing = tuple(m.path for m in r.layout.missing_marks())
    _look_at_family_folder(r, number_before)
    for doc in library_documents(r.layout.roots):
        r.docs.setdefault(doc.file_path, {})[doc.user_id] = doc
    if not (_take_back_vanished(r) and _remove_from_private_folders(r)):
        _enqueue(owner, r.reread_older, r.confirm, r.resume_after, BUSY_RETRY_S)
        return
    if not ollama_model_install.jobs_may_run():
        _enqueue(owner, r.reread_older, r.confirm, r.resume_after, RETRY_S)
        return

    if r.reread_older and r.resume_after is None:
        forget_given_up()
    paths = sorted(r.listing.files, key=_order)
    index_bootstrap.begin_folder_scan(total_files=len(paths))
    behind = False
    last_was_read = False
    throttle = ingest._PerformanceGuard()
    counter = ingest.resolve_token_counter(config.get_embedder())
    cursor = _order(r.resume_after) if r.resume_after else None
    for n, path in enumerate(paths, start=1):
        if cursor is not None and _order(path) <= cursor:
            # Arrived behind the cursor while earlier slices ran: a fresh run reads it.
            behind = behind or _wants_reading(r, path)
            continue
        if last_was_read:
            throttle.wait_if_needed()
        try:
            last_was_read = _handle_file(r, path, counter)
        except _SettingChanged:
            if r.reread_older:  # the save has queued a run, but not one that reads again
                _enqueue(owner, True, False, None)
            return
        except Exception:  # noqa: BLE001 - one file must not stop the others
            _log.warning("family folder: a file was not handled", exc_info=True)
            r.errors += 1
            r.retry = True
            r.unread.add(path)
        if n % 5 == 0 or n == len(paths):
            index_bootstrap.report_folder_scan_progress(done=n, total=len(paths))
        if n < len(paths) and r.over_time():
            _enqueue(owner, r.reread_older, r.confirm, path)  # goes on after this file
            if r.retry:
                _retry_later(owner)
            return

    _take_back_left_behind(r)
    if behind:
        _enqueue(owner, False, r.confirm, None, RETRY_S if r.retry else 0)
    elif not _remove_gone(r):  # the next slice has nothing to read, only to remove
        _enqueue(owner, False, r.confirm, paths[-1] if paths else None)
    if r.retry:
        _retry_later(owner)
    _settle_entities(owner)
    config.get_metadata_store().execute(
        # SCOPE-EXEMPT: instance-wide setting row.
        "UPDATE library_spaces SET last_checked_at = NOW() WHERE space = %s",
        (family_folder.SPACE,),
    )
    index_bootstrap.complete_folder_scan(
        total_files=len(paths), ingested=r.read, skipped=r.skipped, errors=r.errors
    )


def _look_at_family_folder(r: _Run, number_before: str) -> None:
    """Keep what is in a family folder that is away; remember the number of one in use."""
    path = r.layout.settings.path
    if path is None:
        return
    if family_folder_away(r.layout):
        r.listing.absent_roots.add(path)
        _log.warning("family folder: not there or not connected; nothing in it is removed")
        return
    number = family_folder.folder_id(path)
    # The same before and after the listing, or the listed files were in another folder.
    if (
        number
        and number == number_before
        and any(family_folder.is_within(f, path) for f in r.listing.files)
    ):
        family_folder.remember_family_folder(path, number)


def _take_back_vanished(r: _Run) -> bool:
    """A file that left the folder leaves Family at once, before anything is read.

    Under the family folder that includes a copy a person made earlier. Elsewhere such a
    copy goes with its document. ``False`` when time ran out.
    """
    done = 0
    for path, by_user in r.docs.items():
        if path in r.listing.files or _under_absent_root(r, path):
            continue
        for doc in by_user.values():
            by_folder = doc.folder_share is not None or r.layout.in_family(path)
            if not doc.shared or not by_folder or not r.is_gone(path):
                continue
            if done and r.over_time():  # always at least one, so every slice gets on
                return False
            done += 1
            if _try_take_back(doc.id):
                doc.shared, doc.folder_share = False, None
            else:
                r.retry = True
    return True


def _take_back_left_behind(r: _Run) -> None:
    """Folder copies without a document of their own, once they are out of date.

    Deleting an account can leave its shared copies in place. The new library owner reads
    the same files again, so without this Family would keep the old text beside the new.
    """
    rows = config.get_metadata_store().fetch_all(
        "SELECT c.published_from, c.user_id, c.file_path FROM file_index c "
        # SCOPE-EXEMPT: household copies the folder made, whoever owned them.
        "WHERE c.scope = 'shared' AND c.folder_share IS NOT NULL AND NOT EXISTS ("
        "  SELECT 1 FROM file_index s WHERE s.id = c.published_from AND s.scope = 'personal')",
    )
    for row in rows or []:
        path = str(row["file_path"])
        replaced = any(d.shared for d in r.docs.get(path, {}).values())
        gone = path not in r.listing.files and not _under_absent_root(r, path) and r.is_gone(path)
        if not (replaced or gone):
            continue
        if not _try_take_back(int(row["published_from"])):
            r.retry = True


def _under_absent_root(r: _Run, path: str) -> bool:
    return any(family_folder.is_within(path, x) for x in r.listing.absent_roots)


def _remove_from_private_folders(r: _Run) -> bool:
    """Nobody but its admin keeps a document from an "only me" folder.

    ``False`` when time ran out.
    """
    done = 0
    for path, by_user in r.docs.items():
        place = r.layout.placement_for(path)
        if (
            place is None
            or not place.only_me
            or not family_folder.account_exists(place.owner_user_id)
        ):
            continue
        for user_id in [u for u in by_user if u != place.owner_user_id]:
            if done and r.over_time():
                return False
            done += 1
            if _remove(by_user[user_id]):
                del by_user[user_id]
            else:
                r.retry = True
    return True


def _must_wait(r: _Run, path: str, place: family_folder.Placement) -> bool:
    """:meth:`Layout.must_wait`, as it was when this run listed the files."""
    return bool(r.missing) and (
        not place.only_me or any(family_folder.is_within(path, m) for m in r.missing)
    )


def _check_setting_unchanged(r: _Run) -> None:
    now = family_folder.load_layout()
    if (
        now is None
        or now.marks != r.layout.marks
        or now.settings.path != r.layout.settings.path
        or now.settings.owner_user_id != r.layout.settings.owner_user_id
    ):
        raise _SettingChanged


def _needs_reading(r: _Run, doc: _Doc | None, st: Stat) -> bool:
    if doc is None or doc.stat != st:
        return True
    return r.reread_older and doc.ingest_version < ingest.INGEST_VERSION


def _wants_reading(r: _Run, path: str) -> bool:
    place = r.layout.placement_for(path)
    if place is None or _must_wait(r, path, place):
        return False
    st = r.listing.files[path]
    doc = r.docs.get(path, {}).get(place.owner_user_id)
    return (doc is None or doc.stat != st) and _given_up.get(path) != st


def _handle_file(r: _Run, path: str, counter) -> bool:
    """Index one file for its owner and share it if it belongs to Family.

    Returns whether the file was really read, so the next one is throttled.
    """
    place = r.layout.placement_for(path)
    st = r.listing.files[path]
    if place is None or (place.only_me and not family_folder.account_exists(place.owner_user_id)):
        return False
    by_user = r.docs.setdefault(path, {})
    doc = by_user.get(place.owner_user_id)
    was_read = False
    if _needs_reading(r, doc, st):
        if _must_wait(r, path, place):
            r.skipped += 1
            r.unread.add(path)
            return False
        if _given_up.get(path) == st:
            r.skipped += 1
            return False
        _check_setting_unchanged(r)
        doc, was_read = _read(r, path, place.owner_user_id, place.root, st, counter)
        if doc is None:
            by_user.pop(place.owner_user_id, None)
            return was_read
        by_user[place.owner_user_id] = doc
    else:
        r.skipped += 1

    # A changed file that could not be read: what is indexed may hold something its owner
    # took out before the folder was shared, so it is not newly shared.
    current = doc.text_is_current or doc.stat == st
    to_share = place.shared and (not doc.shared or doc.folder_share == "pending")
    if to_share and current and not r.missing:
        try:
            if share(place.owner_user_id, path):
                doc.shared, doc.folder_share = True, "done"
            else:
                r.retry = True
        except Exception:  # noqa: BLE001 - one file must not stop the others
            _log.warning("family folder: not shared document=%s", doc.id, exc_info=True)
            r.retry = True

    # One owner per path. The right copy exists now, so the others can go.
    others = [u for u in by_user if u != place.owner_user_id]
    if others:
        _check_setting_unchanged(r)
    for user_id in others:
        if _remove(by_user[user_id]):
            del by_user[user_id]
        else:
            r.retry = True
    return was_read


def _read(r: _Run, path: str, owner: str, root: str, st: Stat, counter) -> tuple[_Doc | None, bool]:
    """Read a file through the ordinary pipeline. Returns ``(document, was_read)``."""
    from services import projection

    before = _load_doc(owner, path)
    had_document = before is not None
    if before is not None and before.shared and before.stat is not None:
        # Reading takes the household's copy apart. If this stops before the copy is whole
        # again, the next run must not take the file for done.
        config.get_metadata_store().execute(
            "UPDATE file_index SET source_mtime_ns = NULL, source_size = NULL "
            # SCOPE-EXEMPT: the owner's own source row, named by id.
            "WHERE id = %s",
            (before.id,),
        )
    transient_before = ingest._transient_ingest_failures
    try:
        result = ingest._ingest_file_safe(
            path,
            user_id=owner,
            containment_root=Path(root),
            source="folder",
            reread_older=r.reread_older,
            count_tokens=counter,
        )
    except Exception:  # noqa: BLE001 - logged by _ingest_file_safe
        r.errors += 1
        if not _failed_too_often(path, st):
            r.retry = True
            r.unread.add(path)
        else:
            unread_files.note(owner, path, "unreadable")
        return _load_doc(owner, path), True
    doc = _load_doc(owner, path)
    if result is None:
        r.skipped += 1
        if st[1] > config.get_inbox_max_file_bytes():
            _give_up(path, st)
        elif ingest._transient_ingest_failures > transient_before or os.path.lexists(path):
            r.retry = True  # a store or model is down, or the file is still being written
            r.unread.add(path)
        return doc, True
    was_read = not result.skipped
    if was_read:
        r.read += 1
    else:
        r.skipped += 1
    if doc is None:
        if had_document:  # deleted while it was read; the file is still there
            r.retry = True
            r.unread.add(path)
        else:
            _give_up(path, st)  # no text in it
        return None, was_read
    doc.text_is_current = was_read

    if doc.shared:
        # Reading deleted the household's copy of the text; put the new text there.
        # Also after a skip: the previous run may have stopped between the two.
        if not projection.reproject_shared_on_reingest(
            owner, path, removed_entity_ids=result.removed_document_entity_ids
        ):
            r.retry = True
            return doc, was_read
    if not doc.file_hash:
        r.retry = True  # its names could not be read yet (name rules unavailable)
        r.unread.add(path)
        return doc, was_read
    try:
        stored = ingest.remember_read_state(doc.id, doc.file_hash, path, st)
    except OSError:
        return doc, was_read
    if not stored:
        _give_up(path, st)  # blocked or partly unreadable; a changed file is tried again
        return doc, was_read
    doc.stat = st
    return doc, was_read


def _failed_too_often(path: str, st: Stat) -> bool:
    """Whether to stop trying a file that raises.

    The error alone does not tell a broken file from a broken service: a model that runs
    out of memory answers 500. So a file gets several tries, and tries do not count while
    a service is away.
    """
    if not _services_answer():
        return False
    with _state_lock:
        seen, tries = _failed_reads.get(path, (st, 0))
        tries = tries + 1 if seen == st else 1
        _failed_reads[path] = (st, tries)
    if tries < MAX_READS:
        return False
    _give_up(path, st)
    return True


_services_answer = ingest.services_answer


def _give_up(path: str, st: Stat) -> None:
    with _state_lock:
        _given_up[path] = st


def _hashes_of_unread(r: _Run) -> set[str]:
    """Content hashes of files that were not read, if a document has their size."""
    sizes = {d.stat[1] for by_user in r.docs.values() for d in by_user.values() if d.stat}
    out = set()
    for path in r.unread:
        if r.listing.files[path][1] not in sizes:
            continue
        try:
            out.add(ingest._file_hash(path))
        except OSError:
            continue
    return out


def _remove_gone(r: _Run) -> bool:
    """Remove documents whose file is gone. ``False`` when time ran out."""
    listed_hashes: dict[str, set[str]] = defaultdict(set)
    indexed: dict[str, int] = defaultdict(int)
    missing: dict[str, list[_Doc]] = defaultdict(list)
    moved: list[_Doc] = []
    lost_marks = [m.path for m in r.layout.missing_marks()]
    unread_hashes: set[str] | None = None
    unseen = False
    for path, by_user in r.docs.items():
        if path in r.listing.files:
            for doc in by_user.values():
                listed_hashes[doc.user_id].add(doc.file_hash)
    for path, by_user in r.docs.items():
        place = r.layout.placement_for(path)
        if place is None:
            continue
        if place.root in r.listing.empty_roots or _under_absent_root(r, path):
            unseen = True
            continue
        indexed[place.root] += len(by_user)
        if path in r.listing.files or any(family_folder.is_within(path, m) for m in lost_marks):
            continue
        if not r.is_gone(path):
            continue
        for doc in by_user.values():
            if doc.file_hash and doc.file_hash in listed_hashes[doc.user_id]:
                # The file is a new document under its new path. Project lists and old
                # answers that name this one lose it; keeping the id would mend that.
                moved.append(doc)
                continue
            if unread_hashes is None:
                unread_hashes = _hashes_of_unread(r)
            if doc.file_hash in unread_hashes:
                continue  # moved, but its new place could not be read yet
            missing[place.root].append(doc)

    already_held = r.layout.settings.held_removals > 0
    held = 0
    doomed = list(moved)
    for root, docs in missing.items():
        large = len(docs) >= HOLD_MIN and len(docs) >= HOLD_SHARE * indexed[root]
        if (large or already_held) and not r.confirm:
            held += len(docs)
        else:
            doomed.extend(docs)
    if already_held and unseen and not r.confirm:
        # A folder that is not there right now says nothing about its missing files.
        held = max(held, r.layout.settings.held_removals)
    if held:
        _log.warning("family folder: %d missing documents kept until an admin confirms", held)
    config.get_metadata_store().execute(
        # SCOPE-EXEMPT: instance-wide setting row.
        "UPDATE library_spaces SET held_removals = %s WHERE space = %s",
        (held, family_folder.SPACE),
    )
    for n, doc in enumerate(doomed):
        if n and r.over_time():  # always at least one, so a slow listing still gets on
            return False
        if not _remove(doc):
            r.retry = True
    return True


# ---------------------------------------------------------------------------
# What an admin sees and does
# ---------------------------------------------------------------------------


def save(
    *,
    actor_user_id: str,
    mode: family_folder.Mode,
    path: str | None,
    only_me: list[str] | None,
    drop_orphaned: bool = False,
    accept_replaced: bool = False,
) -> int:
    """Store the decision and take back what the household may no longer see.

    Returns how many copies could not be taken back yet. A run is queued together with the
    decision, so it finishes the work if this request does not.
    """
    from services import family_watch

    layout = family_folder.store_decision(
        actor_user_id=actor_user_id,
        mode=mode,
        path=path,
        only_me=only_me,
        drop_orphaned=drop_orphaned,
        accept_replaced=accept_replaced,
    )
    forget_given_up()  # the files may have a new owner, who has no note of them yet
    request_sync()  # again, in case that run has begun and skipped files given up before
    _taken, failed = take_back_misplaced(layout)
    family_watch.restart()
    return failed


def counts(layout: Layout) -> tuple[int, int]:
    """``(documents, those in the family folder that members can see)``."""
    docs = library_documents(layout.roots)
    visible = sum(
        1
        for d in docs
        if d.shared and d.folder_share != "pending" and layout.in_family(d.file_path)
    )
    return len(docs), visible


def run_waiting_or_active() -> bool:
    row = config.get_metadata_store().fetch_one(
        "SELECT 1 AS present FROM user_batch_jobs "
        # SCOPE-EXEMPT: is the instance's one mirror busy.
        "WHERE kind = %s AND (status = 'running' OR "
        "(status = 'pending' AND run_after <= NOW() + INTERVAL '30 seconds')) LIMIT 1",
        (KIND,),
    )
    return bool(row)
