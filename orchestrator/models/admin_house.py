# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Request and response models for ``/api/v1/admin/house`` (LUM-908).

The token and the password never appear in a response model.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from pydantic import Field
from pydantic import field_validator
from services.house.verdicts import VerdictCode

CAMERA_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class HomeAssistantPut(BaseModel):
    base_url: str = Field(max_length=2048)
    token: str | None = Field(default=None, min_length=20, max_length=4096)

    @field_validator("base_url")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


class FrigatePut(BaseModel):
    base_url: str = Field(max_length=2048)
    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=1024)
    excluded_cameras: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("base_url")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


class EnabledPut(BaseModel):
    enabled: bool


class CertificateConfirm(BaseModel):
    fingerprint_sha256: str = Field(max_length=200)

    @field_validator("fingerprint_sha256")
    @classmethod
    def _hex64(cls, v: str) -> str:
        cleaned = v.replace(":", "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", cleaned):
            raise ValueError("fingerprint must be 64 hexadecimal characters")
        return cleaned


class HomeAssistantPublic(BaseModel):
    configured: bool
    enabled: bool
    base_url: str | None = None
    updated_at: datetime | None = None
    updated_by: str | None = None


class FrigatePublic(BaseModel):
    configured: bool
    enabled: bool
    base_url: str | None = None
    signs_in: bool = False
    certificate_pinned: bool = False
    fingerprint_sha256: str | None = None
    excluded_cameras: list[str] = Field(default_factory=list)
    needs_attention: bool = False
    updated_at: datetime | None = None


class HomeAssistantSpeech(BaseModel):
    """Talk's use of Home Assistant's speech recognition (LUM-1216)."""

    enabled: bool = False
    # ``None`` when Home Assistant is not connected or off.
    state: (
        Literal[
            "ready",
            "none",
            "online_only",
            "remote",
            "unreadable",
            "paused",
            "stt_off",
            "other_language",
        ]
        | None
    ) = None
    assistant: str | None = None
    language: str | None = None


class HousePublic(BaseModel):
    home_assistant: HomeAssistantPublic
    frigate: FrigatePublic
    # LUM-907: what the speaker feature needs (shown on the Speakers part of the page).
    speakers_model_tools: bool = False
    speakers_model_reason: Literal["no_local_model", "no_tool_support"] | None = None
    speakers_need_sign_in: bool = False
    rooms_level: Literal["full", "entities_only", "none"] | None = None
    speech: HomeAssistantSpeech = Field(default_factory=HomeAssistantSpeech)


class HouseTestResult(BaseModel):
    ok: bool | None
    code: VerdictCode
    detail: str
    admin_token: bool = False
    fingerprint_sha256: str | None = None
    version: str | None = None
    time_zone: str | None = None
    known_cameras: list[str] | None = None
    known_cameras_source: Literal["config", "recent_events"] | None = None
