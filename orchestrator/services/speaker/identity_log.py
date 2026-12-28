# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The log of identification decisions: signals, reason and time, never words or audio (LUM-1111).

A row belongs to a member only when the voice was theirs *and* they had turned this on; only they
can read it. Every other row has no member, and an admin sees counts per reason only. Rows live 30
days.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from models.notifications import NotificationType
from models.notifications import TypedNotification
from services.notifications import dispatcher
from services.speaker import identity_settings
from services.speaker.identity import POLICY_VERSION
from services.speaker.identity import Evidence
from services.speaker.identity import IdentityDecision
from services.speaker.identity import _age
from services.speaker.identity import _number
from services.speaker.identity import check_reading

import config

_log = logging.getLogger(__name__)

KEEP_DAYS = 30
_RECENT = f"created_at > now() - interval '{KEEP_DAYS} days'"


@dataclass(frozen=True)
class LogRow:
    id: int
    at: datetime
    satellite_id: str
    speaker_label: str
    decision: str
    reason: str
    score: float | None
    runner_up: float | None
    speech_seconds: float | None
    phone_area_match: bool | None
    phone_distance_m: float | None
    live: bool
    test_run: bool
    review: str | None


_SELECT = (
    "SELECT l.id, l.created_at, l.satellite_id, COALESCE(s.label, '') AS label, l.decision, "
    "l.reason, l.score, l.runner_up, l.speech_seconds, l.phone_area_match, l.phone_distance_m, "
    "l.live, l.test_run, l.review FROM speaker_identity_log l "
    "LEFT JOIN house_speakers s ON s.satellite_id = l.satellite_id "
)


def _row(r: dict) -> LogRow:
    return LogRow(
        id=r["id"],
        at=r["created_at"],
        satellite_id=r["satellite_id"],
        speaker_label=r["label"],
        decision=r["decision"],
        reason=r["reason"],
        score=r["score"],
        runner_up=r["runner_up"],
        speech_seconds=r["speech_seconds"],
        phone_area_match=r["phone_area_match"],
        phone_distance_m=r["phone_distance_m"],
        live=r["live"],
        test_run=r["test_run"],
        review=r["review"],
    )


def _insert(
    e: Evidence, d: IdentityDecision, *, live: bool, test_run: bool, with_reading: bool
) -> bool:
    c, v = e.claim, e.voice
    observed = v.updated_at if with_reading and v is not None else None
    row = config.get_metadata_store().fetch_one(
        "INSERT INTO speaker_identity_log (user_id, satellite_id, voice_entity_id, observed_at, "
        "decision, reason, live, policy_version, score, runner_up, speech_seconds, voice_wait_ms, "
        "phone_area_match, phone_distance_m, phone_age_s, tts_disk_cache, test_run) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT DO NOTHING RETURNING id",
        (
            d.member_id,
            e.satellite_id,
            v.entity_id if v else None,
            observed,
            "identified" if d.identified else "not_identified",
            d.reason,
            live,
            POLICY_VERSION,
            _number(v.score) if v else None,
            _number(v.runner_up) if v else None,
            _number(v.speech_seconds) if v else None,
            c.voice_wait_ms if c else None,
            e.phone.area_id == e.satellite_area if e.phone and e.phone.area_id else None,
            _number(e.phone.distance_m) if e.phone else None,
            _age(c.presence_alive_at, e.ha_time) if c else None,
            c.tts_disk_cache if c else None,
            test_run,
        ),
    )
    return row is not None


def record(e: Evidence, d: IdentityDecision, *, live: bool, test_run: bool) -> bool:
    """Write the decision before anything is answered. False when the reading was used already.

    A second turn on the same reading gets a row of its own without the reading, never the
    member's answer. Raises when nothing could be written."""
    fresh = check_reading(e) is None  # a stale or mismatched reading is not this turn's to use up
    if _insert(e, d, live=live, test_run=test_run, with_reading=fresh):
        return True
    reused = IdentityDecision("reused_reading", d.member_id)
    _insert(e, reused, live=False, test_run=test_run, with_reading=False)
    return False


