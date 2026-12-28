# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Reversibility — attempt to undo a previously executed action.

attempt_reverse(reverse_token):
  1. Looks up the original AuditEntry by reverse_token.
  2. Checks the entry hasn't already been reversed.
  3. Finds the reverse handler via reverse_action["action_name"] in the registry.
  4. Claims the entry atomically (sets reversed_at), so two concurrent requests
     cannot both run the reverse action (LUM-914). A crash after this point
     leaves the entry marked reversed: running an undo twice is the worse outcome.
  5. Calls executor.execute() with the reverse action.
  6. Releases the claim if the reverse action failed, so it can be retried.
  7. Returns ActionResult from the reversal.
"""

import logging

from actions.audit import claim_reversal
from actions.audit import release_reversal
from models.actions import ActionResult

import config

_log = logging.getLogger(__name__)


def _already_reversed(action_name: str) -> ActionResult:
    return ActionResult(
        success=False,
        output="",
        error=f"Action {action_name!r} has already been reversed",
        code="already_reversed",
    )


def attempt_reverse(reverse_token: str, *, user_id: str) -> ActionResult:
    """Attempt to reverse the action identified by reverse_token.

    Phase 3: ``user_id`` is keyword-only and required. Reversal is scoped
    to the caller's audit rows; an admin endpoint can pass an explicit
    target user_id, but the implicit ``"default"`` fallback is gone.
    """
    if not isinstance(user_id, str) or not user_id:
        raise TypeError("attempt_reverse: user_id (keyword-only) is required")
    # Look up original audit entry.
    try:
        ms = config.get_metadata_store()
        row = ms.fetch_one(
            "SELECT id, action_name, connector, reverse_action, reversed_at "
            "FROM audit_log WHERE reverse_token = %s AND user_id = %s",
            (reverse_token, user_id),
        )
    except Exception as exc:
        return ActionResult(success=False, output="", error=f"Audit lookup failed: {exc}")

    if not row:
        return ActionResult(
            success=False,
            output="",
            error=f"No reversible action found for token: {reverse_token}",
        )

    if row.get("reversed_at"):
        return _already_reversed(row["action_name"])

    reverse_action = row.get("reverse_action")
    if not reverse_action:
        return ActionResult(
            success=False,
            output="",
            error=f"Action {row['action_name']!r} has no reverse action defined",
        )

    # Execute the reverse action.
    from actions.executor import execute

    reverse_name = reverse_action.get("action_name")
    reverse_input = reverse_action.get("input", {})

    if not reverse_name:
        return ActionResult(
            success=False,
            output="",
            error="Reverse action has no action_name",
        )

    try:
        claimed_at = claim_reversal(reverse_token, user_id=user_id)
    except Exception as exc:
        return ActionResult(success=False, output="", error=f"Reversal claim failed: {exc}")
    if claimed_at is None:
        return _already_reversed(row["action_name"])

    # A token-authenticated reverse of the caller's own audit row is itself an
    # explicit per-message approval, so the reverse write executes under ASK
    # (LUM-623). Without approved=True, reversal is denied whenever the
    # connector sits in its default ASK mode — making "reversible" a lie.
    _log.info("Reversing action %r via %r", row["action_name"], reverse_name)
    try:
        result = execute(reverse_name, reverse_input, user_id=user_id, approved=True)
    except Exception:
        release_reversal(reverse_token, user_id=user_id, claimed_at=claimed_at)
        raise

    if result.success:
        _log.info("Action %r successfully reversed", row["action_name"])
    else:
        release_reversal(reverse_token, user_id=user_id, claimed_at=claimed_at)
        _log.warning("Reversal of %r failed: %s", row["action_name"], result.error)

    return result
