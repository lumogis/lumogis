# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What a speaker asks an admin's phone to approve (LUM-907, LUM-1120).

One kind of pending request, **action**, in one table (``speaker_requests``): a ``house_act`` the
taint check forced, or that the principal's Ask mode refused. A conditional
``UPDATE … WHERE state = 'open' …`` decides who wins, so the first admin to act wins and a second
one gets "taken". The push carries no device name (fixed Core text).

The action is bound to ``(domain, service, entity_ids, data)`` and its SHA-256; the approving
admin's tap re-runs the off-limits check on fresh Home Assistant facts, then posts once.

All comparisons of time use the database clock.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Literal

import permissions
from models.notifications import ChannelId
from models.notifications import NotificationType
from models.notifications import TypedNotification
from models.speaker import SpeakerRequestDevice
from models.speaker import SpeakerRequestView
from services.house import ha_write
from services.house import steps
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from services.house.errors import HouseWriteError
from services.house.off_limits import CallSpec
from services.house.off_limits import Refusal
from services.notifications import dispatcher
from services.speaker import ACTION_REQUEST_TTL_SEC
from services.speaker import ACTION_REQUESTS_PER_HOUR
from services.speaker import SAY_NOT_DONE
from services.speaker import activity
from services.speaker import settings as speaker_settings

import config
from services import users as users_service

if TYPE_CHECKING:
    from services.speaker.tools import SpeakerTurnContext

_log = logging.getLogger(__name__)

PURGE_BATCH = 500
MAX_ACTION_WORDS = 200  # the column's limit
_ENTITY_ID = re.compile(r"[a-z_]+\.[a-z0-9_]+")  # a domain has no digits: "21.5" is a number
TITLE = "Lumogis"
BODY_ACTION = "A speaker asked to do something. Open Lumogis to approve it."
TEXT_KEEP_HOURS = 24  # utterance text is cleared this long after a request ends

WORDS_NO_PHONE_ACTION = "I couldn't reach anyone's phone to approve that."
WORDS_NOBODY = "Nobody can get that on their phone right now."
WORDS_TOO_MANY = "That's too many requests for now."


@dataclass(frozen=True)
class RequestOutcome:
    request_id: str | None
    state: Literal["open", "failed", "not_created"]
    dispatched: int
    reason: str | None


def words_for_outcome(outcome: RequestOutcome) -> str:
    """The sentence for a request that did not go out (Core words only)."""
    if outcome.reason == "no_phone":
        return WORDS_NO_PHONE_ACTION
    if outcome.reason == "nobody":
        return WORDS_NOBODY
    if outcome.reason == "too_many":
        return WORDS_TOO_MANY
    return SAY_NOT_DONE


# -- candidates (LUM-1120) ---------------------------------------------------------------------


def candidates() -> list[str]:
    """Every enabled admin (LUM-1120, C1). Known limit: an admin in quiet hours gets no push
    (``dispatcher.py`` skips it), so with every admin in quiet hours the request fails with
    ``WORDS_NO_PHONE_ACTION``."""
    return [u.id for u in users_service.list_users() if not u.disabled and u.role == "admin"]


# -- creation -----------------------------------------------------------------------------------


def _recent(kind: str, token_id: str) -> int:
    row = config.get_metadata_store().fetch_one(
        "SELECT count(*) AS n FROM speaker_requests WHERE token_id = %s AND kind = %s "
        "AND created_at > now() - interval '1 hour'",
        (token_id, kind),
    )
    return int(row["n"]) if row else 0


def _notify(request_id: str, cands: list[str], body: str) -> int:
    """Emit one push per candidate; the count whose Web Push entry says delivered.

    Delivered means queued: Apple also takes pushes for a Home Screen app that was deleted, so
    this never proves that a phone got one.
    """
    reached = 0
    for uid in cands:
        try:
            result = dispatcher.emit(
                TypedNotification(
                    user_id=uid,
                    notification_type=NotificationType.SPEAKER_REQUEST,
                    title=TITLE,
                    body=body,
                    metadata={"target_path": f"/speaker/{request_id}"},
                )
            )
        except Exception as exc:  # noqa: BLE001 - one member's failure never blocks the others
            _log.warning("speaker request notify failed: %s", type(exc).__name__)
            continue
        push = next((c for c in result.channels if c.channel == ChannelId.WEB_PUSH), None)
        if push is not None and push.status == "delivered":
            reached += 1
    return reached


