# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The ``409`` answer of the routes that turn an optional part on or off."""

from __future__ import annotations

from fastapi import status
from fastapi.responses import JSONResponse

from services import graph_toggle

TOGGLE_RESPONSES: dict = {
    409: {"description": "needs_confirmation, blocked (with ``block``) or busy."},
}


def refuse(exc: graph_toggle.ToggleError) -> JSONResponse:
    """The ``409`` for a refusal; the body never carries more than a code."""
    if isinstance(exc, graph_toggle.NeedsConfirmation):
        body: dict = {"detail": "needs_confirmation"}
    elif isinstance(exc, graph_toggle.Blocked):
        body = {"detail": "blocked", "block": exc.code}
    else:
        body = {"detail": "busy"}
    return JSONResponse(status_code=status.HTTP_409_CONFLICT, content=body)
