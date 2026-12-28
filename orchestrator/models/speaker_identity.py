# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Request and response models of "speakers that know who is asking" (LUM-1111)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator

_REQ = ConfigDict(extra="forbid")
_PERSON = r"^person\.[a-z0-9_]{1,200}$"
_SENSOR = r"^sensor\.[a-z0-9_]{1,200}$"

MemberTest = Literal["O2", "O3", "O5", "O6"]
TestWindow = Literal["live", "recording"]


class SpeakerIdentityPut(BaseModel):
    """The member's own choices. ``confirm_voiceprint`` says "this voiceprint is mine, as it is"."""

    model_config = _REQ

    enabled: bool
    notify: bool = True
    confirm_voiceprint: bool = False
    owner_tests: dict[MemberTest, bool] = Field(default_factory=dict)


class SpeakerIdentityResponse(BaseModel):
    linked: bool
    person_name: str | None  # None also when Home Assistant could not be read just now
    phone_name: str | None
    voiceprint_name: str | None
    enabled: bool
    notify: bool
    voiceprint_confirmed: bool
    voiceprint_changed: bool
    house_live: bool  # the household has left trial mode
    trial_started_at: datetime | None
    trial_failed: bool
    live_since: datetime | None
    owner_tests: dict[MemberTest, bool]
    test_window: TestWindow | None
    test_window_until: datetime | None
    blockers: list[str]
    spoken_test_blockers: list[str]


class SpeakerTestWindowPost(BaseModel):
    model_config = _REQ

    kind: TestWindow


class SpeakerLogRowOut(BaseModel):
    """One decision: signals only. There is no question, answer or audio to show."""

    id: int
    at: datetime
    speaker: str
    decision: Literal["identified", "not_identified"]
    reason: str
    score: float | None
    runner_up: float | None
    speech_seconds: float | None
    phone_area_match: bool | None
    phone_distance_m: float | None
    live: bool
    test_run: bool
    review: Literal["me", "not_me", "test"] | None


class SpeakerLogReview(BaseModel):
    model_config = _REQ

    verdict: Literal["me", "not_me", "test"]


class SpeakerIdentityAdminPut(BaseModel):
    model_config = _REQ

    voice_source: Literal["none", "voxprint"]
    trial_mode: bool


class SpeakerIdentitySpeakerPut(BaseModel):
    model_config = _REQ

    personal_answers: bool
    tested: bool | None = None  # None leaves the mark as it is


class SpeakerIdentitySpeaker(BaseModel):
    satellite_id: str
    label: str
    personal_answers: bool
    tested_at: datetime | None


class SpeakerLinkPut(BaseModel):
    """All three, or none (which removes the link)."""

    model_config = _REQ

    ha_person_entity: str | None = Field(default=None, pattern=_PERSON)
    presence_entity: str | None = Field(default=None, pattern=_SENSOR)
    voiceprint_entity: str | None = Field(default=None, pattern=_SENSOR)

    @model_validator(mode="after")
    def _all_or_none(self) -> SpeakerLinkPut:
        given = [self.ha_person_entity, self.presence_entity, self.voiceprint_entity]
        if any(given) and not all(given):
            raise ValueError("person, phone and voiceprint are set together")
        return self


class SpeakerLink(BaseModel):
    """A member and their link. Never says whether the member turned it on."""

    user_id: str
    name: str
    ha_person_entity: str | None
    presence_entity: str | None
    voiceprint_entity: str | None


class SpeakerIdentityAdminResponse(BaseModel):
    voice_source: Literal["none", "voxprint"]
    trial_mode: bool
    speech_files_kept: bool | None  # None: no speaker has reported it yet
    blockers: list[str]
    reason_counts: dict[str, int]
    speakers: list[SpeakerIdentitySpeaker]
    links: list[SpeakerLink]


class SpeakerLinkOption(BaseModel):
    entity_id: str
    name: str


class SpeakerLinkOptions(BaseModel):
    persons: list[SpeakerLinkOption]
    phones: list[SpeakerLinkOption]
    voiceprints: list[SpeakerLinkOption]
