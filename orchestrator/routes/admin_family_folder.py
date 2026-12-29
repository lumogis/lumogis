# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/admin/family-folder``: which library folder the household shares (LUM-891).

Admin only. Until the first save every library document stays as it was and
``choice_pending`` is true.
"""

from __future__ import annotations

import os
from collections import Counter
from pathlib import Path

from auth import UserContext
from authz import require_admin
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from models.family_folder import FamilyFolderOwner
from models.family_folder import FamilyFolderPreview
from models.family_folder import FamilyFolderSettings
from models.family_folder import FamilyFolderStatus
from models.family_folder import FamilyFolderUpdate
from models.family_folder import OnlyMeFolder
from models.family_folder import PreviewSubfolder

import config
from services import family_folder
from services import family_sync
from services import users

PREVIEW_MAX_FILES = 50_000

router = APIRouter(
    prefix="/api/v1/admin/family-folder",
    tags=["admin-family-folder"],
    dependencies=[Depends(require_admin)],
)


def _owner(user_id: str) -> FamilyFolderOwner:
    return FamilyFolderOwner(
        user_id=user_id,
        label=users.display_label_for(user_id),
        exists=family_folder.account_exists(user_id),
    )


def _shown_path(path: str, family_path: str | None) -> str:
    """Relative to the family folder when it is inside it."""
    if family_path and family_folder.is_within(path, family_path):
        return os.path.relpath(path, family_path)
    return path


def _state(layout: family_folder.Layout, watching: str) -> str:
    """The most important thing an admin should know, first match wins."""
    s = layout.settings
    if not family_folder.account_exists(s.owner_user_id):
        return "owner_missing"
    away = family_sync.family_folder_away(layout)
    # There, but no file was ever read from it: new and empty, not a missing disk.
    never_read = away and not s.folder_id and _can_list(s.path)
    if away and not never_read:
        return "folder_missing"
    if layout.missing_marks():
        return "only_me_missing"
    if s.held_removals:
        return "removals_held"
    if never_read:
        return "folder_empty"
    if family_sync.run_waiting_or_active():
        return "scanning"
    return "off" if watching == "off" else "ok"


def _can_list(path: str) -> bool:
    try:
        os.listdir(path)
    except OSError:
        return False
    return True


def _settings(user_id: str) -> FamilyFolderSettings:
    watching = config.get_library_watch_mode()
    candidates = sorted({r for r in family_folder.configured_roots() if Path(r).is_dir()})
    layout = family_folder.load_layout()
    if layout is None:
        return FamilyFolderSettings(
            mode="undecided",
            choice_pending=True,
            candidates=candidates,
            status=FamilyFolderStatus(watching=watching, state="undecided"),
        )
    s = layout.settings
    documents, shared = family_sync.counts(layout)
    return FamilyFolderSettings(
        mode=s.mode,
        choice_pending=False,
        path=s.path,
        owner=_owner(s.owner_user_id),
        only_me=[
            OnlyMeFolder(
                path=_shown_path(m.path, s.path),
                mine=m.user_id == user_id,
                owner_label=users.display_label_for(m.user_id),
                owner_exists=family_folder.account_exists(m.user_id),
                exists=layout.mark_present(m),
                replaced=layout.path_present(m) and not layout.mark_present(m),
            )
            for m in layout.marks
        ],
        candidates=candidates,
        status=FamilyFolderStatus(
            watching=watching,
            state=_state(layout, watching),
            last_checked_at=s.last_checked_at,
            held_removals=s.held_removals,
            documents=documents,
            shared_documents=shared,
        ),
    )


@router.get("", response_model=FamilyFolderSettings)
def get_family_folder(user: UserContext = Depends(require_admin)) -> FamilyFolderSettings:
    """The setting, the "only me" subfolders and how the folder is doing."""
    return _settings(user.user_id)


@router.put("", response_model=FamilyFolderSettings, dependencies=[Depends(require_same_origin)])
def put_family_folder(
    body: FamilyFolderUpdate, user: UserContext = Depends(require_admin)
) -> FamilyFolderSettings:
    """Save the setting. Documents that may no longer be shared leave Family before this answers.

    503 ``family_folder_busy``: nothing was saved. 503 ``family_leave_incomplete``: the
    setting is saved, but some documents can still be found in Family; Lumogis keeps trying.
    """
    left = family_sync.save(
        actor_user_id=user.user_id,
        mode=body.mode,
        path=body.path,
        only_me=body.only_me,
        drop_orphaned=body.drop_orphaned,
        accept_replaced=body.accept_replaced,
    )
    if left:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "family_leave_incomplete",
                "message": f"Saved, but {left} document(s) could not be taken out of Family "
                "yet. Lumogis tries again by itself.",
                "remaining": left,
            },
        )
    return _settings(user.user_id)


@router.get("/preview", response_model=FamilyFolderPreview)
def preview_family_folder(
    path: str = Query(max_length=4096), user: UserContext = Depends(require_admin)
) -> FamilyFolderPreview:
    """What sharing this folder would do, as counts. Nothing is changed.

    Subfolders another admin keeps to themselves are left out of every count.
    """
    folder = family_folder.check_folder(path)
    marks = [m for m in family_folder.get_marks() if family_folder.account_exists(m.user_id)]
    others = [m.path for m in marks if m.user_id != user.user_id]
    mine = [m.path for m in marks if m.user_id == user.user_id]
    listing = family_sync.list_files(
        (folder,), private=tuple(others + mine), limit=PREVIEW_MAX_FILES
    )
    files = [p for p in listing.files if not _under(p, others)]

    owner = family_folder.planned_owner(folder, user.user_id)
    roots = family_folder.roots_for(folder)
    docs = [d for d in family_sync.library_documents(roots) if not _under(d.file_path, others)]
    owned = {d.file_path: d for d in docs if d.user_id == owner}
    duplicates = sum(
        1 for d in docs if d.user_id != (user.user_id if _under(d.file_path, mine) else owner)
    )

    def hidden_from_members(p: str) -> bool:
        return not (p in owned and owned[p].shared)

    per_folder: Counter[str] = Counter()
    for p in files:
        first, *rest = Path(p).relative_to(folder).parts
        if rest:
            per_folder[first] += 1
    for name in family_sync.subfolders(folder, private=tuple(others)):
        if not _under(os.path.join(folder, name), others):
            per_folder[name] += 0
    return FamilyFolderPreview(
        path=folder,
        files=len(files),
        indexed=sum(1 for p in files if p in owned),
        becomes_visible=sum(1 for p in files if not _under(p, mine) and hidden_from_members(p)),
        duplicates=duplicates,
        subfolders=[PreviewSubfolder(name=n, files=c) for n, c in sorted(per_folder.items())],
        current_owner=_owner(owner),
        truncated=listing.truncated,
    )


def _under(path: str, folders: list[str]) -> bool:
    return any(family_folder.is_within(path, f) for f in folders)
