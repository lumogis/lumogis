# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Privacy levels (LUM-194, LUM-1092, LUM-1125)."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel
from pydantic import StrictBool
from pydantic import model_validator


class InstancePrivacyMode(str, Enum):
    """The four privacy levels, strictest first."""

    LOCAL_ONLY = "local_only"  # Local only (default)
    ALLOW_LOOKUPS = "allow_lookups"  # Local AI + online lookups
    ALLOW_CLEANED = "allow_cleaned"  # Online AI, cleaned
    ALLOW_CLOUD = "allow_cloud"  # Online AI allowed


class PrivacyUserRestriction(str, Enum):
    INHERIT = "inherit"
    ALLOW_CLEANED = "allow_cleaned"
    ALLOW_LOOKUPS = "allow_lookups"
    LOCAL_ONLY = "local_only"


class OutboundUse(str, Enum):
    """Kinds of outbound use that the privacy level decides."""

    # A few words to a public lookup service (web search, page read, weather…).
    ONLINE_LOOKUP = "online_lookup"
    # A question or conversation to an online AI model, as it is.
    ONLINE_AI = "online_ai"
    # Text with names and numbers hidden that the member read and approved.
    ONLINE_AI_CLEANED = "online_ai_cleaned"


class InstancePrivacySettings(BaseModel):
    privacy_mode: InstancePrivacyMode  # the household level
    privacy_effective: InstancePrivacyMode  # equals privacy_mode (kept for clients)


class InstancePrivacyPatch(BaseModel):
    privacy_mode: InstancePrivacyMode | None = None


class MePrivacyModeResponse(BaseModel):
    instance: InstancePrivacySettings
    user_restriction: PrivacyUserRestriction
    privacy_effective: InstancePrivacyMode  # this member's level
    # Levels at or below the household's, strictest first.
    choices: list[InstancePrivacyMode]
    # Health text may go online with names and numbers hidden (LUM-1126). Off by default.
    health_online: bool = False


class MePrivacyModePatch(BaseModel):
    """At least one of the two."""

    user_restriction: PrivacyUserRestriction | None = None
    health_online: StrictBool | None = None

    @model_validator(mode="after")
    def _not_empty(self) -> MePrivacyModePatch:
        if self.user_restriction is None and self.health_online is None:
            raise ValueError("nothing to change")
        return self
