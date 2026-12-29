# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The family folder: its setting, the "only me" subfolders, and where a path belongs (LUM-891).

Every module that shares, unshares or removes a library document asks this one question:
:meth:`Layout.placement_for`. ``load_layout()`` returns ``None`` until an admin has
decided; ``None`` means every older code path runs unchanged. The mirror that acts on
the answers is ``services.family_sync``.
"""

from __future__ import annotations

import logging
import os
import stat
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable
from typing import Iterator
from typing import Literal

import config
from services import data_folders

_log = logging.getLogger(__name__)

SPACE = "family"
Mode = Literal["family", "private"]

# Stable salt; grep the repository for ``pg_advisory`` before changing.
ADVISORY_KEY1 = 8421891
_GATE_KEY2 = 1
RUN_KEY2 = 2
_GATE_TIMEOUT_MS = 30_000

_REFUSED_FOLDERS = frozenset({"/", "/host", "/etc", "/root", "/proc", "/sys", "/dev"})


class FamilyFolderError(Exception):
    """A refusal; ``main.py`` turns it into ``status_code`` with ``code`` and ``message``."""

    status_code = 409
    code = "family_folder"
    message = "This is not possible for a document in the family folder."


class InvalidFolder(FamilyFolderError):
    """The folder or subfolder cannot be used. The text is for the admin."""

    status_code = 422
    code = "invalid_folder"

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.message = reason


class OnlyMeTaken(FamilyFolderError):
    """The subfolder overlaps one another admin keeps to themselves."""

    code = "only_me_taken"
    message = "Another admin keeps this subfolder to themselves."


class GateBusy(FamilyFolderError):
    """The sharing gate could not be taken, so nothing was shared or saved."""

    status_code = 503
    code = "family_folder_busy"
    message = "Lumogis is busy with shared documents. Nothing was changed. Please try again."


class InFamilyFolder(FamilyFolderError):
    """The document is shared by the family folder and leaves it only with its file."""

    code = "in_family_folder"
    message = "This document is in the family folder. Move or delete the file there instead."


class InLibraryFolder(FamilyFolderError):
    """The document follows a library folder; deleting it here would bring it back."""

    code = "in_library_folder"
    message = "This document follows a library folder. Delete the file there instead."


class OnlyMeFolder(FamilyFolderError):
    """The document is in an "only me" folder and cannot be shared."""

    code = "only_me_folder"
    message = "This document is in an 'only me' folder, so it cannot be shared."


@dataclass(frozen=True)
class Settings:
    mode: Mode
    path: str | None
    owner_user_id: str
    last_checked_at: datetime | None = None
    held_removals: int = 0
    folder_id: str = ""  # the family folder's inode number when files were last read


@dataclass(frozen=True)
class Mark:
    """One "only me" folder and the admin who keeps it."""

    path: str
    user_id: str
    folder_id: str  # inode number when it was marked


@dataclass(frozen=True)
class Placement:
    owner_user_id: str
    shared: bool
    only_me: bool
    root: str


def is_within(path: str, folder: str) -> bool:
    """``path`` is ``folder`` or below it. Pure text on normalised absolute paths."""
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _outermost(paths: Iterable[str]) -> tuple[str, ...]:
    kept: list[str] = []
    for p in sorted(set(paths), key=lambda x: (len(Path(x).parts), x)):
        if not any(is_within(p, k) for k in kept):
            kept.append(p)
    return tuple(sorted(kept))


def configured_roots() -> list[str]:
    """The library folders named by configuration, resolved. They need not exist."""
    return [
        str(Path(p).expanduser().resolve(strict=False))
        for p in config.get_configured_ingest_paths()
    ]


@dataclass(frozen=True)
class Layout:
    settings: Settings
    marks: tuple[Mark, ...]
    roots: tuple[str, ...]

    def placement_for(self, path: str) -> Placement | None:
        """Who owns the file at ``path`` and whether the household sees it.

        ``None``: the path is in no library folder, so it is not ours to touch.
        """
        root = next((r for r in self.roots if is_within(path, r)), None)
        if root is None:
            return None
        marks = [m for m in self.marks if is_within(path, m.path)]
        if marks:
            mark = max(marks, key=lambda m: len(m.path))
            return Placement(mark.user_id, shared=False, only_me=True, root=root)
        return Placement(
            self.settings.owner_user_id, shared=self.in_family(path), only_me=False, root=root
        )

    def in_family(self, path: str) -> bool:
        """Under the family folder, ignoring "only me" marks."""
        s = self.settings
        return s.mode == "family" and s.path is not None and is_within(path, s.path)

    def missing_marks(self) -> list[Mark]:
        """Marks whose folder is not where it was. While there is one, nothing new is shared."""
        return [m for m in self.marks if not self.mark_present(m)]

    def mark_present(self, mark: Mark) -> bool:
        """The folder is there, and it is the one that was marked.

        After ``Taxes`` was renamed, a new folder called ``Taxes`` says nothing about where
        the private files went.
        """
        return self.path_present(mark) and (
            folder_id(mark.path) == mark.folder_id
            or (_still_holds_its_files(mark) and not self._is_elsewhere(mark))
        )

    def _is_elsewhere(self, mark: Mark) -> bool:
        """Another library folder has the marked folder's number: it was renamed, and what
        is at its old name is a copy. On a mount that numbers folders anew a chance match
        only makes sharing wait.
        """
        return any(
            path != mark.path and folder_id(path) == mark.folder_id
            for root in self.roots
            for parent, names, _files in os.walk(root)
            for path in (os.path.join(parent, name) for name in names)
        )

    def path_present(self, mark: Mark) -> bool:
        root = next((r for r in self.roots if is_within(mark.path, r)), "/")
        return folder_present(mark.path, root)

    def must_wait(self, path: str) -> bool:
        """New content at ``path`` may not be read or shared now.

        While an "only me" folder is missing its files may be anywhere in the library. A
        new folder at its old name waits too: reading it would make it look like the old.
        """
        missing = self.missing_marks()
        if not missing:
            return False
        place = self.placement_for(path)
        return place is None or not place.only_me or any(is_within(path, m.path) for m in missing)


def folder_id(path: str) -> str:
    """What stays the same when a folder is renamed. ``""`` when it cannot be read.

    Not the device number: that changes with every mount. A deleted folder's number is
    often given to the next new one. So moving a folder to another disk inside the library
    and making a new one in its place goes unnoticed; a rename does not, because the old
    folder keeps its number.
    """
    try:
        return str(os.lstat(path).st_ino)
    except OSError:
        return ""


def _still_holds_its_files(mark: Mark) -> bool:
    """For mounts that number folders anew each time, and folders restored from a backup.

    Every document read from the folder must still be there, one of them untouched.
    """
    rows = config.get_metadata_store().fetch_all(
        "SELECT file_path, source_mtime_ns, source_size FROM file_index "
        # SCOPE-EXEMPT: the documents of the admin who keeps this folder.
        "WHERE user_id = %s AND scope = 'personal' AND published_from IS NULL "
        "AND file_path LIKE ANY(%s)",
        (mark.user_id, [data_folders.like_prefix(Path(mark.path))]),
    )
    untouched = False
    for r in rows or []:
        try:
            st = os.lstat(str(r["file_path"]))
        except OSError:
            return False
        untouched = untouched or (st.st_mtime_ns, st.st_size) == (
            r["source_mtime_ns"],
            r["source_size"],
        )
    return untouched


def remember_folders(layout: Layout) -> bool:
    """Store the new number of folders that got one but are the same. True if any did."""
    changed = False
    for m in layout.marks:
        now = folder_id(m.path)
        if now and now != m.folder_id and layout.mark_present(m):
            config.get_metadata_store().execute(
                # SCOPE-EXEMPT: instance-wide setting row.
                "UPDATE library_private_folders SET folder_id = %s "
                "WHERE path = %s AND folder_id = %s",
                (now, m.path, m.folder_id),
            )
            changed = True
    return changed


def remember_family_folder(path: str, number: str) -> None:
    """Store the number of the family folder, unless another folder was chosen meanwhile."""
    config.get_metadata_store().execute(
        # SCOPE-EXEMPT: instance-wide setting row.
        "UPDATE library_spaces SET folder_id = %s "
        "WHERE space = %s AND path = %s AND folder_id <> %s",
        (number, SPACE, path, number),
    )


def folder_present(path: str, root: str) -> bool:
    """``path`` is a real folder spelled exactly as each parent's listing spells it.

    ``os.path.isdir`` is not enough: on a mount that ignores case, ``Taxes`` still
    "exists" after it became ``taxes``, but no listed file would be under it any more. A
    link left at the old name would hide the move in the same way.
    """
    current = Path(root)
    try:
        for part in Path(path).relative_to(root).parts:
            if part not in os.listdir(current):
                return False
            current = current / part
            if not stat.S_ISDIR(os.lstat(current).st_mode):
                return False
        return current.is_dir()
    except (OSError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def get_settings() -> Settings | None:
    """The stored decision, or ``None`` while no admin has decided."""
    row = config.get_metadata_store().fetch_one(
        "SELECT mode, path, owner_user_id, last_checked_at, held_removals, folder_id "
        # SCOPE-EXEMPT: one instance-wide setting, no member data.
        "FROM library_spaces WHERE space = %s",
        (SPACE,),
    )
    if not row or row.get("mode") not in ("family", "private"):
        return None
    return Settings(
        mode=row["mode"],
        path=row.get("path"),
        owner_user_id=str(row["owner_user_id"]),
        last_checked_at=row.get("last_checked_at"),
        held_removals=int(row.get("held_removals") or 0),
        folder_id=str(row.get("folder_id") or ""),
    )


def get_marks() -> tuple[Mark, ...]:
    rows = config.get_metadata_store().fetch_all(
        # SCOPE-EXEMPT: instance-wide setting; the rows name folders, not documents.
        "SELECT path, kept_by, folder_id FROM library_private_folders ORDER BY path"
    )
    return tuple(Mark(str(r["path"]), str(r["kept_by"]), str(r["folder_id"])) for r in rows or [])


def load_layout() -> Layout | None:
    """Everything needed to place a path, or ``None`` while undecided."""
    settings = get_settings()
    if settings is None:
        return None
    return Layout(settings, get_marks(), roots_for(settings.path))


def roots_for(path: str | None) -> tuple[str, ...]:
    return _outermost([*configured_roots(), *([path] if path else [])])


def is_decided() -> bool:
    """An admin has decided. A failed read counts as undecided and is logged.

    For callers that only choose between the old and the new way of watching. Anything
    that shares or removes must use :func:`load_layout`, which raises.
    """
    try:
        return get_settings() is not None
    except Exception:  # noqa: BLE001
        _log.warning("family folder: setting could not be read", exc_info=True)
        return False


def library_owner() -> str:
    """The account library documents are filed under, or ``""``."""
    try:
        settings = get_settings()
    except Exception:  # noqa: BLE001
        settings = None
    return settings.owner_user_id if settings else config.get_ingest_paths_owner_user_id()


def account_exists(user_id: str) -> bool:
    from auth import auth_enabled

    from services import users

    return not auth_enabled() or users.get_user_by_id(user_id) is not None


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


@contextmanager
def gate(*, exclusive: bool = False) -> Iterator[None]:
    """Serialise "share a document" (shared) against "save the setting" (exclusive).

    Take it before the per-document lock, never after. It fails closed: when it cannot be
    taken the caller must not share.
    """
    conn = None
    lock = "pg_advisory_lock" if exclusive else "pg_advisory_lock_shared"
    try:
        conn = config.get_metadata_store().new_lock_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('lock_timeout', %s, false)", (str(_GATE_TIMEOUT_MS),))
            cur.execute(f"SELECT {lock}(%s::integer, %s::integer)", (ADVISORY_KEY1, _GATE_KEY2))
    except Exception as exc:
        if conn is not None:
            conn.close()
        raise GateBusy("the family folder gate could not be taken") from exc
    try:
        yield
    finally:
        conn.close()  # ends the session, which releases the lock


@contextmanager
def by_hand_share_gate(file_path: str) -> Iterator[None]:
    """Hold the gate while a person's share of ``file_path`` is made.

    Raises :class:`OnlyMeFolder` for a document in an "only me" folder.
    """
    with gate():
        refuse_only_me(file_path)
        yield


def must_leave(layout: Layout, file_path: str, folder_share: str | None) -> bool:
    """Whether the setting no longer allows this household copy."""
    place = layout.placement_for(file_path)
    if place is not None and place.only_me:
        return True  # also a copy a person made
    return folder_share is not None and not (place is not None and place.shared)


def may_reshare(file_path: str, folder_share: str | None) -> bool:
    """May new content of an already shared document reach the household?

    Not when the copy is about to be taken back, and not for any library document while
    an "only me" folder is missing, because the new content may come from it. Call under
    the gate.
    """
    layout = load_layout()
    if layout is None:
        return True
    if must_leave(layout, file_path, folder_share):
        return False
    return layout.placement_for(file_path) is None or not layout.must_wait(file_path)


def refuse_only_me(file_path: str) -> None:
    layout = load_layout()
    place = layout.placement_for(file_path) if layout else None
    if place is not None and place.only_me:
        raise OnlyMeFolder(file_path)


def refuse_unshare(file_path: str) -> None:
    """Raise when the family folder shares this document.

    Not once its file is gone: "move or delete the file" would be no way out then.
    """
    layout = load_layout()
    place = layout.placement_for(file_path) if layout else None
    if place is not None and place.shared and os.path.lexists(file_path):
        raise InFamilyFolder(file_path)


def refuse_delete(file_path: str) -> None:
    """Raise when the mirror would index the file again after a delete."""
    refuse_unshare(file_path)
    layout = load_layout()
    if (
        layout is not None
        and layout.placement_for(file_path) is not None
        and os.path.lexists(file_path)
    ):
        raise InLibraryFolder(file_path)


# ---------------------------------------------------------------------------
# Checking what an admin asks for
# ---------------------------------------------------------------------------


def _bad_text(value: str) -> bool:
    return any(unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"} for c in value)


def check_folder(raw: str) -> str:
    """The resolved family folder, or :class:`InvalidFolder` with a reason to show.

    Spaces are not stripped: ``Taxes `` and ``Taxes`` are two folders.
    """
    value = raw or ""
    if not value or _bad_text(value) or not value.startswith("/"):
        raise InvalidFolder("Choose a folder by its full path.")
    if ".." in Path(value).parts:
        raise InvalidFolder("The folder path cannot contain '..'.")
    resolved = Path(value).resolve(strict=False)
    if str(resolved) in _REFUSED_FOLDERS:
        raise InvalidFolder("Choose a folder inside the disk, not the whole disk.")
    if not resolved.is_dir():
        raise InvalidFolder("Lumogis cannot see this folder. Check that it is mounted.")
    # Only below a library folder. The same disk is often also mounted elsewhere (the
    # folder picker's /host), and there an "only me" folder would have another path.
    root = next((r for r in configured_roots() if is_within(str(resolved), r)), None)
    if root is None or not folder_present(str(resolved), root):
        raise InvalidFolder("Choose one of the library folders or a folder inside one.")
    for own in data_folders.data_folders():
        a, b = str(resolved), str(Path(own.path).resolve(strict=False))
        if is_within(a, b) or is_within(b, a):
            raise InvalidFolder("Lumogis keeps its own files there. Choose another folder.")
    return str(resolved)


def _check_only_me(entries: list[str], path: str, stored: dict[str, Mark]) -> list[str]:
    out: list[str] = []
    for raw in entries:
        # Spaces are part of a folder's name: "Taxes " is not "Taxes".
        value = (raw or "").rstrip("/")
        if value in stored:  # an entry outside the family folder is listed by its full path
            out.append(value)
            continue
        rel = Path(value)
        if not value or _bad_text(value) or rel.is_absolute() or ".." in rel.parts:
            raise InvalidFolder(f"'{raw}' is not a subfolder of the family folder.")
        full = str(Path(path) / rel)
        if full == path:
            raise InvalidFolder("The family folder itself cannot be kept to one person.")
        if full not in stored and not folder_present(full, path):
            raise InvalidFolder(f"There is no subfolder '{raw}' in the family folder.")
        out.append(full)
    return sorted(set(out))


def _first_owner(roots: tuple[str, ...], actor_user_id: str) -> str:
    """The account that keeps the existing documents' ids; see the plan's owner rule."""
    candidates: list[str] = []
    if roots:
        rows = config.get_metadata_store().fetch_all(
            "SELECT user_id, COUNT(*) AS n FROM file_index "
            # SCOPE-EXEMPT: counts source rows per account to pick the library owner.
            "WHERE published_from IS NULL AND file_path LIKE ANY(%s) "
            "GROUP BY user_id ORDER BY n DESC, user_id",
            ([data_folders.like_prefix(Path(r)) for r in roots],),
        )
        candidates = [str(r["user_id"]) for r in rows or []]
    candidates.append(config.get_ingest_paths_owner_user_id())
    return next((c for c in candidates if c and account_exists(c)), actor_user_id)


def planned_owner(path: str | None, actor_user_id: str) -> str:
    """The owner a save by ``actor_user_id`` would leave in place."""
    current = get_settings()
    if current is not None:
        return current.owner_user_id if account_exists(current.owner_user_id) else actor_user_id
    return _first_owner(roots_for(path), actor_user_id)


def store_decision(
    *,
    actor_user_id: str,
    mode: Mode,
    path: str | None,
    only_me: list[str] | None,
    drop_orphaned: bool = False,
    accept_replaced: bool = False,
) -> Layout:
    """Validate and store the decision under the exclusive gate; returns the new layout.

    ``only_me`` is the acting admin's complete list (``None`` keeps it). Another admin's
    folders are never changed while their account exists. A marked folder that was replaced
    by a new one of the same name stays missing until ``accept_replaced``.
    """
    from actions.audit import write_audit
    from models.actions import AuditEntry

    with gate(exclusive=True):
        current = get_settings()
        folder = check_folder(path) if path is not None else (current.path if current else None)
        if mode == "family" and folder is None:
            raise InvalidFolder("Choose the family folder first.")

        marks = {m.path: m for m in get_marks()}
        gone = {m.path for m in marks.values() if not account_exists(m.user_id)}
        others = {p for p, m in marks.items() if m.user_id != actor_user_id and p not in gone}
        keep = set(marks)
        wanted: list[str] = []
        if only_me is not None:
            if only_me and folder is None:
                raise InvalidFolder("Choose the family folder first.")
            wanted = _check_only_me(only_me, folder or "/", marks)
            if any(is_within(w, o) or is_within(o, w) for w in wanted for o in others):
                raise OnlyMeTaken()
            keep = others | gone
        if drop_orphaned:
            keep -= gone
        if path is not None and any(is_within(folder, p) for p in keep | set(wanted)):
            # Nothing in it would be shared, and taking the mark away later would share it all.
            raise InvalidFolder(
                "This folder is kept to one person. Its Only me mark has to go first, "
                "or choose another folder."
            )
        owner = planned_owner(folder, actor_user_id)

        ms = config.get_metadata_store()
        with ms.transaction():
            ms.execute(
                "INSERT INTO library_spaces (space, mode, path, owner_user_id, updated_by) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (space) DO UPDATE SET "
                "mode = EXCLUDED.mode, path = EXCLUDED.path, "
                "owner_user_id = EXCLUDED.owner_user_id, "
                # Never read from the disk here: the folder may be an empty mount point.
                "folder_id = CASE WHEN library_spaces.path IS DISTINCT FROM EXCLUDED.path "
                "THEN '' ELSE library_spaces.folder_id END, "
                "updated_by = EXCLUDED.updated_by, updated_at = NOW()",
                (SPACE, mode, folder, owner, actor_user_id),
            )
            ms.execute(
                # SCOPE-EXEMPT: instance-wide setting; keeps other admins' folders.
                "DELETE FROM library_private_folders WHERE NOT (path = ANY(%s))",
                (sorted(keep),),
            )
            for p in wanted:
                known = marks[p].folder_id if p in marks else ""
                number = known if known and not accept_replaced else (folder_id(p) or known)
                ms.execute(
                    "INSERT INTO library_private_folders (path, kept_by, folder_id) "
                    "VALUES (%s, %s, %s) ON CONFLICT (path) DO UPDATE SET "
                    "kept_by = EXCLUDED.kept_by, folder_id = EXCLUDED.folder_id",
                    (p, actor_user_id, number),
                )
            audited = write_audit(
                AuditEntry(
                    action_name="family_folder_saved",
                    connector="admin",
                    mode="DO",
                    input_summary=f"family folder: mode={mode} path={folder}",
                    result_summary=f"owner={owner} only_me={sorted(keep | set(wanted))}",
                    user_id=actor_user_id,
                )
            )
            if audited is None:
                raise RuntimeError("family folder: the change could not be recorded")
            # In the same transaction: a stored decision always has a run that carries it out.
            from services import family_sync

            family_sync.request_sync()
        layout = load_layout()
        assert layout is not None
        return layout