def _finish_create(request_id: str, cands: list[str], body: str) -> RequestOutcome:
    reached = _notify(request_id, cands, body)
    if reached == 0:
        config.get_metadata_store().execute(
            "UPDATE speaker_requests SET state = 'failed', updated_at = now() "
            "WHERE id = %s::uuid AND state = 'open'",
            (request_id,),
        )
        return RequestOutcome(request_id, "failed", 0, "no_phone")
    return RequestOutcome(request_id, "open", reached, None)


def _args_hash(calls: Sequence[CallSpec]) -> str:
    blob = json.dumps(
        [_as_stored(c) for c in calls], sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(blob.encode()).hexdigest()


def _as_stored(spec: CallSpec) -> dict:
    return {
        "domain": spec.domain,
        "service": spec.service,
        "entity_ids": list(spec.entity_ids),
        "data": dict(spec.data),
    }


def _fit(words: str, total: int) -> str:
    """``action_words`` holds 200 characters: cut at a device, never inside an id."""
    if len(words) <= MAX_ACTION_WORDS:
        return words
    head = words[: MAX_ACTION_WORDS - 20].rsplit(", ", 1)[0]
    return f"{head} and {total - len(_ENTITY_ID.findall(head))} more"


def create_action(
    work: ha_write.Work,
    words: str,
    ctx: SpeakerTurnContext,
    *,
    utterance: str | None,
    reason: str,
    action: str,
) -> RequestOutcome:
    """Record an action for approval on an admin's phone. ``utterance`` is ``None`` for an
    identified member's turn: every admin can read the card, so it names the command only."""
    if _recent("action", ctx.token_id) >= ACTION_REQUESTS_PER_HOUR:
        return RequestOutcome(None, "not_created", 0, "too_many")
    cands = candidates()
    if not cands:
        return RequestOutcome(None, "not_created", 0, "nobody")
    calls = [c.spec for c in work.checked]
    stored = {
        "calls": [_as_stored(c) for c in calls],
        "names": dict(work.names),
        "left_out": [x.entity_id for x in work.left_out if x.entity_id],
        "action": action,
    }
    row = config.get_metadata_store().fetch_one(
        "INSERT INTO speaker_requests (kind, action, args_hash, action_words, utterance, reason, "
        "token_id, satellite_id, area_id, candidates, expires_at) VALUES ('action', %s::jsonb, "
        "%s, %s, %s, %s, %s::uuid, %s, %s, %s, now() + make_interval(secs => %s)) RETURNING id",
        (
            json.dumps(stored),
            _args_hash(calls),
            _fit(words, sum(len(c.entity_ids) for c in calls)),
            utterance[:300] if utterance else None,
            reason,
            ctx.token_id,
            ctx.satellite_id,
            ctx.area_id,
            cands,
            ACTION_REQUEST_TTL_SEC,
        ),
    )
    return _finish_create(str(row["id"]), cands, BODY_ACTION)


# -- reading ------------------------------------------------------------------------------------


def _row_for(request_id: str, user_id: str) -> dict | None:
    """The row, only for a candidate who is an enabled admin now (any other caller reads "not
    found", never "forbidden"). ``candidates`` is a snapshot taken when the request was made, so
    the role is checked again here: this is the only role gate on read, approve and decline."""
    try:
        uuid.UUID(request_id)
    except (ValueError, TypeError, AttributeError):
        return None
    row = config.get_metadata_store().fetch_one(
        "SELECT *, (expires_at <= now()) AS past FROM speaker_requests WHERE id = %s::uuid",
        (request_id,),
    )
    if row is None or user_id not in (row["candidates"] or ()):
        return None
    user = users_service.get_user_by_id(user_id)
    if user is None or user.disabled or user.role != "admin":
        return None
    return row


def open_for(user_id: str) -> list[dict]:
    """The open requests this user may answer (the rule of ``_row_for``), oldest first."""
    user = users_service.get_user_by_id(user_id)
    if user is None or user.disabled or user.role != "admin":
        return []
    return config.get_metadata_store().fetch_all(
        "SELECT id, expires_at FROM speaker_requests WHERE state = 'open' AND expires_at > now() "
        "AND %s = ANY(candidates) ORDER BY created_at LIMIT 5",
        (user_id,),
    )


@dataclass(frozen=True)
class _Stored:
    """A request's ``action`` column."""

    calls: tuple[CallSpec, ...]
    names: dict[str, str]
    left_out: tuple[str, ...]
    action: str


def _stored(row: dict) -> _Stored | None:
    """``None`` for a row that is not in this shape: nothing of it is run."""
    try:
        action = row["action"]
        if isinstance(action, str):
            action = json.loads(action)
        calls = tuple(
            CallSpec(c["domain"], c["service"], tuple(c["entity_ids"]), dict(c.get("data") or {}))
            for c in action["calls"]
        )
        names = {str(k): str(v) for k, v in action["names"].items()}
        left_out = tuple(str(i) for i in action["left_out"])
        return _Stored(calls, names, left_out, str(action["action"])) if calls else None
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _devices(stored: _Stored | None) -> list[SpeakerRequestDevice]:
    """Every device with what happens to it. The id stays beside the friendly name, which alone
    can mislead."""
    out = []
    for call in stored.calls if stored else ():
        for entity_id in call.entity_ids:
            name = activity.clean_text(stored.names.get(entity_id, ""))
            out.append(
                SpeakerRequestDevice(
                    name=f"{name} ({entity_id})" if name else entity_id,
                    change=ha_write.change_for(call),
                )
            )
    return out


def get_for_member(request_id: str, user_id: str) -> SpeakerRequestView | None:
    row = _row_for(request_id, user_id)
    if row is None:
        return None
    state = row["state"]
    if state in ("open", "claimed") and row["past"]:
        state = "expired"
    is_open = state == "open"
    return SpeakerRequestView(
        id=str(row["id"]),
        kind="action",
        state=state,
        action_words=row["action_words"] if is_open else None,
        devices=_devices(_stored(row)) if is_open else [],
        utterance=row["utterance"] if is_open else None,
        reason=row["reason"],
        speaker_label=speaker_settings.speaker_label(row["satellite_id"], row["area_id"]),
        created_at=row["created_at"],
        expires_at=row["expires_at"],
    )


# -- acting -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Acted:
    """The result of a member's tap: an HTTP status and a body the route returns as it is."""

    status: int
    body: dict


def _taken_error(state: str) -> Acted:
    mapping = {"claimed": "taken", "open": "taken"}
    return Acted(409, {"error": mapping.get(state, state)})


def decline(request_id: str, user_id: str) -> Acted:
    row = _row_for(request_id, user_id)
    if row is None:
        return Acted(404, {"error": "not_found"})
    if row["past"] and row["state"] in ("open", "claimed"):
        return Acted(409, {"error": "expired"})
    won = config.get_metadata_store().fetch_one(
        "UPDATE speaker_requests SET state = 'declined', updated_at = now() "
        "WHERE id = %s::uuid AND state = 'open' AND expires_at > now() "
        "AND %s = ANY(candidates) RETURNING id",
        (request_id, user_id),
    )
    if won is None:
        return _taken_error(row["state"])
    return Acted(200, {"declined": True})


def _fail_open_row(request_id: str) -> None:
    """Close an ``open`` request as ``failed`` (a stored action that must not run)."""
    config.get_metadata_store().execute(
        "UPDATE speaker_requests SET state = 'failed', updated_at = now() "
        "WHERE id = %s::uuid AND state = 'open'",
        (request_id,),
    )


def approve(request_id: str, user_id: str) -> Acted:
    """Approve an action request: re-check every call, claim, post once (in that order)."""
    from services.house.connection import house_available

    row = _row_for(request_id, user_id)
    if row is None or row["kind"] != "action":
        return Acted(404, {"error": "not_found"})
    if row["state"] != "open":
        return (
            _taken_error(row["state"])
            if row["state"] == "claimed"
            else Acted(409, {"error": row["state"]})
        )
    if row["past"]:
        return Acted(409, {"error": "expired"})
    stored = _stored(row)
    if stored is None or _args_hash(stored.calls) != row["args_hash"]:
        _fail_open_row(request_id)
        return Acted(409, {"error": "tampered"})
    if not house_available():
        return Acted(409, {"error": "house_off"})
    try:
        checked = ha_write.recheck_all(
            stored.calls, step=stored.action in steps.RELATIVE, deadline=time.monotonic() + 10
        )
    except (HouseBusy, HouseNotConnected, HouseReadError, HouseWriteError):
        return Acted(502, {"error": "house_write_failed"})
    if isinstance(checked, Refusal):
        _fail_open_row(request_id)
        return Acted(409, {"error": checked.reason, "words": ha_write.refusal_words(checked)})
    # Known gap: recheck, claim and post do not share one write slot (`act` holds one), so a
    # concurrent speaker command can land in the few ms between them. The claim is the only
    # thing that stops a double run.
    ms = config.get_metadata_store()
    won = ms.fetch_one(
        "UPDATE speaker_requests SET state = 'claimed', claimed_by = %s, claimed_at = now(), "
        "updated_at = now() WHERE id = %s::uuid AND state = 'open' AND expires_at > now() "
        "AND %s = ANY(candidates) RETURNING id",
        (user_id, request_id, user_id),
    )
    if won is None:
        return Acted(409, {"error": "taken"})
    final = "open"  # whatever happens below, the row leaves "claimed" in exactly one way
    try:
        allowed = permissions.check_permission(
            "homeassistant", "house_act", True, user_id=user_id, approved=True
        )
        if not allowed:
            final = "failed"
            return Acted(409, {"error": "off_limits"})
        ran = ha_write.run_calls(checked.checked, deadline=time.monotonic() + 10)
        skipped = checked.left_out  # off or offline since it was asked
        activity.record_ran(
            action=stored.action,
            satellite_id=row["satellite_id"],
            area_id=row["area_id"],
            calls=stored.calls,
            done=ran.done,
            failed=ran.failed,
            unsure=ran.unsure,
            left_out=(*stored.left_out, *(x.entity_id for x in skipped)),
            names=stored.names,
            approved=True,
        )
        if ran.done:
            final = "done"
            body = {"done": True, "words": ha_write.report(stored.calls, ran, skipped)}
            if ran.failed or ran.unsure or skipped:
                body["partial"] = True
            return Acted(200, body)
        code = ran.error.code if ran.error else None
        if code == "rejected":
            final = "failed"
            return Acted(502, {"error": "house_rejected"})
        if code == "timeout":
            # Home Assistant may have run it: a second tap could run it twice.
            final = "failed"
            return Acted(502, {"error": "house_write_unknown"})
        # NOTE: "unreachable" also covers a 5xx or a dropped connection after the request was
        # sent, so a retry may repeat a call Home Assistant ran. Accepted: every service in
        # off_limits.ALLOWED sets a state (no toggle), and a step is stored as the value it
        # came to, so running it twice changes nothing.
        return Acted(502, {"error": "house_write_failed"})
    except Exception as exc:  # noqa: BLE001 - HouseBusy, a DB error: retryable until it expires
        _log.warning("speaker approve failed: %s", type(exc).__name__)
        return Acted(502, {"error": "house_write_failed"})
    finally:
        try:
            ms.execute(
                "UPDATE speaker_requests SET state = %s, claimed_by = CASE WHEN %s = 'open' "
                "THEN NULL ELSE claimed_by END, updated_at = now() "
                "WHERE id = %s::uuid AND state = 'claimed' AND claimed_by = %s",
                (final, final, request_id, user_id),
            )
        except Exception as exc:  # noqa: BLE001 - bounded: expire_and_purge moves it to expired
            _log.error("speaker approve could not settle the row: %s", type(exc).__name__)


# -- lifetimes ----------------------------------------------------------------------------------


def expire_and_purge() -> None:
    """Move requests past their time to ``expired``, clear old text, delete week-old rows."""
    ms = config.get_metadata_store()
    ms.execute(
        "UPDATE speaker_requests SET state = 'expired', updated_at = now() WHERE id IN ("
        " SELECT id FROM speaker_requests WHERE state IN ('open','claimed') "
        " AND expires_at <= now() LIMIT %s)",
        (PURGE_BATCH,),
    )
    ms.execute(
        "UPDATE speaker_requests SET utterance = NULL, updated_at = now() "
        "WHERE id IN (SELECT id FROM speaker_requests WHERE state IN ('expired','declined','done',"
        "'failed') AND utterance IS NOT NULL "
        "AND updated_at < now() - make_interval(hours => %s) LIMIT %s)",
        (TEXT_KEEP_HOURS, PURGE_BATCH),
    )
    ms.execute(
        "DELETE FROM speaker_requests WHERE id IN (SELECT id FROM speaker_requests "
        "WHERE created_at < now() - interval '7 days' LIMIT %s)",
        (PURGE_BATCH,),
    )
