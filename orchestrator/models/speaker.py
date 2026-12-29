# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Request and response models of the Home Assistant speaker surface (LUM-907).

``SpeakerTurnIn`` is the contract with the Home Assistant component in
``clients/home-assistant``; a pinned test compares its field names with the component's.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field


class SpeakerTurnIn(BaseModel):
    """One sentence from a speaker. Unknown keys are ignored (the component and Core may skew)."""

    model_config = ConfigDict(extra="ignore")

    v: int = Field(default=1, ge=1, le=1)
    text: str = Field(min_length=1, max_length=1000)
    conversation_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")
    language: str = Field(
        default="en", max_length=16, pattern=r"^[A-Za-z]{2,3}([-_][A-Za-z0-9]{2,8})?$"
    )
    device_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")
    satellite_id: str | None = Field(
        default=None, max_length=128, pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$"
    )
    area_id: str | None = Field(default=None, max_length=64, pattern=r"^[a-z0-9_]+$")
    timeout_s: int = Field(default=25, ge=5, le=120)
    speaker_claim: dict | None = None  # parsed by speaker.claims.parse; size-capped by the route


class SpeakerSpeakIn(BaseModel):
    """One piece of an answer to speak. Unknown keys are ignored, as above."""

    model_config = ConfigDict(extra="ignore")

    text: str = Field(min_length=1, max_length=200)
    language: str | None = Field(default=None, pattern=r"^[A-Za-z]{2,3}([-_][A-Za-z0-9]{1,8})*$")


class SpeakerClaim(BaseModel):
    """Who the speaker-ID add-on thinks is talking (LUM-1101's shape).

    Never proof: Core reads the same things from Home Assistant itself (LUM-1111). The last five
    fields are facts only code running inside Home Assistant can see.
    """

    model_config = ConfigDict(extra="ignore")

    source: str | None = Field(default=None, max_length=32)
    satellite_id: str | None = Field(default=None, max_length=128)
    device_id: str | None = Field(default=None, max_length=64)
    area_id: str | None = Field(default=None, max_length=64)
    speaker: str | None = Field(default=None, max_length=128)
    ha_person: str | None = Field(default=None, max_length=128, pattern=r"^person\.[a-z0-9_]+$")
    score: float | None = Field(default=None, ge=0, le=1)
    runner_up_score: float | None = Field(default=None, ge=0, le=1)
    speech_seconds: float | None = Field(default=None, ge=0, le=60)
    error: str | None = Field(default=None, max_length=32)
    observed_at: datetime | None = None
    listening_started_at: datetime | None = None
    voice_wait_ms: int | None = Field(default=None, ge=0, le=60_000)
    # Home Assistant keeps every spoken phrase as an audio file unless this is off.
    tts_disk_cache: bool | None = None
    # The newest report of any Bluetooth presence sensor; names no phone.
    presence_alive_at: datetime | None = None
    # Voiceprint count sensor -> the last moment its enrolment switch may have been on.
    enrolment_last_on: dict[str, datetime] | None = Field(default=None, max_length=50)
    voice_source_version: str | None = Field(default=None, max_length=32)


class SpeakerTurnOut(BaseModel):
    speech: str  # plain text, at most 600 characters
    continue_conversation: bool  # the speech ends with a question
    conversation_id: str


class SpeakerTokenPublic(BaseModel):
    id: str
    label: str
    created_at: datetime
    last_used_at: datetime | None = None


class SpeakerTokenMinted(SpeakerTokenPublic):
    token: str = Field(repr=False)  # shown once


class SpeakerSettingsPut(BaseModel):
    operate_mode: Literal["DO", "ASK"]
    off_limits_entities: list[str] = Field(max_length=200)


class SpeakerSettingsOut(BaseModel):
    operate_mode: Literal["DO", "ASK"]
    off_limits_entities: list[str]
    # The rules Core always applies, in words, so the admin page states them without guessing.
    always_off_limits: list[str]


class SpeakerPut(BaseModel):
    # An old client that still sends member_ids / personal_read_aloud gets 200, not 422.
    model_config = ConfigDict(extra="ignore")

    label: str = Field(max_length=40)


class SpeakerPublic(BaseModel):
    satellite_id: str
    area_id: str | None
    label: str
    last_seen: datetime


class SpeakerRequestOpen(BaseModel):
    """A request waiting for a yes: where to go and until when, never what was asked."""

    id: str
    expires_at: datetime


class SpeakerRequestsOpen(BaseModel):
    requests: list[SpeakerRequestOpen]


class SpeakerRequestDevice(BaseModel):
    name: str  # the friendly name, with the entity id behind it
    change: str


class SpeakerRequestView(BaseModel):
    id: str
    kind: Literal["action"]
    state: Literal["open", "claimed", "done", "declined", "expired", "failed"]
    action_words: str | None = None
    devices: list[SpeakerRequestDevice] = Field(default_factory=list)
    utterance: str | None = None
    reason: Literal["read_outside", "ask_mode"] | None = None
    speaker_label: str
    created_at: datetime
    expires_at: datetime
