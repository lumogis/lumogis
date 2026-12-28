# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/projects`` — groups of chats with their own files and instructions (LUM-1040).

Every route needs a signed-in member. There is no admin god-mode: an admin sees only their
own and shared projects, like chats. Other members' personal projects answer 404, exactly
like a project that does not exist; the owner of a shared project alone edits it (403 for
others). Instructions text is never logged.
"""

from __future__ import annotations

import logging
from typing import Any
from typing import Callable

from auth import UserContext
from authz import require_user
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Response
from fastapi import status
from models.api_v1 import ProjectCreateRequest
from models.api_v1 import ProjectFileAddRequest
from models.api_v1 import ProjectFileListResponse
from models.api_v1 import ProjectFileOut
from models.api_v1 import ProjectListResponse
from models.api_v1 import ProjectOut
from models.api_v1 import ProjectUpdateRequest
from ports.metadata_store import PoolExhaustedError

from services import projects as svc

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/projects",
    tags=["v1-projects"],
    dependencies=[Depends(require_user)],
)

_CONFLICTS = {
    svc.TooManyProjects: "too_many_projects",
    svc.TooManyProjectFiles: "too_many_files",
    svc.ProjectFileExists: "already_in_project",
    svc.DocumentNotIndexed: "document_not_indexed",
}
_NOT_FOUND = {
    svc.ProjectNotFound: "project_not_found",
    svc.ProjectFileNotFound: "file_not_found",
    svc.DocumentNotFound: "document_not_found",
}
_UNPROCESSABLE = {
    svc.InvalidProjectName: "invalid_name",
    svc.InvalidProjectInstructions: "invalid_instructions",
}


def _err(code: int, error: str) -> HTTPException:
    return HTTPException(status_code=code, detail={"error": error})


def _run(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Call a service function and map its typed failures to the contract's status codes."""
    try:
        return fn(*args, **kwargs)
    except PoolExhaustedError:
        raise  # the app answers 503 + Retry-After (LUM-816): busy, not broken
    except svc.NotProjectOwner as exc:
        raise _err(status.HTTP_403_FORBIDDEN, "not_project_owner") from exc
    except tuple(_NOT_FOUND) as exc:
        raise _err(status.HTTP_404_NOT_FOUND, _NOT_FOUND[type(exc)]) from exc
    except tuple(_CONFLICTS) as exc:
        raise _err(status.HTTP_409_CONFLICT, _CONFLICTS[type(exc)]) from exc
    except tuple(_UNPROCESSABLE) as exc:
        raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, _UNPROCESSABLE[type(exc)]) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - a store failure is one outcome
        _log.warning("api_v1.projects: %s failed (%s)", fn.__name__, type(exc).__name__)
        raise _err(status.HTTP_503_SERVICE_UNAVAILABLE, "store_unavailable") from exc


def _out(user: UserContext, project: svc.Project) -> ProjectOut:
    """``ProjectOut`` with counts for the caller (their own chats; file rows)."""
    return ProjectOut(
        project_id=project.project_id,
        name=project.name,
        instructions=project.instructions,
        scope=project.scope,
        is_owner=project.is_owner(user),
        chat_count=svc.count_own_chats(user, project.project_id),
        file_count=svc.count_files(project.project_id),
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


def _file_out(f: svc.ProjectFile) -> ProjectFileOut:
    return ProjectFileOut(
        id=f.id,
        document_id=f.document_id,
        filename=f.filename,
        kind="image" if f.kind == "image" else "document",
        available=f.available,
        household_can_read=f.household_can_read,
    )


@router.get("", response_model=ProjectListResponse)
def list_projects(user: UserContext = Depends(require_user)) -> ProjectListResponse:
    items = _run(svc.list_visible, user)
    return ProjectListResponse(
        projects=[
            ProjectOut(
                project_id=i.project.project_id,
                name=i.project.name,
                instructions=i.project.instructions,
                scope=i.project.scope,
                is_owner=i.project.is_owner(user),
                chat_count=i.chat_count,
                file_count=i.file_count,
                created_at=i.project.created_at,
                updated_at=i.project.updated_at,
            )
            for i in items
        ]
    )


@router.post(
    "",
    response_model=ProjectOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_same_origin)],
)
def create_project(
    body: ProjectCreateRequest, user: UserContext = Depends(require_user)
) -> ProjectOut:
    project = _run(svc.create, user, body.name, body.instructions)
    return _out(user, project)


@router.get("/{project_id}", response_model=ProjectOut)
def get_project(project_id: str, user: UserContext = Depends(require_user)) -> ProjectOut:
    project = _run(svc.get_visible, user, project_id)
    return _run(_out, user, project)


@router.put("/{project_id}", response_model=ProjectOut, dependencies=[Depends(require_same_origin)])
def update_project(
    project_id: str, body: ProjectUpdateRequest, user: UserContext = Depends(require_user)
) -> ProjectOut:
    sent = body.model_fields_set
    # An explicit null is a mistake, not "unchanged"; an absent field is unchanged.
    if "name" in sent and body.name is None:
        raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid_name")
    if "instructions" in sent and body.instructions is None:
        raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid_instructions")
    project = _run(
        svc.update,
        user,
        project_id,
        name=body.name if "name" in sent else None,
        instructions=body.instructions if "instructions" in sent else None,
    )
    return _run(_out, user, project)


@router.delete(
    "/{project_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_same_origin)],
)
def delete_project(project_id: str, user: UserContext = Depends(require_user)) -> Response:
    _run(svc.delete, user, project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{project_id}/share", response_model=ProjectOut, dependencies=[Depends(require_same_origin)]
)
def share_project(project_id: str, user: UserContext = Depends(require_user)) -> ProjectOut:
    project = _run(svc.share, user, project_id)
    return _run(_out, user, project)


@router.delete(
    "/{project_id}/share", response_model=ProjectOut, dependencies=[Depends(require_same_origin)]
)
def unshare_project(project_id: str, user: UserContext = Depends(require_user)) -> ProjectOut:
    project = _run(svc.unshare, user, project_id)
    return _run(_out, user, project)


@router.get("/{project_id}/files", response_model=ProjectFileListResponse)
def list_project_files(
    project_id: str, user: UserContext = Depends(require_user)
) -> ProjectFileListResponse:
    files = _run(svc.list_files, user, project_id)
    return ProjectFileListResponse(files=[_file_out(f) for f in files])


@router.post(
    "/{project_id}/files",
    response_model=ProjectFileOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_same_origin)],
)
def add_project_file(
    project_id: str, body: ProjectFileAddRequest, user: UserContext = Depends(require_user)
) -> ProjectFileOut:
    return _file_out(_run(svc.add_file, user, project_id, body.document_id))


@router.delete(
    "/{project_id}/files/{file_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_same_origin)],
)
def remove_project_file(
    project_id: str, file_id: str, user: UserContext = Depends(require_user)
) -> Response:
    _run(svc.remove_file, user, project_id, file_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
