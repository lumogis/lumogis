# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The speaker-ID claim a satellite may send (LUM-1101's shape): validated, kept per turn only."""

from __future__ import annotations

import json
from typing import Any

from models.speaker import SpeakerClaim
from pydantic import ValidationError

MAX_CLAIM_BYTES = 4096


def parse(raw: Any) -> SpeakerClaim | None:
    """A valid claim, or ``None`` ("not sure"). Never raises: a malformed claim is just absent."""
    if not isinstance(raw, dict):
        return None
    try:
        if len(json.dumps(raw, default=str)) > MAX_CLAIM_BYTES:
            return None
        return SpeakerClaim.model_validate(raw)
    except (ValidationError, TypeError, ValueError, RecursionError):
        return None
