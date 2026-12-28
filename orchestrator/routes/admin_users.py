# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Admin-only user management endpoints.

Mounted at ``/api/v1/admin/users`` per the family-LAN multi-user plan §11.
Strictly admin-only — every route carries ``Depends(require_admin)``.

Routes
------
* ``POST   /api/v1/admin/users``              — create a user (admin or user role).
* ``GET    /api/v1/admin/users``              — list all users with operational fields.
* ``POST   /api/v1/admin/users/{id}/password`` — set password (invalidates sessions per LUM-29).
* ``PATCH  /api/v1/admin/users/{id}``       — update role and/or disabled flag.
* ``DELETE /api/v1/admin/users/{id}``        — hard-delete a user.

Safety invariants enforced here (not in :mod:`services.users`)
--------------------------------------------------------------
1. **Cannot delete the last active admin.** Returns 400.
2. **Cannot demote the last active admin to ``user``.** Returns 400.
3. **Cannot disable the last active admin.** Returns 400.
4. **Cannot self-delete or self-disable.** Returns 400 — admins must
   demote themselves first or rely on another admin. This avoids an
   admin locking themselves out mid-session.
5. **Email uniqueness** enforced by the underlying
   :func:`services.users.create_user` (returns 409 on duplicate).
6. **Disable / role-demote / delete** revoke browser sessions via
   :mod:`services.auth_sessions`; access JWTs obey ``token_version`` until TTL.
