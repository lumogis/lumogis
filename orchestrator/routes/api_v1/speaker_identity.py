# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Speakers that know who is asking (LUM-1111): the member's page and the admin's part.

An admin links a member to a Home Assistant person, phone and voiceprint; only the member can turn
it on, sees their own log, and goes live. No admin route says who turned it on, whose trial
failed, or what is in anyone's log. A speaker token can call none of this.
"""

from __future__ import annotations

import logging

from auth import UserContext
from auth import get_user
from authz import require_admin
from authz import require_user
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from models.speaker_identity import SpeakerIdentityAdminPut
from models.speaker_identity import SpeakerIdentityAdminResponse
from models.speaker_identity import SpeakerIdentityPut
from models.speaker_identity import SpeakerIdentityResponse
from models.speaker_identity import SpeakerIdentitySpeaker
from models.speaker_identity import SpeakerIdentitySpeakerPut
from models.speaker_identity import SpeakerLink
from models.speaker_identity import SpeakerLinkOption
from models.speaker_identity import SpeakerLinkOptions
from models.speaker_identity import SpeakerLinkPut
from models.speaker_identity import SpeakerLogReview
from models.speaker_identity import SpeakerLogRowOut
from models.speaker_identity import SpeakerTestWindowPost
from rate_limit import RequestRateLimiter
from routes.admin_house import _speaker_audit
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from services.speaker import identity_log
from services.speaker import identity_settings as svc
from services.speaker import link_options
from services.speaker import settings as speaker_settings

from services import users

_log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/me/speaker-identity",
    tags=["v1-speaker-identity"],
    dependencies=[Depends(require_user)],
)
admin_router = APIRouter(
    prefix="/api/v1/admin/speaker-identity",
    tags=["v1-speaker-identity"],
    dependencies=[Depends(require_admin)],
)
_SAME_ORIGIN = [Depends(require_same_origin)]
_options_limiter = RequestRateLimiter(max_requests=10, window_seconds=60)


def _conflict(code: str, **extra: object) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": code, **extra})


def _unreachable() -> HTTPException:
    return HTTPException(status_code=503, detail={"code": "home_assistant_unreachable"})


# -- the member ---------------------------------------------------------------------------------


def _response(m: svc.MemberIdentity) -> SpeakerIdentityResponse:
    names: tuple[str | None, str | None, str | None] = (None, None, None)
    changed = False
    if m.linked:
        try:
            names = link_options.names_for(m)
            if m.confirmed_at is not None:
                count = link_options.voiceprint_count(m.voiceprint_entity)
                # No count (the voice add-on is stopped) is not a change.
                changed = count is not None and count != m.confirmed_count
        except (HouseReadError, HouseNotConnected):
            pass  # the page still loads, without names
        if m.confirmed_at is not None:
            reported = svc.reported_enrolment(m.voiceprint_entity)
            changed = changed or reported != m.confirmed_enrolment_at
    return SpeakerIdentityResponse(
        linked=m.linked,
        person_name=names[0],
        phone_name=names[1],
        voiceprint_name=names[2],
        enabled=m.enabled,
        notify=m.notify,
        voiceprint_confirmed=m.confirmed_at is not None,
        voiceprint_changed=changed,
        house_live=not svc.household().trial_mode,
        trial_started_at=m.trial_started_at,
        trial_failed=m.trial_failed_at is not None,
        live_since=m.live_since,
        owner_tests=m.owner_tests,
        test_window=m.test_window,
        test_window_until=m.test_window_until,
        blockers=svc.member_blockers(m) if m.live_since is None else [],
        spoken_test_blockers=svc.live_window_blockers(m) if m.live_since is None else [],
    )


@router.get("", response_model=SpeakerIdentityResponse)
def get_my_speaker_identity(user: UserContext = Depends(require_user)):
    return _response(svc.get_member(user.user_id))


@router.put("", response_model=SpeakerIdentityResponse, dependencies=_SAME_ORIGIN)
def put_my_speaker_identity(body: SpeakerIdentityPut, user: UserContext = Depends(require_user)):
    ticks = dict(body.owner_tests)
    if body.confirm_voiceprint:
        m = svc.get_member(user.user_id)
        if not m.linked:
            raise HTTPException(status_code=422, detail={"code": "not_linked"})
        enrolment_at = svc.reported_enrolment(m.voiceprint_entity)
        if enrolment_at is None:
            raise _conflict("no_speaker_report")
        try:
            count = link_options.voiceprint_count(m.voiceprint_entity)
        except (HouseReadError, HouseNotConnected):
            raise _unreachable() from None
        if count is None:
            raise _unreachable()
        if svc.confirm_voiceprint(user.user_id, count=count, enrolment_at=enrolment_at):
            ticks.pop("O2", None)  # a changed voiceprint needs that test again, not this tick
    try:
        m = svc.put_member(
            user.user_id, enabled=body.enabled, notify=body.notify, owner_tests=ticks
        )
    except svc.Blocked as exc:
        raise HTTPException(status_code=422, detail={"code": exc.blockers[0]}) from None
    return _response(m)


@router.post("/trial/restart", response_model=SpeakerIdentityResponse, dependencies=_SAME_ORIGIN)
def restart_my_trial(user: UserContext = Depends(require_user)):
    return _response(svc.restart_trial(user.user_id))


@router.post("/go-live", response_model=SpeakerIdentityResponse, dependencies=_SAME_ORIGIN)
def go_live(user: UserContext = Depends(require_user)):
    try:
        return _response(svc.go_live(user.user_id))
    except svc.Blocked as exc:
        raise _conflict("not_ready", blockers=exc.blockers) from None


@router.post("/test-window", response_model=SpeakerIdentityResponse, dependencies=_SAME_ORIGIN)
def open_test_window(body: SpeakerTestWindowPost, user: UserContext = Depends(require_user)):
    try:
        return _response(svc.open_window(user.user_id, body.kind))
    except svc.Blocked as exc:
        raise _conflict("not_ready", blockers=exc.blockers) from None


def _row_out(r: identity_log.LogRow) -> SpeakerLogRowOut:
    return SpeakerLogRowOut(
        id=r.id,
        at=r.at,
        speaker=r.speaker_label or r.satellite_id,
        decision=r.decision,
        reason=r.reason,
        score=r.score,
        runner_up=r.runner_up,
        speech_seconds=r.speech_seconds,
        phone_area_match=r.phone_area_match,
        phone_distance_m=r.phone_distance_m,
        live=r.live,
        test_run=r.test_run,
        review=r.review,
    )


@router.get("/log", response_model=list[SpeakerLogRowOut])
def my_speaker_log(
    before: int | None = Query(default=None, ge=1, le=2**63 - 1),
    limit: int = Query(default=50, ge=1, le=100),
    user: UserContext = Depends(require_user),
):
    rows = identity_log.list_for_member(user.user_id, before=before, limit=limit)
    return [_row_out(r) for r in rows]


@router.post("/log/{row_id}/review", response_model=SpeakerLogRowOut, dependencies=_SAME_ORIGIN)
def review_my_speaker_log(
    row_id: int, body: SpeakerLogReview, user: UserContext = Depends(require_user)
):
    if not 1 <= row_id < 2**63:
        raise HTTPException(status_code=404, detail="not_found")
    try:
        row = identity_log.review(row_id, user.user_id, body.verdict)
    except identity_log.NotATestRow:
        raise _conflict("not_a_test_row") from None
    if row is None:  # someone else's row reads exactly like no row
        raise HTTPException(status_code=404, detail="not_found")
    return _row_out(row)


# -- the admin ----------------------------------------------------------------------------------


def _admin_response() -> SpeakerIdentityAdminResponse:
    house = svc.household()
    linked = {m.user_id: m for m in svc.linked_members()}

    def link(u) -> SpeakerLink:
        m = linked.get(u.id)
        return SpeakerLink(
            user_id=u.id,
            name=users._label(u) or u.id,  # noqa: SLF001 - the one attribution-label precedence
            ha_person_entity=m.ha_person_entity if m else None,
            presence_entity=m.presence_entity if m else None,
            voiceprint_entity=m.voiceprint_entity if m else None,
        )

    return SpeakerIdentityAdminResponse(
        voice_source=house.voice_source,
        trial_mode=house.trial_mode,
        speech_files_kept=house.last_tts_disk_cache,
        blockers=svc.house_blockers(house) if house.trial_mode else [],
        reason_counts=identity_log.counts_for_admin(),
        speakers=[
            SpeakerIdentitySpeaker(
                satellite_id=s.satellite_id,
                label=s.label,
                personal_answers=s.personal_answers,
                tested_at=s.tested_at,
            )
            for s in speaker_settings.list_speakers()
        ],
        links=[link(u) for u in users.list_users() if not u.disabled],
    )


@admin_router.get("", response_model=SpeakerIdentityAdminResponse)
def get_speaker_identity_admin():
    return _admin_response()


@admin_router.put("", response_model=SpeakerIdentityAdminResponse, dependencies=_SAME_ORIGIN)
def put_speaker_identity_admin(body: SpeakerIdentityAdminPut, request: Request):
    try:
        svc.put_household(voice_source=body.voice_source, trial_mode=body.trial_mode)
    except svc.Blocked as exc:
        raise _conflict("not_ready", blockers=exc.blockers) from None
    _speaker_audit("__speaker__.identity", get_user(request).user_id, body.model_dump())
    return _admin_response()


@admin_router.get("/options", response_model=SpeakerLinkOptions)
def get_speaker_link_options(request: Request):
    if not _options_limiter.check(get_user(request).user_id):
        raise HTTPException(status_code=429, detail={"code": "rate_limited"})
    try:
        o = link_options.load()
    except (HouseReadError, HouseNotConnected):
        raise _unreachable() from None

    def out(pairs: list[tuple[str, str]]) -> list[SpeakerLinkOption]:
        return [SpeakerLinkOption(entity_id=e, name=n) for e, n in pairs]

    return SpeakerLinkOptions(
        persons=out(o.persons), phones=out(o.phones), voiceprints=out(o.voiceprints)
    )


@admin_router.put(
    "/members/{user_id}", response_model=SpeakerIdentityAdminResponse, dependencies=_SAME_ORIGIN
)
def put_speaker_link(user_id: str, body: SpeakerLinkPut, request: Request):
    if users.get_user_by_id(user_id) is None:
        raise HTTPException(status_code=404, detail="not_found")
    try:
        svc.link_member(
            user_id,
            ha_person=body.ha_person_entity,
            presence=body.presence_entity,
            voiceprint=body.voiceprint_entity,
        )
    except svc.Taken as exc:
        raise _conflict(exc.code) from None
    _speaker_audit(
        "__speaker__.identity_link",
        get_user(request).user_id,
        {"member": user_id, "linked": body.ha_person_entity is not None},
    )
    return _admin_response()


@admin_router.put(
    "/speakers/{satellite_id}",
    response_model=SpeakerIdentityAdminResponse,
    dependencies=_SAME_ORIGIN,
)
def put_speaker_identity_speaker(
    satellite_id: str, body: SpeakerIdentitySpeakerPut, request: Request
):
    if speaker_settings.get_speaker(satellite_id) is None:
        raise HTTPException(status_code=404, detail="not_found")
    voice = None
    if body.tested:
        # The mark belongs to the voice sensor the tests ran with, and stops counting without it.
        try:
            voice = link_options.voice_sensor(satellite_id)
        except (HouseReadError, HouseNotConnected):
            raise _unreachable() from None
        if voice is None:
            raise _conflict("no_voice_sensor")
    speaker_settings.set_identity(
        satellite_id,
        personal_answers=body.personal_answers,
        tested=body.tested,
        tested_voice_entity=voice,
    )
    _speaker_audit(
        "__speaker__.identity_speaker",
        get_user(request).user_id,
        {"satellite_id": satellite_id, **body.model_dump()},
    )
    return _admin_response()