# -- the member's own page ----------------------------------------------------------------------


def list_for_member(user_id: str, *, before: int | None, limit: int) -> list[LogRow]:
    # SCOPE-EXEMPT: the member's own rows, keyed by user_id only.
    rows = config.get_metadata_store().fetch_all(
        _SELECT + f"WHERE l.user_id = %s AND l.{_RECENT} AND (%s::bigint IS NULL OR l.id < %s) "
        "ORDER BY l.id DESC LIMIT %s",
        (user_id, before, before, limit),
    )
    return [_row(r) for r in rows]


class NotATestRow(Exception):
    """``test`` is only for turns inside the recording test window."""


def review(row_id: int, user_id: str, verdict: str) -> LogRow | None:
    """The member's verdict on their own row; None when there is no such row of theirs."""
    ms = config.get_metadata_store()
    with ms.transaction():
        # SCOPE-EXEMPT: the member's own rows, keyed by user_id only.
        row = ms.fetch_one(
            "SELECT live, test_run, decision, review FROM speaker_identity_log "
            f"WHERE id = %s AND user_id = %s AND {_RECENT} FOR UPDATE",
            (row_id, user_id),
        )
        if row is None:
            return None
        if verdict == "test" and not row["test_run"]:
            raise NotATestRow
        ms.execute(
            "UPDATE speaker_identity_log SET review = %s, reviewed_at = now() WHERE id = %s",
            (verdict, row_id),
        )
        wrong = (
            verdict == "not_me" and row["review"] != "not_me" and row["decision"] == "identified"
        )
        if wrong:
            identity_settings.wrong_person(user_id, live=row["live"])
        updated = ms.fetch_one(_SELECT + "WHERE l.id = %s", (row_id,))
    if wrong and row["live"]:
        tell_admins(
            NotificationType.SPEAKER_WRONG_PERSON,
            "A speaker took someone for another person. "
            "Personal answers at speakers are off until you turn them on again.",
        )
    return _row(updated)


def tell_admins(notification_type: NotificationType, body: str) -> None:
    """One fixed Core sentence to every active admin, linking to the speaker settings."""
    from services import users

    for user in users.list_users():
        if user.role != "admin" or user.disabled:
            continue
        try:
            dispatcher.emit(
                TypedNotification(
                    user_id=user.id,
                    notification_type=notification_type,
                    title="Lumogis",
                    body=body,
                    metadata={"target_path": "/settings/home-assistant"},
                )
            )
        except Exception as exc:  # noqa: BLE001 - one admin's failure never blocks the others
            _log.warning("speaker: admin message failed: %s", type(exc).__name__)


# -- admin counts and upkeep --------------------------------------------------------------------


def counts_for_admin() -> dict[str, int]:
    rows = config.get_metadata_store().fetch_all(
        f"SELECT reason, count(*) AS n FROM speaker_identity_log WHERE {_RECENT} "
        "GROUP BY reason ORDER BY n DESC, reason"
    )
    return {r["reason"]: int(r["n"]) for r in rows}


def prune() -> None:
    """Daily. Never raises. A recognised turn that expires unreviewed during a trial starts the
    trial's two weeks over, so evidence cannot vanish unseen."""
    try:
        ms = config.get_metadata_store()
        with ms.transaction():
            gone = ms.fetch_all(
                f"DELETE FROM speaker_identity_log WHERE NOT ({_RECENT}) "
                "RETURNING user_id, decision, review, test_run, created_at"
            )
            unseen = {
                r["user_id"]
                for r in gone
                if r["user_id"]
                and r["decision"] == "identified"
                and r["review"] is None
                and not r["test_run"]
            }
            for user_id in unseen:
                # SCOPE-EXEMPT: the member's own rows, keyed by user_id only.
                ms.execute(
                    "UPDATE speaker_member_identity SET trial_started_at = now() "
                    "WHERE user_id = %s AND live_since IS NULL AND trial_started_at IS NOT NULL",
                    (user_id,),
                )
    except Exception as exc:  # noqa: BLE001 - the next run catches up
        _log.warning("speaker identity: prune failed: %s", type(exc).__name__)
