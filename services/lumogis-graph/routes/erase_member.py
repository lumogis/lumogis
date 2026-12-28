# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""KG service `POST /erase-member`: delete one member's private graph data (LUM-188).

Core calls this when an account is deleted. It is synchronous and not a webhook, because
Core must know that it happened: the webhook path answers before the work is done. Calling
it again is safe, and Core does so for an hour to catch events that were still queued.

  - Bearer token auth: same matrix as `/webhook` (see `webhook.check_webhook_auth`).
  - Every bank is cleared, not only the household one.
  - What the member shared with the household stays (nodes with ``scope: shared``); Core
    keeps the matching rows.
  - 503 when there is no graph store or it fails part-way; Core retries.
"""

import logging

from fastapi import APIRouter
from fastapi import Header
from fastapi import HTTPException
from pydantic import BaseModel
from pydantic import Field

import config
from routes.webhook import check_webhook_auth

router = APIRouter()
_log = logging.getLogger(__name__)

_BANKS = ("coding", "default", "personal")
_BATCH = 5000


class EraseMemberRequest(BaseModel):
    user_id: str = Field(min_length=1)


class EraseMemberResponse(BaseModel):
    nodes_deleted: int


def _erase(gs, user_id: str) -> int:
    """Delete the member's private nodes, and their edges except between shared nodes."""
    removed = 0
    while True:
        rows = gs.query(
            "MATCH (n) WHERE n.user_id = $uid AND coalesce(n.scope, 'personal') <> 'shared' "
            "WITH n LIMIT $batch "
            "WITH n, 1 AS one DETACH DELETE n RETURN count(one) AS deleted",
            {"uid": user_id, "batch": _BATCH},
        )
        n = int(rows[0]["deleted"]) if rows else 0
        removed += n
        if n < _BATCH:
            break
    gs.query(
        "MATCH (a)-[r]->(b) WHERE r.user_id = $uid AND NOT (coalesce(a.scope, '') = 'shared' "
        "AND coalesce(b.scope, '') = 'shared') DELETE r",
        {"uid": user_id},
    )
    return removed


@router.post("/erase-member")
def post_erase_member(
    body: EraseMemberRequest,
    authorization: str | None = Header(default=None),
) -> EraseMemberResponse:
    """Delete the member's nodes and edges in every bank."""
    check_webhook_auth(authorization)
    removed = 0
    try:
        for bank in _BANKS:
            gs = config.get_graph_store(bank)
            if gs is None:
                raise HTTPException(status_code=503, detail="graph store unavailable")
            removed += _erase(gs, body.user_id)
    except HTTPException:
        raise
    except Exception as exc:
        _log.exception("erase-member failed")
        raise HTTPException(status_code=503, detail="graph store failed") from exc
    return EraseMemberResponse(nodes_deleted=removed)