"""

from __future__ import annotations

import logging

from auth import get_user
from authz import require_admin
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from fastapi import status
from models.auth import AckOk
from models.auth import AdminUserPasswordResetRequest
from models.auth import SessionAdminListResponse
from models.auth import SessionAdminRowPublic
from models.auth import UserAdminView
from models.auth import UserCreateRequest
from models.auth import UserPatchRequest
from models.user_erasure import MemberDeleteResponse
from models.user_export import ArchiveInventoryEntry
from models.user_export import ImportPlan
from models.user_export import ImportReceipt
from models.user_export import ImportRefused
from models.user_export import ImportRequest
from models.user_invite import InviteAdminRow
from models.user_invite import InviteMintRequest
from models.user_invite import InviteMintResponse

from services import auth_sessions as auth_sessions_service
from services import user_erasure
from services import user_export as user_export_service
from services import user_invites as user_invites_service
from services import users as users_service

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin/users",
    tags=["admin-users"],
    dependencies=[Depends(require_admin)],
)


def _to_admin_view(internal) -> UserAdminView:
    """Project an :class:`InternalUser` to the admin-visible response."""
    return UserAdminView(
        id=internal.id,
        email=internal.email,
        role=internal.role,
        disabled=internal.disabled,
        created_at=internal.created_at,
        last_login_at=internal.last_login_at,
        last_seen_at=internal.last_seen_at,
        display_name=internal.display_name,  # LUM-585
    )


@router.post(
    "",
    response_model=UserAdminView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_same_origin)],
)
def create_user(body: UserCreateRequest) -> UserAdminView:
    """Create a new account. Returns 409 on duplicate email."""
    # LUM-853: with auth off ``require_admin`` is a no-op and this still writes a real ``users``
    # row (the next restart then refuses to boot, or the bootstrap admin is never created). The
    # Web hides this surface in single-user mode; the API itself is unchanged.
    try:
        user = users_service.create_user(
            email=str(body.email),
            password=body.password,
            role=body.role,
        )
    except ValueError as exc:
        # services.users.create_user raises this on duplicate email
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    _log.info("admin: created user_id=%s email=%s role=%s", user.id, user.email, user.role)
    return _to_admin_view(user)


@router.get("", response_model=list[UserAdminView])
def list_users() -> list[UserAdminView]:
    """List every user. Order: oldest-first (creation order)."""
    return [_to_admin_view(u) for u in users_service.list_users()]


@router.post(
    "/invites",
    response_model=InviteMintResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_same_origin)],
)
def mint_invite(body: InviteMintRequest, request: Request) -> InviteMintResponse:
    caller = get_user(request)
    internal, plaintext = user_invites_service.mint_invite(
        role=body.role,
        allows_shared=body.allows_shared,
        created_by=caller.user_id,
    )
    invite_url = user_invites_service.build_invite_url(plaintext)
    _log.info(
        "admin: minted invite id=%s role=%s by=%s",
        internal.id,
        internal.role,
        caller.user_id,
    )
    return InviteMintResponse(
        invite=user_invites_service.to_admin_row(internal),
        invite_url=invite_url,
        token=plaintext,
    )


@router.get("/invites", response_model=dict)
def list_invites() -> dict[str, list[InviteAdminRow]]:
    rows = [user_invites_service.to_admin_row(i) for i in user_invites_service.list_invites()]
    return {"invites": rows}


@router.delete(
    "/invites/{invite_id}",
    dependencies=[Depends(require_same_origin)],
)
def revoke_invite(invite_id: str, request: Request) -> dict:
    caller = get_user(request)
    ok = user_invites_service.revoke_invite(invite_id, actor_admin_id=caller.user_id)
    if not ok:
        raise HTTPException(status_code=404, detail="invite not found")
    return {"ok": True}


@router.post(
    "/{user_id}/password",
    response_model=AckOk,
    dependencies=[Depends(require_same_origin)],
)
def reset_user_password(
    user_id: str,
    body: AdminUserPasswordResetRequest,
    request: Request,
) -> AckOk:
    """Set ``user_id``'s password. Allowed for disabled accounts (login stays blocked).

    Revokes browser refresh sessions via ``services.users`` password path (LUM-29).
    """
    # LUM-885: the same path also revokes the target's MCP tokens, and the audits
    # name the acting admin. (Kept out of the docstring: it is the OpenAPI text.)
    caller = get_user(request)
    try:
        users_service.admin_reset_user_password(
            user_id, body.new_password, by_admin_user_id=caller.user_id
        )
    except users_service.PasswordPolicyViolationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError:
        raise HTTPException(status_code=404, detail="user not found") from None

    caller = get_user(request)
    _log.info(
        "admin: password reset target_user_id=%s by=%s",
        user_id,
        caller.user_id,
    )
    return AckOk()


@router.patch(
    "/{user_id}",
    response_model=UserAdminView,
    dependencies=[Depends(require_same_origin)],
)
def patch_user(user_id: str, body: UserPatchRequest, request: Request) -> UserAdminView:
    """Update ``role``, ``disabled``, and/or ``display_name``. Any field may be
    omitted; at least one is required.

    Refuses changes that would leave zero active admins, and refuses
    self-disable to avoid locking the calling admin out mid-session. Setting
    ``display_name`` to ``""`` / whitespace clears it (LUM-585 — the attribution
    label then falls back to the email local-part).
    """
    target = users_service.get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="user not found")

    if body.role is None and body.disabled is None and body.display_name is None:
        raise HTTPException(
            status_code=400,
            detail="at least one of {role, disabled, display_name} required",
        )

    caller = get_user(request)

    new_role = body.role if body.role is not None else target.role
    new_disabled = body.disabled if body.disabled is not None else target.disabled

    will_be_active_admin = (new_role == "admin") and (new_disabled is False)
    is_currently_last_admin = (
        target.role == "admin" and not target.disabled and users_service.count_admins() == 1
    )

    if is_currently_last_admin and not will_be_active_admin:
        raise HTTPException(
            status_code=400,
            detail="refusing to demote or disable the last active admin",
        )

    if body.disabled is True and target.id == caller.user_id:
        raise HTTPException(
            status_code=400,
            detail="refusing to self-disable; ask another admin",
        )

    try:
        if body.role is not None and body.role != target.role:
            users_service.update_role(user_id, body.role, by_admin_user_id=caller.user_id)
        if body.disabled is not None and body.disabled != target.disabled:
            # Thread ``by_admin_user_id`` so the cascade-revoke audit emitted
            # by ``set_disabled`` (per plan ``mcp_token_user_map`` D7/D14)
            # records the acting admin instead of the disabled user.
            users_service.set_disabled(
                user_id,
                body.disabled,
                by_admin_user_id=caller.user_id,
            )
    except users_service.LastAdminError:
        # Another admin was deleted, demoted or disabled since the check above.
        raise HTTPException(
            status_code=400,
            detail="refusing to demote or disable the last active admin",
        ) from None
    if body.display_name is not None:
        # LUM-585 — admin-managed attribution label; "" / whitespace clears it
        # (→ NULL → email local-part fallback). Audited below with the acting admin.
        users_service.set_display_name(user_id, body.display_name)
        _log.info("admin: set display_name user_id=%s by=%s", user_id, caller.user_id)

    updated = users_service.get_user_by_id(user_id)
    if updated is None:
        # Should not happen — covered defensively to keep mypy + the tests honest
        raise HTTPException(status_code=500, detail="user vanished after update")

    _log.info(
        "admin: patched user_id=%s role=%s disabled=%s by=%s",
        updated.id,
        updated.role,
        updated.disabled,
        caller.user_id,
    )
    return _to_admin_view(updated)


def _hash_preview(h: str) -> str | None:
    """First four hex chars of a 64-char hash (admin hint only)."""
    if len(h) < 4:
        return None
    return h[:4]


@router.get("/{user_id}/sessions", response_model=SessionAdminListResponse)
def admin_list_user_sessions(user_id: str) -> SessionAdminListResponse:
    """List active ``auth_sessions`` rows for ``user_id`` (admin)."""
    if users_service.get_user_by_id(user_id) is None:
        raise HTTPException(status_code=404, detail="user not found")
    rows = auth_sessions_service.list_sessions_for_admin(user_id)
    sessions: list[SessionAdminRowPublic] = []
    for r in rows:
        sessions.append(
            SessionAdminRowPublic(
                id=r.id,
                device_label=r.device_label,
                created_at=r.created_at,
                last_used_at=r.last_used_at,
                expires_at=r.expires_at,
                ip_hint=_hash_preview(r.ip_hash),
                ua_hint=_hash_preview(r.ua_hash),
            )
        )
    return SessionAdminListResponse(sessions=sessions)


@router.delete(
    "/{user_id}/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    response_class=Response,
    dependencies=[Depends(require_same_origin)],
)
def admin_revoke_user_session(user_id: str, session_id: str, request: Request) -> Response:
    caller = get_user(request)
    if users_service.get_user_by_id(user_id) is None:
        raise HTTPException(status_code=404, detail="user not found")
    row = auth_sessions_service.revoke_session_admin(
        target_user_id=user_id,
        session_id=session_id,
        admin_user_id=caller.user_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/{user_id}",
    response_model=MemberDeleteResponse,
    dependencies=[Depends(require_same_origin)],
)
def delete_user(user_id: str, request: Request) -> MemberDeleteResponse:
    """Delete a member and everything Lumogis holds for them; returns the receipt.

    400 if it would leave zero admins, 409 while the watched folders file under the member.
    A receipt with ``status: partial`` means a store was unreachable: the account is gone
    and Lumogis keeps retrying the rest.
    """
    target = users_service.get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="user not found")

    caller = get_user(request)
    is_last_active_admin = (
        target.role == "admin" and not target.disabled and users_service.count_admins() == 1
    )
    if is_last_active_admin:
        # Check first — most informative when the sole admin tries to
        # self-delete (the self-delete check below is generic).
        raise HTTPException(
            status_code=400,
            detail="refusing to delete the last active admin",
        )

    if target.id == caller.user_id:
        raise HTTPException(
            status_code=400,
            detail="refusing to self-delete here; use Settings, Delete my account",
        )

    try:
        receipt = user_erasure.erase_member(user_id, by_admin_user_id=caller.user_id)
    except users_service.LastAdminError:
        # A concurrent change left this account as the last active admin.
        raise HTTPException(
            status_code=400,
            detail="refusing to delete the last active admin",
        ) from None
    except user_erasure.InboxOwnerError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=user_erasure.INBOX_OWNER_DETAIL
        ) from None
    if receipt is None:
        # A concurrent delete won between the pre-check and the call.
        raise HTTPException(status_code=404, detail="user not found")
    _log.info("admin: deleted user_id=%s by=%s", user_id, caller.user_id)
    return MemberDeleteResponse(receipt=receipt)


# ─── Per-user import endpoints (plan: per_user_backup_export) ───────────────
#
# Mounted under a sibling prefix so /api/v1/admin/users/* keeps its
# resource-oriented URL space and the import endpoints don't have to
# fake a noun like "imports" inside the user namespace. ``main.py``
# imports both `router` and `imports_router` (added below) and
# registers them separately.


imports_router = APIRouter(
    prefix="/api/v1/admin/user-imports",
    tags=["admin-user-imports"],
    dependencies=[Depends(require_admin)],
)


# Maps the structured ``ImportRefused.refusal_reason`` to an HTTP
# status code. Centralised so the contract is greppable from a single
# place; matches the table in the plan §"Import refusal contract".
_REFUSAL_TO_STATUS: dict[str, int] = {
    # Use the integer literal so newer + older Starlette installs both
    # work (HTTP_413_CONTENT_TOO_LARGE replaced HTTP_413_REQUEST_ENTITY_TOO_LARGE).
    "archive_too_large": 413,
    "archive_integrity_failed": status.HTTP_400_BAD_REQUEST,
    "archive_unsafe_entry_names": status.HTTP_400_BAD_REQUEST,
    "manifest_invalid": status.HTTP_400_BAD_REQUEST,
    "missing_user_record": status.HTTP_400_BAD_REQUEST,
    "manifest_section_count_mismatch": status.HTTP_400_BAD_REQUEST,
    "missing_sections": status.HTTP_400_BAD_REQUEST,
    "unsupported_format_version": status.HTTP_400_BAD_REQUEST,
    "forbidden_path": status.HTTP_403_FORBIDDEN,
    "email_exists": status.HTTP_409_CONFLICT,
    "uuid_collision_on_parent_table": status.HTTP_409_CONFLICT,
}


def _refusal_to_http(exc: ImportRefused) -> HTTPException:
    code = _REFUSAL_TO_STATUS.get(exc.refusal_reason, status.HTTP_400_BAD_REQUEST)
    return HTTPException(
        status_code=code,
        detail={"refusal_reason": exc.refusal_reason, "payload": exc.payload},
    )


@imports_router.post(
    "",
    dependencies=[Depends(require_same_origin)],
)
def create_user_import(
    body: ImportRequest,
    request: Request,
    response: Response,
) -> ImportReceipt | ImportPlan:
    """Import an archive — ``dry_run=true`` returns an :class:`ImportPlan`
    without writing; ``dry_run=false`` mints a fresh user and returns
    an :class:`ImportReceipt` with HTTP ``201 Created`` plus a
    ``Location: /api/v1/admin/users/{new_user_id}`` header pointing to
    the canonical resource for the freshly-minted account.

    Dry-run preserves ``200 OK`` (it is non-mutating — no resource was
    created, so 201 + Location would be a lie).

    Refusals carry ``refusal_reason`` + structured ``payload`` in the
    HTTP detail body (mapped via ``_REFUSAL_TO_STATUS``); see the plan's
    "Import refusal contract" table for the full reason→status mapping.
    """
    caller = get_user(request)
    try:
        if body.dry_run:
            plan = user_export_service.dry_run_import(
                body.archive_path,
                str(body.new_user.email),
            )
            return plan
        receipt = user_export_service.import_user(
            archive_path=body.archive_path,
            new_user_email=str(body.new_user.email),
            new_user_password=body.new_user.password,
            new_user_role=body.new_user.role,
        )
        _log.info(
            "admin: imported archive=%s new_user_id=%s by=%s",
            body.archive_path,
            receipt.new_user_id,
            caller.user_id,
        )
        # 201 + Location: the import minted a brand-new ``users`` row;
        # the canonical resource for that row is the
        # ``/api/v1/admin/users/{id}`` endpoint registered above. Using
        # ``response.status_code = 201`` (rather than declaring it on
        # the decorator) keeps the dry-run branch on 200 — the contract
        # depends on the body shape.
        response.status_code = status.HTTP_201_CREATED
        response.headers["Location"] = f"/api/v1/admin/users/{receipt.new_user_id}"
        return receipt
    except ImportRefused as exc:
        raise _refusal_to_http(exc) from exc


@imports_router.get(
    "",
    response_model=list[ArchiveInventoryEntry],
)
def list_user_imports() -> list[ArchiveInventoryEntry]:
    """Inventory of every archive under ``${USER_EXPORT_DIR}/*/``.

    Read-only; opens each zip just long enough to parse its
    ``manifest.json``. Bad archives are surfaced via ``manifest_status``
    rather than excluded — operators need to see them to clean up.
    """
    return user_export_service.list_archives()
